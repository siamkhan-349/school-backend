"""Public admission applications submitted through the /apply form.

The applicant fields mirror the subset of Student fields a visitor may
supply (student profile, parents, address, guardian and previous
institute in the JSON ``profile`` / ``extra`` bags) — no roll / session /
card / fees / subjects here, the office fills those at conversion
through the regular admit form. The review workflow uses its
own status (pending → approved / rejected → admitted), separate from the
student statuses, so a rejected application never pollutes the students
table.
"""

from django.db import models

from core.models import TimeStampedModel


class AdmissionApplication(TimeStampedModel):
    """One online admission application awaiting office review."""

    class Status(models.TextChoices):
        PENDING = "pending", "New"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        ADMITTED = "admitted", "Admitted"

    class Gender(models.TextChoices):
        MALE = "male", "Male"
        FEMALE = "female", "Female"

    BLOOD_GROUPS = ("A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-")

    application_no = models.CharField(max_length=32, unique=True, db_index=True)
    name = models.CharField(max_length=255, db_index=True)
    gender = models.CharField(
        max_length=10, choices=Gender.choices, default=Gender.MALE
    )
    date_of_birth = models.DateField(null=True, blank=True)
    blood_group = models.CharField(max_length=5, blank=True, default="")
    # Relative path under media/photos/applications/ — same convention the
    # students/teachers photo fields use (core/photos.py).
    photo = models.CharField(max_length=512, blank=True, default="")
    address = models.TextField(blank=True)
    institute_name = models.CharField(max_length=255, blank=True)
    note = models.TextField(blank=True)

    # Structured intake — the same whitelisted shape as Student.profile /
    # Student.extra (students.frontend_views). The flat columns below stay
    # as legacy mirrors for search, duplicate detection and older rows.
    profile = models.JSONField(default=dict, blank=True)
    extra = models.JSONField(default=dict, blank=True)

    guardian_name = models.CharField(max_length=255, blank=True)
    guardian_phone = models.CharField(max_length=20, blank=True, db_index=True)
    guardian_phone2 = models.CharField(max_length=20, blank=True)

    # The class the applicant wants to join — a stable Unit row, NOT the
    # session, so the office can accept/reject across sessions freely.
    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.PROTECT,
        related_name="admission_applications",
    )
    department = models.ForeignKey(
        "academics.Department",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="admission_applications",
    )
    section = models.ForeignKey(
        "academics.Section",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="admission_applications",
    )

    # Review workflow.
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    review_note = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_applications",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    converted_student = models.ForeignKey(
        "students.Student",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="admission_applications",
    )

    # Audit / anti-spam meta (the ContactMessage pattern): stored with the
    # row so the office can spot bombarding from one address.
    is_duplicate = models.BooleanField(default=False)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self):
        return f"{self.application_no} — {self.name}"
