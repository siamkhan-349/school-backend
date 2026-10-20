"""Frontend-facing student API (bare routes, camelCase, envelope-wrapped)."""

import datetime
from decimal import Decimal

from django.db.models import Q
from rest_framework import serializers, status as http_status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.viewsets import ModelViewSet

from accounts.models import User
from academics.models import Section, Unit, Subject
from core.api import (EnvelopeMixin, EnvelopePagination, as_datetime_iso, ok)
from core.permissions import ModuleGatePermission
from core.photos import delete_photo, photo_url, save_photo
from core.school import alias_params, error, paginated_list, unit_session_id

from .models import Guardian, Student, StudentFee, StudentSubject, student_pks
from .permissions import IsAdminWriteOrReadOnly, IsManagementStaffOrReadOnly


def resolve_subject(label, unit=None):
    subject = Subject.objects.filter(label=label).first()
    if subject is None:
        subject = Subject.objects.create(
            label=label,
            category="subject",
            unit=unit,
            unit_name=unit.label if unit else "",
        )
    return subject


def _clean_roll(value):
    """A roll as the integer the column holds, or None for none/blank/unreadable."""
    if value in (None, "", "0"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# Spreadsheets speak 1/0, single entry speaks words: map them first so a row
# marked 0 actually arrives inactive instead of silently falling back to active.
BULK_STATUS_ALIASES = {
    "1": "active",
    "true": "active",
    "yes": "active",
    "0": "inactive",
    "false": "inactive",
    "no": "inactive",
    "dropout": "left",
    "dropped": "left",
}


def _clean_date(value):
    """An ISO date (YYYY-MM-DD) or None for blank/unreadable.

    Returns a date, or raises ValueError with a human message for a non-blank
    value that cannot be read, so the row is reported instead of silently
    dropping the date.
    """
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.date.fromisoformat(text[:10])
    except ValueError:
        raise ValueError(f"Invalid date '{text}'. Use YYYY-MM-DD.")


def sync_fee_breakdown(student, mapping):
    """Replace the student's per-name charge snapshot.

    Only called when the caller names fees explicitly (admit / edit) —
    otherwise old rows stand, so legacy totals are never silently rewritten.
    Accepts the old {name: amount} map and the new
    [{name|feeName|feeType, amount, feeItemId?, dueFor?, source?}] list
    (one row per cycle for recurring fees).
    """
    from finance.models import FeeItem

    if mapping is None:
        return
    rows = []
    if isinstance(mapping, dict):
        rows = [{"name": k, "amount": v} for k, v in (mapping or {}).items()]
    elif isinstance(mapping, list):
        rows = mapping
    else:
        return
    StudentFee.objects.filter(student=student).delete()
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        name = str(
            entry.get("name") or entry.get("feeName") or entry.get("feeType") or ""
        ).strip()
        if not name:
            continue
        try:
            value = float(entry.get("amount") or 0)
        except (TypeError, ValueError):
            continue
        if value <= 0:
            continue
        item = None
        raw_item = str(entry.get("feeItemId") or entry.get("fee_item") or "").strip()
        if raw_item:
            item = FeeItem.objects.filter(public_id=raw_item).first()
            if item is None and raw_item.isdigit():
                item = FeeItem.objects.filter(pk=int(raw_item)).first()
        if item is None:
            from finance.cycle import catalog_for_student

            for candidate in catalog_for_student(
                student.unit, student.department, student.section
            ):
                if candidate.name.strip().lower() == name.strip().lower():
                    item = candidate
                    break
        due_for = None
        raw_due = str(entry.get("dueFor") or entry.get("due_for") or "").strip()
        if raw_due:
            try:
                due_for = datetime.date.fromisoformat(raw_due[:10])
            except ValueError:
                due_for = None
        source = str(entry.get("source") or StudentFee.Source.ADMISSION).strip()
        if source not in StudentFee.Source.values:
            source = StudentFee.Source.ADMISSION
        StudentFee.objects.create(
            student=student,
            fee_type=name,
            fee_name=name,
            fee_item=item,
            amount=value,
            due_for=due_for,
            source=source,
        )


def sync_student_subjects(student, subjects, unit=None):
    StudentSubject.objects.filter(student=student).delete()
    if isinstance(subjects, dict):
        for label, amount in subjects.items():
            subject = resolve_subject(label, unit)
            StudentSubject.objects.create(
                student=student,
                subject=subject,
                amount=Decimal(str(amount or 0)),
            )
    elif isinstance(subjects, list):
        # A bare list of names says nothing about money, so none is charged.
        # `Subject` holds the subjects a class teaches and the fees charged at
        # admission under one relation, and the catalogue price belongs to the
        # subject rather than to this student: stamping it here turned every
        # subject the student takes into debt they never agreed to. Prices
        # travel on the {label: amount} map, where somebody has actually
        # decided what this student owes.
        for label in subjects:
            subject = resolve_subject(label, unit)
            StudentSubject.objects.create(student=student, subject=subject, amount=0)


class FkPublicIdField(serializers.CharField):
    """CharField whose output reads a related object's public_id.

    The input stays keyed by the field name so create/update can pop it.
    """

    def __init__(self, fk_attr="", **kwargs):
        super().__init__(**kwargs)
        self.fk_attr = fk_attr

    def get_attribute(self, instance):
        obj = getattr(instance, self.fk_attr, None)
        if obj is None:
            return ""
        return getattr(obj, "public_id", None) or ""


class SubjectsField(serializers.JSONField):
    """Input is a {label: amount} map; the map for serialization is built manually."""

    def get_attribute(self, instance):
        return {}


class StudentFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    name = serializers.CharField(max_length=255)
    cardId = serializers.CharField(
        source="card_id", max_length=64, required=False, allow_blank=True
    )
    email = serializers.SerializerMethodField()
    dateOfBirth = serializers.DateField(
        source="date_of_birth", required=False, allow_null=True
    )
    gender = serializers.ChoiceField(choices=Student.Gender.choices)
    bloodGroup = serializers.ChoiceField(
        source="blood_group",
        choices=Student.BloodGroup.choices,
        required=False,
        allow_blank=True,
    )
    phone = serializers.CharField(required=False, allow_blank=True)
    address = serializers.CharField(required=False, allow_blank=True)
    guardianName = serializers.CharField(required=False, allow_blank=True)
    guardianPhone = serializers.CharField(required=False, allow_blank=True)
    guardianPhone2 = serializers.CharField(required=False, allow_blank=True)
    instituteName = serializers.CharField(
        source="institute_name", required=False, allow_blank=True
    )
    roll = serializers.CharField(required=False, allow_blank=True)
    unitId = FkPublicIdField(fk_attr="unit", required=True)
    batchId = FkPublicIdField(fk_attr="section", required=False, allow_blank=True, allow_null=True)
    departmentId = FkPublicIdField(fk_attr="department", required=False, allow_blank=True, allow_null=True)
    subjects = SubjectsField(required=False, default=list)
    feeBreakdown = serializers.DictField(
        child=serializers.FloatField(), required=False, default=dict
    )
    feeDues = serializers.ListField(
        child=serializers.DictField(), required=False, default=list
    )
    admissionId = serializers.SerializerMethodField()
    status = serializers.ChoiceField(choices=Student.Status.choices)
    totalAmount = serializers.SerializerMethodField()
    paidAmount = serializers.SerializerMethodField()
    dueAmount = serializers.SerializerMethodField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()
    # Optional photo: relative path in DB ("photos/students/..."),
    # photoUrl is what the frontend <img> loads (/media/...).
    photo = serializers.SerializerMethodField()
    photoUrl = serializers.SerializerMethodField()

    def get_email(self, obj):
        return ""

    def get_id(self, obj):
        return str(obj.pk)

    def get_admissionId(self, obj):
        return f"adm_{obj.pk}"

    def get_totalAmount(self, obj):
        return float(obj.total_amount or 0)

    def get_paidAmount(self, obj):
        return float(obj.paid_amount or 0)

    def get_dueAmount(self, obj):
        return float(obj.due_amount or 0)

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)

    def get_photo(self, obj):
        return getattr(obj, "photo", "") or ""

    def get_photoUrl(self, obj):
        return photo_url(getattr(obj, "photo", "") or "")

    def to_representation(self, obj):
        data = super().to_representation(obj)
        data["subjects"] = {
            ss.subject.label: float(ss.amount or 0)
            for ss in obj.studentsubjects.select_related("subject")
        }
        dues = []
        summed = {}
        for row in obj.fee_breakdown.all().order_by("due_for", "id"):
            label = (row.fee_name or row.fee_type or "").strip() or row.fee_type
            amt = float(row.amount or 0)
            summed[label] = (summed.get(label) or 0) + amt
            dues.append(
                {
                    "name": label,
                    "amount": amt,
                    "dueFor": row.due_for.isoformat() if row.due_for else "",
                    "source": row.source or "admission",
                    "feeItemId": (
                        row.fee_item.public_id if row.fee_item else ""
                    ),
                }
            )
        data["feeBreakdown"] = summed
        data["feeDues"] = dues
        data["cardAssignedAt"] = (
            obj.card_assigned_at.isoformat() if obj.card_assigned_at else ""
        )
        guardian = getattr(obj, "guardian", None)
        if guardian:
            data["guardianName"] = guardian.name or ""
            data["guardianPhone"] = guardian.phone or ""
            data["guardianPhone2"] = guardian.phone2 or ""
        else:
            data["guardianName"] = ""
            data["guardianPhone"] = ""
            data["guardianPhone2"] = ""
        # School keys beside the coaching ones: the Vue frontend reads classId
        # / sectionId / sessionId, the data layer stores unit / section.
        data["classId"] = data.get("unitId") or ""
        section = data.get("batchId") or ""
        data["sectionId"] = section or None
        department = getattr(obj, "department", None)
        data["departmentId"] = data.get("departmentId") or None
        data["department"] = department.label if department else ""
        data["sessionId"] = unit_session_id(getattr(obj, "unit", None))
        return data

    def validate_roll(self, value):
        if value in (None, "", "0"):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            raise serializers.ValidationError("Invalid roll.")

    def validate_cardId(self, value):
        """A card number names at most one student (blank = no card yet)."""
        text = str(value or "").strip()
        if not text:
            return ""
        qs = Student.objects.filter(card_id=text)
        if getattr(self, "instance", None) is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("This card ID is already assigned.")
        return text

    def validate(self, attrs):
        """One roll per class + section (the DB constraint is the last line).

        Without this check the unique (unit, section, roll) constraint turns a
        duplicate into an unhandled IntegrityError (500); the caller deserves
        the same 400 it gets for a duplicate card.
        """
        instance = self.instance
        unit_obj = instance.unit if instance is not None else None
        section_obj = instance.section if instance is not None else None
        if "unitId" in attrs:
            unit_obj = Unit.objects.filter(public_id=attrs.get("unitId")).first()
        if "batchId" in attrs:
            section_id = attrs.get("batchId")
            section_obj = (
                Section.objects.filter(public_id=section_id).first()
                if section_id
                else None
            )
        elif "unitId" in attrs:
            # update() drops the section when the class changes without one.
            section_obj = None
        roll = attrs.get("roll") if "roll" in attrs else (
            instance.roll if instance is not None else None
        )
        if unit_obj and section_obj and roll:
            qs = Student.objects.filter(
                unit=unit_obj, section=section_obj, roll=roll
            )
            if instance is not None:
                qs = qs.exclude(pk=instance.pk)
            if qs.exists():
                raise serializers.ValidationError(
                    {"roll": f"Roll {roll} is already taken in this class and section."}
                )
        return attrs

    def _unit_section(self, unit_id, section_id):
        unit = Unit.objects.filter(public_id=unit_id).first()
        if not unit:
            raise serializers.ValidationError({"unitId": "Invalid class."})
        section = None
        if section_id:
            section = Section.objects.filter(public_id=section_id).first()
            if section and section.unit_id != unit.id:
                raise serializers.ValidationError(
                    {"batchId": "Section does not belong to this class."}
                )
        return unit, section

    @staticmethod
    def _department(department_id, unit):
        from academics.models import Department

        if not department_id:
            return None
        department = Department.objects.filter(public_id=department_id).first()
        if not department:
            raise serializers.ValidationError({"departmentId": "Invalid department."})
        if department.unit_id != unit.id:
            raise serializers.ValidationError(
                {"departmentId": "Department does not belong to this class."}
            )
        return department

    def create(self, validated_data):
        unit_id = validated_data.pop("unitId")
        section_id = validated_data.pop("batchId", "")
        department_id = validated_data.pop("departmentId", "")
        subjects = validated_data.pop("subjects", []) or []
        fee_breakdown = validated_data.pop("feeBreakdown", None)
        # Always pop the list forms too — DictField's default fills {} for
        # omitted keys, so a conditional pop would leave feeDues inside
        # validated_data and crash Student.objects.create() with an
        # unexpected keyword argument.
        fee_dues = validated_data.pop("feeDues", None)
        fee_items_extra = validated_data.pop("feeItems", None)
        if fee_dues or fee_items_extra:
            # List form wins: it carries feeItemId + dueFor per cycle.
            fee_breakdown = fee_dues or fee_items_extra
        guardian = {
            "name": validated_data.pop("guardianName", ""),
            "phone": validated_data.pop("guardianPhone", ""),
            "phone2": validated_data.pop("guardianPhone2", ""),
        }
        roll = validated_data.pop("roll", None)
        unit, section = self._unit_section(unit_id, section_id)
        obj = Student.objects.create(
            unit=unit,
            section=section,
            department=self._department(department_id, unit),
            roll=roll,
            **validated_data,
        )
        if obj.card_id:
            # Fresh card at admit: processing cooldown starts now.
            from django.utils import timezone

            obj.card_assigned_at = timezone.now()
            obj.save(update_fields=["card_assigned_at"])
        if any(guardian.values()):
            Guardian.objects.create(student=obj, **guardian)
        sync_student_subjects(obj, subjects, unit)
        sync_fee_breakdown(obj, fee_breakdown)
        obj.recalculate_fees()
        return obj

    def update(self, obj, validated_data):
        old_card = (obj.card_id or "").strip()
        unit_id = validated_data.pop("unitId", None)
        section_id = validated_data.pop("batchId", None)
        department_id = validated_data.pop("departmentId", None)
        subjects = validated_data.pop("subjects", None)
        fee_breakdown = validated_data.pop("feeBreakdown", None)
        # Same unconditional pop as create(): leftover list keys would
        # otherwise land on setattr(obj, ...) below as junk attributes.
        fee_dues = validated_data.pop("feeDues", None)
        fee_items_extra = validated_data.pop("feeItems", None)
        if fee_dues or fee_items_extra:
            fee_breakdown = fee_dues or fee_items_extra
        if "feeBreakdown" not in (self.initial_data or {}) and "feeDues" not in (
            self.initial_data or {}
        ) and "feeItems" not in (self.initial_data or {}):
            # Field default fills {} for omitted keys — only an explicitly
            # sent map may rewrite the snapshot (edit page sends none).
            fee_breakdown = None
        update_guardian = {
            "name": validated_data.pop("guardianName", None),
            "phone": validated_data.pop("guardianPhone", None),
            "phone2": validated_data.pop("guardianPhone2", None),
        }
        if unit_id is not None:
            unit, section = self._unit_section(unit_id, section_id or "")
            obj.unit = unit
            obj.section = section
        if department_id is not None:
            obj.department = self._department(department_id, obj.unit)
        if "roll" in validated_data:
            obj.roll = self.validate_roll(validated_data.pop("roll"))
        for key, value in validated_data.items():
            setattr(obj, key, value)
        # validated_data keys follow `source`, so the card lives on the
        # object already — compare against the pre-edit value.
        new_card = (obj.card_id or "").strip()
        if new_card and new_card != old_card:
            # Freshly (re)issued card: processing cooldown starts now.
            from django.utils import timezone

            obj.card_assigned_at = timezone.now()
        obj.save()
        if any(update_guardian.values()):
            Guardian.objects.update_or_create(
                student=obj,
                defaults={
                    k: (v or "") for k, v in update_guardian.items() if v is not None
                },
            )
        if subjects is not None:
            sync_student_subjects(obj, subjects, obj.unit)
            obj.recalculate_fees()
        if fee_breakdown is not None:
            sync_fee_breakdown(obj, fee_breakdown)
        return obj


