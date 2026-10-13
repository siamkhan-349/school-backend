"""Texting a result to a guardian, and the policy that says when one may go.

Everything that has an opinion about *whether* a result may leave the building
lives here, rather than in the send view or the OMR view, because the two callers
have to agree. A student texted by hand on the SMS page and a student texted
because their sheet was scanned are both results, and a rule that applied to only
one of them would be a rule somebody could route around.

The policy is one setting, `SystemConfig.result_sms_mode`:

``after_publish``
    The default. A result reaches a guardian only once somebody has published
    it, which is the same act that freezes the marks on the results page.

``per_student``
    The result is texted as soon as that student's marks are on record, and no
    publish step is required. Faster, and the reason it is not the default: a
    number that has not been read by anybody cannot be recalled from a
    guardian's phone.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.utils import timezone

from core.models import SystemConfig

from .models import SmsBalance, SmsMessage, SmsTemplate
from .phone import guardian_phone
from .render import render_body


def policy():
    """The configured mode, tolerating the config row never having been written."""

    config = SystemConfig.objects.filter(pk=1).first()
    if not config:
        return SystemConfig.ResultSmsMode.AFTER_PUBLISH, ""
    return config.result_sms_mode, config.result_sms_template_id


def blocks_send(exam):
    """Why this exam's result may not be texted yet, or ``None`` if it may.

    The test is ``published_at`` and not the exam's ``status``, which is the
    important subtlety here. One column carries two lifecycles: the results page
    reads ``status == "published"`` as "a moderator approved this", and the OMR
    page maps its own "Ongoing" onto the same word. An exam whose scan is merely
    open therefore already says "published" while its marks are still being
    entered, and it would carry marks nobody has approved.

    ``published_at`` is written in exactly one place — the approve action — so it
    is the only value on the row that means somebody signed off on this.
    """

    if exam is None:
        return None
    mode, _ = policy()
    if mode != SystemConfig.ResultSmsMode.AFTER_PUBLISH:
        return None
    if exam.published_at:
        return None
    return (
        f'“{exam.exam_name}” has not been published, so its result may not be sent to a '
        "guardian yet. Publish it on the results page first, or have a super admin switch "
        "result SMS to per-student."
    )


def already_told(exam, student_id):
    """Whether this student's result for this exam has already gone out.

    Checked rather than enforced by a unique constraint on purpose: a re-scan or
    a second sync is a thing an operator does on purpose, and it should report
    "already sent" and carry on rather than blow up the whole run halfway
    through with a database error.
    """

    if not exam or not student_id:
        return False
    return SmsMessage.objects.filter(
        exam=exam, recipient_id=str(student_id)
    ).exists()


def format_mark(value):
    """A mark as a message reads it: ``47`` not ``47.0``, ``4.5`` kept.

    Done in decimal rather than by going through a float, because the float
    round trip puts the ``.0`` straight back on a whole number and a guardian is
    told ``47.0/30.0``.
    """

    try:
        number = Decimal(str(value if value is not None else 0))
    except (ArithmeticError, TypeError, ValueError):
        return "0"
    if not number.is_finite():
        return "0"
    text = format(number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def to_number(value, default=0):
    """A mark as a float, with anything unreadable counting as nothing."""

    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def short_subject(name, max_length=10):
    """Initials rather than a cut, so "Higher M." still says which subject it is."""

    clean = str(name or "").strip()
    if len(clean) <= max_length:
        return clean
    words = clean.split()
    if len(words) > 1:
        initials = " ".join(f"{word[0]}." for word in words[1:])
        short = f"{words[0]} {initials}"
        if len(short) <= max_length:
            return short
    return clean[: max_length - 1].rstrip(".,;:!?").rstrip() + "…"


def _subject_lines(exam, entry):
    """The subjects of the paper as message lines, from the marks actually saved.

    A single-subject paper keeps no per-subject marks, because the entry's own
    marks are that subject's marks, so one line is built from the paper. A paper
    naming several subjects but with nothing entered yet has no honest line to
    draw — the marks exist but not which subject they belong to — so the total
    stands alone rather than a made-up split.
    """

    saved = entry.subject_marks or {}
    if saved:
        lines = []
        for name in saved:
            blob = saved[name] or {}
            lines.append(
                {
                    "subject": name,
                    "short": short_subject(name),
                    "marks": blob.get("marksObtained", 0),
                    "full": blob.get("fullMarks", 0),
                    "grade": blob.get("grade") or "",
                    "passing": _line_passes(blob),
                }
            )
        return lines
    paper_subject = (exam.subject or "").strip()
    if not paper_subject or "," in paper_subject:
        return []
    return [
        {
            "subject": paper_subject,
            "short": short_subject(paper_subject),
            "marks": entry.marks_obtained,
            "full": exam.total_marks,
            "grade": "",
            "passing": True,
        }
    ]


def _line_passes(blob):
    """Whether one saved subject mark is a pass.

    The saved blob carries both an ``isPassing`` flag and the letter that was
    graded, and either one saying no is enough. Reading only the flag is what
    let a subject graded "F" be reported to a guardian as passed.
    """

    if blob.get("isPassing") is False:
        return False
    return str(blob.get("grade") or "").strip().upper() != "F"


def _verdict(exam, entry, total_full):
    """``(grade, passing, percentage)`` for one entry, the way the page grades it.

    The pass rule that splits the paper into halves is applied only on a paper
    that really has two of them. `ResultEntry.mcq_marks` is the whole mark on an
    MCQ-only paper and is left at zero by an older save, so judging the MCQ bar
    on its own there fails students who passed and fails a paper with no MCQ on
    it at all.
    """

    from exams.enrichment import grade_for, is_passing_split

    marks = to_number(entry.marks_obtained)
    full = to_number(total_full)
    combined = bool(exam.total_mcq_marks) and bool(exam.total_written_marks)
    passing = is_passing_split(
        marks,
        full_marks=full,
        pass_marks=to_number(exam.pass_marks),
        pass_rule="separate" if combined and exam.pass_rule == "separate" else "combined",
        mcq_marks=to_number(entry.mcq_marks),
        mcq_full_marks=to_number(exam.total_mcq_marks),
        mcq_pass_marks=to_number(exam.mcq_pass_marks),
        written_marks=to_number(entry.written_marks),
        written_full_marks=to_number(exam.total_written_marks),
        written_pass_marks=to_number(exam.written_pass_marks),
    )
    percentage = round((marks / full) * 100) if full > 0 else 0
    grade = grade_for(marks, full or 1) if passing else "F"
    return grade, passing, percentage


def _half_verdict(marks, full, bar):
    """Whether one half of a paper cleared its own bar.

    A half with no bar configured is always cleared, which is what the results
    page does — otherwise a paper nobody set a split bar for fails every student.
    """

    if to_number(full) <= 0 or to_number(bar) <= 0:
        return True
    return to_number(marks) >= to_number(bar)


def rank_map(entries):
    """Each entry's position on the paper, best first, ties sharing a place.

    Ranked here rather than per message because one send walks the whole class,
    and asking the database for the order once is cheaper than once per student.
    """

    ordered = sorted(
        (entry for entry in entries if entry is not None),
        key=lambda e: to_number(e.marks_obtained),
        reverse=True,
    )
    ranks = {}
    previous = None
    place = 0
    for index, entry in enumerate(ordered, start=1):
        marks = to_number(entry.marks_obtained)
        if previous is None or marks != previous:
            place = index
            previous = marks
        ranks[entry.pk] = place
    return ranks


def student_result_variables(exam, entry, rank=None):
    """What one student is told about one paper.

    Graded from the row itself rather than from anything the page has already
    computed, because the two callers of this module hold a `ResultEntry` and not
    the page's enriched copy of one. The wording is the page's: subject lines
    lead because a total alone cannot say where the marks went, and the total
    follows as their summary.
    """

    lines = _subject_lines(exam, entry)
    failed = [line for line in lines if not line["passing"]]
    passed = [line for line in lines if line["passing"]]

    total_full = (
        sum(Decimal(str(line["full"] or 0)) for line in lines)
        if lines
        else exam.total_marks
    )
    total = format_mark(entry.marks_obtained)
    total_full_text = format_mark(total_full)
    grade, pooled_pass, percentage_number = _verdict(exam, entry, total_full)
    # A subject that failed is the whole verdict, not a detail: the page grades
    # the paper "F" when any subject did not clear its bar, and a guardian told
    # "Pass" beside a failed subject line has been told something untrue.
    is_passing = pooled_pass and not failed
    percentage = str(int(percentage_number))

    # Composed rather than left to the template, because the parts are
    # independently optional: a paper with no full marks is graded "F" with no
    # letter, and a template writing `Grade {{grade}} ({{percentage}}%)` would
    # send that as "Grade  (0%)".
    if grade:
        grade_text = f"Grade {grade}" + (f" ({percentage}%)" if percentage else "")
    elif percentage:
        grade_text = f"({percentage}%)"
    else:
        grade_text = ""
    result_line = ", ".join(
        part for part in [f"Total {total}/{total_full_text}", grade_text] if part
    )

    subjects_text = ", ".join(
        "{short} {marks}/{full}{grade}".format(
            short=line["short"],
            marks=format_mark(line["marks"]),
            full=format_mark(line["full"]),
            grade=f"({line['grade']})" if line["grade"] else "",
        )
        for line in lines
    )

    if subjects_text:
        headline = f"{subjects_text}. Total {total}/{total_full_text}"
        if grade_text:
            headline += f", {grade_text}"
        headline += "."
    else:
        headline = f"{result_line}."

    if failed:
        note = " Failed in: " + ", ".join(line["subject"] for line in failed) + "."
    elif not is_passing:
        note = " Not passing."
    else:
        note = ""

    variables = {
        "marks": total,
        # The shipped Result template asked for `total` before `marks`, and
        # templates already in a centre's account still say `total`, so both
        # names answer the same number.
        "total": total,
        "fullMarks": total_full_text,
        "passMarks": format_mark(exam.pass_marks),
        "grade": grade,
        "percentage": percentage,
        "resultLine": result_line,
        "resultStatus": "Pass" if is_passing else "Fail",
        "rank": str(rank) if rank else "",
        "passedSubjects": ", ".join(line["subject"] for line in passed),
        "failedSubjects": ", ".join(line["subject"] for line in failed),
        "subjects": subjects_text,
        "resultHeadline": headline,
        "resultNote": note,
    }

    # The halves clear their own bars only when the paper decides a pass on
    # separate bars; on a pooled total these would read as though each half were
    # judged alone.
    if exam.pass_rule == "separate" and (exam.total_mcq_marks or exam.total_written_marks):
        variables["mcqMarks"] = format_mark(entry.mcq_marks)
        variables["mcqFullMarks"] = format_mark(exam.total_mcq_marks)
        variables["writtenMarks"] = format_mark(entry.written_marks)
        variables["writtenFullMarks"] = format_mark(exam.total_written_marks)
        variables["mcqVerdict"] = (
            "Pass"
            if _half_verdict(entry.mcq_marks, exam.total_mcq_marks, exam.mcq_pass_marks)
            else "Fail"
        )
        variables["writtenVerdict"] = (
            "Pass"
            if _half_verdict(
                entry.written_marks, exam.total_written_marks, exam.written_pass_marks
            )
            else "Fail"
        )

    return variables


def auto_template():
    """The template the per-student mode texts, or ``None`` if none is usable.

    A template that has been deleted leaves a dangling id behind, so the choice
    is resolved here and reported as absent rather than raising mid-scan.
    """

    _, template_id = policy()
    if not template_id:
        return None
    return SmsTemplate.objects.filter(public_id=template_id).first()


def auto_send(exam, student_ids=None, written_available=False):
    """Text each student's result for this exam, if the institute asked for that.

    Called from every place marks are written — the OMR sync and the results page
    — rather than from one of them, because the two halves of a combined paper
    arrive by different routes. A scanned MCQ sheet and a written script entered
    by hand are separate events, and whichever one completes the student's result
    is the one that should text it.

    ``written_available`` says whether this call carried the written half. It is
    the whole of the combined-paper rule: an OMR sync never carries written
    marks, so a combined exam is never texted from a scan, and a student with an
    MCQ score and no written marks entered yet is never told their total. Sending
    that would mean reporting the MCQ score as though it were the whole paper.

    Nothing is sent twice. A student already told about this exam is counted and
    left alone, so re-scanning a sheet or running the sync again costs the
    institute one message rather than two.
    """

    from exams.models import ResultEntry

    mode, _ = policy()
    report = {
        "mode": mode,
        "sent": 0,
        "skippedAlreadySent": 0,
        "skippedNoPhone": 0,
        "waitingForWritten": False,
        "reason": "",
        "detail": [],
    }
    if mode != SystemConfig.ResultSmsMode.PER_STUDENT:
        report["reason"] = "Result SMS is set to send after a result is published."
        return report
    template = auto_template()
    if not template:
        report["reason"] = (
            "Per-student result SMS is on but no result template has been chosen, "
            "so nothing was sent."
        )
        return report
    if exam is None:
        return report

    combined = bool(exam.total_written_marks) and bool(exam.total_mcq_marks)
    if combined and not written_available:
        # Deliberately a no-op rather than a partial send: the total on a
        # combined paper is not a fact yet.
        report["waitingForWritten"] = True
        report["reason"] = (
            "This paper has a written half, so each student is texted once their "
            "written marks are entered rather than when their MCQ sheet is scanned."
        )
        return report

    entries = list(ResultEntry.objects.filter(result=exam).select_related("student"))
    # Ranked over the whole class rather than over the rows this call is about,
    # so a message that names a place is the same place the results page shows.
    ranks = rank_map(entries)
    if student_ids is not None:
        wanted = {str(value) for value in student_ids if value}
        entries = [e for e in entries if e.student and str(e.student_id) in wanted]

    sent_rows = []
    for entry in entries:
        student = entry.student
        if not student:
            continue
        if already_told(exam, student.pk):
            report["skippedAlreadySent"] += 1
            continue
        phone, _source = guardian_phone(student)
        if not phone:
            report["skippedNoPhone"] += 1
            report["detail"].append(f"{student.name} has no phone number")
            continue
        variables = {
            **student_result_variables(exam, entry, rank=ranks.get(entry.pk)),
            "studentName": student.name,
        }
        sms = SmsMessage.objects.create(
            template=template,
            template_name=template.name,
            template_type=template.type,
            recipient_type="guardian",
            recipient_id=str(student.pk),
            recipient_name=student.name,
            phone=phone,
            message=render_body(template.body, variables),
            exam=exam,
            status=SmsMessage.Status.SENT,
        )
        sms.sent_at = timezone.now()
        sms.save(update_fields=["sent_at"])
        sent_rows.append(sms)
        report["sent"] += 1

    if sent_rows:
        balance = SmsBalance.objects.first()
        if balance:
            balance.used = balance.used + len(sent_rows)
            balance.save()
    return report
