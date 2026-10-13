"""Scanning endpoints.

This is a backend-only capability: it has no screen, no navigation entry and no
forms. It exists so an external scanner can talk to the system, and it is
switched by the Scanning module on the super-admin Modules page. ``GET`` reads
the exams and their template layouts; ``POST`` takes a batch of scanned sheets
and files each one either as a graded mark or as a refused scan.
"""

from rest_framework import status as http_status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EnvelopeMixin, ok
from core.permissions import ScanningModulePermission
from exams.frontend_views import _taken_subject_labels, exam_dict_of
from exams.enrichment import evaluate_omr_mark
from exams.models import Exam, OmrMark
from exams.omr_blocks import normalise_set
from students.models import Student

# The scanner names a paper set with a letter; the exam stores it as a number.
# Both spellings are accepted so a set cannot be lost to a naming difference.
# Defined in exams.omr_blocks because the refused-sheet page reads a set the same
# way and cannot import from this module without a cycle.
SET_LETTERS = {"A": "1", "B": "2", "C": "3", "D": "4"}
SET_NUMBERS = {number: letter for letter, number in SET_LETTERS.items()}

# Every reason a sheet is refused. The code is what is stored and compared; the
# wording a person reads is carried by the same choice, so the two cannot drift.
#
# Every sheet that arrives leaves a row. Zero is what the backend says when a
# sheet is fine as paper but the exam will not have it graded, so the row is kept
# whole and becomes a mark the moment the key is saved.
REASON_SOMETHING_WRONG = OmrMark.Reason.SOMETHING_WRONG
REASON_NO_SET = OmrMark.Reason.NO_SET
REASON_NO_STUDENT = OmrMark.Reason.NO_STUDENT
REASON_WRONG_SUBJECT = OmrMark.Reason.WRONG_SUBJECT
REASON_SET_NOT_FOUND = OmrMark.Reason.SET_NOT_FOUND


def _sets_the_exam_prints(exam):
    """
    The sets this exam was actually sat and graded in, as the numbers the sheets
    carry.

    Read off the exam rather than off its answer keys on purpose. The two answer
    the same question only once every key has been filled in, and the whole point
    of asking is to catch the exam where they do not agree: an exam that sat
    three sets but was saved with two, or a sheet naming a set that was never
    printed at all. Answer keys would say "no" to a set that is perfectly real and
    merely not keyed yet, which is a different problem and a different place.
    """
    return set(range(1, (exam.total_sets or 0) + 1))

# No authentication and no authorization: these endpoints are called by a
# scanner, not by a signed-in user, and the only thing that should decide whether
# they answer is whether the Scanning module is unlocked.
SCANNING_PERMISSIONS = [AllowAny, ScanningModulePermission]


class ScanningStatusView(EnvelopeMixin, APIView):
    """GET: hand the scanner every exam it is expected to scan, plus its layout.

    The scanner needs two things per exam: which exam it is, and how that exam's
    paper is laid out so filled bubbles can be read against the right geometry.
    The exam supplies the first, its template the second.

    The exam fields are read from the exam and the template fields from that
    exam's template, because the layout describes one printed paper rather than
    any single sitting of it. An exam with no template still has to appear in the
    list: it is still a real exam, and hiding it would leave the scanner unable
    to say it does not know about it. Its template fields come back null.
    """

    authentication_classes: list = []
    permission_classes = SCANNING_PERMISSIONS

    def get(self, request):
        exams = Exam.objects.select_related("template").order_by("id")
        # Only exams the backend can actually grade are offered. The scanner
        # reads this list to decide what it is allowed to scan, so an exam whose
        # keys are only half filled in is held back whole rather than handed
        # over and then refused shet by sheet.
        scannable = [exam for exam in exams if self._is_scannable(exam)]
        return ok(
            {
                "module": "scanning",
                "available": True,
                "endpoints": ["GET /scanning/status", "POST /scanning/submit"],
                "exams": [self._exam_payload(exam) for exam in scannable],
            },
            message="Scanning service available",
        )

    @staticmethod
    def _is_scannable(exam):
        """Whether every set this exam has an answer key for.

        A sheet is only ever filed when it can be graded against a key, and a
        key that is not filled in means the sheet is turned away and lost. So an
        exam is offered to the scanner only when all of its sets are ready, and
        a missing one keeps the whole exam off the list instead of letting some
        sets through and refusing the rest: a half-listed exam is an exam the
        operator will happily scan, and every sheet they send comes back
        refused. It is worth the exam being invisible here to keep a student's
        paper out of that, and it comes back on its own once the key is saved.
        """
        total = int(exam.total_sets or 0)
        if total < 1:
            return False
        keys = exam.answer_keys or {}
        return all(keys.get(str(number)) for number in range(1, total + 1))

    @staticmethod
    def _exam_payload(exam):
        template = exam.template
        return {
            "exam_id": exam.pk,
            "exam_name": exam.exam_name,
            "template_id": template.pk if template else None,
            "template": (
                {
                    "name": template.name,
                    "multiple": template.multiple,
                    "scanner_info": template.scanner_info or {},
                }
                if template
                else None
            ),
        }


