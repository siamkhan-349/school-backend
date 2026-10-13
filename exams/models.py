from django.db import models

from core.models import PublicIdModel, TimeStampedModel

from .omr_blocks import template_option_labels


class Exam(TimeStampedModel):
    class Type(models.TextChoices):
        MCQ = "mcq", "MCQ"
        WRITTEN = "written", "Written"
        COMBINED = "combined", "Combined"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        PUBLISHED = "published", "Published"
        COMPLETED = "completed", "Completed"

    class PassRule(models.TextChoices):
        COMBINED = "combined", "Combined"
        SEPARATE = "separate", "Separate"

    exam_name = models.CharField(max_length=255)
    exam_date = models.DateField(db_index=True)

    # Who sat it. An exam belongs to one class, and to a batch when the class was
    # split into batches. A null batch means the whole class sat it together.
    unit = models.ForeignKey(
        "academics.Unit",
        on_delete=models.CASCADE,
        related_name="omr_exams",
        null=True,
        blank=True,
        db_index=True,
    )
    batch = models.ForeignKey(
        "academics.Batch",
        on_delete=models.CASCADE,
        related_name="omr_exams",
        null=True,
        blank=True,
    )

    # The template this exam was printed from. The reference lives here, not in
    # paper_config, so the link is a real foreign key: it can be filtered on,
    # and a deleted template says so instead of leaving a dangling id in a blob.
    # Everything else an exam reports about its paper - which subjects, how many
    # questions, what each is worth, what the pass marks are - lives on the
    # template and on its subjects, and is read back through the properties
    # below. Only what belongs to this sitting stays on the exam.
    template = models.ForeignKey(
        "exams.ExamTemplate",
        on_delete=models.SET_NULL,
        related_name="exams",
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    published_at = models.DateTimeField(null=True, blank=True)
    # The answers for this particular sitting, keyed by set. A template cannot
    # hold these: two exams printed from the same template have different keys.
    answer_keys = models.JSONField(default=dict, blank=True)
    # How many copies of the paper this exam prints. Not read off the template:
    # a template's omr_set is the layout it offers, while this is what was
    # actually sat and graded, and the two are allowed to differ.
    total_sets = models.PositiveIntegerField(default=1)
    # What each half of the paper was worth when this exam was sat, copied off
    # the template at the time. These two are a snapshot, unlike the rest of the
    # paper: a result's total should not move because the template it was
    # printed from was edited afterwards.
    total_mcq_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    total_written_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)

    class Meta:
        # An exam is an exam whether the marks came off a scanned sheet or were
        # typed in, so the table is named for the thing rather than for the way
        # it is usually marked.
        db_table = "exams"
        ordering = ("-exam_date",)
        indexes = [
            models.Index(
                fields=("unit", "batch", "exam_date"),
                name="idx_omr_exam_class_batch_date",
            ),
            models.Index(
                fields=("template",),
                name="idx_omr_exam_template",
            ),
        ]

    def __str__(self):
        return f"{self.exam_name} ({self.unit.label if self.unit else 'No unit'})"

    @property
    def template_subjects(self):
        """The template's subject rows, or none when the template is gone."""
        if self.template_id is None:
            return []
        return list(self.template.subjects.all())

    @property
    def subject_labels(self):
        return [s.subject for s in self.template_subjects]

    @property
    def subject(self):
        """Every subject on the paper, as one label."""
        return ", ".join(self.subject_labels)

    @property
    def subject_name(self):
        return self.subject

    @property
    def total_questions(self):
        return sum(s.total_questions for s in self.template_subjects)

    @property
    def per_mcq_marks(self):
        subjects = self.template_subjects
        return subjects[0].per_mcq_marks if subjects else 0

    @property
    def per_mcq_negative_marks(self):
        subjects = self.template_subjects
        return subjects[0].negative_mark if subjects else 0

    def capture_paper_totals(self):
        """Copy the template's mark totals onto the exam.

        Everything else about the paper is read off the template each time it is
        asked for, but these two are a snapshot. Called when the exam is
        created, and by hand when a paper is reprinted.
        """
        subjects = self.template_subjects
        self.total_mcq_marks = sum(
            s.per_mcq_marks * s.total_questions for s in subjects
        )
        self.total_written_marks = sum(s.written_full_marks for s in subjects)
        return self

    @property
    def total_marks(self):
        return self.total_mcq_marks + self.total_written_marks

    @property
    def mcq_pass_marks(self):
        return sum(s.pass_marks for s in self.template_subjects)

    @property
    def written_pass_marks(self):
        return sum(s.written_pass_marks for s in self.template_subjects)

    @property
    def pass_marks(self):
        return self.mcq_pass_marks + self.written_pass_marks

    @property
    def pass_rule(self):
        """How the paper decides a pass, taken from the template's subjects.

        A subject whose MCQ and written halves have their own bars is judged
        `separate`; a subject with a single bar across both halves is `combined`.
        The paper is only judged as one pooled number when every subject says
        `combined` - if even one subject is judged `separate`, its own bars have
        to hold, so the paper is judged `separate`. Mixing the two therefore
        lands on the stricter reading rather than quietly dropping a bar.
        """
        subjects = self.template_subjects
        if not subjects:
            return self.PassRule.SEPARATE
        if {s.pass_mode for s in subjects} == {"combined"}:
            return self.PassRule.COMBINED
        return self.PassRule.SEPARATE

    @property
    def type(self):
        """Whether the paper is MCQ, written, or both, read off what it was worth.

        Derived from the mark totals rather than stored, so a paper can never
        claim to be one thing and be graded as another. A written-only paper used
        to report `combined` just because it carried written marks, which the API
        then labelled "MCQ & Written" for a paper with no MCQ on it at all.
        """
        has_mcq = self.total_mcq_marks > 0
        has_written = self.total_written_marks > 0
        if has_mcq and has_written:
            return self.Type.COMBINED
        if has_written:
            return self.Type.WRITTEN
        return self.Type.MCQ

    @property
    def subjects(self):
        """The template's subjects as the API reports them."""
        return [
            {
                "subject": s.subject,
                "totalQuestions": float(s.total_questions),
                "startingNumber": s.starting_number,
                "subBlockStarts": list(s.sub_block_starts or []),
                "perMcqMarks": float(s.per_mcq_marks),
                "passMarks": float(s.pass_marks),
                "negativeMark": float(s.negative_mark),
                "passMode": s.pass_mode,
                "writtenFullMarks": float(s.written_full_marks),
                "writtenPassMarks": float(s.written_pass_marks),
                "multiple": bool(self.template.multiple) if self.template_id else False,
                "optionsPerRow": (
                    self.template.options_per_row if self.template_id else 0
                ),
                "optionLabels": (
                    template_option_labels(self.template) if self.template_id else []
                ),
            }
            for s in self.template_subjects
        ]

    @property
    def paper_config(self):
        """The sheet geometry, assembled live from the template.

        Same shape the API and the frontend already expect, minus `template`:
        the template is a foreign key now, reported on its own as `templateId`
        rather than buried inside this blob.
        """
        if not self.template_id:
            return {}
        template = self.template
        return {
            "subjects": self.subjects,
            "totalQuestions": self.total_questions,
            "perMcqMarks": float(self.per_mcq_marks or 0),
            "perMcqNegativeMarks": float(self.per_mcq_negative_marks or 0),
            "totalSets": self.total_sets,
            # How many questions fit in one printed block. Subjects with more get
            # split across blocks, so this decides the whole sheet layout.
            "rows": template.rows,
            "optionsPerRow": template.options_per_row,
            "optionLabels": template_option_labels(template),
            "multiple": bool(template.multiple),
        }


