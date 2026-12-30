"""Frontend-facing payments + salary API (bare routes, envelope-wrapped)."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response
from rest_framework.status import HTTP_400_BAD_REQUEST
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from accounts.models import User
from core.api import EnvelopeMixin, as_date_iso, as_datetime_iso, ok
from core.models import PaymentMethod
from core.permissions import ModuleGatePermission
from core.photos import photo_url
from core.school import alias_params, error, paginated_list
from core.schooltime import local_today
from staff.models import Employee, Leave, Teacher
from students.models import Student, student_pks
from students.permissions import (
    IsManagementRole,
    IsManagementStaffOrReadOnly,
    MANAGEMENT_ROLES,
)

from .models import FeeHead, FeeStructure, LedgerHead, LedgerTransaction, Payment, SalaryRecord


def compute_payment(amount, discount, paid, payment_date):
    # School ledger knows four states only (same as the Vue frontend).
    # The status reads the ROUNDED due: 100.00 - 33.33 - 66.67 leaves a
    # ~1e-14 float residue that is > 0 raw but prints as 0.00 — receipts
    # used to say "Due: 0.00" with status "partial", corrupting dues
    # reports. Rounding decides before the status does.
    due = round(max(0.0, float(amount) - float(discount) - float(paid)), 2)
    if due <= 0:
        status_value = "paid"
    elif float(paid) > 0:
        status_value = "partial"
    else:
        status_value = "pending"
    return {"due": due, "status": status_value}


def resolve_payment_method(value):
    if not value:
        return None
    normalized = str(value).strip().lower()
    method = (
        PaymentMethod.objects.filter(type=normalized).first()
        or PaymentMethod.objects.filter(label__iexact=value).first()
    )
    if not method:
        method = PaymentMethod.objects.create(
            label=str(value).title(), type=normalized, enabled=True
        )
    return method


def method_type_of(method):
    return method.type if method else "cash"


def next_receipt_number(payment_date, instance_id=None):
    prefix = f"RCP-{payment_date.replace('-', '')}-"
    seqs = [
        int(r.receipt_number[len(prefix):])
        for r in Payment.objects.filter(receipt_number__startswith=prefix)
        if r.receipt_number[len(prefix):].isdigit()
    ]
    nxt = max(seqs, default=0) + 1
    return f"{prefix}{nxt:03d}"


class PaymentFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    studentId = serializers.SerializerMethodField()
    studentName = serializers.SerializerMethodField()
    classId = serializers.SerializerMethodField()
    classLabel = serializers.SerializerMethodField()
    feeType = serializers.CharField(source="fee_type")
    amount = serializers.SerializerMethodField()
    discount = serializers.SerializerMethodField()
    paid = serializers.SerializerMethodField()
    due = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    paymentMethod = serializers.SerializerMethodField()
    paymentDate = serializers.DateField(source="payment_date", format="%Y-%m-%d")
    paymentMonths = serializers.SerializerMethodField()
    breakdown = serializers.SerializerMethodField()
    collectorName = serializers.CharField(source="collector_name")
    collectorEmail = serializers.SerializerMethodField()
    receiptNumber = serializers.CharField(source="receipt_number")
    notes = serializers.CharField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.public_id or f"pay_{obj.pk}"

    def get_studentId(self, obj):
        return str(obj.student_id)

    def get_studentName(self, obj):
        return obj.student.name

    def get_classId(self, obj):
        unit = getattr(obj.student, "unit", None)
        return unit.public_id if unit else ""

    def get_classLabel(self, obj):
        unit = getattr(obj.student, "unit", None)
        return unit.label if unit else ""

    def get_amount(self, obj):
        return float(obj.amount)

    def get_discount(self, obj):
        return float(obj.discount)

    def get_paid(self, obj):
        return float(obj.paid)

    def get_due(self, obj):
        return float(obj.due)

    def get_status(self, obj):
        return obj.status

    def get_paymentMethod(self, obj):
        return method_type_of(obj.payment_method)

    def get_paymentMonths(self, obj):
        return obj.payment_months or []

    def get_breakdown(self, obj):
        rows = obj.breakdown or []
        clean = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            # New rows store the display label in feeType; old rows may carry
            # only feeName — both name the same head.
            fee_type = str(row.get("feeName") or row.get("feeType") or "").strip()
            if not fee_type:
                continue
            try:
                line = {
                    "feeType": fee_type,
                    "amount": float(row.get("amount") or 0),
                    "paid": float(row.get("paid") or 0),
                }
            except (TypeError, ValueError):
                continue
            # The cycle a recurring line paid for (and its catalog item) must
            # survive serialization: the collect page matches receipts to
            # dues by (name, dueFor) and falls back to FIFO without it.
            due_for = str(row.get("dueFor") or "").strip()
            if due_for:
                line["dueFor"] = due_for[:10]
            if row.get("feeItemId"):
                line["feeItemId"] = str(row["feeItemId"])
            clean.append(line)
        return clean

    def get_collectorEmail(self, obj):
        return ""

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)

    def to_representation(self, obj):
        data = super().to_representation(obj)
        computed = compute_payment(
            data["amount"], data["discount"], data["paid"], data["paymentDate"]
        )
        data["due"] = computed["due"]
        data["status"] = computed["status"]
        return data


def apply_payment_filters(qs, params):
    params = alias_params(params)
    search = params.get("search")
    if search:
        qs = qs.filter(
            Q(student__name__icontains=search)
            | Q(student_id__in=student_pks([search]))
            | Q(receipt_number__icontains=search)
        )
    if params.get("feeType"):
        qs = qs.filter(fee_type=params["feeType"])
    if params.get("status"):
        qs = qs.filter(status=params["status"])
    if params.get("studentId"):
        qs = qs.filter(student_id__in=student_pks([params["studentId"]]))
    if params.get("unitId"):
        qs = qs.filter(student__unit__public_id=params["unitId"])
    if params.get("batchId"):
        qs = qs.filter(student__section__public_id=params["batchId"])
    if params.get("from"):
        qs = qs.filter(payment_date__gte=params["from"])
    if params.get("to"):
        qs = qs.filter(payment_date__lte=params["to"])
    return qs.order_by("-payment_date")


def month_bounds(month_key):
    """``YYYY-MM`` → (first day, first day of next month)."""
    try:
        year, month = (int(part) for part in month_key.split("-"))
        if not 1 <= month <= 12:
            return None
    except (AttributeError, TypeError, ValueError):
        return None
    start = date(year, month, 1)
    end = date(year + (month == 12), (month % 12) + 1, 1)
    return start, end


def months_outstanding(student, month_keys):
    """One student's unpaid total across the selected ``YYYY-MM`` cycles.

    Mirrors the collect screen: each receipt line is matched to a fee row by
    (name, dueFor); an old receipt without dueFor falls onto the oldest unpaid
    row with the same name (FIFO). Overflow and legacy receipts whose head
    label changed spill onto the remaining unpaid rows oldest-first so the
    per-row ledger still adds up to the student's real balance. Without this a
    month filter would list a student who already paid that month (or paid in
    full) but still shows an old unpaid row.
    """
    month_keys = set(month_keys)
    rows = []
    for fee in student.fee_breakdown.all():
        name = (fee.fee_name or fee.fee_type or "").strip()
        if not name:
            continue
        rows.append(
            {
                "name": name,
                "name_key": name.lower(),
                "due_for": fee.due_for,
                "charge": float(fee.amount or 0),
                "paid": 0.0,
                "id": fee.id or 0,
            }
        )
    rows.sort(key=lambda r: (r["due_for"] or date.min, r["id"]))
    by_key = {
        f'{r["name_key"]}||{r["due_for"].isoformat() if r["due_for"] else ""}': r
        for r in rows
    }

    def remaining(row):
        return max(0.0, row["charge"] - row["paid"])

    def allocate(name, due_for, amount):
        amount = float(amount or 0)
        if amount <= 0:
            return
        name_key = name.strip().lower()
        exact = by_key.get(f"{name_key}||{due_for}")
        if exact is not None:
            take = min(amount, remaining(exact))
            exact["paid"] += take
            amount -= take
            if amount <= 1e-9:
                return
        # Same fee name, oldest unpaid cycle first (FIFO overflow).
        for row in rows:
            if amount <= 1e-9:
                return
            if row["name_key"] == name_key and remaining(row) > 1e-9:
                take = min(amount, remaining(row))
                row["paid"] += take
                amount -= take
        # Legacy receipt written under an old head label / bundled amount:
        # any money left over still paid down this student's other rows.
        for row in rows:
            if amount <= 1e-9:
                return
            if remaining(row) > 1e-9:
                take = min(amount, remaining(row))
                row["paid"] += take
                amount -= take

    payments = [
        p
        for p in student.payments.all()
        if p.status in (Payment.Status.PAID, Payment.Status.PARTIAL)
    ]
    payments.sort(key=lambda p: (p.payment_date or date.min, p.id or 0))
    for payment in payments:
        lines = payment.breakdown or []
        attributions = []
        for line in lines:
            name = (line.get("feeName") or line.get("feeType") or "").strip()
            if not name:
                continue
            attributions.append(
                (
                    name,
                    str(line.get("dueFor") or "")[:10],
                    float(line.get("paid") or 0),
                )
            )
        if not attributions:
            attributions = [
                ((payment.fee_type or "").strip(), "", float(payment.paid or 0))
            ]
        for name, due_for, paid in attributions:
            if not name or paid <= 0:
                continue
            allocate(name, due_for, paid)

    # The stored balance is authoritative: a fully-paid student (due <= 0)
    # cannot owe any month, whatever the old receipt shape looks like.
    if float(student.due_amount or 0) <= 0.005:
        return 0.0

    total = 0.0
    for row in rows:
        due_for = row["due_for"]
        if not due_for or due_for.strftime("%Y-%m") not in month_keys:
            continue
        total += max(0.0, row["charge"] - row["paid"])
    return round(total, 2)


class PaymentViewSet(EnvelopeMixin, ModelViewSet):
    queryset = Payment.objects.select_related("student", "student__unit", "payment_method")
    serializer_class = PaymentFrontSerializer
    lookup_field = "public_id"
    filter_backends = [OrderingFilter]
    ordering_fields = ["payment_date", "amount", "paid"]
    ordering = ["-payment_date"]
    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get_permissions(self):
        # The dues list is a management report — every student's balance with
        # guardian contacts attached. A parent's fee view reads its own
        # children's receipts (/students/<id>/payments), never this list.
        if self.action == "dues":
            return [IsManagementRole(), ModuleGatePermission()]
        return super().get_permissions()

    def get_queryset(self):
        qs = self.queryset.all()
        user = getattr(self.request, "user", None)
        if getattr(user, "role", None) == User.Role.PARENT:
            # The parent portal reads receipt rows for its own children
            # (/students/<id>/payments). The flat list must not become a way
            # around that, so a parent sees only rows of the children linked
            # to that login.
            from core.frontend_views import my_students

            qs = qs.filter(student_id__in=my_students(user).values("pk"))
        return apply_payment_filters(qs, self.request.query_params)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        return paginated_list(self, queryset, PaymentFrontSerializer, message="Payments retrieved")

    def _build(self, payload, skip_receipt=False):
        student_id = str(payload.get("studentId", "")).strip()
        student = Student.find(student_id)
        if not student:
            raise ValueError("Student not found")
        breakdown = self._clean_breakdown(payload.get("breakdown"))
        if breakdown:
            # One receipt, several heads: sums travel on the receipt,
            # per-head attribution in breakdown.
            amount = sum(r["amount"] for r in breakdown)
            paid = sum(r["paid"] for r in breakdown)
            discount = 0.0
            fee_type = breakdown[0]["feeType"]
        else:
            amount = float(payload.get("amount") or 0)
            discount = float(payload.get("discount") or 0)
            paid = float(payload.get("paid") or 0)
            fee_type = str(payload.get("feeName") or payload.get("feeType") or "").strip()
            if not fee_type:
                raise ValueError("Fee name is required")
        payment_date = str(payload.get("paymentDate") or local_today().isoformat())
        computed = compute_payment(amount, discount, paid, payment_date)
        receipt = "" if skip_receipt else next_receipt_number(payment_date)
        return {
            "student": student,
            "fee_type": fee_type,
            "amount": amount,
            "discount": discount,
            "paid": paid,
            "due": computed["due"],
            "status": computed["status"],
            "payment_method": resolve_payment_method(payload.get("paymentMethod") or "cash"),
            "payment_date": payment_date,
            "payment_months": payload.get("paymentMonths") or [],
            "breakdown": breakdown,
            "collector_name": str(payload.get("collectorName") or "Admin"),
            "receipt_number": receipt,
            "notes": str(payload.get("notes") or ""),
        }

    @staticmethod
    def _clean_breakdown(raw):
        """[{feeName|feeType, amount, paid, dueFor?}] with positive paid, or [].

        New receipts send feeName + optional dueFor (monthly cycles);
        old receipts send feeType only — both read the same way.
        """
        if not isinstance(raw, list):
            return []
        rows = []
        for row in raw:
            if not isinstance(row, dict):
                continue
            fee_type = str(
                row.get("feeName") or row.get("feeType") or ""
            ).strip()
            if not fee_type:
                continue
            try:
                amount = float(row.get("amount") or 0)
                paid = float(row.get("paid") or 0)
            except (TypeError, ValueError):
                continue
            if paid <= 0:
                continue
            clean = {"feeType": fee_type, "amount": amount, "paid": paid}
            due_for = str(row.get("dueFor") or "").strip()
            if due_for:
                clean["dueFor"] = due_for[:10]
            if row.get("feeItemId"):
                clean["feeItemId"] = str(row.get("feeItemId"))
            rows.append(clean)
        return rows

    def _create_with_receipt_retry(self, payload):
        """Create the receipt + its ledger row atomically, retrying the race.

        Two staff collecting at the same moment can both read the same max
        receipt number; the second save used to die with an IntegrityError
        500 and the collection data was lost mid-admission-day. A collision
        now rebuilds with the next free number and tries again. The ledger
        posting shares the create's transaction, so a payment can never
        exist without its income row (or the reverse).
        """
        last_exc = None
        for _attempt in range(5):
            try:
                with transaction.atomic():
                    payment = Payment.objects.create(**self._build(payload))
                    post_fee_collection(payment)
                    return payment
            except IntegrityError as exc:
                # Unique receipt_number collision — _build() mints a fresh
                # number on the rebuild.
                last_exc = exc
        raise last_exc

    def create(self, request, *args, **kwargs):
        try:
            payment = self._create_with_receipt_retry(request.data)
        except ValueError as exc:
            return Response(
                {"success": False, "message": str(exc), "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        return ok(PaymentFrontSerializer(payment).data, message="Payment recorded", status=201)

    def update(self, request, *args, **kwargs):
        payment = self.get_object()
        payload = request.data
        # Receipt money is final: fee/amount/discount/paid/breakdown can only
        # change via delete + collect-again. Edit covers metadata only
        # (method/date/collector/notes) — anything else is ignored.
        for key, value in payload.items():
            if key in ("id", "paid", "status", "due", "receiptNumber", "studentId", "createdAt", "updatedAt"):
                continue
            if key in ("feeType", "feeName", "amount", "discount", "breakdown"):
                continue
            if key == "paymentMethod":
                payment.payment_method = resolve_payment_method(value)
            elif key == "paymentDate":
                payment.payment_date = value
            elif key == "paymentMonths":
                payment.payment_months = value or []
            elif key == "feeType":
                payment.fee_type = value
            elif key == "collectorName":
                payment.collector_name = value
            elif key == "notes":
                payment.notes = value
            else:
                setattr(payment, key, value)
        payment.save()
        return ok(PaymentFrontSerializer(payment).data, message="Payment updated")

    def destroy(self, request, *args, **kwargs):
        payment = self.get_object()
        student = payment.student
        # Reverse + delete share one transaction: a reverse that outlives a
        # failed delete (or the reverse) left the ledger and the receipts
        # telling different stories.
        with transaction.atomic():
            reverse_fee_collection(payment)
            payment.delete()
            # Deleting via save() never runs, so recalc here — otherwise the
            # student's paid/due would keep counting a deleted receipt.
            student.recalculate_fees()
        return ok(None, message="Payment deleted")

    @action(detail=False, methods=["get"], url_path="dues")
    def dues(self, request):
        from students.frontend_views import (
            StudentFrontSerializer,
            StudentSlimFrontSerializer,
            student_front_queryset,
            student_slim_queryset,
        )

        months_param = str(request.query_params.get("months") or "").strip()
        single_month = str(request.query_params.get("month") or "").strip()
        keys = (
            [part.strip() for part in months_param.split(",") if part.strip()]
            if months_param
            else ([single_month] if single_month else [])
        )
        # `months=2026-10,2026-11`; `month=2026-10` stays accepted.
        keys = list(dict.fromkeys(keys))
        bounds = [month_bounds(key) for key in keys]
        if keys and any(bound is None for bound in bounds):
            return error("Invalid month. Use YYYY-MM.")

        slim = str(request.query_params.get("slim") or "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        if slim and not bounds:
            # Dashboard hot path: only the balance-card fields, straight off
            # the row (no subject/fee/enrollment prefetch or serialization).
            rows = (
                Student.objects.filter(due_amount__gt=0)
                .order_by("-due_amount")
                .values("pk", "name", "roll", "due_amount", "gender", "photo")
            )
            return ok(
                [
                    {
                        "id": str(row["pk"]),
                        "name": row["name"],
                        "roll": row["roll"],
                        "dueAmount": float(row["due_amount"] or 0),
                        "gender": row["gender"],
                        "photoUrl": photo_url(row["photo"] or ""),
                    }
                    for row in rows
                ],
                message="Dues fetched",
            )

        rows = (
            (student_slim_queryset() if slim else student_front_queryset())
            .filter(due_amount__gt=0)
            .order_by("-due_amount")
        )
        if bounds:
            rows = rows.prefetch_related("payments")
            if slim:
                # months_outstanding only reads the fee-row snapshot fields.
                rows = rows.prefetch_related("fee_breakdown")
            cycle_filter = Q()
            for start, end in bounds:
                cycle_filter |= Q(
                    fee_breakdown__due_for__gte=start,
                    fee_breakdown__due_for__lt=end,
                )
            rows = rows.filter(cycle_filter).distinct()

        students = list(rows)
        serializer = StudentSlimFrontSerializer if slim else StudentFrontSerializer
        data = serializer(students, many=True).data
        if bounds:
            for student, payload in zip(students, data):
                payload["monthDue"] = months_outstanding(student, keys)
            data = [row for row in data if (row.get("monthDue") or 0) > 0]
        return ok(data, message="Dues fetched")

    def bulk(self, request, *args, **kwargs):
        rows = request.data.get("records") or []
        created = []
        errors = []
        for index, row in enumerate(rows):
            row_number = index + 1
            try:
                student_id = str(row.get("studentId") or "").strip()
                if not student_id:
                    raise ValueError("studentId is required")
                student = Student.find(student_id)
                if not student:
                    raise ValueError("Student not found")
                payment_date = str(row.get("paymentDate") or "") or local_today().isoformat()
                fee_name = str(row.get("feeName") or row.get("feeType") or "").strip()
                if not fee_name:
                    raise ValueError("Fee name is required")
                payment = self._create_with_receipt_retry(
                    {
                        "studentId": student_id,
                        "feeType": fee_name,
                        "amount": row.get("amount"),
                        "discount": row.get("discount"),
                        "paid": row.get("paid"),
                        "paymentMethod": row.get("paymentMethod") or "cash",
                        "paymentDate": payment_date,
                        "collectorName": row.get("collectorName") or "Admin",
                        "notes": row.get("notes") or "",
                    }
                )
                created.append(PaymentFrontSerializer(payment).data)
            except ValueError as exc:
                errors.append({"row": row_number, "message": str(exc)})
        return ok({"created": created, "errors": errors}, message="Bulk payments created", status=201)


def active_fee_types():
    """Keys the school collects, in display order. Falls back to the builtin
    catalogue when the school never defined its own heads (fresh installs
    that ran an older seed)."""
    heads = list(FeeHead.objects.filter(is_active=True).order_by("label"))
    if heads:
        return [(h.key, h.label) for h in heads]
    return list(Payment.FeeType.choices)


class FeeHeadView(EnvelopeMixin, APIView):
    """Fee heads managed in Academic Setup (one school, its own heads)."""

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request):
        heads = FeeHead.objects.all().order_by("label")
        return ok(
            [{"key": h.key, "label": h.label, "isActive": h.is_active} for h in heads],
            message="Fee heads retrieved",
        )

    def post(self, request):
        import re

        payload = request.data if isinstance(request.data, dict) else dict(request.data)
        label = str(payload.get("label") or "").strip()
        if not label:
            return error("Fee head label is required.")
        key = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
        if not key:
            return error("Fee head label is required.")
        if FeeHead.objects.filter(key__iexact=key).exists():
            return error("This fee head already exists.")
        head = FeeHead.objects.create(key=key, label=label, is_active=True)
        return ok({"key": head.key, "label": head.label, "isActive": head.is_active},
                  message="Fee head created", status=201)

    def delete(self, request, public_id=None):
        head = FeeHead.objects.filter(key=public_id).first()
        if not head:
            return error("Fee head not found.", status=404)
        if FeeStructure.objects.filter(fee_type=head.key).exists():
            return error("Cannot delete: amounts are set for this fee head.")
        if Payment.objects.filter(fee_type=head.key).exists():
            return error("Cannot delete: payments exist under this fee head.")
        head.delete()
        return ok(None, message="Fee head removed")


class FeeStructureOverviewView(EnvelopeMixin, APIView):
    """Every saved structure row in one call — the Fee Structure page's
    overview table (coaching /admin/fees standard: what is set, where).

    Only rows with a stored amount come back (missing = 0 = unset, and an
    all-zero overview would bury the configured classes).
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request):
        rows = (
            FeeStructure.objects.select_related("unit", "department")
            .exclude(amount=0)
            .order_by("unit__label", "department__label", "fee_type")
        )
        return ok(
            [
                {
                    "classId": r.unit.public_id,
                    "classLabel": r.unit.label,
                    "departmentId": r.department.public_id if r.department else None,
                    "department": r.department.label if r.department else "",
                    "feeType": r.fee_type,
                    "amount": float(r.amount),
                }
                for r in rows
            ],
            message="Fee structures retrieved",
        )


