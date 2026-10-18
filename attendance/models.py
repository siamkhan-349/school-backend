from django.db import models

from core.models import PublicIdModel, TimeStampedModel


class StudentAttendance(TimeStampedModel, PublicIdModel):
    object_prefix = "att"
    class Status(models.TextChoices):
        PRESENT = "present", "Present"
        ABSENT = "absent", "Absent"
        LATE = "late", "Late"
        LEAVE = "leave", "Leave"
        HOLIDAY = "holiday", "Holiday"

    student = models.ForeignKey(
        "students.Student",
        on_delete=models.CASCADE,
        related_name="attendances",
        db_index=True,
    )
    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.CASCADE,
        related_name="attendances",
        db_index=True,
    )
    section = models.ForeignKey(
        "academics.Section",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="attendances",
    )
    date = models.DateField(db_index=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PRESENT
    )
    entry_time = models.TimeField(null=True, blank=True)
    exit_time = models.TimeField(null=True, blank=True)

    class Meta:
        ordering = ("date",)
        constraints = [
            # One row per student per day: the morning card tap and the
            # evening roster save share the row; `section` is a snapshot of
            # the student's section at write time.
            models.UniqueConstraint(
                fields=("student", "unit", "date"),
                name="unique_student_attendance",
            )
        ]
        indexes = [
            models.Index(
                fields=("unit", "section", "date"),
                name="idx_student_attendance_sheet",
            ),
        ]

    def __str__(self):
        return f"{self.student.name} — {self.date}: {self.status}"


class StaffAttendance(TimeStampedModel):
    class StaffType(models.TextChoices):
        TEACHER = "teacher", "Teacher"
        STAFF = "staff", "Staff"

    class Status(models.TextChoices):
        PRESENT = "present", "Present"
        ABSENT = "absent", "Absent"
        LATE = "late", "Late"
        LEAVE = "leave", "Leave"
        HOLIDAY = "holiday", "Holiday"

    staff_id = models.CharField(max_length=64, db_index=True)
    staff_type = models.CharField(
        max_length=20, choices=StaffType.choices, default=StaffType.TEACHER
    )
    teacher = models.ForeignKey(
        "staff.Teacher",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendances",
    )
    employee = models.ForeignKey(
        "staff.Employee",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendances",
    )
    date = models.DateField(db_index=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PRESENT
    )
    entry_time = models.TimeField(null=True, blank=True)
    exit_time = models.TimeField(null=True, blank=True)

    class Meta:
        ordering = ("date",)
        constraints = [
            models.UniqueConstraint(
                fields=("staff_id", "staff_type", "date"),
                name="unique_staff_attendance",
            )
        ]

    def __str__(self):
        return f"{self.staff_id} — {self.date}: {self.status}"