class ResultEntry(TimeStampedModel):
    result = models.ForeignKey(
        Exam, on_delete=models.CASCADE, related_name="entries", db_index=True
    )
    student = models.ForeignKey(
        "students.Student",
        on_delete=models.CASCADE,
        related_name="result_entries",
        db_index=True,
    )
    student_name = models.CharField(max_length=255, blank=True)
    mcq_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    written_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    marks_obtained = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    remarks = models.TextField(blank=True)
    subject_marks = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("student_name",)
        constraints = [
            models.UniqueConstraint(
                fields=("result", "student"), name="unique_result_entry"
            )
        ]

    def __str__(self):
        return f"{self.student_name} — {self.result.exam_name}"


class OmrMark(TimeStampedModel):
    """One sheet of scanned paper: either graded into marks, or kept as refused.

    A row with no ``refused_reason`` is a graded mark and every mark number on
    it is real. A row with one is a scan the backend refused to grade, and it is
    kept whole rather than dropped: the scanner is a separate program and a sheet
    that vanished from the system is far worse to chase than a row that says what
    was wrong with it, and keeping the submitted sheet means it can be corrected
    and sent again without the image having to be scanned a second time.

    A refused sheet can name an exam that no longer exists and a roll that is not
    a number, so ``exam`` and ``student`` are left empty for it and the exam
    number and the raw roll are kept beside them. The mark columns stay at their
    defaults, which is why every mark reading has to leave the refused rows out.
    """

    class Reason(models.IntegerChoices):
        # The code is what is stored and compared; the wording is the readable
        # form of the same code, so a row is never left holding prose alone.
        #
        # Every reason here is something about the sheet, about who was sitting
        # it, or about the exam it was sent for, and every one of them leaves a
        # row rather than a gap. An exam number that names no exam and an answer
        # key that was never filled in are both faults in the paper, and the
        # sheet is still kept: SOMETHING_WRONG is the honest word for them, and
        # it becomes a real mark on its own once the exam is put back or the key
        # is saved. Nothing is turned away at the door any more. "Wrong template"
        # used to be a seventh, merged into WRONG_SUBJECT, which is the same
        # complaint in a different place.
        #
        # The numbers run 0 to 4. Zero is not an accident: it is the reason for a
        # sheet the backend could not do anything useful with, so a scanner that
        # sends something this code has no better word for still leaves a row
        # behind rather than a gap. Every sheet that arrives is filed, and
        # anything more specific than "something is wrong" is one of 1 to 4.
        # 0036 renumbered the stored rows when the two reasons that came out of the
        # middle were withdrawn, and nothing reads these numbers but the code
        # itself and the frontend checks on particular reasons.
        #
        # SET_NOT_FOUND is a different complaint from a missing answer key, and
        # keeping the two apart is the whole point of having both. A set the exam
        # does not have is a real fault on a sheet that came back from a working
        # scanner: the exam sat three sets and was configured with two, or a
        # student shaded a set that was never printed. The sheet is whole and
        # readable either way, so it gets a place of its own to be looked at,
        # and a person can put it right by fixing the exam or by reading the
        # sheet. A missing answer key gets no such place on purpose:
        # /scanning/status leaves an exam whose keys are not all filled in off
        # the list, so a scanner is never handed a paper it cannot grade, and
        # that case is a fault in the exam rather than something to sort sheet
        # by sheet.
        SOMETHING_WRONG = 0, "Something is wrong with this sheet or this exam"
        NO_SET = 1, "Set not filled up"
        NO_STUDENT = 2, "Student not found in this exam's class and batch"
        WRONG_SUBJECT = 3, (
            "Wrong subject: a block has answers for a subject this student does not take"
        )
        SET_NOT_FOUND = 4, "Set not found: this sheet names a set this exam does not have"

    exam = models.ForeignKey(
        Exam,
        on_delete=models.CASCADE,
        related_name="marks",
        db_index=True,
        null=True,
        blank=True,
    )
    student = models.ForeignKey(
        "students.Student",
        on_delete=models.CASCADE,
        related_name="omr_marks",
        db_index=True,
        null=True,
        blank=True,
    )
    roll = models.PositiveIntegerField(null=True, blank=True)
    student_name = models.CharField(max_length=255, blank=True)
    question_set = models.CharField(max_length=16)
    # The scanner's source file for this sheet, so a scanned mark can be traced
    # back to the image/JSON it came from.
    answer_name = models.CharField(max_length=255, blank=True)
    # The filled sheet: {answer_name, exam_id, roll, set, answer_block}, where
    # answer_block holds one entry per printed block. See exams/omr_blocks.py.
    answers = models.JSONField(default=dict, blank=True)
    evaluated_by_omr = models.BooleanField(default=False)
    correct_count = models.PositiveIntegerField(default=0)
    wrong_count = models.PositiveIntegerField(default=0)
    skipped_count = models.PositiveIntegerField(default=0)
    marks_obtained = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    total_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    grade = models.CharField(max_length=8, blank=True)
    subject_marks = models.JSONField(default=dict, blank=True)
    # Per-question snapshot: what the student ticked, the key, and why it was
    # right or wrong. Kept so a later answer-key edit cannot rewrite history.
    question_details = models.JSONField(default=dict, blank=True)
    # Why a refused scan was refused, as a code from ``Reason``. Empty means the
    # sheet was graded, and only a graded row is ever read as a mark.
    refused_reason = models.PositiveSmallIntegerField(
        choices=Reason.choices, null=True, blank=True
    )
    # The exam number the scanner named, kept beside the relation because a
    # refused scan can name an exam that no longer exists, and that sheet must
    # still be storable so it is not lost. Never read back through the relation.
    scanned_exam_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    # The roll exactly as it was scanned, beside the number above because a roll
    # that is not a number is one of the things a refused scan can turn out to
    # be, and it is the value the person fixing the sheet needs to read.
    scanned_roll = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ("roll",)
        constraints = [
            models.UniqueConstraint(
                fields=("exam", "student", "question_set"),
                name="unique_omr_mark",
            )
        ]
        indexes = [
            models.Index(fields=("exam", "question_set"), name="idx_omr_mark_set"),
            models.Index(
                fields=("scanned_exam_id", "scanned_roll"), name="idx_omr_refused"
            ),
        ]

    def __str__(self):
        if self.refused_reason:
            return f"roll {self.scanned_roll or self.roll or '?'} — {self.get_refused_reason_display()}"
        exam_name = self.exam.exam_name if self.exam else "no exam"
        return f"{self.student_name} — {exam_name}"