class FeeStructureView(EnvelopeMixin, APIView):
    """Fee heads per class, optionally per department.

    GET returns every fee type with its amount (missing rows read as 0), so
    the frontend always renders a full table. PUT takes the whole table and
    upserts it — one call, no per-row endpoints, no duplicates (a NULL
    department would slip past a plain unique constraint, so the dedupe
    lives here, not in the model).
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def _scope(self, payload):
        from academics.models import Department, Unit

        params = alias_params(payload)
        unit = Unit.objects.filter(
            public_id=str(params.get("unitId") or "").strip()
        ).first()
        if not unit:
            return None, None, error("Class not found.")
        department = None
        raw_dep = str(params.get("departmentId") or "").strip()
        if raw_dep:
            department = Department.objects.filter(public_id=raw_dep).first()
            if not department:
                return None, None, error("Department not found.")
            if department.unit_id != unit.id:
                return None, None, error("Department does not belong to this class.")
        return unit, department, None

    def get(self, request):
        unit, department, err = self._scope(request.query_params)
        if err:
            return err
        params = alias_params(request.query_params)
        merged = str(params.get("merged") or "").lower() in ("1", "true", "yes")
        stored: dict[str, float] = {}
        if merged and department is not None:
            # School semantics: a department student owes the class-common
            # heads PLUS the department-specific ones (dept wins per head).
            # Without merged, each scope reads exactly its own rows (the
            # Fee Structure admin screen stays scope-exact).
            for row in FeeStructure.objects.filter(unit=unit, department=None):
                stored[row.fee_type] = float(row.amount)
            for row in FeeStructure.objects.filter(unit=unit, department=department):
                stored[row.fee_type] = float(row.amount)
        else:
            stored = {
                row.fee_type: float(row.amount)
                for row in FeeStructure.objects.filter(unit=unit, department=department)
            }
        data = [
            {"feeType": value, "amount": stored.get(value, 0)}
            for value, _ in active_fee_types()
        ]
        return ok(data, message="Fee structure retrieved")

    def put(self, request):
        unit, department, err = self._scope(request.data)
        if err:
            return err
        valid = {value for value, _ in active_fee_types()}
        fees = request.data.get("fees")
        if not isinstance(fees, list):
            return Response(
                {"success": False, "message": "fees must be a list.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        for entry in fees:
            if not isinstance(entry, dict):
                continue
            fee_type = str(entry.get("feeType") or "").strip()
            if fee_type not in valid:
                continue
            try:
                amount = float(entry.get("amount") or 0)
            except (TypeError, ValueError):
                continue
            if amount < 0:
                continue
            FeeStructure.objects.update_or_create(
                unit=unit, department=department, fee_type=fee_type,
                defaults={"amount": amount},
            )
        stored = {
            row.fee_type: float(row.amount)
            for row in FeeStructure.objects.filter(unit=unit, department=department)
        }
        data = [
            {"feeType": value, "amount": stored.get(value, 0)}
            for value, _ in active_fee_types()
        ]
        return ok(data, message="Fee structure saved")


class FeeCatalogView(EnvelopeMixin, APIView):
    """Named fees per class (the Fee Head matrix replacement).

    GET ?classId=&departmentId=&sectionId=&merged=true returns active +
    inactive FeeItems for the exact scope. A section row overrides the
    same fee name at class/department level; merged resolves that
    precedence: common → department → section → department+section.
    PUT upserts: [{id?, name, amount, cycleDays?, isActive?}] — id
    updates, bare name creates, missing rows are left alone (delete is
    explicit per id). Invalid rows return 400 with every row error and
    nothing is saved. DELETE ?id= deactivates when dues/payments exist,
    else deletes.
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def _scope(self, payload):
        from academics.models import Department, Section, Unit

        params = alias_params(payload)
        unit = Unit.objects.filter(
            public_id=str(params.get("unitId") or params.get("classId") or "").strip()
        ).first()
        if not unit:
            return None, None, None, error("Class not found.")
        department = None
        raw_dep = str(params.get("departmentId") or "").strip()
        if raw_dep:
            department = Department.objects.filter(public_id=raw_dep).first()
            if not department:
                return None, None, None, error("Department not found.")
            if department.unit_id != unit.id:
                return None, None, None, error(
                    "Department does not belong to this class."
                )
        section = None
        raw_sec = str(params.get("sectionId") or "").strip()
        if raw_sec:
            section = Section.objects.filter(public_id=raw_sec).first()
            if not section:
                return None, None, None, error("Section not found.")
            if section.unit_id != unit.id:
                return None, None, None, error("Section does not belong to this class.")
        return unit, department, section, None

    @staticmethod
    def _row(item):
        return {
            "id": item.public_id or f"fee_{item.pk}",
            "classId": item.unit.public_id if item.unit else "",
            "classLabel": item.unit.label if item.unit else "",
            "departmentId": item.department.public_id if item.department else None,
            "department": item.department.label if item.department else "",
            "sectionId": item.section.public_id if item.section else None,
            "section": item.section.label if item.section else "",
            "name": item.name,
            "amount": float(item.amount or 0),
            "cycleDays": int(item.cycle_days or 0),
            "isActive": bool(item.is_active),
        }

    def get(self, request):
        from .models import FeeItem

        unit, department, section, err = self._scope(request.query_params)
        if err:
            return err
        params = alias_params(request.query_params)
        merged = str(params.get("merged") or "").lower() in ("1", "true", "yes")
        all_scopes = str(params.get("all") or "").lower() in ("1", "true", "yes")
        related = ("unit", "department", "section")
        if all_scopes:
            # Promotion needs every active row for the class, including the
            # section/department overrides that a plain unscoped read hides.
            items = list(
                FeeItem.objects.filter(unit=unit, is_active=True)
                .select_related(*related)
                .order_by("name")
            )
        elif merged:
            by_name = {}
            scopes = [(None, None)]
            if department is not None:
                scopes.append((department, None))
            if section is not None:
                scopes.append((None, section))
            if department is not None and section is not None:
                scopes.append((department, section))
            for dep, sec in scopes:
                for item in FeeItem.objects.filter(
                    unit=unit, department=dep, section=sec, is_active=True
                ).select_related(*related):
                    by_name[item.name.strip().lower()] = item
            items = sorted(by_name.values(), key=lambda i: i.name.lower())
        else:
            items = list(
                FeeItem.objects.filter(
                    unit=unit, department=department, section=section
                ).select_related(*related).order_by("name")
            )
        return ok([self._row(i) for i in items], message="Fee catalog retrieved")

    def put(self, request):
        from .models import FeeItem

        unit, department, section, err = self._scope(request.data)
        if err:
            return err
        fees = request.data.get("fees")
        if not isinstance(fees, list):
            return Response(
                {"success": False, "message": "fees must be a list.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )

        cleaned = []
        errors = []
        seen = set()
        for index, entry in enumerate(fees):
            label = f"Row {index + 1}"
            if not isinstance(entry, dict):
                errors.append(f"{label}: must be an object.")
                continue

            name = str(entry.get("name") or "").strip()
            raw_id = str(entry.get("id") or "").strip()
            if name:
                label = f'Row {index + 1} ("{name}")'
            if len(name) > 255:
                errors.append(f"{label}: fee name must be 255 characters or fewer.")
                continue

            raw_amount = entry.get("amount", 0)
            if raw_amount in (None, ""):
                raw_amount = 0
            try:
                amount = Decimal(str(raw_amount))
            except (InvalidOperation, TypeError, ValueError):
                errors.append(f"{label}: amount must be a number 0 or greater.")
                continue
            if not amount.is_finite() or amount < 0:
                errors.append(f"{label}: amount must be a number 0 or greater.")
                continue
            if amount > Decimal("9999999999.99"):
                errors.append(f"{label}: amount is too large.")
                continue
            amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            raw_cycle = entry.get("cycleDays", entry.get("cycle_days", 0))
            if raw_cycle in (None, ""):
                raw_cycle = 0
            try:
                cycle_value = Decimal(str(raw_cycle))
            except (InvalidOperation, TypeError, ValueError):
                errors.append(
                    f"{label}: cycle must be a whole number of days (0 = one-time)."
                )
                continue
            if (
                not cycle_value.is_finite()
                or cycle_value < 0
                or cycle_value != cycle_value.to_integral_value()
            ):
                errors.append(
                    f"{label}: cycle must be a whole number of days (0 = one-time)."
                )
                continue
            if cycle_value > Decimal("2147483647"):
                errors.append(f"{label}: cycle is too large.")
                continue
            cycle_days = int(cycle_value)

            is_active = entry.get("isActive", entry.get("is_active", True))
            is_active = False if str(is_active).lower() in ("0", "false", "no") else True

            item = None
            if raw_id:
                item = FeeItem.objects.filter(public_id=raw_id, unit=unit).first()
                if item is None and raw_id.isdigit():
                    item = FeeItem.objects.filter(pk=int(raw_id), unit=unit).first()
                if item is None:
                    errors.append(f"{label}: fee not found.")
                    continue
                same_dep = (item.department_id or None) == (
                    department.id if department else None
                )
                same_sec = (item.section_id or None) == (
                    section.id if section else None
                )
                if not (same_dep and same_sec):
                    errors.append(f"{label}: does not belong to this scope.")
                    continue
                if not name:
                    name = item.name
            else:
                if not name:
                    errors.append(f"{label}: fee name is required.")
                    continue
                item = FeeItem.objects.filter(
                    unit=unit,
                    department=department,
                    section=section,
                    name__iexact=name,
                ).first()

            conflict = FeeItem.objects.filter(
                unit=unit,
                department=department,
                section=section,
                name__iexact=name,
            )
            if item is not None:
                conflict = conflict.exclude(pk=item.pk)
            if conflict.exists():
                errors.append(
                    f"{label}: another fee already uses this name in this scope."
                )
                continue

            target = ("id", item.pk) if item is not None else ("name", name.lower())
            if target in seen:
                errors.append(f"{label}: appears more than once in this request.")
                continue
            seen.add(target)

            cleaned.append(
                {
                    "item": item,
                    "name": name,
                    "amount": amount,
                    "cycle_days": cycle_days,
                    "is_active": is_active,
                }
            )

        if errors:
            return Response(
                {
                    "success": False,
                    "message": "Fee catalog not saved. " + " ".join(errors),
                    "errors": {"fees": errors},
                },
                status=HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            for entry in cleaned:
                item = entry["item"]
                if item is None:
                    item = FeeItem(
                        unit=unit,
                        department=department,
                        section=section,
                        name=entry["name"],
                    )
                else:
                    item.name = entry["name"]
                item.amount = entry["amount"]
                item.cycle_days = entry["cycle_days"]
                item.is_active = entry["is_active"]
                item.save()

        items = list(
            FeeItem.objects.filter(
                unit=unit, department=department, section=section
            ).select_related("unit", "department", "section").order_by("name")
        )
        return ok([self._row(i) for i in items], message="Fee catalog saved")

    def delete(self, request):
        from students.models import StudentFee

        from .models import FeeItem, Payment

        params = alias_params(request.query_params)
        raw_id = str(params.get("id") or "").strip()
        item = FeeItem.objects.filter(public_id=raw_id).first()
        if item is None and raw_id.isdigit():
            item = FeeItem.objects.filter(pk=int(raw_id)).first()
        if not item:
            return error("Fee not found.", status=404)
        used = StudentFee.objects.filter(fee_item=item).exists() or Payment.objects.filter(
            fee_type__iexact=item.name
        ).exists()
        if used:
            item.is_active = False
            item.save(update_fields=["is_active"])
            return ok(self._row(item), message="Fee deactivated (dues exist).")
        item.delete()
        return ok(None, message="Fee removed.")


class FeeCatalogOverviewView(EnvelopeMixin, APIView):
    """Every active catalog fee in one call — the Fee page overview."""

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request):
        from .models import FeeItem

        rows = FeeItem.objects.filter(is_active=True).select_related(
            "unit", "department", "section"
        ).order_by("unit__label", "department__label", "section__label", "name")
        return ok(
            [FeeCatalogView._row(r) for r in rows],
            message="Fee catalog overview retrieved",
        )


class GenerateDuesView(EnvelopeMixin, APIView):
    """Accrue recurring dues now (manual button beside the monthly job).

    POST {classId?, asOf?: YYYY-MM-DD} → {created, students}.
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def post(self, request):
        import datetime

        from .cycle import generate_cycle_dues

        payload = request.data if isinstance(request.data, dict) else {}
        as_of = None
        raw = str(payload.get("asOf") or payload.get("as_of") or "").strip()
        if raw:
            try:
                as_of = datetime.date.fromisoformat(raw[:10])
            except ValueError:
                return error("asOf must be YYYY-MM-DD.")
        unit = None
        class_id = str(
            payload.get("classId") or payload.get("unitId") or ""
        ).strip()
        if class_id:
            from academics.models import Unit

            unit = Unit.objects.filter(public_id=class_id).first()
            if not unit:
                return error("Class not found.")
        result = generate_cycle_dues(as_of=as_of, unit=unit)
        return ok(result, message=f"{result['created']} dues generated.")


def _extra_fee_scope(payload):
    """Resolve class/department/section for an ad-hoc fee.

    A missing class means the whole school; department and section are
    only allowed when a class is named, and must belong to that class.
    Returns ``(unit, department, section, error)``.
    """
    from academics.models import Department, Section, Unit

    params = alias_params(payload)
    raw_class = str(params.get("classId") or params.get("unitId") or "").strip()
    unit = None
    if raw_class:
        unit = Unit.objects.filter(public_id=raw_class).first()
        if not unit:
            return None, None, None, error("Class not found.")
    department = None
    raw_dep = str(params.get("departmentId") or "").strip()
    if raw_dep:
        if unit is None:
            return None, None, None, error("Pick a class before a department.")
        department = Department.objects.filter(public_id=raw_dep).first()
        if not department:
            return None, None, None, error("Department not found.")
        if department.unit_id != unit.id:
            return None, None, None, error(
                "Department does not belong to this class."
            )
    section = None
    raw_sec = str(params.get("sectionId") or "").strip()
    if raw_sec:
        if unit is None:
            return None, None, None, error("Pick a class before a section.")
        section = Section.objects.filter(public_id=raw_sec).first()
        if not section:
            return None, None, None, error("Section not found.")
        if section.unit_id != unit.id:
            return None, None, None, error("Section does not belong to this class.")
    return unit, department, section, None


def serialize_extra_fee(fee):
    """One ExtraFee row for the Vue extra-fee page."""
    if fee.unit_id:
        scope = fee.unit.label
        if fee.department_id:
            scope += f" · {fee.department.label}"
        if fee.section_id:
            scope += f" · {fee.section.label}"
    else:
        scope = "Whole school"
    return {
        "id": fee.public_id or f"xfee_{fee.pk}",
        "name": fee.name,
        "amount": float(fee.amount or 0),
        "classId": fee.unit.public_id if fee.unit else None,
        "classLabel": fee.unit.label if fee.unit else "",
        "departmentId": fee.department.public_id if fee.department else None,
        "department": fee.department.label if fee.department else "",
        "sectionId": fee.section.public_id if fee.section else None,
        "section": fee.section.label if fee.section else "",
        "scope": scope,
        "dueFor": fee.due_for.isoformat() if fee.due_for else "",
        "notes": fee.notes or "",
        "status": fee.status,
        "appliedAt": as_datetime_iso(fee.applied_at),
        "studentCount": fee.student_fees.count(),
        "createdAt": as_datetime_iso(fee.created_at),
        "updatedAt": as_datetime_iso(fee.updated_at),
    }


class ExtraFeeView(EnvelopeMixin, APIView):
    """Ad-hoc fees assigned to current students (exam, tour, picnic…).

    GET lists every extra fee. POST creates one and, unless
    ``applyNow=false``, immediately writes its dues. The fee name is
    deliberately used as the collection label, so two live extra fees
    cannot share a name.
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request):
        from .models import ExtraFee

        rows = ExtraFee.objects.select_related(
            "unit", "department", "section"
        ).prefetch_related("student_fees")
        return ok(
            [serialize_extra_fee(fee) for fee in rows],
            message="Extra fees retrieved",
        )

    def post(self, request):
        import datetime
        from decimal import Decimal, InvalidOperation

        from .extra_fees import apply_extra_fee
        from .models import ExtraFee, FeeItem

        payload = alias_params(request.data)
        name = str(payload.get("name") or "").strip()
        if not name:
            return error("Fee name is required.")
        try:
            amount = Decimal(str(payload.get("amount") or 0))
        except (InvalidOperation, TypeError, ValueError):
            return error("Amount must be a number.")
        if amount <= 0:
            return error("Amount must be greater than zero.")
        unit, department, section, err = _extra_fee_scope(payload)
        if err:
            return err
        due_for = None
        raw_due = str(
            payload.get("dueFor") or payload.get("due_for") or ""
        ).strip()
        if raw_due:
            try:
                due_for = datetime.date.fromisoformat(raw_due[:10])
            except ValueError:
                return error("Due date must be YYYY-MM-DD.")
        notes = str(payload.get("notes") or "").strip()
        if (
            ExtraFee.objects.filter(name__iexact=name)
            .exclude(status=ExtraFee.Status.CANCELLED)
            .exists()
        ):
            return error("An extra fee with this name already exists.")
        if FeeItem.objects.filter(name__iexact=name).exists():
            return error(
                "This name is already used by a standard fee. "
                "Choose a distinct name (e.g. Annual Exam Fee 2026)."
            )
        fee = ExtraFee.objects.create(
            name=name,
            amount=amount,
            unit=unit,
            department=department,
            section=section,
            due_for=due_for,
            notes=notes,
            created_by=request.user if request.user.is_authenticated else None,
        )
        apply_now = payload.get("applyNow")
        if apply_now is None:
            apply_now = payload.get("apply_now")
        if apply_now is None:
            apply_now = True
        if isinstance(apply_now, str):
            apply_now = apply_now.strip().lower() not in (
                "0",
                "false",
                "no",
                "off",
            )
        if apply_now:
            result = apply_extra_fee(fee)
            message = (
                f"Extra fee applied to {result['created']} student(s)."
                if result["created"]
                else "Every student in this scope already has this fee."
            )
        else:
            message = "Extra fee saved as a draft."
        fee.refresh_from_db()
        return ok(serialize_extra_fee(fee), message=message, status=201)


class ExtraFeePreviewView(EnvelopeMixin, APIView):
    """How many active students an ExtraFee scope would charge."""

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request):
        from .extra_fees import students_for_scope

        unit, department, section, err = _extra_fee_scope(request.query_params)
        if err:
            return err
        count = students_for_scope(unit, department, section).count()
        return ok({"students": count}, message="Scope preview")


