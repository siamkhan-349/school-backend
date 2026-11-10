import uuid

from django.db import models


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class PublicIdModel(models.Model):
    """Mixin that adds a stable, non-integer public id used by the frontend."""

    object_prefix = "obj"
    public_id = models.CharField(
        max_length=64, unique=True, db_index=True, null=True, blank=True
    )

    class Meta:
        abstract = True
        indexes = [models.Index(fields=["public_id"])]

    def save(self, *args, **kwargs):
        if not self.public_id:
            self.public_id = f"{self.object_prefix}_{uuid.uuid4().hex[:10]}"
        super().save(*args, **kwargs)

    def __str__(self):
        return self.public_id


class StatusModel(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True
    )

    class Meta:
        abstract = True


class SystemConfig(TimeStampedModel):
    class ResultSmsMode(models.TextChoices):
        """When a result is allowed to reach a guardian.

        The two modes answer one question the institute has to decide for
        itself: is a result that a teacher has only just entered a fact that may
        go out, or is it a number somebody has to sign off on first?
        """

        AFTER_PUBLISH = "after_publish", "After publish"
        PER_STUDENT = "per_student", "Per student"

    class StaffLateCutMode(models.TextChoices):
        """How late days add up to a hajira cut on the monthly sheet.

        ``MONTH`` counts any late days in the month in blocks of N (3 late =
        1 hajira, 6 = 2, …). ``CONSECUTIVE`` only counts a run of N late days
        in a row; a present/absent/leave day resets the run, while holidays
        are skipped so a weekend does not break a streak.
        """

        MONTH = "month", "Any days in the month"
        CONSECUTIVE = "consecutive", "Consecutive late days"

    class ExamEntryMode(models.TextChoices):
        """Who fills each exam subject's numbers (category + CQ/MCQ bars).

        ``admin`` is the classic flow: the admin types every subject while
        creating the exam. ``teacher`` lets the admin publish only the exam
        shell and each subject's assigned teacher fills their own row from the
        teacher panel. ``marks`` keeps the admin typing subjects (higher bars,
        full-marks setup) but hands only the student marks entry to each
        subject's teacher. Per-institute, super-admin only; the default keeps
        the old behaviour so existing exams are untouched.
        """

        ADMIN = "admin", "Admin"
        TEACHER = "teacher", "Teacher"
        MARKS = "marks", "Teacher (marks only)"

    platform_name = models.CharField(max_length=255)
    school_address = models.CharField(max_length=512, blank=True, default="")
    school_phone = models.CharField(max_length=64, blank=True, default="")
    # EIIN (Educational Institution Identification Number) — the board's
    # official id for the institute. Typed once on the school's own Settings
    # page; report cards and the public website footer reuse it from here so
    # nobody has to maintain copies on the website side.
    eiin_number = models.CharField("EIIN", max_length=32, blank=True, default="")
    # Daily routine the admin maintains from their own Settings page:
    # when the school day starts and ends ("HH:MM", blank = not set).
    school_start_time = models.CharField(max_length=8, blank=True, default="")
    school_end_time = models.CharField(max_length=8, blank=True, default="")
    # Card tap at/after this is "late" (legacy absolute cutoff — the class/
    # school start + late_minutes below are the live rule now; kept so
    # pre-upgrade rows stay readable and the API field keeps its shape).
    late_time = models.CharField(max_length=8, blank=True, default="")
    # Student late grace (super-admin, Attendance card): minutes after the
    # class start (else school start) before a student tap counts late — a
    # 09:00 class with 15 is late from 09:15. Minutes, not a fixed clock
    # time, so every class's own start time gets the same grace; a class may
    # override with its own Unit.late_minutes.
    late_minutes = models.PositiveIntegerField(default=0)
    # Staff late grace (super-admin, Payroll card): minutes after the school
    # start before a staff tap counts late. Kept separate from the student
    # rule — a teacher's late time does not have to match the students'.
    staff_late_minutes = models.PositiveIntegerField(default=0)
    # Per-person staff timing (super-admin, Payroll card): when on, each
    # teacher's own base_time counts for late instead of the school start —
    # some schools run shifts per teacher, just like classes. Off = the
    # school start counts for everyone (stored base times are simply unused).
    staff_own_times = models.BooleanField(default=False)
    # Staff late → hajira cut (super-admin, Payroll card): every N late days
    # cuts one day's pay on the monthly salary sheet. The count repeats in
    # N-day blocks (3 late = 1 hajira, 6 = 2, 9 = 3 …). 0 turns the cut off.
    staff_late_days_per_cut = models.PositiveIntegerField(default=3)
    # Whether those late days must be consecutive or may be any days in the
    # month. Both count in repeated N-day blocks (see StaffLateCutMode).
    staff_late_cut_mode = models.CharField(
        max_length=20,
        choices=StaffLateCutMode.choices,
        default=StaffLateCutMode.MONTH,
    )
    # Weekly holidays as weekday codes, e.g. ["Fri"]. A card tap or roster
    # save on one of these days records "holiday", not presence.
    weekly_holidays = models.JSONField(default=list, blank=True)
    # Fixed holidays: [{"from": "2026-12-16", "to": "2026-12-18", "label": "..."}].
    # "to" may be blank for a single day.
    holiday_dates = models.JSONField(default=list, blank=True)
    support_email = models.EmailField(blank=True)
    default_seat_limit = models.PositiveIntegerField(default=0)
    invite_only = models.BooleanField(default=False)
    maintenance_mode = models.BooleanField(default=False)
    # `after_publish` is the default because it is the mode that cannot be
    # regretted: a result that went out before anybody read it cannot be taken
    # back from a guardian's phone. `per_student` trades that for immediacy and
    # is an explicit choice the platform makes.
    result_sms_mode = models.CharField(
        max_length=20,
        choices=ResultSmsMode.choices,
        default=ResultSmsMode.AFTER_PUBLISH,
    )
    # Card-tap auto SMS: entry punch → "present + entry time", exit punch →
    # "exit time" to the guardian. School may send neither, either or both,
    # so each has its own super-admin toggle (default off = no surprise cost).
    entry_sms_enabled = models.BooleanField(default=False)
    exit_sms_enabled = models.BooleanField(default=False)
    # Which template `per_student` texts. Held as the template's public id
    # rather than a foreign key so `core` does not have to know about `sms` at
    # import time, and so a deleted template leaves the setting readable instead
    # of raising on every read of the config.
    result_sms_template_id = models.CharField(max_length=64, blank=True)
    # Minutes a fresh card stays in "processing" before taps are accepted.
    # Super-admin only (dynamic per institute). 0 disables the cooldown.
    card_cooldown_minutes = models.PositiveIntegerField(default=1)
    # Auto day close. Off by default: a school that wants to review its own
    # sheets can keep using the manual "Close day (absent)" button forever.
    # When on, every working day after `close_at` (school end + the grace
    # below) gets its missing students stamped absent — see
    # attendance/autoclose.py. Holidays are stamped holiday, never absent.
    auto_close_enabled = models.BooleanField(default=False)
    # Minutes after the school end time before the day closes. 0 closes at
    # the end time itself. Classes with their own end time are not touched
    # until their own window has passed.
    auto_close_minutes = models.PositiveIntegerField(default=60)
    # Staff day close — Payroll's own switch, deliberately independent of the
    # student one above: a school may auto-close students and still review
    # teachers by hand (or the reverse). When on, a staff member with no row
    # after their own end time + the grace is stamped absent on the payroll
    # month; holidays are stamped holiday. See attendance/staffclose.py.
    staff_auto_close_enabled = models.BooleanField(default=False)
    staff_auto_close_minutes = models.PositiveIntegerField(default=60)
    # Whether the coaching admin gets the Filter Options page. Some centres ask
    # the platform team to configure every filter for them and want no filter
    # page in the admin panel at all — then only the super admin can reach it.
    # On by default so existing installs keep the page they already have.
    admin_filters_enabled = models.BooleanField(default=True)
    exam_entry_mode = models.CharField(
        max_length=20,
        choices=ExamEntryMode.choices,
        default=ExamEntryMode.ADMIN,
    )
    # Exam routine entry style. Off (default) = the standard school routine:
    # one subject per sitting. On = a sitting may cover several subjects
    # (oral/mixed sittings), which the exam form then offers as chips.
    exam_combined_sitting = models.BooleanField(default=False)

    class Meta:
        verbose_name = "System Config"
        verbose_name_plural = "System Configs"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def __str__(self):
        return self.platform_name