class OmrRefusedAction(TimeStampedModel):
    """One person fixing one refused sheet, kept after the sheet is graded.

    Clearing a refusal and grading the sheet is the one thing on this page that
    puts real marks on a student's record, so it is the one thing that has to be
    answerable later: which sheet, which student it was decided to be, who
    decided, and what it said before. The mark itself only keeps its current
    state, so without this row a corrected sheet and the sheet it replaced are
    indistinguishable once both are graded.

    The mark link is cleared rather than cascading when a mark is deleted, so the
    trail outlives the thing it describes. Everything needed to read the entry
    afterwards is copied onto the row for that reason.
    """

    refused = models.ForeignKey(
        OmrMark,
        on_delete=models.SET_NULL,
        related_name="refused_actions",
        null=True,
        blank=True,
    )
    exam = models.ForeignKey(
        Exam,
        on_delete=models.SET_NULL,
        related_name="refused_actions",
        null=True,
        blank=True,
    )
    student = models.ForeignKey(
        "students.Student",
        on_delete=models.SET_NULL,
        related_name="omr_refused_actions",
        null=True,
        blank=True,
    )
    # Copied off the mark so the entry still reads after the mark is gone.
    scanned_roll = models.CharField(max_length=64, blank=True)
    answer_name = models.CharField(max_length=255, blank=True)
    question_set = models.CharField(max_length=16, blank=True)
    reason_before = models.PositiveSmallIntegerField(
        choices=OmrMark.Reason.choices, null=True, blank=True
    )
    # Left empty when the sheet came out graded, which is the usual case.
    reason_after = models.PositiveSmallIntegerField(
        choices=OmrMark.Reason.choices, null=True, blank=True
    )
    # Subjects added to the student's record to make the sheet gradeable. This
    # is the only part of the action that edits a student, so it is named
    # separately from the grading itself rather than buried in a note.
    subjects_added = models.JSONField(default=list, blank=True)
    # Subjects the sheet had answers for, which were left out of the mark
    # because this class does not offer them. Kept beside the ones that were
    # added, because "graded" and "graded from what was actually read" are
    # different claims, and only this column tells them apart.
    subjects_dropped = models.JSONField(default=list, blank=True)
    # The student's record, and the mark's numbers, as they stood beforehand, so
    # a mistaken action can be read back and undone without a database restore.
    previous_marks = models.JSONField(default=dict, blank=True)
    note = models.CharField(max_length=255, blank=True)
    actor = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        related_name="omr_refused_actions",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=("exam", "-created_at"), name="idx_omr_action_exam"),
        ]

    def __str__(self):
        return f"roll {self.scanned_roll or '?'} → {self.student or 'no student'}"