class ExtraFeeDetailView(EnvelopeMixin, APIView):
    """Delete an unapplied extra fee (applied ones must be reverted first)."""

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def delete(self, request, public_id):
        from .models import ExtraFee

        fee = ExtraFee.objects.filter(public_id=public_id).first()
        if not fee:
            return error("Extra fee not found.", status=404)
        if fee.status == ExtraFee.Status.APPLIED and fee.student_fees.exists():
            return error("Revert this extra fee before deleting it.")
        fee.delete()
        return ok(None, message="Extra fee deleted.")


class ExtraFeeApplyView(EnvelopeMixin, APIView):
    """Apply (or re-apply) an extra fee to every missing student in scope."""

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def post(self, request, public_id):
        from .extra_fees import apply_extra_fee
        from .models import ExtraFee

        fee = ExtraFee.objects.select_related(
            "unit", "department", "section"
        ).filter(public_id=public_id).first()
        if not fee:
            return error("Extra fee not found.", status=404)
        result = apply_extra_fee(fee)
        fee.refresh_from_db()
        message = (
            f"Extra fee applied to {result['created']} new student(s)."
            if result["created"]
            else "Every student in this scope already has this fee."
        )
        return ok(
            {
                "created": result["created"],
                "students": result["students"],
                "skipped": result["skipped"],
                "fee": serialize_extra_fee(fee),
            },
            message=message,
        )


