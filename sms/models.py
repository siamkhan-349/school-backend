from django.db import models

from core.models import PublicIdModel, TimeStampedModel


class SmsBalance(TimeStampedModel):
    total = models.PositiveIntegerField(default=0)
    used = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"SMS balance {self.used}/{self.total}"


class SmsTemplate(TimeStampedModel, PublicIdModel):
    object_prefix = "tpl"
    class Type(models.TextChoices):
        ATTENDANCE = "attendance", "Attendance"
        PAYMENT = "payment", "Payment"
        RECEIPT = "receipt", "Receipt"
        RESULT = "result", "Result"
        OTHERS = "others", "Others"

    name = models.CharField(max_length=255, unique=True)
    type = models.CharField(
        max_length=20, choices=Type.choices, default=Type.OTHERS, db_index=True
    )
    body = models.TextField()
    variables = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class SmsMessage(TimeStampedModel):
    class Status(models.TextChoices):
        SENT = "sent", "Sent"
        PENDING = "pending", "Pending"
        FAILED = "failed", "Failed"

    template = models.ForeignKey(
        SmsTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="messages",
    )
    # The exam this message is a result of, when it is one.
    #
    # Kept as a nullable FK to `exams.Exam` rather than folded into
    # `recipient_id`: without it there is no way to tell a result message from
    # any other message to the same student, so a student who sat four exams
    # looks the same as one who sat four attendance reminders. It is also the
    # only thing that makes "has this student already been told about this
    # exam?" answerable, which is what stops a re-scanned sheet from texting a
    # guardian twice and charging the institute twice.
    exam = models.ForeignKey(
        "exams.Exam",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sms_messages",
    )
    template_name = models.CharField(max_length=255, blank=True)
    template_type = models.CharField(max_length=20, blank=True)
    recipient_type = models.CharField(max_length=32, blank=True)
    recipient_id = models.CharField(max_length=64, blank=True)
    recipient_name = models.CharField(max_length=255, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    message = models.TextField()
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(
                fields=("recipient_type", "recipient_id"),
                name="idx_sms_recipient",
            ),
            models.Index(fields=("phone",), name="idx_sms_phone"),
            models.Index(fields=("status", "sent_at"), name="idx_sms_status_sent"),
            # Serves the "already told about this exam?" lookup, which is always
            # narrowed by the exam and then filtered on the student.
            models.Index(fields=("exam", "recipient_id"), name="idx_sms_exam_recipient"),
        ]

    def __str__(self):
        return f"SMS to {self.recipient_name or self.phone} ({self.status})"