class ExamTemplate(TimeStampedModel):
    class Mode(models.TextChoices):
        # These are the values the API has always written. The old SET_A..SET_D
        # choices were leftovers and never matched stored data.
        MCQ = "mcq", "Only MCQ"
        MCQ_CQ = "mcq-cq", "MCQ + CQ"
        CQ = "cq", "Only CQ"

    name = models.CharField(max_length=255)
    omr_set = models.CharField(max_length=16, db_index=True)
    mode = models.CharField(max_length=20, choices=Mode.choices, default=Mode.MCQ)
    rows = models.PositiveIntegerField(default=25)
    options_per_row = models.PositiveIntegerField(default=4)
    option_labels = models.JSONField(default=list, blank=True)
    multiple = models.BooleanField(default=False)
    # How the scanner should read a sheet printed from this template: page
    # geometry, bubble detection thresholds and the printed block origins. It
    # describes one physical layout, so it belongs to the template rather than
    # to any single exam drawn from it. The scanner code is not part of this
    # project, so the blob is stored as given instead of being split into
    # columns that would then have to be kept in step with it.
    scanner_info = models.JSONField(default=dict, blank=True)

    class Meta:
        # A template is a paper layout, not a scanning artefact, so it is named
        # for the thing it is rather than for the OMR module it started in.
        db_table = "exam_templates"
        ordering = ("name",)

    def __str__(self):
        return f"{self.name} ({self.omr_set})"


