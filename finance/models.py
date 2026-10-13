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
    (e.g. "ভর্তি ফি", "মাসিক বেতন") with its own amount and repeat
    cycle. ``cycle_days`` 0 = one-time (admission), >0 = repeats every
    N days (30 ~= monthly, 365 ~= yearly). department null = common.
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
    name = models.CharField(max_length=255, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cycle_days = models.PositiveIntegerField(default=0, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ("unit", "name")

    def __str__(self):
        scope = self.department.label if self.department else "common"
        return f"{self.unit.label} {scope} {self.name}: {self.amount}"

    @property
    def is_recurring(self):
        return (self.cycle_days or 0) > 0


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