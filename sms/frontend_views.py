"""Frontend-facing SMS API (bare routes, envelope-wrapped)."""

from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.status import HTTP_400_BAD_REQUEST
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from core.api import EnvelopeMixin, as_datetime_iso, ok

from .models import SmsBalance, SmsMessage, SmsTemplate
from .phone import guardian_phone
from .render import derive_variables, render_body
from .result_sms import blocks_send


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
        template = SmsTemplate.objects.create(
            name=str(payload.get("name") or "Untitled Template"),
            type=str(payload.get("type") or "others"),
            body=body,
            variables=derive_variables(body),
        )
        return ok(SmsTemplateFrontSerializer(template).data, message="SMS template created", status=201)

    def update(self, request, *args, **kwargs):
        template = self.get_object()
        payload = request.data
        if "name" in payload:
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
        return obj.exam.exam_name if obj.exam else ""

    def get_sentAt(self, obj):
        return as_datetime_iso(obj.sent_at)

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # School keys beside the coaching ones for the Vue frontend.
        data["audience"] = data.get("recipientType") or ""
        data["count"] = 1
        return data


class SmsMessageView(EnvelopeMixin, APIView):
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
                | Q(exam__exam_name__icontains=search)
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


class SmsSendBaseView(EnvelopeMixin, APIView):
    @staticmethod
    def _audience_recipients(audience, unit_id):
        """Guardian/student recipients for a school audience + class."""
        from academics.models import Unit
        from students.models import Student

        audience = (audience or "all").strip().lower()
        qs = Student.objects.filter(status="active")
        if unit_id:
            qs = qs.filter(unit__public_id=unit_id)
        recipients = []
        for student in qs.select_related("guardian"):
            guardian = getattr(student, "guardian", None)
            if audience in ("teachers", "teacher"):
                continue
            if audience in ("students", "student"):
                recipients.append({
                    "recipientId": str(student.pk),
                    "recipientType": "student",
                    "phone": student.phone or "",
                    "variables": {"studentName": student.name},
                })
            else:
                recipients.append({
                    "recipientId": str(student.pk),
                    "recipientType": "guardian",
                    "phone": (guardian.phone if guardian else "") or student.phone or "",
                    "variables": {"studentName": student.name},
                })
        return recipients

    def _handle(self, request):
        from academics.models import Unit
        from core.school import alias_params
        from students.models import Student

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
            # A message that names an exam is a result message, so it is held to
            # the same rule the automatic mode is: whatever this institute has
            # chosen about results going out is checked here, at the API, not
            # only on the page. A rule the page enforces and the API does not is
            # a rule nobody has to keep.
            blocked = blocks_send(exam)
            if blocked:
                return Response(
                    {"success": False, "message": blocked, "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
        created = []
        failed = []
        for index, recipient in enumerate(recipients or []):
            recipient_id = str(recipient.get("recipientId") or "")
            recipient_type = str(recipient.get("recipientType") or "guardian")
            student = Student.find(recipient_id)
            student_name = student.name if student else (recipient_id or "Unknown")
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
                # A result message is about one student's own marks, so the marks
                # travel with the recipient rather than with the send. Without
                # this every guardian would be told the same grade, which for a
                # result is not a near-miss but a different message to everyone.
                **(recipient.get("variables") or {}),
                "studentName": student_name,
            }
            message = render_body(base_body, variables)

            sms = SmsMessage.objects.create(
                template=template,
                template_name=template.name if template else "Custom",
                template_type=template.type if template else "general",
                recipient_type=recipient_type,
                recipient_id=recipient_id,
                recipient_name=student_name,
                phone=phone,
                message=message,
                exam=exam,
                status=SmsMessage.Status.SENT,
            )
            sms.sent_at = timezone.now()
            sms.save(update_fields=["sent_at"])
            created.append(
                {
                    "id": f"sms_{sms.pk}",
                    "templateId": template_id or "",
                    "templateName": template.name if template else "Custom",
                    "templateType": template.type if template else "general",
                    "recipientType": recipient_type,
                    "recipientId": recipient_id,
                    "recipientName": student_name,
                    "phone": phone,
                    "message": message,
                    "status": "sent",
                    "sentAt": as_datetime_iso(sms.sent_at),
                }
            )
        if created:
            balance = SmsBalance.objects.first()
            if balance:
                balance.used = balance.used + len(created)
                balance.save()
        balance = SmsBalance.objects.first()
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


class SmsSendView(SmsSendBaseView):
    def post(self, request):
        return self._handle(request)


class SmsBulkView(SmsSendBaseView):
    def post(self, request):
        return self._handle(request)