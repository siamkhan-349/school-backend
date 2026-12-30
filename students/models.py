import datetime
from decimal import Decimal

from django.db import models

from core.models import StatusModel, TimeStampedModel, PublicIdModel


def student_pks(values):
    """The numeric ids inside a mixed list.

    A request names students by number now, but a stale link or a hand-written
    body still arrives carrying something else, and comparing a foreign key
    against a non-number raises rather than simply matching nothing. Filtering
    the list down first keeps a bad token a miss instead of a 500.
    """
    pks = []
    for value in values:
        text = str(value or "").strip()
        if text.isdigit():
            pks.append(int(text))
    return pks


class Student(TimeStampedModel, StatusModel):
    class Gender(models.TextChoices):
        MALE = "male", "Male"
        FEMALE = "female", "Female"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"
        COMPLETED = "completed", "Completed"
        # Stored as "left", read as "Dropout" everywhere it is shown: the word is
        # about leaving for good, not about a chair.
        LEFT = "left", "Dropout"

    class BloodGroup(models.TextChoices):
        A_POSITIVE = "A+", "A+"
        A_NEGATIVE = "A-", "A-"
        B_POSITIVE = "B+", "B+"
        B_NEGATIVE = "B-", "B-"
        AB_POSITIVE = "AB+", "AB+"
        AB_NEGATIVE = "AB-", "AB-"
        O_POSITIVE = "O+", "O+"
        O_NEGATIVE = "O-", "O-"

    name = models.CharField(max_length=255, db_index=True)
    # Physical ID-card number (RFID / USB reader attendance). Blank until a
    # card is issued; duplicates are rejected in the serializer, not here,
    # so any number of card-less students can coexist.
    card_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    # When the current card was issued. Fresh cards stay in "processing"
    # for the super-admin's cooldown minutes before taps are accepted,
    # so a double-read during issue can never mark attendance by accident.
    card_assigned_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # Optional photo: relative path under media/photos/students/
    # (e.g. "photos/students/rahim-uddin_20260101-101530_a1b2c3d4.jpg").
    # Empty = no photo. Set only through the photo upload endpoint —
    # the file is renamed on save, then this path is stored.
    photo = models.CharField(max_length=512, blank=True, default="")
    gender = models.CharField(
        max_length=10, choices=Gender.choices, default=Gender.MALE
    )
    # Personal profile (DOB, blood group, nationality, shared present/permanent
    # address, father/mother/guardian details and the primary phone slot). Kept
    # in JSONB like Teacher.profile so a school can carry the fields it needs
    # without a schema change; writes are whitelisted and validated in
    # StudentDetailFrontSerializer.validate_profile.
    profile = models.JSONField(default=dict, blank=True)
    # Rarely queried paperwork: previous institute, academic records and
    # document paths (transfer certificate, transcripts, ...). Same JSONB
    # contract as Teacher.extra; see StudentDetailFrontSerializer.validate_extra.
    extra = models.JSONField(default=dict, blank=True)
    # Contact for a student is the guardian's: a school has no student panel,
    # so Guardian.phone (the selected primary contact) is the number SMS and
    # calls use.
    # Student ID/Roll: alphanumeric text ("10", "U-1", "A-12"), blank = none.
    roll = models.CharField(max_length=32, null=True, blank=True)
    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.CASCADE,
        related_name="students",
        db_index=True,
    )
    section = models.ForeignKey(
        "academics.Section",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="students",
        db_index=True,
    )
    department = models.ForeignKey(
        "academics.Department",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="students",
        db_index=True,
    )
    admission_date = models.DateField(null=True, blank=True)
    subjects = models.ManyToManyField(
        "academics.Subject", through="StudentSubject", related_name="students"
    )
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    due_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        ordering = ("unit", "section", "roll")
        constraints = [
            models.UniqueConstraint(
                fields=("unit", "section", "roll"),
                name="unique_student_roll",
            )
        ]
        indexes = [
            models.Index(fields=("unit", "section"), name="idx_student_class_section"),
        ]

    def __str__(self):
        return f"Student #{self.pk} — {self.name}"

    # ---- read-only compatibility shims for the moved JSON fields ---------
    # Old code (tools, seeds, reports) still reads these attributes; the data
    # now lives in `profile` / `extra`, so the getters keep working without
    # columns. New writes go through the serializer's profile/extra bags.

    def _profile_value(self, *path):
        node = self.profile if isinstance(self.profile, dict) else {}
        for key in path:
            if not isinstance(node, dict):
                return ""
            node = node.get(key)
        return node if node is not None else ""

    @property
    def date_of_birth(self):
        text = str(self._profile_value("dateOfBirth") or "").strip()
        if not text:
            return None
        try:
            return datetime.date.fromisoformat(text[:10])
        except ValueError:
            return None

    @property
    def blood_group(self):
        return str(self._profile_value("bloodGroup") or "")

    @property
    def address(self):
        return str(self._profile_value("presentAddress") or "")

    @property
    def institute_name(self):
        node = self.extra if isinstance(self.extra, dict) else {}
        prev = node.get("previousInstitute")
        if not isinstance(prev, dict):
            return ""
        return str(prev.get("name") or "")

    @classmethod
    def find(cls, value, unit_id=None):
        """The student an incoming id names, or None for anything that names none.

        Ids are numbers now, but a stale link or a hand-typed body still arrives
        carrying `stu_xxxx` or a word, and asking the database for a foreign key
        that is not a number raises instead of simply finding nothing. Checking
        first turns a bad token into an ordinary miss. Passing `unit_id` also
        pins the match to one class, for the places that grade on its behalf.
        """
        text = str(value or "").strip()
        if not text.isdigit():
            return None
        queryset = cls.objects.filter(pk=int(text))
        if unit_id is not None:
            queryset = queryset.filter(unit_id=unit_id)
        return queryset.first()

    def recalculate_fees(self):
        from django.db.models import Sum

        from finance.models import Payment

        # School semantics: the total is set at admission and kept as stored.
        # What is paid accumulates from every live receipt (paid + partial),
        # mirroring the frontend ledger: due = total - paid.
        receipts = Payment.objects.filter(
            student=self, status__in=[Payment.Status.PAID, Payment.Status.PARTIAL]
        )
        # A new-structure/custom promotion starts a fresh balance: the old
        # receipts belong to the previous class and must not be counted
        # against the new total when the next receipt is saved. The latest
        # reset is the baseline even if a later promotion carried its balance
        # forward.
        reset = (
            self.promotions.filter(fee_handling__in=["new_structure", "custom"])
            .order_by("-promotion_date", "-id")
            .first()
        )
        if reset is not None and reset.promotion_date is not None:
            receipts = receipts.filter(payment_date__gte=reset.promotion_date)
        paid = receipts.aggregate(s=Sum("paid"))["s"] or 0
        self.paid_amount = Decimal(str(paid))
        total = (
            self.total_amount
            if isinstance(self.total_amount, Decimal)
            else Decimal(str(self.total_amount or 0))
        )
        self.total_amount = total
        self.due_amount = round(total - self.paid_amount, 2)
        self.save(update_fields=["paid_amount", "due_amount"])