class ScanningSubmitView(EnvelopeMixin, APIView):
    """POST: take a batch of scanned sheets and file every one of them.

    Every sheet in the body is graded into ``exams_omrmark`` when it can be, and
    kept whole on ``exams_omrmark`` with a ``refused_reason`` when it cannot.
    Nothing is silently dropped and one bad sheet never stops the rest of the
    batch, because the scanner sends a whole run of sheets at once and a single
    unreadable roll would otherwise cost the operator every sheet alongside it.

    A sheet is refused for exactly one of these reasons, and there is no other
    outcome but a mark or a row:

    * ``0`` something is wrong with the sheet or the exam, and the backend
      cannot do anything useful with it yet;
    * ``1`` the ``set`` is blank, or is not one of A-D;
    * ``2`` no student in the exam's class and batch has this roll;
    * ``3`` a block carries answers for a subject the student does not take;
    * ``4`` the sheet names a set the exam does not print.

    Zero is the one that is not a fault in the sheet, and it is here rather than
    in a rejection of its own because a rejected sheet leaves no row and a
    student who sat a paper would simply have vanished. So an exam with no
    answer key for the set that was scanned, and an ``exam_id`` that names no
    exam, both land on zero: the sheet is kept whole, named, and turns into a
    real mark by itself the moment the key is saved or the exam is put back.
    ``/scanning/status`` also leaves such exams off the list, so the scanner is
    not normally offered a paper the backend cannot grade.

    Four is the opposite case and is kept apart from zero on purpose. There the
    set is the problem, not the exam's paperwork, and it is a thing a person can
    settle by looking: the exam may have sat more sets than it was saved with, or
    a student may have shaded a set that was never printed. Since a set outside
    ``1..total_sets`` can never be keyed either way, it is refused before the key
    is asked about, and a real set whose key is merely unsaved stays on zero,
    where the cure is one person saving a key for the whole batch at once.

    That last reason is read off the sheet rather than off the student's record.
    A student who does not take a subject leaves that block entirely blank, so a
    block that is not blank for a subject they do not take means the sheet does
    not belong to them. An all-blank block for a subject they do not take is
    simply a subject they sat nothing in, and the sheet is graded as it stands.
    """

    authentication_classes: list = []
    permission_classes = SCANNING_PERMISSIONS

    def post(self, request):
        batch = request.data if isinstance(request.data, list) else [request.data]
        saved, refused = [], []
        for sheet in batch:
            outcome = self._file_sheet(sheet if isinstance(sheet, dict) else {})
            (saved if outcome["saved"] else refused).append(outcome)
        # Every sheet is now either graded or kept as a row, so received always
        # equals saved plus refused and the scanner can check it without reading
        # the lists. The rejected list is still sent, always empty, because the
        # scanner is a separate program that was written against a response
        # carrying it and dropping a key it reads would break it.
        message = f"{len(saved)} saved, {len(refused)} refused"
        return ok(
            {
                "received": len(batch),
                "saved": saved,
                "refused": refused,
                "rejected": [],
                "savedCount": len(saved),
                "refusedCount": len(refused),
                "rejectedCount": 0,
            },
            message=message,
            status=http_status.HTTP_202_ACCEPTED,
        )

    def _file_sheet(self, sheet):
        """Grade one sheet, or refuse it. Always returns a small outcome dict."""
        raw_exam_id = sheet.get("exam_id", sheet.get("examId"))
        raw_roll = sheet.get("roll")
        raw_set = sheet.get("set", sheet.get("questionSet"))
        set_name = normalise_set(raw_set)
        summary = {
            "saved": False,
            "answer_name": str(sheet.get("answer_name") or ""),
            "exam_id": str(raw_exam_id or ""),
            "roll": str(raw_roll or ""),
            "set": str(raw_set or ""),
        }
        # Bound before the checks below, so a refusal raised before either is
        # looked up can still say which exam and student it did find.
        exam, student = None, None

        def refuse(reason, extra=None):
            # A refusal is filed under the exam and the student when both are
            # already known, so the same sheet sent again correctly turns the
            # row into a mark in place. A refusal raised before the student was
            # looked up still looks them up here, so a sheet that only missed a
            # key can be corrected into a mark in the same place. That sharing
            # of one slot per student and set is why a graded mark is never
            # replaced by a refusal: the sheet arriving twice leaves the real
            # mark alone, and only a row that is already a refusal is rewritten.
            known_student = student
            if known_student is None and exam:
                known_student = self._find_student(exam, raw_roll)
            outcome = {**summary, "saved": False, "remark": reason,
                       "reasonText": OmrMark.Reason(reason).label, **(extra or {})}
            slot = None
            if exam and known_student and set_name:
                slot = OmrMark.objects.filter(
                    exam=exam, student=known_student, question_set=set_name
                ).first()
            if slot and not slot.refused_reason:
                return {**outcome, "markKept": True}
            if slot:
                slot.refused_reason = reason
                slot.answers = sheet
                slot.answer_name = summary["answer_name"]
                slot.scanned_roll = str(raw_roll or "")
                slot.save(
                    update_fields=[
                        "refused_reason",
                        "answers",
                        "answer_name",
                        "scanned_roll",
                        "updated_at",
                    ]
                )
                return outcome
            OmrMark.objects.create(
                exam=exam,
                student=known_student,
                # The set as it was scanned, so the reason can be acted on even
                # when the set is what could not be read.
                question_set=(set_name or str(raw_set or "").strip())[:16],
                roll=_as_int(raw_roll),
                student_name=known_student.name if known_student else "",
                answer_name=summary["answer_name"],
                answers=sheet,
                evaluated_by_omr=False,
                refused_reason=reason,
                scanned_exam_id=_as_int(raw_exam_id),
                scanned_roll=str(raw_roll or ""),
            )
            return outcome

        exam = Exam.objects.filter(pk=raw_exam_id).first() if _as_int(raw_exam_id) else None
        if not exam:
            # The scanner named an exam that is not there: deleted, mistyped, or
            # a number from a paper the admin has since replaced. There is no
            # paper to grade against and no class to look a student up in, so
            # the row cannot name an exam or a student -- but it still has the
            # whole sheet and the number that was asked for, which is the only
            # way anyone can tell which exam was meant. Refused as zero rather
            # than turned away: a sheet that came back with no row at all is a
            # student who sat a paper and left no trace, and that is worse than
            # a row saying the number did not match anything.
            return refuse(REASON_SOMETHING_WRONG, extra={"cause": "exam_not_found"})
        printed = _sets_the_exam_prints(exam)
        if not set_name:
            # An empty set bubble is a question only when the exam printed more
            # than one set, because only then is there more than one answer it
            # could be. An exam that sat a single set has no set to name, so a
            # blank one cannot be wrong -- it is that set -- and refusing it here
            # sent a whole class of sheets that had nothing wrong with them to be
            # opened by hand, one at a time, for a decision there was no question
            # to make. It is taken instead of asked.
            #
            # This is the same thing the paper page does when a person opens one of
            # these sheets by hand, done before the sheet is turned away: the row is
            # filed under the set it is graded against either way, so leaving the
            # bubble empty changes nothing about how the sheet is read.
            if len(printed) == 1:
                set_name = str(next(iter(printed)))
            else:
                return refuse(REASON_NO_SET)
        if _as_int(set_name) not in printed:
            if len(printed) == 1:
                # The same "one answer" rule as the blank bubble above. A
                # single-set exam has no set choice to get wrong: whatever the
                # scanner read, the paper is the one set that was printed, so
                # the sheet is graded against it instead of refused. Without
                # this a whole class of sheets with nothing wrong on them but a
                # stray set bubble would pile up waiting for a decision there
                # was never a question to make.
                set_name = str(next(iter(printed)))
            else:
                # The sheet names a set this exam never printed, so there is no
                # question to answer and no key that could make one: the numbers on
                # the page are perfectly readable and simply do not belong to a paper
                # with this many sets. It is refused on its own rather than folded
                # into something vaguer because it is the one refusal a person can
                # act on immediately, and which of two things went wrong is not
                # guessable from here. Either the exam sat more sets than it was
                # saved with, in which case the fix is to say so and key them, or a
                # student shaded a set that was never printed, in which case the
                # sheet says so itself. Keeping the sheet whole is what lets that
                # call be made from the page rather than by rescanning blind.
                return refuse(
                    REASON_SET_NOT_FOUND,
                    extra={"examId": exam.pk, "set": str(set_name),
                           "printedSets": ",".join(str(n) for n in sorted(printed)),
                           "cause": "set_not_printed"},
                )
        if not (exam.answer_keys or {}).get(set_name):
            # The set is one the exam does print and its key is not saved. That
            # should not reach here: /scanning/status leaves an exam whose keys
            # are not all filled in off the list, so a scanner is never handed a
            # paper it cannot grade. What does reach here is a key removed while
            # a batch was in flight, or a batch posted by hand.
            #
            # It stays a plain "something is wrong" and gets no page of its own,
            # because there is nothing sheet by sheet to do about it: the exam is
            # the thing that needs the key, and one person saving it settles
            # every sheet at once. The row is still kept whole, and it grades
            # itself the moment the key is saved, either by scanning the same
            # sheet again or by pressing grade on the refused page. Losing it
            # would mean a student sat a paper and the system has no record of
            # it, which is the one outcome worth going out of the way to avoid.
            return refuse(
                REASON_SOMETHING_WRONG,
                extra={"examId": exam.pk, "set": str(set_name),
                       "cause": "answer_key_missing"},
            )

        student = self._find_student(exam, raw_roll)
        if not student:
            return refuse(REASON_NO_STUDENT)

        if self._has_wrong_subject(sheet, student):
            return refuse(REASON_WRONG_SUBJECT)

        exam_dict = exam_dict_of(exam)
        evaluated = evaluate_omr_mark(
            exam_dict,
            {
                "answers": sheet,
                "questionSet": set_name,
                "set": set_name,
                "roll": _as_int(raw_roll),
                "answerName": summary["answer_name"],
                "examId": exam.pk,
            },
        )
        mark, _ = OmrMark.objects.update_or_create(
            exam=exam,
            student=student,
            question_set=set_name,
            defaults={
                "roll": _as_int(raw_roll),
                "student_name": student.name,
                "answer_name": summary["answer_name"],
                "answers": sheet,
                "evaluated_by_omr": True,
                "correct_count": evaluated["correctCount"],
                "wrong_count": evaluated["wrongCount"],
                "skipped_count": evaluated["skippedCount"],
                "marks_obtained": evaluated["marksObtained"],
                "total_marks": evaluated["totalMarks"],
                "grade": evaluated["grade"],
                "subject_marks": evaluated.get("subjectMarks") or {},
                "question_details": evaluated.get("questionDetails") or {},
                # The slot this sheet shares with a refused row of the same
                # student and set, so a sheet that is now graded stops being
                # read as a refusal and starts counting as a mark.
                "refused_reason": None,
                "scanned_exam_id": exam.pk,
                "scanned_roll": str(raw_roll or ""),
            },
        )
        return {
            **summary,
            "saved": True,
            "mark_id": mark.pk,
            "student_name": student.name,
            "marksObtained": evaluated["marksObtained"],
            "grade": evaluated["grade"],
        }

    @staticmethod
    def _find_student(exam, roll):
        """The student on this exam's class and batch with this roll."""
        number = _as_int(roll)
        if number is None:
            return None
        students = Student.objects.filter(unit_id=exam.unit_id, roll=number)
        if exam.batch_id is not None:
            students = students.filter(batch_id=exam.batch_id)
        return students.first()

    @staticmethod
    def _has_wrong_subject(sheet, student):
        """Whether a block answers a subject this student does not take.

        Only a block the student actually filled is evidence. A block left blank
        for a subject they do not take is how a sheet legitimately looks, so
        blankness is never treated as a mismatch.
        """
        taken = _taken_subject_labels(student)
        if not taken:
            # Nothing on record to compare against, so nothing can contradict it.
            return False
        container = sheet.get("answer_block")
        if not isinstance(container, dict):
            return False
        for key, block in container.items():
            if not key.startswith("block_") or not isinstance(block, dict):
                continue
            subject = str(block.get("subject") or "").strip().lower()
            if not subject or subject in taken:
                continue
            cells = block.get("answer")
            if isinstance(cells, list) and any(str(cell or "").strip() for cell in cells):
                return True
        return False


def _as_int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None