class ExtraFeeRevertView(EnvelopeMixin, APIView):
    """Remove the dues an extra fee created, before any receipt names it."""

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def post(self, request, public_id):
        from .extra_fees import revert_extra_fee
        from .models import ExtraFee

        fee = ExtraFee.objects.select_related(
            "unit", "department", "section"
        ).filter(public_id=public_id).first()
        if not fee:
            return error("Extra fee not found.", status=404)
        if fee.status != ExtraFee.Status.APPLIED:
            return error("Only an applied extra fee can be reverted.")
        result, err = revert_extra_fee(fee)
        if err:
            return error(err)
        fee.refresh_from_db()
        return ok(
            {
                "removed": result["removed"],
                "students": result["students"],
                "fee": serialize_extra_fee(fee),
            },
            message=f"Extra fee reverted for {result['removed']} student(s).",
        )


class StudentBillView(EnvelopeMixin, APIView):
    """Add one manual bill row to a single student.

    Covers the student admitted before the class fee catalog existed (or
    with no fees ticked) plus later one-off charges. Writes one StudentFee
    row and keeps the student's total/due in step; the normal collection
    flow then shows and collects it like any other due.
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def post(self, request):
        import datetime

        from students.models import StudentFee

        from .cycle import catalog_for_student
        from .models import FeeItem

        payload = alias_params(request.data)
        student_id = str(payload.get("studentId") or "").strip()
        student = Student.find(student_id) if student_id else None
        if not student:
            return error("Student not found.", status=404)
        name = str(
            payload.get("name")
            or payload.get("feeName")
            or payload.get("feeType")
            or ""
        ).strip()
        if not name:
            return error("Fee name is required.")
        if len(name) > 255:
            return error("Fee name must be 255 characters or fewer.")
        try:
            amount = Decimal(str(payload.get("amount") or 0))
        except (InvalidOperation, TypeError, ValueError):
            return error("Amount must be a number.")
        if not amount.is_finite() or amount <= 0:
            return error("Amount must be greater than zero.")
        if amount > Decimal("9999999999.99"):
            return error("Amount is too large.")
        amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        due_for = None
        raw_due = str(payload.get("dueFor") or payload.get("due_for") or "").strip()
        if raw_due:
            try:
                due_for = datetime.date.fromisoformat(raw_due[:10])
            except ValueError:
                return error("Due date must be YYYY-MM-DD.")

        # Link to the student's class catalog row when the name matches, so
        # the bill behaves like one created at admission/cycle. A custom
        # name stays free-text (fee_item null).
        fee_item = None
        raw_item = str(payload.get("feeItemId") or "").strip()
        if raw_item:
            fee_item = FeeItem.objects.filter(public_id=raw_item).first()
            if fee_item is None and raw_item.isdigit():
                fee_item = FeeItem.objects.filter(pk=int(raw_item)).first()
            if fee_item is None:
                return error("Fee item not found.")
            name = fee_item.name.strip() or name
        else:
            for item in catalog_for_student(
                student.unit, student.department, student.section
            ):
                if item.name.strip().lower() == name.lower():
                    fee_item = item
                    name = item.name.strip() or name
                    break

        with transaction.atomic():
            locked = Student.objects.select_for_update().get(pk=student.pk)
            duplicate = StudentFee.objects.filter(
                Q(fee_name__iexact=name) | Q(fee_type__iexact=name),
                student=locked,
                due_for=due_for,
            ).exists()
            if duplicate:
                return error("This fee is already on the student's bill.")
            fee = StudentFee.objects.create(
                student=locked,
                fee_type=name,
                fee_name=name,
                fee_item=fee_item,
                amount=amount,
                due_for=due_for,
                source=StudentFee.Source.MANUAL,
            )
            total = (locked.total_amount or Decimal(0)) + amount
            paid = locked.paid_amount or Decimal(0)
            locked.total_amount = total
            locked.due_amount = total - paid
            locked.save(update_fields=["total_amount", "due_amount"])

        data = {
            "id": fee.pk,
            "name": fee.fee_name or fee.fee_type,
            "amount": float(fee.amount or 0),
            "dueFor": fee.due_for.isoformat() if fee.due_for else "",
            "feeItemId": fee_item.public_id if fee_item else "",
            "source": fee.source,
            "totalAmount": float(locked.total_amount or 0),
            "paidAmount": float(locked.paid_amount or 0),
            "dueAmount": float(locked.due_amount or 0),
        }
        return ok(data, message="Bill added to student.", status=201)


class StudentAdvanceDuesView(EnvelopeMixin, APIView):
    """Generate a single student's future recurring dues up to a month.

    Used by the collect screen so a guardian can pay several months (or a
    year) in advance: the missing cycle rows are created exactly like the
    monthly job would create them, then the normal per-row collection flow
    attributes each receipt line to its cycle.
    """

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def post(self, request):
        import calendar
        import datetime

        from core.schooltime import local_today

        from .cycle import catalog_for_student, generate_cycle_dues

        payload = alias_params(request.data)
        student_id = str(payload.get("studentId") or "").strip()
        student = Student.find(student_id) if student_id else None
        if not student:
            return error("Student not found.", status=404)
        if student.status != Student.Status.ACTIVE:
            return error("Advance dues can only be added for active students.")

        raw_until = str(
            payload.get("until") or payload.get("month") or ""
        ).strip()
        if not raw_until:
            return error("Pick a month to advance through.")
        try:
            if len(raw_until) == 7:
                year, month = (int(part) for part in raw_until.split("-"))
                if not 1 <= month <= 12:
                    raise ValueError
                end = datetime.date(
                    year, month, calendar.monthrange(year, month)[1]
                )
            else:
                parsed = datetime.date.fromisoformat(raw_until[:10])
                end = datetime.date(
                    parsed.year,
                    parsed.month,
                    calendar.monthrange(parsed.year, parsed.month)[1],
                )
        except (TypeError, ValueError):
            return error("Month must be YYYY-MM.")

        today = local_today()
        if end > today + datetime.timedelta(days=366 * 5):
            return error("Advance dues can be added up to 5 years ahead.")

        recurring = [
            item
            for item in catalog_for_student(
                student.unit, student.department, student.section
            )
            if (item.cycle_days or 0) > 0
        ]
        if not recurring:
            return error(
                "No recurring fees are set in Fee Management for this class."
            )

        with transaction.atomic():
            result = generate_cycle_dues(
                as_of=end, student_ids=[student.pk]
            )
            fresh = Student.objects.get(pk=student.pk)

        created = int(result.get("created") or 0)
        data = {
            "created": created,
            "students": int(result.get("students") or 0),
            "until": end.isoformat(),
            "totalAmount": float(fresh.total_amount or 0),
            "paidAmount": float(fresh.paid_amount or 0),
            "dueAmount": float(fresh.due_amount or 0),
        }
        message = (
            f"{created} due row(s) added for advance payment."
            if created
            else "No new dues for this period."
        )
        return ok(data, message=message, status=201 if created else 200)


class PaymentMethodView(EnvelopeMixin, APIView):
    def get(self, request):
        methods = PaymentMethod.objects.filter(enabled=True).order_by("sort_order", "label")
        data = [
            {
                "id": f"pm_{m.pk}",
                "label": m.label,
                "value": m.type,
                "type": "card" if m.type in ("card", "online") else "mfs",
                "accountHolder": m.account_holder,
                "accountNumber": m.account_number,
                "instructions": m.instructions or f"Pay via {m.label}",
                "enabled": m.enabled,
                "sortOrder": m.sort_order,
            }
            for m in methods
        ]
        return ok(data, message="Payment methods retrieved")


class SalaryFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    employeeId = serializers.SerializerMethodField()
    employeeName = serializers.SerializerMethodField()
    teacherId = serializers.SerializerMethodField()
    month = serializers.SerializerMethodField()
    year = serializers.IntegerField()
    basic = serializers.SerializerMethodField()
    allowance = serializers.SerializerMethodField()
    deduction = serializers.SerializerMethodField()
    bonus = serializers.SerializerMethodField()
    grossSalary = serializers.SerializerMethodField()
    netSalary = serializers.SerializerMethodField()
    status = serializers.CharField()
    attendanceDays = serializers.IntegerField(source="attendance_days")
    presentDays = serializers.IntegerField(source="present_days")
    absentDays = serializers.IntegerField(source="absent_days")
    lateDays = serializers.IntegerField(source="late_days")
    lateCutDays = serializers.IntegerField(source="late_cut_days")
    lateDeduction = serializers.SerializerMethodField()
    paymentDate = serializers.DateField(source="payment_date", required=False, allow_null=True, format="%Y-%m-%d")
    notes = serializers.CharField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.public_id or f"sal_{obj.pk}"

    def get_employeeId(self, obj):
        return obj.employee.public_id

    def get_employeeName(self, obj):
        return obj.employee.name

    def get_teacherId(self, obj):
        return obj.teacher.public_id if obj.teacher else ""

    def get_month(self, obj):
        return obj.month

    def get_basic(self, obj):
        return float(obj.basic)

    def get_allowance(self, obj):
        return float(obj.allowance)

    def get_deduction(self, obj):
        return float(obj.deduction)

    def get_lateDeduction(self, obj):
        return float(obj.late_deduction)

    def get_bonus(self, obj):
        return float(obj.bonus)

    def get_grossSalary(self, obj):
        return float(obj.gross_salary)

    def get_netSalary(self, obj):
        return float(obj.net_salary)

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # School keys beside the coaching ones for the Vue frontend.
        data["teacherName"] = data.get("employeeName") or ""
        data["net"] = data.get("netSalary") or 0
        return data


def parse_month(value, default_year=None, default_month=None):
    if value is None or value == "":
        return None, None
    text = str(value).strip()
    if len(text) >= 7 and text[4] == "-":
        try:
            return int(text[5:7]), int(text[0:4])
        except ValueError:
            pass
    try:
        return int(text), default_year
    except (TypeError, ValueError):
        try:
            suffix = text.lower()
            months = {name: i + 1 for i, name in enumerate([
                "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
            ])}
            if any(suffix.startswith(name) for name in months):
                return months[next(name for name in months if suffix.startswith(name))], default_year
        except (TypeError, ValueError):
            pass
    return None, None


def apply_salary_filters(qs, params):
    search = params.get("search")
    if search:
        qs = qs.filter(
            Q(employee__name__icontains=search) | Q(employee__public_id__icontains=search)
        )
    if params.get("employeeId"):
        qs = qs.filter(employee__public_id=params["employeeId"])
    if params.get("teacherId"):
        qs = qs.filter(teacher__public_id=params["teacherId"])
    month_value, year_value = parse_month(params.get("month"), None, None)
    if month_value is not None:
        qs = qs.filter(month=month_value)
    if params.get("year"):
        qs = qs.filter(year=int(params["year"]))
    if params.get("status"):
        qs = qs.filter(status=params["status"])
    return qs.order_by("-year", "-month")


class SalaryViewSet(EnvelopeMixin, ModelViewSet):
    queryset = SalaryRecord.objects.select_related("employee", "teacher")
    serializer_class = SalaryFrontSerializer
    lookup_field = "public_id"
    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get_permissions(self):
        # Sheet-draft + one-click generation are payroll-screen tools.
        if self.action in ("sheet_draft", "generate_month"):
            return [IsManagementRole(), ModuleGatePermission()]
        # Reads are payroll data: management sees every sheet, a teacher only
        # their own (queryset-scoped below), the parent portal none at all.
        if self.request.method in SAFE_METHODS:
            user = getattr(self.request, "user", None)
            role = getattr(user, "role", None)
            if (
                not getattr(user, "is_superuser", False)
                and role not in MANAGEMENT_ROLES
                and role != User.Role.TEACHER
            ):
                return [IsManagementRole(), ModuleGatePermission()]
        return [IsManagementStaffOrReadOnly(), ModuleGatePermission()]

    def get_queryset(self):
        qs = apply_salary_filters(self.queryset.all(), self.request.query_params)
        user = getattr(self.request, "user", None)
        role = getattr(user, "role", None)
        if getattr(user, "is_superuser", False) or role in MANAGEMENT_ROLES:
            return qs
        if role == User.Role.TEACHER:
            teacher = getattr(user, "profile", None)
            if not isinstance(teacher, Teacher):
                teacher = Teacher.objects.filter(user=user).first()
            if teacher is None:
                return qs.none()
            return qs.filter(Q(teacher=teacher) | Q(employee__teacher=teacher))
        return qs.none()

    def list(self, request, *args, **kwargs):
        return paginated_list(self, self.get_queryset(), SalaryFrontSerializer, message="Salary sheets retrieved")

    def _build(self, payload):
        payload = alias_params(payload)
        employee = None
        teacher = None
        if payload.get("employeeId"):
            employee = Employee.objects.filter(public_id=payload["employeeId"]).first()
            if employee:
                teacher = employee.teacher
        if not employee and payload.get("teacherId"):
            teacher_id = str(payload["teacherId"])
            employee = Employee.objects.filter(teacher__public_id=teacher_id).first()
            if not employee:
                teacher = Teacher.objects.filter(public_id=teacher_id).first()
                if teacher and hasattr(teacher, "employee"):
                    employee = teacher.employee
            if not employee and teacher:
                # Auto-provision: first salary sheet creates the Employee row
                # from the teacher master (coaching pattern).
                employee = Employee.objects.create(
                    name=teacher.name,
                    phone=teacher.phone,
                    basic_salary=teacher.basic_salary,
                    type=Employee.Type.TEACHER,
                    teacher=teacher,
                )
        if not employee:
            raise ValueError("Employee not found")
        if not teacher:
            teacher = employee.teacher
        month_value, year_value = parse_month(payload.get("month"), None, None)
        try:
            if payload.get("month") is not None and month_value is None:
                month_value = int(payload["month"])
        except (TypeError, ValueError):
            pass
        try:
            if payload.get("year") is not None:
                year_value = int(payload["year"])
        except (TypeError, ValueError):
            pass
        if month_value is None:
            today = local_today()
            month_value, year_value = today.month, today.year
        if not year_value:
            year_value = local_today().year

        def provided(key):
            return key in payload and payload.get(key) not in (None, "")

        master_basic = float(
            (teacher.basic_salary if teacher else employee.basic_salary) or 0
        )
        master_allowance = float(getattr(teacher, "extra_allowance", 0) or 0)
        basic = float(payload.get("basic")) if provided("basic") else master_basic
        allowance = float(payload.get("allowance")) if provided("allowance") else master_allowance
        deduction = float(payload.get("deduction") or 0)
        bonus = float(payload.get("bonus") or 0)
        gross = basic + allowance + bonus
        net = gross - deduction
        # School ledger knows pending/paid only (same as the Vue frontend).
        status_value = "paid" if payload.get("paymentDate") else "pending"
        attendance = self._attendance_counts(teacher, month_value, year_value, payload)
        late = self._late_cut(teacher, month_value, year_value)
        return {
            "employee": employee,
            "teacher": employee.teacher,
            "month": month_value,
            "year": year_value or local_today().year,
            "basic": basic,
            "allowance": allowance,
            "deduction": deduction,
            "bonus": bonus,
            "gross_salary": gross,
            "net_salary": net,
            "status": status_value,
            "attendance_days": attendance["days"],
            "present_days": attendance["present"],
            "absent_days": attendance["absent"],
            "late_days": attendance["late"],
            "late_cut_days": late["cutDays"],
            "late_deduction": late["amount"],
            # Pending sheets carry no date — the date appears only once paid.
            "payment_date": payload.get("paymentDate") or None,
            "notes": str(payload.get("notes") or ""),
        }

    @staticmethod
    def _build_fields(
        employee,
        teacher,
        month_value,
        year_value,
        payload,
        attendance=None,
        late=None,
    ):
        """Pure field builder shared by single create and monthly generation."""
        def provided(key):
            return key in payload and payload.get(key) not in (None, "")

        master_basic = float(
            (teacher.basic_salary if teacher else employee.basic_salary) or 0
        )
        master_allowance = float(getattr(teacher, "extra_allowance", 0) or 0)
        basic = float(payload.get("basic")) if provided("basic") else master_basic
        allowance = (
            float(payload.get("allowance")) if provided("allowance") else master_allowance
        )
        deduction = float(payload.get("deduction") or 0)
        bonus = float(payload.get("bonus") or 0)
        gross = basic + allowance + bonus
        net = gross - deduction
        status_value = "paid" if payload.get("paymentDate") else "pending"
        if attendance is None:
            attendance = SalaryViewSet._attendance_counts(
                teacher, month_value, year_value, payload
            )
        if late is None:
            late = SalaryViewSet._late_cut(teacher, month_value, year_value)
        return {
            "employee": employee,
            "teacher": teacher,
            "month": month_value,
            "year": year_value or local_today().year,
            "basic": basic,
            "allowance": allowance,
            "deduction": deduction,
            "bonus": bonus,
            "gross_salary": gross,
            "net_salary": net,
            "status": status_value,
            "attendance_days": attendance["days"],
            "present_days": attendance["present"],
            "absent_days": attendance["absent"],
            "late_days": attendance["late"],
            "late_cut_days": late["cutDays"],
            "late_deduction": late["amount"],
            "payment_date": payload.get("paymentDate") or None,
            "notes": str(payload.get("notes") or ""),
        }

    @staticmethod
    def _attendance_counts(teacher, month_value, year_value, payload):
        """Present/absent/late for the sheet month from StaffAttendance.

        Explicit payload values win; otherwise count the recorded rows so a
        sheet reflects the actual month instead of placeholder 26/24/2.
        """
        def provided(key):
            return key in payload and payload.get(key) not in (None, "")

        if any(
            provided(k)
            for k in ("attendanceDays", "presentDays", "absentDays", "lateDays")
        ):
            return {
                "days": int(payload.get("attendanceDays") or 0),
                "present": int(payload.get("presentDays") or 0),
                "absent": int(payload.get("absentDays") or 0),
                "late": int(payload.get("lateDays") or 0),
            }
        present = absent = late = 0
        if teacher is not None and month_value and year_value:
            from attendance.models import StaffAttendance

            rows = StaffAttendance.objects.filter(
                date__year=int(year_value), date__month=int(month_value)
            ).filter(Q(teacher=teacher) | Q(staff_id=teacher.public_id))
            for r in rows.only("status"):
                if r.status == StaffAttendance.Status.PRESENT:
                    present += 1
                elif r.status == StaffAttendance.Status.ABSENT:
                    absent += 1
                elif r.status == StaffAttendance.Status.LATE:
                    late += 1
                elif r.status == StaffAttendance.Status.LEAVE:
                    absent += 1
        return {
            "days": present + absent + late,
            "present": present,
            "absent": absent,
            "late": late,
        }

    def update(self, request, *args, **kwargs):
        salary = self.get_object()
        payload = request.data
        for key, value in payload.items():
            if key in ("id", "createdAt", "updatedAt"):
                continue
            if key in ("employeeId", "teacherId"):
                continue
            if key == "month":
                month_value, year_value = parse_month(value, salary.year, salary.month)
                if month_value is not None:
                    salary.month = month_value
                if year_value:
                    salary.year = year_value
            elif key in ("basic", "allowance", "deduction", "bonus"):
                # JSON numbers arrive as int/float; mixing them with the Decimal
                # values already stored on the row breaks the gross/net
                # arithmetic in SalaryRecord.save() — coerce before assigning.
                try:
                    setattr(salary, key, Decimal(str(value or 0)))
                except (InvalidOperation, TypeError, ValueError):
                    return error(f"Invalid amount for {key}.", status=400)
            elif key == "status":
                salary.status = value
            elif key in ("attendanceDays", "presentDays", "absentDays", "lateDays"):
                attr = {"attendanceDays": "attendance_days", "presentDays": "present_days", "absentDays": "absent_days", "lateDays": "late_days"}[key]
                setattr(salary, attr, int(value or 0))
            elif key == "paymentDate":
                salary.payment_date = value or None
            elif key == "notes":
                salary.notes = value
        if "paymentDate" in payload and "status" not in payload:
            salary.status = (
                SalaryRecord.Status.PAID if salary.payment_date
                else SalaryRecord.Status.PENDING
            )
        salary.save()
        if salary.status == SalaryRecord.Status.PAID:
            post_salary_payment(salary)
        else:
            reverse_salary_payment(salary)
        return ok(SalaryFrontSerializer(salary).data, message="Salary sheet updated")

    def destroy(self, request, *args, **kwargs):
        salary = self.get_object()
        reverse_salary_payment(salary)
        salary.delete()
        return ok(None, message="Salary sheet deleted")

    @action(detail=True, methods=["post"], url_path="pay")
    def pay(self, request, public_id=None):
        salary = self.get_object()
        salary.status = SalaryRecord.Status.PAID
        salary.payment_date = local_today()
        salary.save()
        post_salary_payment(salary)
        return ok(SalaryFrontSerializer(salary).data, message="Salary marked as paid")

    @staticmethod
    def _per_day_rate(teacher):
        """One hajira's money: the override, else (basic + extra) / working days."""
        if teacher is None:
            return 0.0
        override = float(getattr(teacher, "per_day_salary", 0) or 0)
        if override:
            return round(override * 100) / 100
        working_days = int(getattr(teacher, "working_days", 0) or 30) or 30
        base = float(teacher.basic_salary or 0) + float(
            getattr(teacher, "extra_allowance", 0) or 0
        )
        return round((base / working_days) * 100) / 100

    @staticmethod
    def _consecutive_late_cuts(
        late_dates, month_start, next_month, days_per_cut, holiday_days
    ):
        """Hajira days from runs of N consecutive late days.

        Holiday days are skipped (a weekend does not break a run). A present,
        absent or leave day breaks it; so does a working day with no recorded
        row, because a missing roster cannot prove the run continued.
        """
        import datetime as _dt

        late_set = set(late_dates)
        cuts = 0
        streak = 0
        day = month_start
        while day < next_month:
            if day in holiday_days:
                day += _dt.timedelta(days=1)
                continue
            if day in late_set:
                streak += 1
                if streak >= days_per_cut:
                    cuts += 1
                    streak = 0
            else:
                streak = 0
            day += _dt.timedelta(days=1)
        return cuts

    @staticmethod
    def _late_cut(
        teacher,
        month_value,
        year_value,
        config=None,
        holiday_days=None,
        late_dates=None,
    ):
        """Late days → hajira cut for one teacher + month.

        Reads the Payroll card's late rule: N late days = one hajira
        (0 = off), counted either as any days in the month or only as
        consecutive runs. Both repeat in N-day blocks (3 = 1 cut, 6 = 2 …).
        Money uses the same per-day rate as leave.
        Returns {late, cutDays, perDay, amount, mode, daysPerCut}.
        """
        import datetime as _dt

        from core.models import SystemConfig

        result = {
            "late": 0,
            "cutDays": 0,
            "perDay": 0.0,
            "amount": 0.0,
            "mode": SystemConfig.StaffLateCutMode.MONTH,
            "daysPerCut": 0,
        }
        if teacher is None or not month_value or not year_value:
            return result
        if config is None:
            config = SystemConfig.objects.filter(pk=1).first()
        days_per_cut = int(
            getattr(config, "staff_late_days_per_cut", 0) or 0
        )
        mode = (
            getattr(config, "staff_late_cut_mode", "")
            or SystemConfig.StaffLateCutMode.MONTH
        )
        result["mode"] = mode
        result["daysPerCut"] = days_per_cut
        if days_per_cut <= 0:
            return result

        from attendance.holidays import (
            WEEKDAY_CODES,
            holiday_ranges,
            weekly_holidays,
        )

        month_start = _dt.date(int(year_value), int(month_value), 1)
        next_month = _dt.date(
            int(year_value) + (1 if int(month_value) == 12 else 0),
            int(month_value) % 12 + 1,
            1,
        )
        if holiday_days is None:
            weekly = weekly_holidays(config)
            spans = holiday_ranges(config)
            holiday_days = set()
            day = month_start
            while day < next_month:
                if WEEKDAY_CODES[day.weekday()] in weekly or any(
                    span["from"] <= day <= span["to"] for span in spans
                ):
                    holiday_days.add(day)
                day += _dt.timedelta(days=1)
        if late_dates is None:
            from attendance.models import StaffAttendance

            rows = (
                StaffAttendance.objects.filter(
                    date__gte=month_start, date__lt=next_month
                )
                .filter(Q(teacher=teacher) | Q(staff_id=teacher.public_id))
                .only("date", "status")
            )
            late_dates = [
                row.date
                for row in rows
                if row.status == StaffAttendance.Status.LATE
            ]
        late_dates = [day for day in late_dates if day not in holiday_days]
        result["late"] = len(late_dates)
        if not late_dates:
            return result

        if mode == SystemConfig.StaffLateCutMode.CONSECUTIVE:
            cuts = SalaryViewSet._consecutive_late_cuts(
                late_dates, month_start, next_month, days_per_cut, holiday_days
            )
        else:
            cuts = len(late_dates) // days_per_cut
        per_day = SalaryViewSet._per_day_rate(teacher)
        result["cutDays"] = cuts
        result["perDay"] = per_day
        result["amount"] = round(cuts * per_day * 100) / 100
        return result

    @staticmethod
    def _leave_deduction(teacher, month_value, year_value):
        """Leave-driven cut for one teacher + month.

        Approved, salary-deductible leaves clipped to the month × per-day
        rate (override wins, else (basic + extra) / working days).
        Returns (days, working_days, per_day, amount).
        """
        import calendar as _cal
        import datetime as _dt

        days = 0
        working_days = 30
        per_day = 0.0
        if teacher is None or not month_value or not year_value:
            return days, working_days, per_day, 0.0
        month_start = _dt.date(int(year_value), int(month_value), 1)
        month_end = _dt.date(
            int(year_value), int(month_value),
            _cal.monthrange(int(year_value), int(month_value))[1],
        )
        leaves = Leave.objects.filter(
            teacher=teacher,
            status="approved",
            salary_deductible=True,
            start_date__lte=month_end,
            end_date__gte=month_start,
        )
        for leave in leaves:
            start = max(leave.start_date, month_start)
            end = min(leave.end_date, month_end)
            days += max(0, (end - start).days + 1)
        working_days = int(teacher.working_days or 30) or 30
        per_day = SalaryViewSet._per_day_rate(teacher)
        amount = round(days * per_day * 100) / 100
        return days, working_days, per_day, amount

    @staticmethod
    def _salary_month_context(teachers, month_value, year_value):
        """Preload the month's payroll inputs in a handful of queries.

        sheet_draft and generate_month used to run ~8 queries per teacher
        (config, leave, leave again, two attendance, existing sheet). One
        query each for config, attendance, leaves, existing sheets and
        employees replaces the whole per-teacher fan-out.
        """
        import calendar as _cal
        import datetime as _dt

        from attendance.holidays import (
            WEEKDAY_CODES,
            holiday_ranges,
            weekly_holidays,
        )
        from attendance.models import StaffAttendance
        from core.models import SystemConfig

        config = SystemConfig.objects.filter(pk=1).first()
        month_start = _dt.date(int(year_value), int(month_value), 1)
        month_end = _dt.date(
            int(year_value),
            int(month_value),
            _cal.monthrange(int(year_value), int(month_value))[1],
        )
        next_month = _dt.date(
            int(year_value) + (1 if int(month_value) == 12 else 0),
            int(month_value) % 12 + 1,
            1,
        )
        weekly = weekly_holidays(config)
        spans = holiday_ranges(config)
        holiday_days = set()
        day = month_start
        while day < next_month:
            if WEEKDAY_CODES[day.weekday()] in weekly or any(
                span["from"] <= day <= span["to"] for span in spans
            ):
                holiday_days.add(day)
            day += _dt.timedelta(days=1)

        teacher_ids = [t.pk for t in teachers]
        by_public = {t.public_id: t.pk for t in teachers}
        by_id = set(teacher_ids)
        counts = {
            tid: {"present": 0, "absent": 0, "late": 0}
            for tid in teacher_ids
        }
        late_dates = {tid: [] for tid in teacher_ids}
        if teacher_ids:
            rows = (
                StaffAttendance.objects.filter(
                    date__gte=month_start, date__lt=next_month
                )
                .filter(Q(teacher_id__in=teacher_ids) | Q(staff_id__in=list(by_public)))
                .values_list("teacher_id", "staff_id", "date", "status")
            )
            for teacher_id, staff_id, att_date, att_status in rows:
                matched = set()
                if teacher_id in by_id:
                    matched.add(teacher_id)
                pub_owner = by_public.get(staff_id)
                if pub_owner is not None:
                    matched.add(pub_owner)
                if not matched:
                    continue
                for tid in matched:
                    bucket = counts[tid]
                    if att_status == StaffAttendance.Status.PRESENT:
                        bucket["present"] += 1
                    elif att_status == StaffAttendance.Status.ABSENT:
                        bucket["absent"] += 1
                    elif att_status == StaffAttendance.Status.LATE:
                        bucket["late"] += 1
                        late_dates[tid].append(att_date)
                    elif att_status == StaffAttendance.Status.LEAVE:
                        bucket["absent"] += 1
        leaves = {}
        if teacher_ids:
            leaf_rows = Leave.objects.filter(
                teacher_id__in=teacher_ids,
                status="approved",
                start_date__lte=month_end,
                end_date__gte=month_start,
            ).values_list(
                "teacher_id", "start_date", "end_date", "salary_deductible"
            )
            for tid, start, end, deductible in leaf_rows:
                start = max(start, month_start)
                end = min(end, month_end)
                days = max(0, (end - start).days + 1)
                entry = leaves.setdefault(
                    tid, {"approved": 0, "deductible": 0}
                )
                entry["approved"] += days
                if deductible:
                    entry["deductible"] += days
        existing = {}
        if teacher_ids:
            recs = (
                SalaryRecord.objects.filter(
                    month=month_value, year=year_value
                )
                .filter(
                    Q(employee__teacher_id__in=teacher_ids)
                    | Q(teacher_id__in=teacher_ids)
                )
                .select_related("employee__teacher", "teacher")
                .order_by("-year", "-month", "pk")
            )
            for rec in recs:
                matched = set()
                if rec.teacher_id in by_id:
                    matched.add(rec.teacher_id)
                employee = getattr(rec, "employee", None)
                if employee is not None and employee.teacher_id in by_id:
                    matched.add(employee.teacher_id)
                for tid in matched:
                    existing.setdefault(tid, rec)
        return {
            "config": config,
            "month_start": month_start,
            "month_end": month_end,
            "next_month": next_month,
            "holiday_days": holiday_days,
            "counts": counts,
            "late_dates": late_dates,
            "leaves": leaves,
            "existing": existing,
        }

    @action(detail=False, methods=["get"], url_path="sheet-draft")
    def sheet_draft(self, request):
        """Preview rows for a month before creating: master pay, leave + late
        cuts, month attendance and any existing sheet per teacher/staff."""
        month_param = str(request.query_params.get("month") or "")
        month_value, year_value = parse_month(
            month_param, local_today().year, local_today().month
        )
        if not month_value:
            try:
                month_value = int(request.query_params.get("month") or 0) or None
            except (TypeError, ValueError):
                month_value = None
        try:
            year_value = int(request.query_params.get("year") or year_value or 0)
        except (TypeError, ValueError):
            pass
        if not month_value or not year_value:
            return error("month and year are required.")
        teachers = list(Teacher.objects.filter(status="active").order_by("name"))
        ctx = self._salary_month_context(teachers, month_value, year_value)
        cfg = ctx["config"]
        rows = []
        for teacher in teachers:
            per_day = self._per_day_rate(teacher)
            leave_days = ctx["leaves"].get(
                teacher.pk, {"approved": 0, "deductible": 0}
            )
            days = leave_days["deductible"]
            approved_leave_days = leave_days["approved"]
            amount = round(days * per_day * 100) / 100
            att = ctx["counts"][teacher.pk]
            late = self._late_cut(
                teacher,
                month_value,
                year_value,
                config=cfg,
                holiday_days=ctx["holiday_days"],
                late_dates=ctx["late_dates"][teacher.pk],
            )
            existing = ctx["existing"].get(teacher.pk)
            rows.append(
                {
                    "teacherId": teacher.public_id,
                    "teacherName": teacher.name,
                    "kind": teacher.kind,
                    "basic": float(teacher.basic_salary or 0),
                    "allowance": float(
                        getattr(teacher, "extra_allowance", 0) or 0
                    ),
                    "perDay": per_day,
                    "present": att["present"],
                    "absent": att["absent"],
                    "late": att["late"],
                    "leaveDays": days,
                    "approvedLeaveDays": approved_leave_days,
                    "leaveDeduction": amount,
                    "lateCutDays": late["cutDays"],
                    "lateDeduction": late["amount"],
                    "suggestedDeduction": round(amount + late["amount"], 2),
                    "existingSheetId": (
                        existing.public_id if existing else ""
                    ),
                    "existingStatus": existing.status if existing else "",
                    "existingNet": (
                        float(existing.net_salary) if existing else 0
                    ),
                }
            )
        return ok(
            {"month": month_value, "year": year_value, "rows": rows},
            message="Sheet draft retrieved",
        )

    @action(detail=False, methods=["post"], url_path="generate-month")
    def generate_month(self, request):
        """One click monthly sheet: every active teacher/staff gets a sheet.

        Body {month (1-12), year, rows?: [{teacherId, basic?, allowance?,
        bonus?, deduction?}]} — per-row overrides from the draft screen.
        Master pay, leave deduction and the staff late cut are filled
        automatically; existing sheets for the month are skipped, never
        duplicated.
        """
        payload = request.data if isinstance(request.data, dict) else {}
        try:
            month_value = int(payload.get("month") or 0)
            year_value = int(payload.get("year") or 0)
        except (TypeError, ValueError):
            month_value, year_value = 0, 0
        if not 1 <= month_value <= 12 or year_value < 2000:
            return error("month (1-12) and year are required.")
        overrides = {}
        raw_rows = payload.get("rows") or []
        if isinstance(raw_rows, list):
            for entry in raw_rows:
                if isinstance(entry, dict) and entry.get("teacherId"):
                    overrides[str(entry["teacherId"])] = entry
        teachers = list(Teacher.objects.filter(status="active").order_by("name"))
        ctx = self._salary_month_context(teachers, month_value, year_value)
        cfg = ctx["config"]
        employees = {}
        if teachers:
            employees = {
                emp.teacher_id: emp
                for emp in Employee.objects.filter(
                    teacher_id__in=[t.pk for t in teachers]
                )
            }
        created = []
        skipped = []
        for teacher in teachers:
            if teacher.pk in ctx["existing"]:
                skipped.append(teacher.name)
                continue
            per_day = self._per_day_rate(teacher)
            leave_days = ctx["leaves"].get(
                teacher.pk, {"approved": 0, "deductible": 0}
            )["deductible"]
            amount = round(leave_days * per_day * 100) / 100
            late = self._late_cut(
                teacher,
                month_value,
                year_value,
                config=cfg,
                holiday_days=ctx["holiday_days"],
                late_dates=ctx["late_dates"][teacher.pk],
            )
            build_payload = {
                "teacherId": teacher.public_id,
                "month": month_value,
                "year": year_value,
                "deduction": round(amount + late["amount"], 2),
                "notes": "Monthly sheet",
            }
            override = overrides.get(teacher.public_id, {})
            for key in ("basic", "allowance", "bonus", "deduction"):
                if isinstance(override, dict) and override.get(key) not in (None, ""):
                    try:
                        build_payload[key] = float(override[key])
                    except (TypeError, ValueError):
                        pass
            employee = employees.get(teacher.pk)
            if employee is None:
                try:
                    employee = teacher.employee
                except Exception:
                    employee = None
            if employee is None:
                employee = Employee.objects.create(
                    name=teacher.name,
                    phone=teacher.phone,
                    basic_salary=teacher.basic_salary,
                    type=Employee.Type.TEACHER,
                    teacher=teacher,
                )
            employees[teacher.pk] = employee
            att = ctx["counts"][teacher.pk]
            attendance = {
                "days": att["present"] + att["absent"] + att["late"],
                "present": att["present"],
                "absent": att["absent"],
                "late": att["late"],
            }
            try:
                fields = self._build_fields(
                    employee,
                    teacher,
                    month_value,
                    year_value,
                    build_payload,
                    attendance=attendance,
                    late=late,
                )
            except ValueError as exc:
                skipped.append(f"{teacher.name} ({exc})")
                continue
            salary = SalaryRecord.objects.create(**fields)
            created.append(SalaryFrontSerializer(salary).data)
        return ok(
            {
                "month": month_value,
                "year": year_value,
                "created": len(created),
                "skipped": skipped,
                "sheets": created,
            },
            message=(
                f"Monthly sheet ready — {len(created)} created"
                + (f", {len(skipped)} already existed." if skipped else ".")
            ),
            status=201 if created else 200,
        )


