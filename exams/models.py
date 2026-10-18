from django.db import models

from core.models import TimeStampedModel


class Exam(TimeStampedModel):
    """Simple school exam: name + date + class/section + totals + status.

    Subjects live in ExamSubject rows under the exam; marks in
    ResultEntry rows. No templates, no scanning.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        PUBLISHED = "published", "Published"
        COMPLETED = "completed", "Completed"

    name = models.CharField(max_length=255)
    exam_date = models.DateField(db_index=True)
    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.CASCADE,
        related_name="school_exams",
        null=True,
        blank=True,
        db_index=True,
    )
    section = models.ForeignKey(
        "academics.Section",
        on_delete=models.CASCADE,
        related_name="school_exams",
        null=True,
        blank=True,
        db_index=True,
    )
    # Department inside the class (Science / Arts / Commerce). Null = the
    # whole class (or the class has no departments at all).
    department = models.ForeignKey(
        "academics.Department",
        on_delete=models.CASCADE,
        related_name="school_exams",
        null=True,
        blank=True,
        db_index=True,
    )
    full_marks = models.DecimalField(max_digits=8, decimal_places=2, default=100)
    pass_marks = models.DecimalField(max_digits=8, decimal_places=2, default=33)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True
    )

    class Meta:
        db_table = "exams"
        ordering = ("-exam_date", "-pk")

    def __str__(self):
        return f"{self.name} — {self.exam_date}"


class ExamSubject(TimeStampedModel):
    """One subject inside a school exam: full/pass + optional CQ/MCQ split.

    No split (cq_full + mcq_full == 0): single bar, ``pass_marks`` decides.
    Split: ``full_marks == cq_full + mcq_full`` enforced at write time.
    ``pass_rule`` picks the board question per subject: separate (CQ pass +
    MCQ pass + total pass) or combine (total pass only).
    """

    class PassRule(models.TextChoices):
        SEPARATE = "separate", "Separate"
        COMBINE = "combine", "Combine"

    exam = models.ForeignKey(
        Exam, on_delete=models.CASCADE, related_name="subjects", db_index=True
    )
    # The academics subject this row belongs to (auto-created rows always
    # carry it). Null on hand-typed rows — teacher ownership then falls back
    # to matching the name against the class's TeacherSubject mappings.
    subject = models.ForeignKey(
        "academics.Subject",
        on_delete=models.SET_NULL,
        related_name="exam_subjects",
        null=True,
        blank=True,
        db_index=True,
    )
    name = models.CharField(max_length=255, db_index=True)
    full_marks = models.DecimalField(max_digits=8, decimal_places=2, default=100)
    pass_marks = models.DecimalField(max_digits=8, decimal_places=2, default=33)
    cq_full = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    cq_pass = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    mcq_full = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    mcq_pass = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    pass_rule = models.CharField(
        max_length=20, choices=PassRule.choices, default=PassRule.SEPARATE, db_index=True
    )

    class Meta:
        ordering = ("pk",)
        constraints = [
            models.UniqueConstraint(
                fields=("exam", "name"), name="unique_exam_subject"
            )
        ]

    @property
    def has_split(self):
        return (float(self.cq_full or 0) + float(self.mcq_full or 0)) > 0

    def __str__(self):
        return f"{self.exam.name} — {self.name}"


class ResultEntry(TimeStampedModel):
    exam = models.ForeignKey(
        Exam, on_delete=models.CASCADE, related_name="entries", db_index=True
    )
    student = models.ForeignKey(
        "students.Student",
        on_delete=models.CASCADE,
        related_name="school_result_entries",
        db_index=True,
    )
    student_name = models.CharField(max_length=255, blank=True)
    # Per-subject mark. subject null = legacy whole-exam total (pre-split rows).
    subject = models.ForeignKey(
        ExamSubject, on_delete=models.CASCADE, related_name="marks",
        null=True, blank=True, db_index=True,
    )
    subject_name = models.CharField(max_length=255, blank=True, default="")
    cq_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    mcq_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    marks_obtained = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    # Absent in this subject: counts as fail, sits at the merit bottom.
    absent = models.BooleanField(default=False, db_index=True)

    class Meta:
        db_table = "exams_resultentry"
        ordering = ("student_name",)
        constraints = [
            models.UniqueConstraint(
                fields=("exam", "student", "subject"), name="unique_school_subject_mark"
            ),
        ]

    def __str__(self):
        return f"{self.student_name} — {self.exam.name}"