class ExamTemplateSubject(TimeStampedModel):
    class PassMode(models.TextChoices):
        COMBINED = "combined", "Combined"
        SEPARATE = "separate", "Separate"

    template = models.ForeignKey(
        ExamTemplate, on_delete=models.CASCADE, related_name="subjects"
    )
    subject = models.CharField(max_length=255)
    total_questions = models.PositiveIntegerField(default=0)
    # The question number the subject's first block starts at. Zero means the
    # admin left it alone, and the block simply carries on from the block above
    # it, so a sheet numbered straight through needs no numbers typed at all.
    starting_number = models.PositiveIntegerField(default=0)
    # Starting number of each extra block a subject spills into when it holds
    # more questions than the template's `rows`. The first block always uses
    # `starting_number`, so this list starts at the second block. A zero entry
    # means "carry on from the previous block", a number means the printed sheet
    # really does start there.
    sub_block_starts = models.JSONField(default=list, blank=True)
    per_mcq_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    pass_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    negative_mark = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    # Whether this subject's MCQ and written halves clear their own bars or
    # share one bar across both. Only meaningful for an MCQ+CQ paper; a
    # MCQ-only or CQ-only template always saves `combined`, because there is
    # nothing to split.
    pass_mode = models.CharField(
        max_length=20, choices=PassMode.choices, default=PassMode.SEPARATE
    )
    written_full_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    written_pass_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)

    class Meta:
        db_table = "exam_template_subjects"
        # Creation order is the order the admin saved the subjects in, so the
        # sheet, the key and the grading all read the same block serial. Without
        # this the database returns the rows in whatever order it likes and a
        # subject jumps blocks between pages.
        ordering = ("id",)
        constraints = [
            models.UniqueConstraint(
                fields=("template", "subject"), name="unique_template_subject"
            )
        ]

    def __str__(self):
        return f"{self.template.name} — {self.subject}"


class SchoolExam(TimeStampedModel):
    """Simple school exam: name + date + class/section + totals + status.

    Separate from the coaching ``Exam`` (template/OMR machinery) so the school
    frontend gets exactly the shape it reads: no templates, no MCQ splits.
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
    batch = models.ForeignKey(
        "academics.Batch",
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
        ordering = ("-exam_date", "-pk")

    def __str__(self):
        return f"{self.name} — {self.exam_date}"


class SchoolResultEntry(TimeStampedModel):
    exam = models.ForeignKey(
        SchoolExam, on_delete=models.CASCADE, related_name="entries", db_index=True
    )
    student = models.ForeignKey(
        "students.Student",
        on_delete=models.CASCADE,
        related_name="school_result_entries",
        db_index=True,
    )
    student_name = models.CharField(max_length=255, blank=True)
    marks_obtained = models.DecimalField(max_digits=8, decimal_places=2, default=0)

    class Meta:
        ordering = ("student_name",)
        constraints = [
            models.UniqueConstraint(
                fields=("exam", "student"), name="unique_school_result_entry"
            )
        ]

    def __str__(self):
        return f"{self.student_name} — {self.exam.name}"