class StudentSubject(TimeStampedModel):
    student = models.ForeignKey(
        Student, on_delete=models.CASCADE, related_name="studentsubjects"
    )
    subject = models.ForeignKey(
        "academics.Subject",
        on_delete=models.CASCADE,
        related_name="studentsubjects",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("student", "subject"), name="unique_student_subject"
            )
        ]

    def __str__(self):
        return f"{self.student.name} — {self.subject.label}"


class Guardian(TimeStampedModel):
    """Searchable contact row for the student's guardian.

    Only the name (display/search) and the selected primary phone (SMS,
    parent login) stay as columns. Relationship, address and any alternate
    number live in ``Student.profile["guardian"]``.
    """

    student = models.OneToOneField(
        Student, on_delete=models.CASCADE, related_name="guardian"
    )
    name = models.CharField(max_length=255, blank=True)
    phone = models.CharField(max_length=20, blank=True)

    def __str__(self):
        return f"{self.name} ({self.student.name})"

    @property
    def phone2(self):
        """Compatibility read for the alternate number now kept in JSON."""
        student = getattr(self, "student", None)
        profile = getattr(student, "profile", None) if student is not None else None
        if isinstance(profile, dict):
            guardian = profile.get("guardian")
            if isinstance(guardian, dict):
                return str(guardian.get("altPhone") or "")
        return ""


