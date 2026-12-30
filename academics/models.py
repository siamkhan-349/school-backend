from django.db import models
from django.db.models import Q
from django.db.models.functions import Coalesce

from core.models import PublicIdModel, StatusModel, TimeStampedModel


class AcademicSession(TimeStampedModel, PublicIdModel):
    """School year a class belongs to (e.g. "2026").

    A class is still defined once for every session, but a student's class
    membership is recorded per session in ``students.StudentEnrollment``.
    ``is_current`` says which year new admissions and the current roster
    belong to; old sessions keep their enrollment rows as history.
    """

    object_prefix = "ses"

    label = models.CharField(max_length=255, unique=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    is_current = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ("-is_current", "-start_date", "label")
        constraints = [
            models.UniqueConstraint(
                fields=("is_current",),
                condition=Q(is_current=True),
                name="unique_current_academic_session",
            )
        ]

    def __str__(self):
        return self.label


def current_academic_session():
    """The session new admissions should be recorded in, if one is set."""
    return AcademicSession.objects.filter(is_current=True).first()


def latest_academic_session():
    """Most recent dated session, then the newest row for undated data."""
    return (
        AcademicSession.objects.filter(start_date__isnull=False)
        .order_by("-start_date", "-pk")
        .first()
        or AcademicSession.objects.order_by("-pk").first()
    )


class Unit(TimeStampedModel):
    """A class (e.g. "Class 6") — defined once, NOT per session.

    Classes used to hang off AcademicSession, so every new year forced the
    admin to re-create Class 6..10 and every list multiplied. A class is
    stable; the session is just the year record. Students/sections/subjects
    hang off the class directly, so one "Class 6" serves every session.
    """

    label = models.CharField(max_length=255)
    public_id = models.CharField(max_length=64, unique=True, db_index=True)
    # Position on the class ladder (PG=1, Nursery=2, KG=3, Class 1=4 …).
    # Alphabetical label order put "Class 10" before "Class 2" and PG at the
    # end; the admin sets this explicitly (auto-appended on create).
    sort_order = models.PositiveIntegerField(default=0, db_index=True)
    # Whether this class splits into departments (Science / Arts / Commerce,
    # typically Class 9-10). Switched on at class creation; when on, the class
    # gets a Departments block in Academic Setup and students of the class
    # pick a department at admit time.
    has_departments = models.BooleanField(default=False, db_index=True)
    # Daily school hours for this class (e.g. 08:00–12:40) — set per class, not
    # per section. Used as the late cutoff for this class's attendance taps and
    # as the fence for its class-type routine periods; blank falls back to the
    # school-wide timings in Settings.
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    # Grace minutes after start_time before an attendance tap counts late
    # (09:00 class, 15 = late from 09:15). Blank = the school-wide grace
    # from Settings, which itself counts from this class's start time.
    late_minutes = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        # The model was ClassRoom once, and the table it lived in was renamed
        # with it rather than left behind under the old name.
        db_table = "academics_class"
        ordering = ("sort_order", "label")

    def __str__(self):
        return self.label


class Section(TimeStampedModel, PublicIdModel):
    """One section of a class (A, B, C…). School word for the group.

    Like departments, sections belong to exactly one class. Unlike
    departments they are not opt-in: every admitted student sits in one
    (default A), and a null section on a row means "the whole class".

    Labels are free text, so a class that runs shifts simply has sections
    named "1st Shift" / "2nd Shift" (Play Group, Nursery) while others use
    plain or themed names (A/B/C, Rose, Marigold…).
    """

    object_prefix = "sec"

    label = models.CharField(max_length=255)
    unit = models.ForeignKey(
        Unit, on_delete=models.CASCADE, related_name="sections", db_index=True
    )
    is_active = models.BooleanField(default=True, db_index=True)
    # Optional section-wise timing overrides. Blank = inherit the class's
    # start/end/late grace (which in turn falls back to school-wide settings).
    # Classes that run shifts (e.g. "1st Shift" / "2nd Shift") use these; a
    # class with no sections keeps using its own hours for everyone.
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    late_minutes = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ("unit", "label")
        constraints = [
            models.UniqueConstraint(
                fields=("unit", "label"), name="unique_section_per_unit"
            )
        ]

    def __str__(self):
        return self.label


class Department(TimeStampedModel, PublicIdModel):
    """A department/group inside one class (Science, Arts, Commerce).

    Like sections, departments belong to exactly one class: Class 9-Science
    and Class 10-Science are different groups. Unlike sections, they are
    opt-in per class via ``Unit.has_departments`` — most classes have none.
    """

    object_prefix = "dep"

    label = models.CharField(max_length=255)
    unit = models.ForeignKey(
        Unit, on_delete=models.CASCADE, related_name="departments", db_index=True
    )
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ("unit", "label")
        constraints = [
            models.UniqueConstraint(
                fields=("unit", "label"), name="unique_department_per_unit"
            )
        ]

    def __str__(self):
        return self.label


class Subject(TimeStampedModel, PublicIdModel):
    object_prefix = "fo_sub"

    class FeeType(models.IntegerChoices):
        SUBJECT = 1, "Subject"
        ADMISSION = 2, "Admission"
        OTHER = 3, "Other"

    category = models.CharField(max_length=64, blank=True, db_index=True)
    label = models.CharField(max_length=255)
    unit_name = models.CharField(max_length=255, blank=True)
    unit = models.ForeignKey(
        Unit,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subjects",
    )
    # Department inside the class (Science / Arts / Commerce, Class 9-10).
    # Null = common subject taught to every department of the class
    # (Bangla, English, Mathematics…); set = group-specific
    # (Physics for Science, Accounting for Commerce…).
    department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subjects",
        db_index=True,
    )
    amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    status = models.IntegerField(
        choices=FeeType.choices, default=FeeType.SUBJECT, db_index=True
    )
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ("label",)

    def __str__(self):
        return self.label


