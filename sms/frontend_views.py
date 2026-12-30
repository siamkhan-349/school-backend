"""Frontend-facing SMS API (bare routes, envelope-wrapped)."""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.status import HTTP_400_BAD_REQUEST
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from core.api import EnvelopeMixin, as_datetime_iso, ok
from core.permissions import ModuleGatePermission
from students.permissions import IsManagementRole, IsManagementStaffOrReadOnly

from accounts.permissions import IsSuperAdminOrReadOnly

from .models import SmsBalance, SmsMessage, SmsTemplate
from .phone import guardian_phone
from .render import derive_variables, render_body


class SmsTemplateFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    name = serializers.CharField()
    type = serializers.CharField()
    body = serializers.CharField()
    variables = serializers.SerializerMethodField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.public_id or f"tpl_{obj.pk}"

    def get_variables(self, obj):
        return obj.variables or derive_variables(obj.body)

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)


class SmsTemplateViewSet(EnvelopeMixin, ModelViewSet):
    queryset = SmsTemplate.objects.all()
    serializer_class = SmsTemplateFrontSerializer
    lookup_field = "public_id"
    pagination_class = None
    # System templates: everyone signed in may read/use, only super admin
    # may add/edit/remove (frontend hides the buttons too, but the API
    # enforces it since a client can be skipped).
    permission_classes = [IsSuperAdminOrReadOnly]

    def get_queryset(self):
        qs = SmsTemplate.objects.all()
        if self.request.query_params.get("type"):
            qs = qs.filter(type=self.request.query_params["type"])
        search = self.request.query_params.get("search")
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(body__icontains=search))
        return qs.order_by("name")

    def list(self, request, *args, **kwargs):
        return ok(
            SmsTemplateFrontSerializer(self.get_queryset(), many=True).data,
            message="SMS templates retrieved",
        )

    def create(self, request, *args, **kwargs):
        payload = request.data
        body = str(payload.get("body") or "")
        name = str(payload.get("name") or "Untitled Template")
        # `name` is unique; without this check the duplicate reaches the database
        # and the unique constraint answers with a 500 instead of a message a
        # super admin can act on.
        if SmsTemplate.objects.filter(name=name).exists():
            return Response(
                {"success": False, "message": "A template with this name already exists.", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        template = SmsTemplate.objects.create(
            name=name,
            type=str(payload.get("type") or "others"),
            body=body,
            variables=derive_variables(body),
        )
        return ok(SmsTemplateFrontSerializer(template).data, message="SMS template created", status=201)

    def update(self, request, *args, **kwargs):
        template = self.get_object()
        payload = request.data
        if "name" in payload:
            if (
                payload["name"] != template.name
                and SmsTemplate.objects.filter(name=payload["name"]).exclude(pk=template.pk).exists()
            ):
                return Response(
                    {"success": False, "message": "A template with this name already exists.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            template.name = payload["name"]
        if "type" in payload:
            template.type = payload["type"]
        if "body" in payload:
            template.body = payload["body"]
            template.variables = derive_variables(payload["body"])
        template.save()
        return ok(SmsTemplateFrontSerializer(template).data, message="SMS template updated")

    def destroy(self, request, *args, **kwargs):
        template = self.get_object()
        template.delete()
        return ok(None, message="SMS template deleted")


class SmsMessageFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    templateId = serializers.SerializerMethodField()
    templateName = serializers.CharField(source="template_name")
    templateType = serializers.CharField(source="template_type")
    # The exam this message is a result of, as the results page refers to exams.
    # Carried on the row rather than looked up per student because the history
    # table is the audit: "which message told this student about that exam?" is
    # the question, and it is unanswerable from the message body alone once two
    # exams use the same template.
    examId = serializers.SerializerMethodField()
    examName = serializers.SerializerMethodField()
    recipientType = serializers.CharField(source="recipient_type")
    recipientId = serializers.CharField(source="recipient_id")
    recipientName = serializers.CharField(source="recipient_name")
    phone = serializers.CharField()
    message = serializers.CharField()
    status = serializers.CharField()
    sentAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return f"sms_{obj.pk}"

    def get_templateId(self, obj):
        return obj.template.public_id if obj.template else ""

    def get_examId(self, obj):
        # Numeric, because `exams.Exam` has no public id and the results page
        # identifies an exam by its primary key. `resolve_exam` reads the same
        # value, so the history column and the send endpoint agree on what an
        # exam id is. Stringified to match every other id on the wire, which
        # leaves the table one type to render rather than two.
        return str(obj.exam_id) if obj.exam_id else ""

    def get_examName(self, obj):
        return obj.exam.name if obj.exam else ""

    def get_sentAt(self, obj):
        return as_datetime_iso(obj.sent_at)

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # School keys beside the coaching ones for the Vue frontend.
        data["audience"] = data.get("recipientType") or ""
        data["count"] = 1
        return data


class SmsMessageView(EnvelopeMixin, APIView):
    # History rows carry every guardian's phone number and message body; the
    # SmsView history tab is a management screen, so the API says the same
    # instead of trusting the client to hide it.
    permission_classes = [IsManagementRole, ModuleGatePermission]

    def get(self, request):
        qs = SmsMessage.objects.all().select_related("template", "exam")
        if request.query_params.get("status"):
            qs = qs.filter(status=request.query_params["status"])
        if request.query_params.get("type"):
            qs = qs.filter(template_type=request.query_params["type"])
        # Narrowing to one exam is the audit question asked the other way round:
        # every result message for an exam, to see who was told and who was not.
        exam = request.query_params.get("exam")
        if exam:
            qs = qs.filter(exam=resolve_exam(exam))
        search = request.query_params.get("search")
        if search:
            qs = qs.filter(
                Q(recipient_name__icontains=search)
                | Q(phone__icontains=search)
                | Q(message__icontains=search)
                | Q(exam__name__icontains=search)
            )
        if request.query_params.get("from"):
            qs = qs.filter(sent_at__date__gte=request.query_params["from"])
        if request.query_params.get("to"):
            qs = qs.filter(sent_at__date__lte=request.query_params["to"])
        qs = qs.order_by("-sent_at", "-pk")
        return ok(
            SmsMessageFrontSerializer(qs, many=True).data,
            message="SMS history retrieved",
        )


class SmsBalanceView(EnvelopeMixin, APIView):
    # Same rule as the history: the balance is part of the SMS control
    # surface, shown in SmsView/SMS Control, not to teacher/parent sessions.
    permission_classes = [IsManagementRole, ModuleGatePermission]

    def get(self, request):
        balance = SmsBalance.objects.first()
        total = balance.total if balance else 0
        used = balance.used if balance else 0
        return ok(
            {"total": total, "used": used, "remaining": max(0, total - used)},
            message="SMS balance retrieved",
        )


def resolve_exam(raw):
    """The exam a result message names, or ``None``.

    An exam has no public id: the results page reports it as the numeric `id` of
    the exam row, and that is what the picker here offers, so a value that is not
    a number names no exam. Filtering on a `public_id` the model does not have
    raises `FieldError` rather than reporting "not found", which would turn a
    mis-typed id into a 500.
    """

    from exams.models import Exam

    text = str(raw or "").strip()
    if not text.isdigit():
        return None
    return Exam.objects.filter(pk=int(text)).first()


def _fmt_amount(value):
    """Money/numbers without trailing zeros (920.00 → 920)."""
    try:
        s = str(float(value or 0))
        return s.rstrip("0").rstrip(".") if "." in s else s
    except (TypeError, ValueError):
        return "0"


def _student_pk(raw):
    """The numeric Student pk a recipient id names, or None for a non-id."""
    text = str(raw or "").strip()
    if not text.isdigit():
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _load_students_for_sms(recipient_ids):
    """Load every referenced student once, with last absence/receipt data.

    A send used to call ``Student.find()`` inside the recipient loop (one
    SELECT each) and scan every historical attendance/payment row for the
    recipient set. One query with correlated scalar subqueries now supplies
    the student, class, last absent day and latest receipt for the whole send.
    """
    from django.db.models import OuterRef, Subquery

    from attendance.models import StudentAttendance
    from finance.models import Payment
    from students.models import Student

    pks = {
        pk
        for raw in recipient_ids
        for pk in (_student_pk(raw),)
        if pk is not None
    }
    if not pks:
        return {}
    last_absent = (
        StudentAttendance.objects.filter(
            student_id=OuterRef("pk"), status="absent"
        )
        .order_by("-date")
        .values("date")[:1]
    )
    last_payment = Payment.objects.filter(student_id=OuterRef("pk")).order_by(
        "-payment_date", "-pk"
    )
    rows = (
        Student.objects.filter(pk__in=pks)
        .select_related("unit", "guardian")
        .annotate(
            sms_last_absent=Subquery(last_absent),
            sms_last_payment_id=Subquery(last_payment.values("pk")[:1]),
            sms_fee_type=Subquery(last_payment.values("fee_type")[:1]),
            sms_paid=Subquery(last_payment.values("paid")[:1]),
        )
    )
    return {student.pk: student for student in rows}


def _student_data_vars(recipient_ids, students=None):
    """Record-backed template variables per student id.

    roll / className ← student record; dueAmount ← dues; absentDate ← last
    absent day; feeName / paidAmount ← latest receipt. Shared `variables` in
    the payload still apply, and per-recipient `variables` win over these.
    """
    if students is None:
        students = _load_students_for_sms(recipient_ids)
    out = {}
    for raw in recipient_ids:
        pk = _student_pk(raw)
        if pk is None:
            continue
        student = students.get(pk)
        if not student:
            continue
        absent = getattr(student, "sms_last_absent", None)
        has_payment = getattr(student, "sms_last_payment_id", None) is not None
        unit = getattr(student, "unit", None)
        out[str(pk)] = {
            "roll": "" if student.roll is None else str(student.roll),
            "className": getattr(unit, "label", "") or "",
            "dueAmount": _fmt_amount(student.due_amount),
            "absentDate": (
                absent.isoformat()
                if hasattr(absent, "isoformat")
                else (str(absent) if absent else "")
            ),
            "feeName": (
                (getattr(student, "sms_fee_type", "") or "")
                if has_payment
                else ""
            ),
            "paidAmount": (
                _fmt_amount(getattr(student, "sms_paid", 0))
                if has_payment
                else ""
            ),
        }
    return out


class SmsSendBaseView(EnvelopeMixin, APIView):
    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    @staticmethod
    def _audience_recipients(audience, unit_id):
        """Recipients for a school audience + class.

        guardians → active students of the class (each guardian's own number).
        teachers → active teachers. all → guardians + teachers. A "students"
        audience used to text the student's own phone; the school has no
        student panel, guardians carry it, so the audience no longer exists.
        """
        from staff.models import Teacher
        from students.models import Student

        audience = (audience or "all").strip().lower()
        recipients = []
        if audience in ("guardians", "guardian", "all"):
            qs = Student.objects.filter(status="active")
            if unit_id:
                qs = qs.filter(unit__public_id=unit_id)
            for student in qs.select_related("guardian"):
                guardian = getattr(student, "guardian", None)
                recipients.append({
                    "recipientId": str(student.pk),
                    "recipientType": "guardian",
                    "recipientName": student.name,
                    "phone": guardian.phone if guardian else "",
                    "variables": {"studentName": student.name},
                })
        if audience in ("teachers", "teacher", "all"):
            for teacher in Teacher.objects.filter(status="active").order_by("name"):
                if not (teacher.phone or "").strip():
                    continue
                recipients.append({
                    "recipientId": teacher.public_id or str(teacher.pk),
                    "recipientType": "teacher",
                    "recipientName": teacher.name,
                    "phone": teacher.phone or "",
                    "variables": {"teacherName": teacher.name, "studentName": teacher.name},
                })
        return recipients

    def _handle(self, request):
        from core.school import alias_params

        payload = request.data if isinstance(request.data, dict) else dict(request.data)
        recipients = payload.get("recipients") or []
        # School shorthand: {templateId, audience, classId} expands to one
        # recipient per guardian/student of the class.
        if not recipients and (payload.get("audience") or payload.get("classId")):
            recipients = self._audience_recipients(
                str(payload.get("audience") or "all"),
                alias_params(payload).get("unitId") or "",
            )
        template = None
        template_id = str(payload.get("templateId") or "")
        if template_id:
            template = SmsTemplate.objects.filter(public_id=template_id).first()
            if not template:
                return Response(
                    {"success": False, "message": "SMS template not found", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
        base_body = str(payload.get("body") or "") if not template else template.body
        base_variables = payload.get("variables") or {}
        exam = None
        if payload.get("examId"):
            exam = resolve_exam(payload["examId"])
            if not exam:
                return Response(
                    {"success": False, "message": "Exam not found", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
        # Resolve every recipient before writing anything: the phone decides
        # whether a message goes out, and the count of messages that will
        # actually go out decides whether the balance can cover the send.
        # Per-student data variables (roll, className, dueAmount, absentDate,
        # feeName, paidAmount) resolve from records — never hand-typed per
        # recipient. One query per source, not per recipient.
        recipient_ids = [
            str((r or {}).get("recipientId") or "") for r in (recipients or [])
        ]
        students = _load_students_for_sms(recipient_ids)
        data_vars = _student_data_vars(recipient_ids, students=students)
        prepared = []
        failed = []
        for recipient in recipients or []:
            recipient_id = str(recipient.get("recipientId") or "")
            recipient_type = str(recipient.get("recipientType") or "guardian")
            pk = _student_pk(recipient_id)
            student = students.get(pk) if pk is not None else None
            student_name = (
                str(recipient.get("recipientName") or "").strip()
                or (student.name if student else "")
                or (recipient_id or "Unknown")
            )
            phone = str(recipient.get("phone") or "")
            if not phone and student:
                phone, _source = guardian_phone(student, recipient_type)
            if not phone:
                failed.append(
                    {"recipientId": recipient_id, "message": f"{student_name} has no phone number"}
                )
                continue
            variables = {
                **base_variables,
                # Record-backed data first: roll, className, dueAmount,
                # absentDate, feeName, paidAmount come from the database.
                **data_vars.get(recipient_id, {}),
                # A result message is about one student's own marks, so the marks
                # travel with the recipient rather than with the send. Without
                # this every guardian would be told the same grade, which for a
                # result is not a near-miss but a different message to everyone.
                **(recipient.get("variables") or {}),
                "studentName": student_name,
            }
            prepared.append(
                {
                    "recipientId": recipient_id,
                    "recipientType": recipient_type,
                    "recipientName": student_name,
                    "phone": phone,
                    "message": render_body(base_body, variables),
                }
            )

        # Hard credit check + write share one transaction with a row lock on
        # the balance. Two concurrent sends can no longer both pass the quota
        # check and overshoot; a send that needs more messages than remain is
        # refused whole before any message row is written. No row at all means
        # no quota was set up (the school seed creates one), so an unseeded
        # install stays usable instead of locking itself out.
        sent_at = timezone.now()
        template_name = template.name if template else "Custom"
        template_type = template.type if template else "general"
        with transaction.atomic():
            balance = SmsBalance.objects.select_for_update().order_by("pk").first()
            if balance is not None:
                remaining = max(0, balance.total - balance.used)
                if remaining < len(prepared):
                    return Response(
                        {
                            "success": False,
                            "message": (
                                f"Not enough SMS balance: this send needs {len(prepared)} "
                                f"message(s) but only {remaining} credit(s) remain."
                            ),
                            "errors": {},
                        },
                        status=HTTP_400_BAD_REQUEST,
                    )
            messages = [
                SmsMessage(
                    template=template,
                    template_name=template_name,
                    template_type=template_type,
                    recipient_type=item["recipientType"],
                    recipient_id=item["recipientId"],
                    recipient_name=item["recipientName"],
                    phone=item["phone"],
                    message=item["message"],
                    exam=exam,
                    status=SmsMessage.Status.SENT,
                    sent_at=sent_at,
                )
                for item in prepared
            ]
            if messages:
                SmsMessage.objects.bulk_create(messages)
            if messages and balance is not None:
                balance.used = balance.used + len(messages)
                balance.save(update_fields=["used", "updated_at"])

        created = [
            {
                "id": f"sms_{sms.pk}",
                "templateId": template_id or "",
                "templateName": template_name,
                "templateType": template_type,
                "recipientType": item["recipientType"],
                "recipientId": item["recipientId"],
                "recipientName": item["recipientName"],
                "phone": item["phone"],
                "message": item["message"],
                "status": "sent",
                "sentAt": as_datetime_iso(sms.sent_at or sent_at),
            }
            for item, sms in zip(prepared, messages)
        ]
        total = balance.total if balance else 0
        used = balance.used if balance else 0
        return ok(
            {
                "created": created,
                "failed": failed,
                "sent": len(created),
                "balance": {"total": total, "used": used, "remaining": max(0, total - used)},
            },
            message="SMS sent",
        )


class SmsBulkView(SmsSendBaseView):
    def post(self, request):
        return self._handle(request)