def apply_student_filters(qs, params):
    params = alias_params(params)
    search = params.get("search")
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(phone__icontains=search)
            | Q(card_id__icontains=search)
        )
    unit_id = params.get("unitId")
    if unit_id:
        qs = qs.filter(unit__public_id=unit_id)
    section_id = params.get("batchId")
    if section_id:
        qs = qs.filter(section__public_id=section_id)
    department_id = params.get("departmentId")
    if department_id:
        qs = qs.filter(department__public_id=department_id)
    if params.get("gender"):
        qs = qs.filter(gender=params["gender"])
    if params.get("status"):
        qs = qs.filter(status=params["status"])
    if str(params.get("hasDue") or "").lower() in ("1", "true", "yes"):
        qs = qs.filter(due_amount__gt=0)
    # Card-ID management page: "yes" = card issued, "no" = still missing.
    has_card = str(params.get("hasCard") or "").lower()
    if has_card in ("1", "true", "yes"):
        qs = qs.exclude(card_id="")
    elif has_card in ("0", "false", "no"):
        qs = qs.filter(card_id="")
    return qs


class StudentViewSet(EnvelopeMixin, ModelViewSet):
    queryset = (
        Student.objects.select_related("unit", "section", "department", "guardian")
        .prefetch_related("studentsubjects__subject", "fee_breakdown")
        .order_by("unit__label", "section__label", "roll")
    )
    serializer_class = StudentFrontSerializer
    pagination_class = EnvelopePagination
    lookup_field = "pk"
    # Newest-first for the dashboard's "recent students" (`?ordering=-created_at`).
    # Without the param the queryset's own order (class, section, roll) stands,
    # so the students list page is untouched. list() must run the queryset
    # through filter_queryset for OrderingFilter to see the param.
    filter_backends = [OrderingFilter]
    ordering_fields = ["created_at", "name", "roll", "due_amount"]

    def get_permissions(self):
        # Deletes are admin-only (the UI hides the button from the accountant);
        # adds/edits are the accountant's daily work.
        if self.action == "destroy":
            return [IsAdminWriteOrReadOnly(), ModuleGatePermission()]
        if self.action in ("create", "update", "photo", "bulk", "bulk_status"):
            return [IsManagementStaffOrReadOnly(), ModuleGatePermission()]
        return super().get_permissions()

    def get_queryset(self):
        user = getattr(self.request, "user", None)
        if getattr(user, "role", None) == User.Role.PARENT:
            # The parent portal reads through this endpoint (children list,
            # child detail, payment history). Only the children linked to that
            # login may show up; with none linked the answer is empty, never
            # the school roster (the same contract my_students() carries).
            from core.frontend_views import my_students

            qs = self.queryset.filter(pk__in=my_students(user).values("pk"))
        else:
            qs = self.queryset.all()
        return apply_student_filters(qs, self.request.query_params)

    def list(self, request, *args, **kwargs):
        return paginated_list(
            self,
            self.filter_queryset(self.get_queryset()),
            StudentFrontSerializer,
            message="Students fetched",
        )

    @staticmethod
    def _apply_fee_totals(obj, payload):
        """Admission-time totals the school frontend sends outright.

        School semantics: the total comes from the class/department fee
        structure (FeeStructure rows), never from per-subject amounts.
        The frontend prefills it; if a caller omits totalAmount entirely,
        fall back to the merged structure sum here so the API and the UI
        can never disagree.
        """
        changed = False
        if payload.get("totalAmount") is not None:
            try:
                obj.total_amount = float(payload["totalAmount"] or 0)
                changed = True
            except (TypeError, ValueError):
                pass
        elif not (obj.total_amount or 0):
            struct_total = StudentViewSet._structure_total(obj)
            if struct_total:
                obj.total_amount = struct_total
                changed = True
        if payload.get("paidAmount") is not None:
            try:
                obj.paid_amount = float(payload["paidAmount"] or 0)
                changed = True
            except (TypeError, ValueError):
                pass
        if changed:
            obj.due_amount = (obj.total_amount or 0) - (obj.paid_amount or 0)
            obj.save(update_fields=["total_amount", "paid_amount", "due_amount"])
        return obj

    @staticmethod
    def _structure_total(obj):
        """Catalog sum for the student's class/department/section scope.

        Same merge rule as GET /fees/catalog?merged=true (most specific
        scope wins per name) — the fallback when a caller omits totalAmount.
        """
        from finance.cycle import catalog_for_student

        if not getattr(obj, "unit_id", None):
            return Decimal(0)
        return sum(
            (
                item.amount or Decimal(0)
                for item in catalog_for_student(
                    obj.unit, obj.department, obj.section
                )
            ),
            Decimal(0),
        )

    def create(self, request, *args, **kwargs):
        payload = alias_params(request.data)
        serializer = self.get_serializer(data=payload)
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        self._apply_fee_totals(obj, payload)
        return ok(StudentFrontSerializer(obj).data, message="Student created successfully", status=201)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", True)
        instance = self.get_object()
        payload = alias_params(request.data)
        serializer = self.get_serializer(instance, data=payload, partial=partial)
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        self._apply_fee_totals(obj, payload)
        return ok(StudentFrontSerializer(obj).data, message="Student updated successfully")

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        delete_photo(getattr(instance, "photo", "") or "")
        instance.delete()
        return ok(None, message="Student deleted successfully")

    @action(
        detail=True,
        methods=["post", "delete"],
        url_path="photo",
        parser_classes=[MultiPartParser, FormParser],
    )
    def photo(self, request, pk=None):
        """Upload / remove the student's photo (multipart key ``photo``).

        The file is renamed to ``<name>_<timestamp>_<unique><ext>`` and
        stored under media/photos/students/; the relative path is saved
        on the record and returned as photo/photoUrl.
        """
        student = self.get_object()
        if request.method == "DELETE":
            delete_photo(getattr(student, "photo", "") or "")
            student.photo = ""
            student.save(update_fields=["photo"])
            return ok(StudentFrontSerializer(student).data, message="Photo removed")
        upload = request.FILES.get("photo")
        if not upload:
            return error("No photo file received. Send it as 'photo'.")
        try:
            rel_path = save_photo(upload, "students", student.name)
        except ValueError as exc:
            return error(str(exc))
        delete_photo(getattr(student, "photo", "") or "")
        student.photo = rel_path
        student.save(update_fields=["photo"])
        return ok(StudentFrontSerializer(student).data, message="Photo uploaded")

    @action(detail=True, methods=["get"], url_path="payments")
    def payments(self, request, pk=None):
        from finance.frontend_views import PaymentFrontSerializer
        from finance.models import Payment

        student = self.get_object()
        rows = Payment.objects.filter(student=student).select_related("payment_method").order_by("-payment_date")
        return ok(PaymentFrontSerializer(rows, many=True).data, message="Payments fetched")

    def bulk(self, request):
        """Create or update many students from one import.

        Rows are upserted by roll within the class: a centre re-imports a
        corrected sheet every exam season, and without the upsert a second import
        would either duplicate every student or have to be all-or-nothing. A row
        that cannot be read is reported against its row number and the rest still
        go in, because one bad phone number should not cost a whole import.
        """
        records = request.data.get("records") or []
        created = []
        updated = []
        errors = []
        for index, row in enumerate(records):
            row_number = index + 1
            try:
                if not isinstance(row, dict):
                    raise ValueError("Each record must be an object.")
                name = str(row.get("name") or "").strip()
                if not name:
                    raise ValueError("Student name is required.")
                unit, section = self._bulk_unit_section(row)
                roll = _clean_roll(row.get("roll"))
                student = None
                if roll is not None:
                    student = Student.objects.filter(unit=unit, roll=roll).first()
                if student is None:
                    student = Student(
                        unit=unit,
                        section=section,
                        roll=roll,
                        name=name,
                    )
                else:
                    student.name = name
                    student.section = section
                status = str(row.get("status") or "").strip().lower()
                # Spreadsheets speak 1/0: map them to words first, so a row
                # marked 0 actually arrives inactive instead of silently
                # falling back to active.
                status = BULK_STATUS_ALIASES.get(status, status)
                if status in Student.Status.values:
                    student.status = status
                gender = str(row.get("gender") or "").strip().lower()
                if gender in Student.Gender.values:
                    student.gender = gender
                fields = {
                    "phone": str(row.get("phone") or "").strip(),
                    "address": str(row.get("address") or "").strip(),
                    "institute_name": str(
                        row.get("instituteName", row.get("institute_name", ""))
                        or ""
                    ).strip(),
                }
                for field, value in fields.items():
                    if value:
                        setattr(student, field, value)
                # Single entry collects these optionally; bulk used to drop them.
                dob_raw = row.get("dateOfBirth", row.get("date_of_birth", ""))
                if str(dob_raw or "").strip():
                    student.date_of_birth = _clean_date(dob_raw)
                admission_raw = row.get(
                    "admissionDate", row.get("admission_date", "")
                )
                if str(admission_raw or "").strip():
                    student.admission_date = _clean_date(admission_raw)
                guardian_fields = {
                    "name": str(
                        row.get("guardianName", row.get("guardian_name", ""))
                        or ""
                    ).strip(),
                    "phone": str(
                        row.get("guardianPhone", row.get("guardian_phone", ""))
                        or ""
                    ).strip(),
                    "phone2": str(
                        row.get(
                            "guardianPhone2",
                            row.get("guardian_phone2", row.get("guardianphone2", "")),
                        )
                        or ""
                    ).strip(),
                }
                is_new = student.pk is None
                student.save()
                if any(guardian_fields.values()):
                    guardian, _ = Guardian.objects.get_or_create(student=student)
                    for field, value in guardian_fields.items():
                        if value:
                            setattr(guardian, field, value)
                    guardian.save()
                (created if is_new else updated).append(
                    StudentFrontSerializer(student).data
                )
            except ValueError as exc:
                errors.append({"row": row_number, "message": str(exc)})
            except serializers.ValidationError as exc:
                errors.append({"row": row_number, "message": str(exc.messages[0])})
        return ok(
            {"created": created, "updated": updated, "errors": errors},
            message=(
                f"{len(created)} student(s) added, {len(updated)} updated"
                + (f", {len(errors)} skipped" if errors else "")
            ),
            status=201 if created else 200,
        )

    def _bulk_unit_section(self, row):
        unit = Unit.objects.filter(
            public_id=str(row.get("unitId") or "").strip()
        ).first()
        if not unit:
            raise ValueError("Class not found.")
        section = None
        section_id = str(row.get("batchId") or "").strip()
        if section_id:
            section = Section.objects.filter(public_id=section_id).first()
            if section and section.unit_id != unit.id:
                raise ValueError("Section does not belong to this class.")
        return unit, section

    @action(detail=False, methods=["post"])
    def bulk_status(self, request):
        """Set one status across many students in a single save.

        This is the flow a centre needs at the end of a year: when a whole class
        finishes or is dropped, every student on it changes at once, and doing it
        one edit form at a time is not a thing anybody can actually do.
        """
        new_status = str(request.data.get("status") or "").strip()
        if new_status not in Student.Status.values:
            raise serializers.ValidationError(
                {"status": "Choose one of: "
                + ", ".join(Student.Status.values) + "."}
            )
        raw_ids = request.data.get("studentIds")
        unit_id = str(request.data.get("unitId") or "").strip()
        section_id = str(request.data.get("batchId") or "").strip()
        if not raw_ids and not unit_id:
            raise serializers.ValidationError(
                {"studentIds": "Pick students, or name a class to change."}
            )

        targets = self._bulk_status_targets(raw_ids, unit_id, section_id)
        # Counted before the write so the response can say how many actually
        # changed: a request that names 40 students of which 38 are already
        # completed has changed 0, and saying 40 would be a lie about the work.
        changed = [s for s in targets if s.status != new_status]
        for student in changed:
            student.status = new_status
        if changed:
            Student.objects.bulk_update(changed, ["status"])
        return ok(
            {
                "updated": len(changed),
                "unchanged": len(targets) - len(changed),
                "status": new_status,
            },
            message=(
                f"{len(changed)} student(s) marked {dict(Student.Status.choices)[new_status]}"
                + (
                    f", {len(targets) - len(changed)} already were"
                    if len(targets) - len(changed)
                    else ""
                )
            ),
        )

    def _bulk_status_targets(self, raw_ids, unit_id, section_id):
        queryset = self.queryset.all()
        if raw_ids:
            ids = [str(i) for i in raw_ids if str(i).strip()]
            return list(self.queryset.filter(pk__in=student_pks(ids)).distinct())
        queryset = queryset.filter(unit__public_id=unit_id)
        if section_id:
            queryset = queryset.filter(section__public_id=section_id)
        return list(queryset)