# ---------------------------------------------------------------------------
# School fund ledger: money INTO school / OUT of school (single-fund model).
# Fee collection and salary payment post here automatically; everything else
# (donation, rent, electricity…) is a manual entry from the Accounts page.
# ---------------------------------------------------------------------------

def post_fee_collection(payment):
    """Auto IN post for a fee receipt (idempotent per receipt)."""
    amount = float(payment.paid or 0)
    if amount <= 0:
        return None
    row, _ = LedgerTransaction.objects.get_or_create(
        ref_type="payment",
        ref_id=payment.public_id or f"pay_{payment.pk}",
        defaults={
            "date": payment.payment_date,
            "kind": LedgerTransaction.Kind.INCOME,
            "head": payment.fee_type or "Tuition Fee",
            "amount": amount,
            "note": f"Fee from {payment.student.name} ({payment.receipt_number})",
        },
    )
    return row


def reverse_fee_collection(payment):
    ref = payment.public_id or f"pay_{payment.pk}"
    LedgerTransaction.objects.filter(ref_type="payment", ref_id=ref).delete()


def post_salary_payment(salary):
    """Auto OUT post for a paid salary sheet (idempotent per sheet)."""
    amount = float(salary.net_salary or 0)
    if amount <= 0 or salary.status != SalaryRecord.Status.PAID:
        return None
    name = salary.employee.name if salary.employee else "—"
    row, _ = LedgerTransaction.objects.get_or_create(
        ref_type="salary",
        ref_id=salary.public_id or f"sal_{salary.pk}",
        defaults={
            "date": salary.payment_date or local_today(),
            "kind": LedgerTransaction.Kind.EXPENSE,
            "head": "Salary",
            "amount": amount,
            "note": f"Salary {salary.month}/{salary.year} — {name}",
        },
    )
    # Keep the post in sync when a paid sheet is edited.
    changed = False
    if row.amount != salary.net_salary:
        row.amount = salary.net_salary
        changed = True
    if salary.payment_date and row.date != salary.payment_date:
        row.date = salary.payment_date
        changed = True
    if changed:
        row.save()
    return row


