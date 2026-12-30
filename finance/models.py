import datetime

from django.db import models

from core.models import PublicIdModel, TimeStampedModel


class LedgerHead(TimeStampedModel):
    """Income / expense heads for the school fund (single-fund model).

    Money comes INTO the school or goes OUT of it — no per-person
    custodian tracking. Fee collection and salary payment post here
    automatically; anything else (donation, rent, electricity…) is a
    manual entry from the Accounts page.
    """

    class Kind(models.TextChoices):
        INCOME = "income", "Income"
        EXPENSE = "expense", "Expense"

    name = models.CharField(max_length=128, unique=True, db_index=True)
    kind = models.CharField(max_length=20, choices=Kind.choices, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ("kind", "name")

    def __str__(self):
        return f"{self.name} ({self.kind})"


class LedgerTransaction(TimeStampedModel, PublicIdModel):
    """One school-fund movement. Auto-posted from fees/salary, or manual."""

    object_prefix = "txn"

    class Kind(models.TextChoices):
        INCOME = "income", "Income"
        EXPENSE = "expense", "Expense"

    date = models.DateField(db_index=True)
    kind = models.CharField(max_length=20, choices=Kind.choices, db_index=True)
    head = models.CharField(max_length=128, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # Source of auto posts: payment / salary / manual. Auto rows are
    # locked — they reverse through their source, never by direct delete.
    ref_type = models.CharField(max_length=20, default="manual", db_index=True)
    ref_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    note = models.TextField(blank=True)

    class Meta:
        ordering = ("-date", "-id")
        indexes = [
            models.Index(fields=("kind", "date"), name="idx_txn_kind_date"),
        ]

    def __str__(self):
        return f"{self.date} {self.kind} {self.head} ({self.amount})"


class Payment(TimeStampedModel, PublicIdModel):
    object_prefix = "pay"
    class FeeType(models.TextChoices):
        ADMISSION = "admission", "Admission"
        MONTHLY = "monthly", "Monthly"
        TUITION = "tuition", "Tuition"
        EXAM = "exam", "Exam"
        TRANSPORT = "transport", "Transport"
        LAB = "lab", "Lab"
        RE_REGISTRATION = "re-registration", "Re-Registration"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        PAID = "paid", "Paid"
        PENDING = "pending", "Pending"
        PARTIAL = "partial", "Partial"
        CANCELLED = "cancelled", "Cancelled"

    student = models.ForeignKey(
        "students.Student",
        on_delete=models.CASCADE,
        related_name="payments",
        db_index=True,
    )
    fee_type = models.CharField(
        max_length=255, default="Monthly", db_index=True
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    paid = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    due = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    payment_method = models.ForeignKey(
        "core.PaymentMethod",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payments",
    )
    payment_date = models.DateField(db_index=True)
    collector_name = models.CharField(max_length=255, blank=True)
    receipt_number = models.CharField(max_length=64, unique=True)
    notes = models.TextField(blank=True)
    payment_months = models.JSONField(default=list, blank=True)
    # One receipt can cover several heads (admission 1000 + exam 350 + ...):
    # [{"feeType": "admission", "amount": 1500, "paid": 1000}, ...].
    # The receipt's own amount/paid stay the sums, fee_type the first head
    # (legacy single-head receipts keep breakdown empty and read as before).
    breakdown = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ("-payment_date",)
        indexes = [
            models.Index(fields=("student", "payment_date"), name="idx_payment_student_date"),
        ]

    def __str__(self):
        return f"{self.receipt_number} — {self.student.name} ({self.paid})"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.student.recalculate_fees()


class FeeHead(TimeStampedModel):
    """Fee heads a school collects (Tuition, Exam, Development Fee…).

    Every school has different heads, so these are managed in Academic Setup
    — not hardcoded. ``key`` (lowercase slug) is what payments and structures
    store; ``label`` is what humans read.
    """

    key = models.CharField(max_length=64, unique=True, db_index=True)
    label = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ("label",)

    def __str__(self):
        return self.label


class FeeStructure(TimeStampedModel):
    """Fee heads per class, optionally per department (Class 9-10 groups).

    One row = "Class 6 tuition is ৳500" or "Class 10-Science lab fee is ৳300".
    department null = common to every department of the class. The collect
    form reads these to prefill amounts; duplicates are prevented in the view
    (NULL department defeats a plain unique constraint on Postgres).
    """

    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.CASCADE,
        related_name="fee_structures",
        db_index=True,
    )
    department = models.ForeignKey(
        "academics.Department",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="fee_structures",
        db_index=True,
    )
    fee_type = models.CharField(max_length=255, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        ordering = ("unit", "fee_type")

    def __str__(self):
        scope = self.department.label if self.department else "common"
        return f"{self.unit.label} {scope} {self.fee_type}: {self.amount}"


class FeeItem(TimeStampedModel, PublicIdModel):
    """A named fee under one class (no global heads).

    Replaces the old Class x FeeHead matrix: each row is free text
    (e.g. "Admission Fee", "Monthly Fee") with its own amount and repeat
    cycle. ``cycle_days`` 0 = one-time (admission), >0 = repeats every
    N days (30 ~= monthly, 365 ~= yearly). department null = common to
    every department; section null = common to every section. A section
    row overrides the same fee name at class/department level for that
    section, so a school can charge 1st/2nd shift differently without
    duplicating every fee.
    """

    object_prefix = "fee"

    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.CASCADE,
        related_name="fee_items",
        db_index=True,
    )
    department = models.ForeignKey(
        "academics.Department",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="fee_items",
        db_index=True,
    )
    section = models.ForeignKey(
        "academics.Section",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="fee_items",
        db_index=True,
    )
    name = models.CharField(max_length=255, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cycle_days = models.PositiveIntegerField(default=0, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ("unit", "name")

    def __str__(self):
        parts = [self.unit.label]
        if self.department:
            parts.append(self.department.label)
        if self.section:
            parts.append(self.section.label)
        if len(parts) == 1:
            parts.append("common")
        return f"{' / '.join(parts)} {self.name}: {self.amount}"

    @property
    def is_recurring(self):
        return (self.cycle_days or 0) > 0


class ExtraFee(TimeStampedModel, PublicIdModel):
    """An ad-hoc one-time charge pushed onto current students.

    Standard fees live in FeeItem and reach students through the admission
    snapshot or the recurring cycle. An ExtraFee covers the other case: an
    exam, tour, or picnic charge that appears after admission and must be
    collected from everyone in a class, a section, or the whole school.
    Applying it writes one StudentFee row per active student in scope; the
    normal Student Fee page then collects it like any other due. ``unit``
    null means the whole school.
    """

    object_prefix = "xfee"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        APPLIED = "applied", "Applied"
        CANCELLED = "cancelled", "Cancelled"

    name = models.CharField(max_length=255, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="extra_fees",
        db_index=True,
    )
    department = models.ForeignKey(
        "academics.Department",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="extra_fees",
        db_index=True,
    )
    section = models.ForeignKey(
        "academics.Section",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="extra_fees",
        db_index=True,
    )
    due_for = models.DateField(null=True, blank=True, db_index=True)
    notes = models.TextField(blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    applied_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="extra_fees",
    )

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self):
        scope = self.unit.label if self.unit else "Whole school"
        return f"{self.name} ({scope}): {self.amount}"


class LateFeeRule(TimeStampedModel):
    """Per-late student fee rule for one scope: global, class or section.

    Scope is decided by the foreign keys: both null = global rule (edited on
    the Settings page), ``unit`` set with ``section`` null = class override,
    ``section`` set = section override (its class is stored too, for lookup).
    The nearest scope wins completely: a section or class rule never merges
    with or falls back to the rule above it. No row for a scope means that
    scope inherits (or, with no rule anywhere, no late fee is charged).

    ``effective_from`` stops retroactive charges: a late attendance row dated
    before this day never creates a charge, even if attendance is re-saved
    later. Each ``LateFeeEntry`` snapshots these values, so editing the rule
    never rewrites late days that were already recorded.
    """

    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="late_fee_rules",
        db_index=True,
    )
    section = models.ForeignKey(
        "academics.Section",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="late_fee_rules",
        db_index=True,
    )
    # Stable key for the unique constraint (NULLs do not collide in Postgres,
    # so the scope columns alone could not enforce one global rule).
    scope_key = models.CharField(max_length=64, unique=True, editable=False)
    is_enabled = models.BooleanField(default=False)
    amount_per_late = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    free_late_days = models.PositiveIntegerField(default=0)
    # 0 = no monthly cap.
    monthly_cap = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    effective_from = models.DateField(default=datetime.date.today, db_index=True)
    updated_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ("unit_id", "section_id")

    def _scope_key(self):
        if self.section_id:
            return f"section:{self.section_id}"
        if self.unit_id:
            return f"unit:{self.unit_id}"
        return "global"

    def save(self, *args, **kwargs):
        if self.section_id and not self.unit_id:
            self.unit_id = (
                type(self)
                .objects.filter(section_id=self.section_id)
                .values_list("unit_id", flat=True)
                .first()
            )
        self.scope_key = self._scope_key()
        super().save(*args, **kwargs)

    def __str__(self):
        scope = (
            f"Section #{self.section_id}"
            if self.section_id
            else f"Class #{self.unit_id}"
            if self.unit_id
            else "Global"
        )
        return f"{scope} late fee ({self.amount_per_late}/late)"


class LateFeeEntry(TimeStampedModel):
    """One late attendance day's fee snapshot.

    A student can have one entry per date. Effective/void entries are kept
    for audit; correcting attendance from late to present/leave/absent voids
    an unpaid entry (void entries are never billed). ``billed_amount`` is the
    entry's share of the consolidated monthly ``StudentFee`` row after free
    days and the monthly cap, recomputed on every monthly sync.
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        VOID = "void", "Void"

    student = models.ForeignKey(
        "students.Student",
        on_delete=models.CASCADE,
        related_name="late_fee_entries",
        db_index=True,
    )
    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.CASCADE,
        related_name="late_fee_entries",
        db_index=True,
    )
    section = models.ForeignKey(
        "academics.Section",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="late_fee_entries",
        db_index=True,
    )
    date = models.DateField(db_index=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.ACTIVE, db_index=True
    )
    # Snapshot of the winning rule at the moment this late day was recorded.
    per_late_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    free_late_days = models.PositiveIntegerField(default=0)
    monthly_cap = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    # This day's share of the month's consolidated StudentFee row.
    billed_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    fee_row = models.ForeignKey(
        "students.StudentFee",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="late_entries",
        db_index=True,
    )
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ("-date",)
        constraints = [
            models.UniqueConstraint(
                fields=("student", "date"), name="uniq_latefee_student_date"
            )
        ]
        indexes = [
            models.Index(
                fields=("student", "status", "date"),
                name="idx_latefee_stu_status_date",
            )
        ]

    def __str__(self):
        return f"{self.student_id} {self.date}: {self.status} ({self.billed_amount})"


class SalaryRecord(TimeStampedModel, PublicIdModel):
    object_prefix = "sal"
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PAID = "paid", "Paid"
        PROCESSING = "processing", "Processing"

    employee = models.ForeignKey(
        "staff.Employee",
        on_delete=models.CASCADE,
        related_name="salaries",
        db_index=True,
    )
    teacher = models.ForeignKey(
        "staff.Teacher",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="salaries",
        db_index=True,
    )
    month = models.PositiveSmallIntegerField()
    year = models.PositiveIntegerField()
    basic = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    deduction = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    bonus = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gross_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    attendance_days = models.PositiveIntegerField(default=0)
    present_days = models.PositiveIntegerField(default=0)
    absent_days = models.PositiveIntegerField(default=0)
    late_days = models.PositiveIntegerField(default=0)
    # Late → hajira cut for this sheet: how many days' pay the late rule cut
    # and the money that was part of `deduction`. Kept beside the leave data
    # so the sheet can explain the number after the admin edits it.
    late_cut_days = models.PositiveIntegerField(default=0)
    late_deduction = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    payment_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ("-year", "-month")
        constraints = [
            models.UniqueConstraint(
                fields=("employee", "month", "year"),
                name="unique_salary_per_employee_month",
            )
        ]

    def __str__(self):
        return f"{self.employee.name} — {self.month}/{self.year}"

    def save(self, *args, **kwargs):
        self.gross_salary = self.basic + self.allowance + self.bonus
        self.net_salary = self.gross_salary - self.deduction
        super().save(*args, **kwargs)