class StudentFee(TimeStampedModel):
    """Per-name charge snapshot taken at admission + cycle dues.

    Replaces the old per-head snapshot: each row is a fee NAME (free text,
    e.g. "Monthly Fee") with the amount agreed at the time. ``fee_type``
    is kept as the lookup key (old installs store slugs like "admission";
    new rows store the name itself). Recurring fees accrue extra rows with
    ``due_for`` set per cycle (Oct, Nov, ...) and ``source="cycle"``;
    one-time admission rows leave ``due_for`` empty.
    """

    class Source(models.TextChoices):
        ADMISSION = "admission", "Admission"
        CYCLE = "cycle", "Cycle"
        MANUAL = "manual", "Manual"
        LATE_FEE = "late_fee", "Late Fee"

    student = models.ForeignKey(
        Student, on_delete=models.CASCADE, related_name="fee_breakdown"
    )
    fee_type = models.CharField(max_length=255, db_index=True)
    fee_name = models.CharField(max_length=255, blank=True, default="")
    fee_item = models.ForeignKey(
        "finance.FeeItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_index=True,
    )
    # Set only for an ad-hoc ExtraFee assignment, never for catalog rows.
    extra_fee = models.ForeignKey(
        "finance.ExtraFee",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="student_fees",
        db_index=True,
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    due_for = models.DateField(null=True, blank=True, db_index=True)
    source = models.CharField(
        max_length=20, default=Source.ADMISSION, db_index=True
    )
    # Waivers never delete or rewrite the original charge: paid receipts keep
    # matching the row while ``waived_amount`` permanently removes the unpaid
    # portion from the payable total. Reason / actor / time are the audit trail.
    waived_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal("0.00")
    )
    waiver_reason = models.CharField(max_length=255, blank=True, default="")
    waived_at = models.DateTimeField(null=True, blank=True)
    waived_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        indexes = [
            models.Index(fields=("student", "due_for"), name="idx_studentfee_duefor"),
        ]

    @property
    def display_name(self):
        return self.fee_name or self.fee_type

    @property
    def net_amount(self):
        amount = self.amount if isinstance(self.amount, Decimal) else Decimal(str(self.amount or 0))
        waived = (
            self.waived_amount
            if isinstance(self.waived_amount, Decimal)
            else Decimal(str(self.waived_amount or 0))
        )
        return max(Decimal("0.00"), amount - waived)

    def __str__(self):
        return f"{self.student.name} — {self.display_name}: {self.amount}"


class StudentPromotion(TimeStampedModel, PublicIdModel):
    """One student's class promotion record — immutable audit trail."""

    object_prefix = "spm"

    student = models.ForeignKey(
        Student, on_delete=models.CASCADE, related_name="promotions", db_index=True
    )
    from_unit = models.ForeignKey(
        "academics.Unit", on_delete=models.PROTECT, related_name="promotions_from"
    )
    to_unit = models.ForeignKey(
        "academics.Unit", on_delete=models.PROTECT, related_name="promotions_to"
    )
    from_section = models.ForeignKey(
        "academics.Section",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promotions_from",
    )
    to_section = models.ForeignKey(
        "academics.Section",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promotions_to",
    )
    from_department = models.ForeignKey(
        "academics.Department",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promotions_from",
    )
    to_department = models.ForeignKey(
        "academics.Department",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promotions_to",
    )
    from_roll = models.CharField(max_length=32, null=True, blank=True)
    to_roll = models.CharField(max_length=32, null=True, blank=True)
    promotion_date = models.DateField(db_index=True)
    fee_handling = models.CharField(
        max_length=20,
        choices=[
            ("new_structure", "New class fee structure"),
            ("carry_forward", "Carry forward balance"),
            ("custom", "Custom amount"),
        ],
        default="new_structure",
    )
    custom_total_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    promoted_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        ordering = ("-promotion_date", "-pk")
        indexes = [
            models.Index(fields=("student", "promotion_date"), name="idx_promo_student_date"),
            models.Index(fields=("from_unit", "to_unit"), name="idx_promo_units"),
        ]

    def __str__(self):
        return f"{self.student.name}: {self.from_unit} → {self.to_unit} ({self.promotion_date})"


class StudentEnrollment(TimeStampedModel, PublicIdModel):
    """One student's class membership in one academic session.

    The ``Student`` row always holds the student's *current* class, which is
    what admission, fees and attendance use day to day. This row is the
    historical snapshot: promoting a student closes the old session's row and
    opens the target session's row, so "who was in Class 7 in 2024?" can still
    be answered after the student has moved to Class 8.

    Classes are global (``Unit`` is not duplicated per session); only the
    membership is per session. A student has at most one enrollment per
    session.
    """

    object_prefix = "enr"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        LEFT = "left", "Left"

    student = models.ForeignKey(
        Student, on_delete=models.CASCADE, related_name="enrollments", db_index=True
    )
    session = models.ForeignKey(
        "academics.AcademicSession",
        on_delete=models.PROTECT,
        related_name="enrollments",
        db_index=True,
    )
    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.PROTECT,
        related_name="enrollments",
        db_index=True,
    )
    section = models.ForeignKey(
        "academics.Section",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="enrollments",
        db_index=True,
    )
    department = models.ForeignKey(
        "academics.Department",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="enrollments",
        db_index=True,
    )
    roll = models.CharField(max_length=32, null=True, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True
    )
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ("-session__start_date", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("student", "session"),
                name="unique_student_enrollment_session",
            )
        ]
        indexes = [
            models.Index(fields=("session", "unit"), name="idx_enrollment_session_unit"),
            models.Index(fields=("student", "status"), name="idx_enrollment_student_status"),
        ]

    def __str__(self):
        return f"{self.student.name} — {self.session.label} — {self.unit.label}"