def reverse_salary_payment(salary):
    ref = salary.public_id or f"sal_{salary.pk}"
    LedgerTransaction.objects.filter(ref_type="salary", ref_id=ref).delete()


def serialize_txn(row):
    return {
        "id": row.public_id or f"txn_{row.pk}",
        "date": row.date.isoformat() if row.date else "",
        "kind": row.kind,
        "head": row.head,
        "amount": float(row.amount or 0),
        "refType": row.ref_type,
        "note": row.note or "",
    }


class LedgerHeadViewSet(EnvelopeMixin, ModelViewSet):
    queryset = LedgerHead.objects.order_by("kind", "name")
    lookup_field = "pk"
    # Phase-12 audit: the ledger family is school money — management only
    # (superadmin/admin/accountant) for reads and writes alike.
    permission_classes = [IsManagementRole, ModuleGatePermission]

    def list(self, request, *args, **kwargs):
        qs = self.queryset.all()
        if request.query_params.get("kind") in ("income", "expense"):
            qs = qs.filter(kind=request.query_params["kind"])
        return ok(
            [
                {"id": h.pk, "name": h.name, "kind": h.kind}
                for h in qs.filter(is_active=True)
            ],
            message="Ledger heads retrieved",
        )

    def create(self, request, *args, **kwargs):
        payload = request.data if isinstance(request.data, dict) else {}
        name = str(payload.get("name") or "").strip()
        kind = str(payload.get("kind") or "").strip()
        if not name or kind not in ("income", "expense"):
            return error("name and kind (income/expense) are required.")
        head, _ = LedgerHead.objects.get_or_create(
            name=name, defaults={"kind": kind}
        )
        return ok(
            {"id": head.pk, "name": head.name, "kind": head.kind},
            message="Ledger head saved",
            status=201,
        )

    def destroy(self, request, *args, **kwargs):
        try:
            head = LedgerHead.objects.get(pk=kwargs.get("pk"))
        except (LedgerHead.DoesNotExist, ValueError):
            return error("Head not found.", status=404)
        if LedgerTransaction.objects.filter(head=head.name).exists():
            head.is_active = False
            head.save(update_fields=["is_active"])
            return ok(
                {"id": head.pk, "name": head.name, "kind": head.kind},
                message="Head has entries — hidden from new lists.",
            )
        head.delete()
        return ok(None, message="Head deleted")


