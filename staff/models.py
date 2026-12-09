from django.conf import settings
from django.db import models

from core.models import PublicIdModel, StatusModel, TimeStampedModel


class Teacher(TimeStampedModel, StatusModel, PublicIdModel):
    object_prefix = "tch"
    class SalaryType(models.TextChoices):
        FIXED = "fixed", "Fixed"
        PERCENT = "percent", "Percent"

    class Kind(models.TextChoices):
        TEACHER = "teacher", "Teacher"
        STAFF = "staff", "Staff"

    name = models.CharField(max_length=255, db_index=True)
    phone = models.CharField(max_length=20, blank=True)
    # Contact email typed on the teacher form. Independent of the optional
    # login account (Teacher.user); blank = fall back to the linked user email.
    email = models.EmailField(blank=True, default="")
    designation = models.CharField(max_length=128, blank=True)
    # Physical ID-card / finger-reader ID (blank until issued).
    # The reader sends an ID either way, so fingers need no extra field.
    card_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    # Own start time (per-person staff timing): while the Payroll card's
    # per-person toggle is on, late counts from here instead of the school
    # start. Blank = school start.
    base_time = models.TimeField(null=True, blank=True)
    # Own end time (per-person staff timing): while the Payroll card's
    # per-person toggle is on, the exit window opens at this time instead of
    # the school end. Blank = school end.
    end_time = models.TimeField(null=True, blank=True)
    # Teacher or Staff — used for the list filter and the subject-assign prompt.
    kind = models.CharField(
        max_length=20, choices=Kind.choices, default=Kind.TEACHER, db_index=True
    )
    # Optional photo: relative path under media/photos/teachers/.
    # Empty = no photo. Set only through the photo upload endpoint.
    photo = models.CharField(max_length=512, blank=True, default="")
    joining_date = models.DateField(null=True, blank=True)
    basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # Payroll master: which salary-type row (Monthly/Daily/...) applies.
    # Managed from Settings like departments; null = fall back to Monthly.
    pay_type = models.ForeignKey(
        "SalaryType",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="teachers",
        db_index=True,
    )
    # Monthly extra allowance (House rent + Medical + Transport combined).
    extra_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # Absent-day rule: per-day cut = basic / working_days (default 30,
    # the old hardcoded divisor, now configurable per teacher).
    working_days = models.PositiveIntegerField(default=30)
    # Per-day salary override (0 = auto: (basic + extra) / working_days).
    # Editable from the teacher add/edit page; payroll deduction
    # uses this value.
    per_day_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # Free-form personal profile (father/mother names, DOB, NID, addresses,
    # emergency contact). Kept in JSONB so a school can carry the fields it
    # needs without a schema change; writes are whitelisted and validated in
    # TeacherDetailFrontSerializer.
    profile = models.JSONField(default=dict, blank=True)
    # Everything that is rarely queried: qualification/training/experience
    # lists, document paths and per-school custom fields. Same whitelist rule
    # as `profile`; see TeacherDetailFrontSerializer.validate_extra.
    extra = models.JSONField(default=dict, blank=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="teacher_profile",
    )

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class SalaryType(TimeStampedModel, PublicIdModel):
    """Payroll master: salary types (Monthly, Daily, Hourly, ...).

    Managed from Settings like departments — the teacher form picks one,
    and a single row stays auto-selected. Follows the PublicId pattern
    so the frontend uses stable ids.
    """

    object_prefix = "slt"

    name = models.CharField(max_length=64, unique=True, db_index=True)
    description = models.CharField(max_length=255, blank=True, default="")
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class TeacherSubject(TimeStampedModel, PublicIdModel):
    """Direct teacher-subject mapping (which teacher teaches which subject).

    Separate from Routine — subjects can be assigned without building one.
    One teacher per subject: a class-subject never has two teachers at once
    (Bangladesh school norm), so assigning a new teacher means unassigning
    the old one first.
    """

    object_prefix = "tsb"

    teacher = models.ForeignKey(
        Teacher, on_delete=models.CASCADE, related_name="subjects", db_index=True
    )
    subject = models.ForeignKey(
        "academics.Subject",
        on_delete=models.CASCADE,
        related_name="teachers",
        db_index=True,
    )

    class Meta:
        ordering = ("subject__label",)
        constraints = [
            models.UniqueConstraint(fields=["subject"], name="unique_subject_teacher")
        ]

    def __str__(self):
        return f"{self.teacher.name} — {self.subject.label}"


class Employee(TimeStampedModel, StatusModel, PublicIdModel):
    object_prefix = "emp"
    class Type(models.TextChoices):
        TEACHER = "teacher", "Teacher"
        STAFF = "staff", "Staff"

    class SalaryType(models.TextChoices):
        FIXED = "fixed", "Fixed"
        PERCENT = "percent", "Percent"

    class Role(models.TextChoices):
        ACCOUNTANT = "accountant", "Accountant"
        ADMIN = "admin", "Admin"
        STAFF = "staff", "Staff"
        OTHER = "other", "Other"

    name = models.CharField(max_length=255, db_index=True)
    phone = models.CharField(max_length=20, blank=True)
    address = models.TextField(blank=True)
    role = models.CharField(
        max_length=32, choices=Role.choices, default=Role.STAFF, blank=True
    )
    joining_date = models.DateField(null=True, blank=True)
    salary_type = models.CharField(
        max_length=20, choices=SalaryType.choices, default=SalaryType.FIXED
    )
    basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    type = models.CharField(
        max_length=20, choices=Type.choices, default=Type.STAFF, db_index=True
    )
    teacher = models.OneToOneField(
        Teacher,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="employee",
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="employee_profile",
    )

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class Leave(TimeStampedModel, PublicIdModel):
    object_prefix = "lv"
    class Type(models.TextChoices):
        LEAVE = "leave", "Leave"
        CASUAL = "casual", "Casual"
        SICK = "sick", "Sick"
        ANNUAL = "annual", "Annual"
        SPECIAL = "special", "Special"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    teacher = models.ForeignKey(
        Teacher, on_delete=models.CASCADE, related_name="leaves", db_index=True
    )
    type = models.CharField(
        max_length=20, choices=Type.choices, default=Type.LEAVE
    )
    start_date = models.DateField()
    end_date = models.DateField()
    days = models.PositiveIntegerField()
    reason = models.TextField(blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    salary_deductible = models.BooleanField(default=False)
    note = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-start_date",)

    def __str__(self):
        return f"{self.teacher.name} — {self.type} ({self.start_date})"

    def save(self, *args, **kwargs):
        if self.start_date and self.end_date:
            self.days = (self.end_date - self.start_date).days + 1
        super().save(*args, **kwargs)