class SmsBalance(TimeStampedModel):
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    used = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        verbose_name = "SMS Balance"
        verbose_name_plural = "SMS Balances"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @property
    def remaining(self):
        return self.total - self.used

    def __str__(self):
        return f"SMS Balance: {self.remaining}"


class Module(TimeStampedModel, StatusModel):
    class Category(models.TextChoices):
        ACADEMIC = "academic", "Academic"
        ADMIN = "admin", "Admin"
        FINANCE = "finance", "Finance"
        COMMUNICATION = "communication", "Communication"

    key = models.CharField(max_length=64, unique=True, db_index=True)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    category = models.CharField(
        max_length=32, choices=Category.choices, default=Category.ACADEMIC
    )
    base_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    discount_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    is_mandatory = models.BooleanField(default=False)
    dependencies = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class Subscription(TimeStampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"
        CANCELLED = "cancelled", "Cancelled"

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
    )
    enabled_modules = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return f"Subscription ({self.status})"


class FilterOption(TimeStampedModel, PublicIdModel):
    object_prefix = "fo"
    class Category(models.TextChoices):
        CLASS = "class", "Class"
        SECTION = "section", "Section"
        SUBJECT = "subject", "Subject"
        OTHER = "other", "Other"

    category = models.CharField(
        max_length=32,
        choices=Category.choices,
        db_index=True,
    )
    label = models.CharField(max_length=255)
    value = models.CharField(max_length=64)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ("category", "label")
        constraints = [
            models.UniqueConstraint(
                fields=("category", "value"), name="unique_filter_option"
            )
        ]

    def __str__(self):
        return f"{self.category}: {self.label}"


class PaymentMethod(TimeStampedModel):
    class Type(models.TextChoices):
        CASH = "cash", "Cash"
        BANK = "bank", "Bank"
        BKASH = "bkash", "bKash"
        NOJOKH = "nojokh", "Nagad"
        MOBILE = "mobile", "Mobile"

    label = models.CharField(max_length=255)
    type = models.CharField(max_length=20, choices=Type.choices, default=Type.CASH)
    account_holder = models.CharField(max_length=255, blank=True)
    account_number = models.CharField(max_length=64, blank=True)
    instructions = models.TextField(blank=True)
    enabled = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "label")

    def __str__(self):
        return self.label