class LedgerViewSet(EnvelopeMixin, ModelViewSet):
    queryset = LedgerTransaction.objects.order_by("-date", "-id")
    lookup_field = "public_id"
    # Phase-12 audit: ledger rows are school money — management only
    # (superadmin/admin/accountant) for reads and writes alike.
    permission_classes = [IsManagementRole, ModuleGatePermission]

    def get_queryset(self):
        qs = self.queryset.all()
        params = alias_params(self.request.query_params)
        if params.get("from"):
            qs = qs.filter(date__gte=params["from"][:10])
        if params.get("to"):
            qs = qs.filter(date__lte=params["to"][:10])
        if params.get("kind") in ("income", "expense"):
            qs = qs.filter(kind=params["kind"])
        if params.get("head"):
            qs = qs.filter(head__icontains=params["head"])
        if params.get("search"):
            qs = qs.filter(
                Q(head__icontains=params["search"])
                | Q(note__icontains=params["search"])
            )
        return qs

    def list(self, request, *args, **kwargs):
        return ok(
            [serialize_txn(r) for r in self.get_queryset()[:500]],
            message="Ledger retrieved",
        )

    @action(detail=False, methods=["get"], url_path="summary")
    def summary(self, request):
        params = alias_params(request.query_params)
        qs = self.queryset.all()
        from_date = (params.get("from") or "")[:10]
        to_date = (params.get("to") or "")[:10]
        if from_date:
            qs = qs.filter(date__gte=from_date)
        if to_date:
            qs = qs.filter(date__lte=to_date)
        total_in = float(
            qs.filter(kind="income").aggregate(s=Sum("amount"))["s"] or 0
        )
        total_out = float(
            qs.filter(kind="expense").aggregate(s=Sum("amount"))["s"] or 0
        )
        # Opening = everything before the period (carry-forward).
        # Closing = opening + period income - period expense.
        opening_in = opening_out = 0.0
        if from_date:
            prior = self.queryset.filter(date__lt=from_date)
            opening_in = float(
                prior.filter(kind="income").aggregate(s=Sum("amount"))["s"] or 0
            )
            opening_out = float(
                prior.filter(kind="expense").aggregate(s=Sum("amount"))["s"] or 0
            )
        opening_balance = round(opening_in - opening_out, 2)
        closing_balance = round(opening_balance + total_in - total_out, 2)
        by_head = [
            {
                "head": r["head"],
                "kind": r["kind"],
                "amount": float(r["total"] or 0),
                "count": r["count"],
            }
            for r in qs.values("head", "kind")
            .annotate(total=Sum("amount"), count=Count("id"))
            .order_by("-total")
        ]
        by_month = [
            {
                "month": f'{r["date__year"]}-{r["date__month"]:02d}',
                "income": float(r["income"] or 0),
                "expense": float(r["expense"] or 0),
            }
            for r in qs.values("date__year", "date__month")
            .annotate(
                income=Sum("amount", filter=Q(kind="income")),
                expense=Sum("amount", filter=Q(kind="expense")),
            )
            .order_by("-date__year", "-date__month")[:12]
        ]
        return ok(
            {
                "totalIn": total_in,
                "totalOut": total_out,
                "balance": closing_balance,
                "openingBalance": opening_balance,
                "closingBalance": closing_balance,
                "count": qs.count(),
                "byHead": by_head,
                "byMonth": list(reversed(by_month)),
            },
            message="Ledger summary retrieved",
        )

    def create(self, request, *args, **kwargs):
        """Manual income/expense entry (donation, rent, bills…)."""
        payload = request.data if isinstance(request.data, dict) else {}
        kind = str(payload.get("kind") or "").strip()
        head = str(payload.get("head") or "").strip()
        try:
            amount = float(payload.get("amount") or 0)
        except (TypeError, ValueError):
            amount = 0
        raw_date = str(payload.get("date") or local_today().isoformat())[:10]
        try:
            day = date.fromisoformat(raw_date)
        except ValueError:
            return error("date must be YYYY-MM-DD.")
        if kind not in ("income", "expense") or not head or amount <= 0:
            return error("kind (income/expense), head and amount > 0 are required.")
        LedgerHead.objects.get_or_create(name=head, defaults={"kind": kind})
        row = LedgerTransaction.objects.create(
            date=day,
            kind=kind,
            head=head,
            amount=amount,
            ref_type="manual",
            note=str(payload.get("note") or ""),
        )
        return ok(serialize_txn(row), message="Entry saved", status=201)

    def destroy(self, request, *args, **kwargs):
        row = self.get_object()
        if row.ref_type != "manual":
            return error(
                "Auto-posted entries reverse through their source "
                "(receipt / salary sheet), not here."
            )
        row.delete()
        return ok(None, message="Entry deleted")