class Routine(TimeStampedModel, PublicIdModel):
    object_prefix = "rtn"
    class Day(models.TextChoices):
        SATURDAY = "Sat", "Saturday"
        SUNDAY = "Sun", "Sunday"
        MONDAY = "Mon", "Monday"
        TUESDAY = "Tue", "Tuesday"
        WEDNESDAY = "Wed", "Wednesday"
        THURSDAY = "Thu", "Thursday"
        FRIDAY = "Fri", "Friday"

    class RoutineType(models.TextChoices):
        CLASS = "class", "Class"
        EXAM = "exam", "Exam"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"

    unit = models.ForeignKey(
        Unit, on_delete=models.CASCADE, related_name="routines", db_index=True
    )
    section = models.ForeignKey(
        Section,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="routines",
        db_index=True,
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        related_name="routines",
        db_index=True,
    )
    # One sitting can cover several subjects (e.g. four 10-mark MCQ papers in a
    # single 40-minute exam slot), so the rest travel here while `subject` stays
    # the primary one for clash messages and old readers.
    extra_subjects = models.JSONField(default=list, blank=True)
    teacher = models.ForeignKey(
        "staff.Teacher",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="routines",
        db_index=True,
    )
    # One exam often has several invigilators, so the rest travel here while
    # `teacher` stays the primary one for clash messages and old readers.
    extra_teachers = models.JSONField(default=list, blank=True)
    # Free-text teacher name for timetables that run without the Teachers &
    # Staff module — informational only (no clash checks, no teacher-portal
    # ownership). The FK above wins whenever it is set.
    teacher_name = models.CharField(max_length=255, blank=True, default="")
    room = models.CharField(max_length=128, blank=True)
    # Exam routines belong to a named exam ("1st Term Exam", "Model Test 1") so
    # the timetable says which exam each sitting is part of. Class routines
    # leave this blank — their identity is the subject + section + time.
    title = models.CharField(max_length=255, blank=True, default="")
    day = models.CharField(max_length=9, choices=Day.choices)
    # Exam sittings happen on one concrete date (day is derived from it);
    # class periods repeat weekly so date stays empty for them.
    date = models.DateField(null=True, blank=True, db_index=True)
    start_time = models.TimeField()
    end_time = models.TimeField(null=True, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True
    )
    routine_type = models.CharField(
        max_length=20,
        choices=RoutineType.choices,
        default=RoutineType.CLASS,
    )

    class Meta:
        ordering = ("day", "start_time")
        constraints = [
            # One class period per (class, section, room, day, start). Sections
            # are coalesced so section-less whole-class periods are protected
            # too (SQL treats NULL sections as always distinct).
            models.UniqueConstraint(
                models.F("unit"),
                Coalesce("section_id", models.Value(0)),
                models.F("room"),
                models.F("day"),
                models.F("start_time"),
                condition=models.Q(routine_type="class"),
                name="unique_routine_class_slot",
            ),
            # Exam sittings are dated: the same weekday next week is a new
            # sitting, so the exam slot key carries the date, not the weekday.
            models.UniqueConstraint(
                models.F("unit"),
                Coalesce("section_id", models.Value(0)),
                models.F("room"),
                models.F("date"),
                models.F("start_time"),
                condition=models.Q(routine_type="exam"),
                name="unique_routine_exam_slot",
            ),
        ]

    @property
    def subject_labels(self):
        """Every subject this slot covers, primary first."""
        labels = [self.subject.label]
        for extra in self.extra_subjects or []:
            label = str(extra or "").strip()
            if label and label not in labels:
                labels.append(label)
        return labels

    @property
    def teacher_ids(self):
        """Every teacher on this slot, primary first, as public ids."""
        ids = [self.teacher.public_id] if self.teacher else []
        for extra in self.extra_teachers or []:
            pid = str(extra or "").strip()
            if pid and pid not in ids:
                ids.append(pid)
        return ids

    def __str__(self):
        return f"{', '.join(self.subject_labels)} — {self.day} {self.start_time}"