from datetime import date
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Batch, Subject, Unit
from core.models import Module, Subscription
from core.permissions import ModuleGatePermission, module_for_path
from exams.frontend_views import _taken_subject_labels
from exams.models import (Exam, ExamTemplate, ExamTemplateSubject, OmrMark,
                          OmrRefusedAction)
from students.models import Student


class ScanningModuleRowTests(TestCase):
    """The module has to exist as a row, since the gate reads enabled keys."""

    def test_the_scanning_module_is_present_and_active(self):
        module = Module.objects.filter(key="scanning").first()
        self.assertIsNotNone(module)
        self.assertEqual(module.name, "Scanning")
        self.assertEqual(module.category, "scanning")
        self.assertEqual(module.status, Module.Status.ACTIVE)
        # Nothing is enabled by default, so a centre that never unlocks it never
        # reaches the endpoints.
        self.assertFalse(module.is_mandatory)
        self.assertEqual(module.dependencies, [])


class ScanningPathGateTests(TestCase):
    def test_the_scanning_paths_belong_to_the_scanning_module(self):
        self.assertEqual(module_for_path("/scanning/status"), "scanning")
        self.assertEqual(module_for_path("/scanning/submit"), "scanning")

    def test_the_prefix_cannot_be_slipped_past_by_another_module(self):
        # The prefixes are segment-aware, so a longer path is still scanning
        # rather than falling through to the generic "/" catch-all.
        self.assertEqual(module_for_path("/scanning/submit/1"), "scanning")

    def test_a_similarly_named_path_is_not_scanning(self):
        self.assertNotEqual(module_for_path("/scanners"), "scanning")

    def test_unrelated_paths_are_untouched(self):
        self.assertEqual(module_for_path("/omr/marks"), "mcq")
        self.assertEqual(module_for_path("/results"), "result")


class ModuleGateUnauthenticatedTests(TestCase):
    """Why the scanning endpoints need their own permission class.

    The shared gate lets an anonymous request through and relies on
    IsAuthenticated to stop it. Scanning has no IsAuthenticated, so reusing that
    gate would let a locked module's endpoints answer anyone.
    """

    def test_the_shared_gate_allows_an_anonymous_request(self):
        request = type("R", (), {"user": None, "path": "/scanning/status"})()
        self.assertTrue(ModuleGatePermission().has_permission(request, None))


class ScanningEndpointTests(TestCase):
    """Both endpoints answer with no login, and only while the module is on."""

    def setUp(self):
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        Module.objects.create(
            key="scanning",
            name="Scanning",
            category="scanning",
            status=Module.Status.ACTIVE,
        )
        Module.objects.create(key="core", name="Admin Core", status=Module.Status.ACTIVE)
        # An empty enabled list means "everything unlocked" across the platform,
        # so a locked module is expressed as a list that leaves it out.
        self.subscription = Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core"]
        )

    def _unlock(self):
        self.subscription.enabled_modules = ["core", "scanning"]
        self.subscription.save(update_fields=["enabled_modules", "updated_at"])

    def _lock(self):
        self.subscription.enabled_modules = ["core"]
        self.subscription.save(update_fields=["enabled_modules", "updated_at"])

    def test_get_answers_while_unlocked_without_a_token(self):
        self._unlock()
        response = self.client.get("/scanning/status")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertTrue(body["data"]["available"])
        self.assertEqual(body["data"]["module"], "scanning")

    def test_post_answers_while_unlocked_without_a_token(self):
        self._unlock()
        response = self.client.post(
            "/scanning/submit", {"sheet": "abc"}, format="json"
        )
        self.assertEqual(response.status_code, 202)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["data"]["received"], 1)
        self.assertEqual(body["data"]["savedCount"], 0)
        # The payload names no exam at all, so it cannot be graded, but it is
        # still a sheet a scanner sent and it is kept as a row under zero: the
        # contract is that nothing a scanner sends is ever thrown away.
        self.assertEqual(body["data"]["refusedCount"], 1)
        self.assertEqual(body["data"]["rejectedCount"], 0)
        # saved and refused account for every sheet received, with nothing left
        # in a third bucket the scanner would have to know about.
        self.assertEqual(
            body["data"]["savedCount"] + body["data"]["refusedCount"],
            body["data"]["received"],
        )

    def test_get_is_refused_while_locked(self):
        self._lock()
        response = self.client.get("/scanning/status")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["success"])

    def test_post_is_refused_while_locked(self):
        self._lock()
        response = self.client.post("/scanning/submit", {}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["success"])

    def test_locking_does_not_need_a_signed_in_user(self):
        # The point of the dedicated permission: an anonymous caller is refused
        # too, which the shared gate would have let through.
        self._lock()
        self.assertEqual(self.client.get("/scanning/status").status_code, 403)


class ScanningStatusKeyTests(TestCase):
    """The status list offers only exams whose every set can be graded.

    A scanned sheet is turned away, and lost, when the exam has no answer key
    for the set that was scanned. The status list is where the scanner learns
    what it may scan, so an exam with a key missing from even one of its sets is
    kept off it entirely.
    """

    def setUp(self):
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        Module.objects.create(
            key="scanning", name="Scanning", category="scanning",
            status=Module.Status.ACTIVE,
        )
        Module.objects.create(key="core", name="Admin Core", status=Module.Status.ACTIVE)
        self.subscription = Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "scanning"]
        )

    @staticmethod
    def _exam(name, total_sets, keys):
        return Exam.objects.create(
            exam_name=name,
            exam_date="2026-01-04",
            total_sets=total_sets,
            answer_keys={str(n): {"block_1": ["1"]} for n in keys},
        )

    def _names(self):
        return [e["exam_id"] for e in self.client.get("/scanning/status").json()["data"]["exams"]]

    def test_offers_an_exam_with_a_key_for_every_set(self):
        exam = self._exam("Ready", 2, [1, 2])
        self.assertIn(exam.pk, self._names())

    def test_withholds_an_exam_whose_second_set_has_no_key(self):
        # The case that started this: the exam has two sets, one of them keyed.
        # Offering it means the operator scans set 2 and every sheet is refused
        # and lost, so the whole exam stays off the list.
        exam = self._exam("Half keyed", 2, [1])
        self.assertNotIn(exam.pk, self._names())

    def test_withholds_an_exam_with_no_keys_at_all(self):
        exam = self._exam("Unkeyed", 3, [])
        self.assertNotIn(exam.pk, self._names())

    def test_a_key_for_a_set_the_exam_does_not_have_does_not_count(self):
        # Only the sets the exam actually has to be filled in; an extra key for
        # a set that was never set up is not a reason to offer the exam.
        exam = self._exam("Short", 2, [1])
        exam.answer_keys = {"1": {"b": ["1"]}, "3": {"b": ["1"]}}
        exam.save(update_fields=["answer_keys"])
        self.assertNotIn(exam.pk, self._names())

    def test_comes_back_once_the_last_key_is_saved(self):
        # Nothing has to be switched on for this: filling the key is the fix,
        # and the exam is offered again by itself.
        exam = self._exam("Filled in later", 2, [1])
        self.assertNotIn(exam.pk, self._names())
        exam.answer_keys = {"1": {"b": ["1"]}, "2": {"b": ["1"]}}
        exam.save(update_fields=["answer_keys"])
        self.assertIn(exam.pk, self._names())

    def test_a_single_set_exam_needs_only_one_key(self):
        exam = self._exam("One set", 1, [1])
        self.assertIn(exam.pk, self._names())

    def test_a_sheet_for_a_key_removed_mid_flight_is_kept_not_graded(self):
        # The backstop, for an exam that was offered and then lost a key. The
        # sheet must not be graded against a key that is not there, and it must
        # not be lost either: it lands under zero and waits for the key.
        exam = self._exam("Key pulled", 1, [1])
        self.assertIn(exam.pk, self._names())
        exam.answer_keys = {}
        exam.save(update_fields=["answer_keys"])
        response = self.client.post(
            "/scanning/submit",
            [{"exam_id": str(exam.pk), "roll": None, "set": "A",
              "answer_block": {"block_1": {"subject": "Bangla", "answer": ["1"]}}}],
            format="json",
        )
        body = response.json()["data"]
        self.assertEqual(body["savedCount"], 0)
        self.assertEqual(body["refusedCount"], 1)
        self.assertEqual(body["refused"][0]["cause"], "answer_key_missing")
        self.assertEqual(OmrMark.objects.get().refused_reason, OmrMark.Reason.SOMETHING_WRONG)


class ScanningRefusedScanTests(TestCase):
    """A refused scan is a row on the marks table that carries a reason.

    It has to be storable even when the sheet names nothing the system can look
    up, and it has to stay out of every mark reading, or it would count as a
    student who scored nothing.
    """

    def setUp(self):
        # The scanning endpoints answer anonymous callers, and anonymous callers
        # are rate limited. The limiter counts every request in the run, so the
        # sheet history is dropped first or a test that files more than ten
        # sheets is answered with 429 instead of the refusal it is about.
        cache.clear()
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        Module.objects.create(
            key="scanning", name="Scanning", category="scanning",
            status=Module.Status.ACTIVE,
        )
        Module.objects.create(key="core", name="Admin Core", status=Module.Status.ACTIVE)
        Module.objects.create(key="mcq", name="MCQ", category="mcq",
                              status=Module.Status.ACTIVE)
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE,
            enabled_modules=["core", "mcq", "scanning"],
        )
        self.user = User.objects.create_user("clerk", "pw", name="Clerk")
        self.unit = Unit.objects.create(label="Class 9")
        self.student = Student.objects.create(
            name="Asha", roll=7, unit=self.unit
        )
        # The subject the student is on, so a block for any other subject is a
        # sheet that does not belong to them.
        self.student.subjects.add(Subject.objects.create(label="Maths"))
        self.template = ExamTemplate.objects.create(name="Paper", omr_set="1", rows=10)
        ExamTemplateSubject.objects.create(
            template=self.template,
            subject="Maths",
            total_questions=10,
            starting_number=1,
            per_mcq_marks=Decimal("1"),
        )
        self.exam = Exam.objects.create(
            exam_name="Mid-term",
            exam_date=date(2026, 9, 1),
            unit=self.unit,
            template=self.template,
            answer_keys=self._key(),
        )
        self.exam.capture_paper_totals()
        self.exam.save(update_fields=["total_mcq_marks", "updated_at"])

    @staticmethod
    def _key(set_name="1"):
        return {set_name: {"block_1": {"subject": "Maths", "answer": ["A"] * 10}}}

    def _submit(self, sheet):
        response = self.client.post("/scanning/submit", sheet, format="json")
        self.assertEqual(response.status_code, 202)
        return response.json()["data"]

    def _sheet(self, **over):
        return {
            "exam_id": self.exam.pk,
            "roll": 7,
            "set": "A",
            "answer_name": "scan-1.png",
            "answer_block": {"block_1": {"subject": "Maths", "answer": ["A"] * 10}},
            **over,
        }

    def test_a_sheet_naming_an_exam_that_does_not_exist_is_kept_as_a_row(self):
        # There is no paper to grade against and no class to look a student up
        # in, so the row cannot name either. It still holds the whole sheet and
        # the number that was asked for, which is the only way anyone can tell
        # which exam was meant. A sheet that came back with no row at all would
        # be a student who sat a paper and left no trace, so this is refused as
        # zero rather than turned away.
        data = self._submit(self._sheet(exam_id=999999, roll="12A"))
        self.assertEqual(OmrMark.objects.count(), 1)
        self.assertEqual(data["refusedCount"], 1)
        self.assertEqual(data["rejectedCount"], 0)
        row = OmrMark.objects.get()
        self.assertEqual(row.refused_reason, OmrMark.Reason.SOMETHING_WRONG)
        self.assertIsNone(row.exam)
        self.assertEqual(row.answers["exam_id"], 999999)
        self.assertEqual(data["refused"][0]["cause"], "exam_not_found")
        # The number is reported back, so a person can correct the machine even
        # though the row could never hold it as an exam.
        self.assertIn("999999", data["refused"][0]["exam_id"])

    def test_the_sheet_itself_is_still_reported_back_to_the_scanner(self):
        # The outcome says which roll and answer name the sheet carried, so a
        # person can match it up by hand if the machine cannot be corrected
        # straight away.
        data = self._submit(self._sheet(exam_id=999999, roll="12A"))
        refused = data["refused"][0]
        self.assertEqual(refused["roll"], "12A")
        self.assertEqual(refused["exam_id"], "999999")
        self.assertEqual(refused["answer_name"], "scan-1.png")

    def test_a_missing_set_is_refused_with_its_own_reason(self):
        # Two sets printed, so a blank bubble really is a question with two answers
        # and no way to tell which was meant. A single-set exam is the other case
        # entirely, and the test below it is that one.
        self.exam.total_sets = 2
        self.exam.save(update_fields=["total_sets"])
        self._submit(self._sheet(set=""))
        self.assertEqual(OmrMark.objects.get().refused_reason, OmrMark.Reason.NO_SET)

    def test_a_missing_set_on_a_one_set_exam_is_that_set(self):
        # The exam printed one set, so there was no choice on the paper to get
        # wrong and nothing for a person to decide. The sheet is graded against the
        # set the exam printed rather than refused, because refusing it filled the
        # refused list with sheets that had nothing wrong with them.
        self.assertEqual(self.exam.total_sets, 1)
        data = self._submit(self._sheet(set=""))
        self.assertEqual(data["savedCount"], 1)
        mark = OmrMark.objects.get()
        self.assertIsNone(mark.refused_reason)
        # Filed under the set it was graded against, not under an empty one.
        self.assertEqual(mark.question_set, "1")

    def test_a_missing_set_still_refuses_on_a_two_set_exam(self):
        # The rule above is about there being one answer, not about blank bubbles
        # being forgiven: with two sets printed the same blank sheet is still a
        # question nobody can answer from here.
        self.exam.total_sets = 2
        self.exam.answer_keys = {**self._key(), "2": self._key()["1"]}
        self.exam.save(update_fields=["total_sets", "answer_keys"])
        self._submit(self._sheet(set=""))
        self.assertEqual(OmrMark.objects.get().refused_reason, OmrMark.Reason.NO_SET)

    def test_a_missing_answer_key_is_kept_as_a_row_that_fixes_itself(self):
        # There is no mark to make without a key, but the sheet is a real
        # student's paper, so it is kept whole under the exam and the student.
        # Saving the key and sending the same sheet again turns that one row
        # into a mark, which is why the row is worth having.
        # The exam prints two sets and has keyed one, so set B is a set this exam
        # really does print and is refused for want of its key alone. A set the
        # exam never printed is a different complaint with its own reason.
        self.exam.total_sets = 2
        self.exam.save(update_fields=["total_sets"])
        data = self._submit(self._sheet(set="B"))
        self.assertEqual(OmrMark.objects.count(), 1)
        self.assertEqual(data["refusedCount"], 1)
        self.assertEqual(data["rejectedCount"], 0)
        row = OmrMark.objects.get()
        self.assertEqual(row.refused_reason, OmrMark.Reason.SOMETHING_WRONG)
        self.assertEqual(row.exam_id, self.exam.pk)
        self.assertEqual(row.answers["answer_block"], self._sheet()["answer_block"])
        self.assertEqual(data["refused"][0]["cause"], "answer_key_missing")

    def test_a_sheet_naming_a_set_the_exam_does_not_print_is_refused(self):
        # The exam prints two sets and the sheet says set C. The paper on the desk
        # is perfectly readable, there is just no such paper with that many sets
        # behind it, so the row is kept and refused on its own rather than folded
        # into something vaguer. Which of the two things went wrong is not
        # guessable from here: the exam may have sat three sets and been saved with
        # two, or a student shaded a set that was never printed.
        self.exam.total_sets = 2
        self.exam.save(update_fields=["total_sets"])
        data = self._submit(self._sheet(set="C"))
        self.assertEqual(OmrMark.objects.count(), 1)
        self.assertEqual(data["refusedCount"], 1)
        self.assertEqual(data["rejectedCount"], 0)
        row = OmrMark.objects.get()
        self.assertEqual(row.refused_reason, OmrMark.Reason.SET_NOT_FOUND)
        self.assertEqual(row.exam_id, self.exam.pk)
        self.assertEqual(row.answers["answer_block"], self._sheet()["answer_block"])
        # The row keeps the sheet as it was sent, letter and all, so the paper on
        # the desk can be matched to the row; the number it stands for is said
        # back over the wire, where a machine reads it.
        self.assertEqual(row.answers["set"], "C")
        self.assertEqual(data["refused"][0]["set"], "3")
        # Which sets it should have been, so the person reading the row can tell
        # a miscounted exam from a miscounted student without going to look.
        self.assertEqual(data["refused"][0]["printedSets"], "1,2")
        self.assertEqual(data["refused"][0]["cause"], "set_not_printed")

    def test_a_wrong_set_on_a_one_set_exam_is_that_set(self):
        # The exam printed one set, so a set bubble naming anything else is not
        # a question either: whatever the scanner read, the paper is the one
        # set that was printed. Same "one answer" rule as the blank bubble —
        # refusing it would pile set-category rows onto the refused list that
        # nobody could decide any differently.
        self.assertEqual(self.exam.total_sets, 1)
        data = self._submit(self._sheet(set="B"))
        self.assertEqual(data["savedCount"], 1)
        self.assertEqual(data["refusedCount"], 0)
        mark = OmrMark.objects.get()
        self.assertIsNone(mark.refused_reason)
        # Filed under the set it was graded against, not the one scanned.
        self.assertEqual(mark.question_set, "1")

    def test_a_set_beyond_the_exams_count_is_refused_before_the_key_is_asked_for(self):
        # Three sets keyed but the exam says it printed two. The key exists, so
        # this is not a missing key, and it is not the set the exam counts: it is
        # refused because the exam and the sheet disagree about the paper, and
        # saying "no key" would point at the wrong thing entirely.
        self.exam.answer_keys = {**self._key(), "2": self._key("2")["2"],
                                 "3": self._key("3")["3"]}
        self.exam.total_sets = 2
        self.exam.save(update_fields=["answer_keys", "total_sets"])
        data = self._submit(self._sheet(set="C"))
        self.assertEqual(
            OmrMark.objects.get().refused_reason, OmrMark.Reason.SET_NOT_FOUND
        )
        self.assertEqual(data["refused"][0]["cause"], "set_not_printed")

    def test_the_highest_set_the_exam_prints_is_not_refused_as_not_found(self):
        # The boundary. An exam printing two sets accepts set B, so the count is
        # what decides this and not an off-by-one that would turn the last real
        # set into a phantom.
        self.exam.total_sets = 2
        self.exam.answer_keys = {**self._key(), "2": self._key("2")["2"]}
        self.exam.save(update_fields=["total_sets", "answer_keys"])
        data = self._submit(self._sheet(set="B"))
        self.assertEqual(data["savedCount"], 1)
        self.assertIsNone(OmrMark.objects.get().refused_reason)

    def test_an_unknown_roll_is_refused_with_its_own_reason(self):
        self._submit(self._sheet(roll=404))
        row = OmrMark.objects.get()
        self.assertEqual(row.refused_reason, OmrMark.Reason.NO_STUDENT)
        self.assertEqual(row.exam_id, self.exam.pk)
        self.assertIsNone(row.student_id)

    def test_a_block_for_a_subject_the_student_does_not_take_is_refused(self):
        self._submit(
            self._sheet(
                answer_block={
                    "block_1": {"subject": "Physics", "answer": ["B"] * 10}
                }
            )
        )
        self.assertEqual(
            OmrMark.objects.get().refused_reason, OmrMark.Reason.WRONG_SUBJECT
        )

    def test_a_graded_sheet_is_stored_with_no_reason(self):
        data = self._submit(self._sheet())
        self.assertEqual(data["savedCount"], 1)
        row = OmrMark.objects.get()
        self.assertIsNone(row.refused_reason)
        self.assertTrue(row.evaluated_by_omr)
        self.assertEqual(row.student_id, self.student.pk)
        self.assertEqual(row.scanned_roll, "7")
        # The numbers too, not just the fact of a mark. A row with no reason on it
        # is what a graded sheet looks like, but it is also what a sheet whose
        # blocks matched nothing looks like, and those are not the same thing.
        # This sheet answers all ten questions the way the key does, so it has to
        # come back as ten correct and the full mark.
        self.assertEqual(row.correct_count, 10)
        self.assertEqual(row.skipped_count, 0)
        self.assertEqual(row.marks_obtained, Decimal("10"))


    def test_a_sheet_kept_for_a_missing_key_lands_once_the_key_arrives(self):
        # The first run leaves a row under zero, holding the whole sheet. Filling
        # the key and sending the same sheet again has to reuse that one row
        # rather than making a second, so the student ends up with a mark and
        # not a mark plus a stale refusal.
        # Two sets printed, one keyed: set B is a real set of this exam whose key
        # has not been saved, which is what keeps it on the plain zero.
        self.exam.total_sets = 2
        self.exam.save(update_fields=["total_sets"])
        self.assertEqual(
            self._submit(self._sheet(set="B"))["refusedCount"], 1
        )
        self.assertEqual(OmrMark.objects.count(), 1)
        self.assertEqual(
            OmrMark.objects.get().refused_reason, OmrMark.Reason.SOMETHING_WRONG
        )
        self.exam.answer_keys = self._key("2")
        self.exam.save(update_fields=["answer_keys"])
        self._submit(self._sheet(set="B"))
        self.assertEqual(OmrMark.objects.count(), 1)
        self.assertIsNone(OmrMark.objects.get().refused_reason)

    def test_a_refused_sheet_never_replaces_a_mark_already_filed(self):
        self._submit(self._sheet())
        graded = OmrMark.objects.get()
        self._submit(
            self._sheet(answer_block={"block_1": {"subject": "Physics", "answer": ["B"] * 10}})
        )
        self.assertEqual(OmrMark.objects.count(), 1)
        row = OmrMark.objects.get()
        self.assertEqual(row.pk, graded.pk)
        self.assertIsNone(row.refused_reason)
        self.assertTrue(row.evaluated_by_omr)

    def test_a_refused_sheet_is_left_out_of_the_marks_report(self):
        self._submit(self._sheet())
        self._submit(self._sheet(set="B", roll=404))
        # A refused row carries no marks, so reading it as one would show a
        # student who scored nothing and push everyone else's position down.
        self.client.force_authenticate(self.user)
        marks = self.client.get(f"/omr/{self.exam.pk}/marks")
        self.assertEqual(marks.status_code, 200)
        body = marks.json()["data"]
        self.assertEqual(len(body), 1)
        self.assertTrue(all(row["studentId"] for row in body))
        report = self.client.get(f"/omr/{self.exam.pk}/report")
        self.assertEqual(len(report.json()["data"]), 1)

    def test_a_sheet_naming_a_deleted_exam_is_kept_without_an_exam(self):
        # The exam is gone, so the row cannot name one and there is no refused
        # page to open for it. It is still kept, because the alternative is a
        # student who sat a paper leaving no trace at all, and the counts
        # endpoint is what makes such a row findable rather than lost.
        self._submit(self._sheet(exam_id=999999))
        self.exam.delete()
        self.assertEqual(OmrMark.objects.count(), 1)
        row = OmrMark.objects.get()
        self.assertIsNone(row.exam_id)
        self.assertEqual(row.refused_reason, OmrMark.Reason.SOMETHING_WRONG)

    def test_a_refused_sheet_goes_with_the_exam_it_belongs_to(self):
        # A refusal filed against a real exam is filed under it, so deleting the
        # exam takes the sheet with it rather than leaving a row nothing can
        # reach. The number of sheets that never found an exam is what the
        # scanned_exam_id column keeps.
        self._submit(self._sheet(roll=404))
        self.assertEqual(OmrMark.objects.count(), 1)
        self.exam.delete()
        self.assertEqual(OmrMark.objects.count(), 0)


class RefusedReaderGateTests(TestCase):
    """The refused readers are the admin half of the Scanning module.

    They sit under /scanning so the module lock catches them, but unlike the
    scanner's own endpoints they are a screen a person reads, so they need a
    login and an admin role on top of it.
    """

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        for key, name, category in (
            ("scanning", "Scanning", Module.Category.SCANNING),
            ("core", "Admin Core", Module.Category.ACADEMIC),
            ("mcq", "MCQ", Module.Category.ACADEMIC),
        ):
            Module.objects.create(
                key=key, name=name, category=category, status=Module.Status.ACTIVE
            )
        self.subscription = Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "scanning"]
        )
        self.admin = User.objects.create_user("boss", "pw", name="Boss", role=User.Role.ADMIN)
        self.teacher = User.objects.create_user(
            "teach", "pw", name="Teach", role=User.Role.TEACHER
        )
        self.unit = Unit.objects.create(label="Class 9")
        self.exam = Exam.objects.create(
            exam_name="Mid-term", exam_date=date(2026, 9, 1), unit=self.unit
        )

    def _refuse(self, **over):
        fields = {
            "exam": self.exam,
            "student": None,
            "question_set": "1",
            "roll": None,
            "student_name": "",
            "answer_name": "scan_00010_result.json",
            "refused_reason": OmrMark.Reason.NO_STUDENT,
            "scanned_exam_id": self.exam.pk,
            "scanned_roll": "123465",
        }
        fields.update(over)
        return OmrMark.objects.create(**fields)

    def _lock(self):
        self.subscription.enabled_modules = ["core"]
        self.subscription.save(update_fields=["enabled_modules", "updated_at"])

    def test_the_refused_paths_belong_to_the_scanning_module(self):
        self.assertEqual(module_for_path("/scanning/refused/counts"), "scanning")
        self.assertEqual(
            module_for_path("/scanning/exams/7/refused"), "scanning"
        )

    def test_a_signed_out_caller_is_refused(self):
        self._refuse()
        self.assertEqual(self.client.get("/scanning/refused/counts").status_code, 401)
        self.assertEqual(
            self.client.get(f"/scanning/exams/{self.exam.pk}/refused").status_code, 401
        )

    def test_a_teacher_is_refused(self):
        # A refused sheet is a student's answered bubbles, so the reader is the
        # same two roles the exam page itself admits and nothing wider.
        self._refuse()
        self.client.force_authenticate(self.teacher)
        self.assertEqual(self.client.get("/scanning/refused/counts").status_code, 403)
        self.assertEqual(
            self.client.get(f"/scanning/exams/{self.exam.pk}/refused").status_code, 403
        )

    def test_an_admin_is_answered(self):
        self._refuse()
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get("/scanning/refused/counts").status_code, 200)
        self.assertEqual(
            self.client.get(f"/scanning/exams/{self.exam.pk}/refused").status_code, 200
        )

    def test_a_locked_module_is_refused_even_for_an_admin(self):
        # The gate is the module switch, not the role: unlocking the role is not
        # what buys the page.
        self._refuse()
        self._lock()
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get("/scanning/refused/counts").status_code, 403)
        self.assertEqual(
            self.client.get(f"/scanning/exams/{self.exam.pk}/refused").status_code, 403
        )


class RefusedListViewTests(TestCase):
    """One exam's refused sheets, grouped by the reason they were refused."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        for key, name, category in (
            ("scanning", "Scanning", Module.Category.SCANNING),
            ("core", "Admin Core", Module.Category.ACADEMIC),
        ):
            Module.objects.create(
                key=key, name=name, category=category, status=Module.Status.ACTIVE
            )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "scanning"]
        )
        self.admin = User.objects.create_user("boss", "pw", name="Boss", role=User.Role.ADMIN)
        self.client.force_authenticate(self.admin)
        self.unit = Unit.objects.create(label="Class 9")
        self.exam = Exam.objects.create(
            exam_name="Mid-term", exam_date=date(2026, 9, 1), unit=self.unit
        )
        self.other = Exam.objects.create(
            exam_name="Final", exam_date=date(2026, 9, 2), unit=self.unit
        )
        self._student_seq = 0
        self._batch_seq = 0

    def _refuse(self, exam=..., scanned_exam_id=..., **over):
        fields = {
            "exam": self.exam if exam is ... else exam,
            "student": None,
            "question_set": "1",
            "roll": None,
            "student_name": "",
            "answer_name": "scan_00010_result.json",
            "refused_reason": OmrMark.Reason.NO_STUDENT,
            "scanned_roll": "123465",
            "scanned_exam_id": None if scanned_exam_id is ... else scanned_exam_id,
        }
        fields.update(over)
        return OmrMark.objects.create(**fields)

    def _get(self, exam=None):
        return self.client.get(f"/scanning/exams/{(exam or self.exam).pk}/refused").json()["data"]

    def _rows(self, reason, exam=None):
        """The rows refused for one reason, found by code rather than by position.

        The response is a list of groups, so reaching into it by index breaks the
        moment a reason is added or removed, and a test that silently reads the
        wrong group still passes. Looking the code up keeps these tests honest
        about which reason they are about.
        """
        groups = {g["reason"]: g for g in self._get(exam)["reasons"]}
        return groups[reason]["rows"]

    def test_an_unknown_exam_is_not_found(self):
        response = self.client.get("/scanning/exams/999999/refused")
        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.json()["success"])

    def test_an_exam_with_nothing_refused_answers_with_every_reason_empty(self):
        # Every reason is always sent so the wording lives with the data. A page
        # that had to know the codes would drift the moment a reason was reworded.
        # Zero is among them: a sheet the backend could not do anything with is
        # a sheet a person has to look at, so it has a group and a label like
        # any other.
        data = self._get()
        self.assertEqual(data["total"], 0)
        self.assertEqual(
            [group["reason"] for group in data["reasons"]], [0, 1, 2, 3, 4]
        )
        self.assertTrue(all(group["count"] == 0 for group in data["reasons"]))
        self.assertTrue(all(group["rows"] == [] for group in data["reasons"]))

    def test_rows_are_grouped_under_their_own_reason(self):
        self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT, scanned_roll="2")
        self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT, scanned_roll="3")
        self._refuse(refused_reason=OmrMark.Reason.WRONG_SUBJECT, scanned_roll="1")
        data = self._get()
        self.assertEqual(data["total"], 3)
        by_reason = {group["reason"]: group for group in data["reasons"]}
        self.assertEqual(by_reason[OmrMark.Reason.NO_STUDENT]["count"], 2)
        self.assertEqual(by_reason[OmrMark.Reason.WRONG_SUBJECT]["count"], 1)
        self.assertIn("Wrong subject", by_reason[OmrMark.Reason.WRONG_SUBJECT]["label"])
        self.assertEqual(by_reason[OmrMark.Reason.NO_SET]["count"], 0)

    def test_a_graded_row_is_never_listed(self):
        self._refuse()
        OmrMark.objects.create(
            exam=self.exam,
            question_set="1",
            refused_reason=None,
            marks_obtained=Decimal("40"),
        )
        self.assertEqual(self._get()["total"], 1)

    def test_another_exams_rows_are_left_out(self):
        self._refuse(exam=self.other, scanned_exam_id=self.other.pk, scanned_roll="9")
        self.assertEqual(self._get()["total"], 0)

    def test_a_refused_row_with_no_exam_relation_is_still_listed(self):
        # A row can have no exam relation, only the number the scanner sent, and
        # it is collected by that number rather than lost with the missing
        # relation. The set reason is used because it is one the scanner can
        # still produce; the point of the test is the missing relation, not the
        # reason.
        self._refuse(
            exam=None,
            scanned_exam_id=self.exam.pk,
            refused_reason=OmrMark.Reason.NO_SET,
            scanned_roll="12A",
        )
        data = self._get()
        self.assertEqual(data["total"], 1)
        row = next(r for g in data["reasons"] for r in g["rows"])
        self.assertEqual(row["scannedExamId"], self.exam.pk)
        # The roll is not a number, which is why the raw one is kept beside it.
        self.assertEqual(row["scannedRoll"], "12A")
        self.assertEqual(row["roll"], "")

    def _batch(self, label):
        self._batch_seq += 1
        return Batch.objects.create(
            public_id=f"bat-refused-{self._batch_seq}", label=label, unit=self.unit
        )

    def _student(self, roll, name="Rahim", unit=..., batch=None):
        """A student on the exam's class, for the roster suggestions to be drawn from."""
        self._student_seq += 1
        return Student.objects.create(
            name=name,
            roll=roll,
            unit=self.unit if unit is ... else unit,
            batch=batch,
        )

    def test_a_student_the_sheet_could_not_be_matched_to_is_reported_as_absent(self):
        # A sheet refused for "no such student" is the one case where the row has
        # no student, and the page has to be able to say that plainly rather than
        # showing a blank that reads like missing data.
        self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT, scanned_roll="0007")
        row = self._rows(OmrMark.Reason.NO_STUDENT)[0]
        self.assertIsNone(row["studentId"])
        self.assertEqual(row["studentRoll"], "")
        self.assertEqual(row["studentSubjects"], [])

    def test_a_student_the_sheet_was_filed_against_is_named_with_their_subjects(self):
        # A sheet refused for a missing key or a wrong subject did resolve a
        # student, and knowing which subjects they take is what makes a block
        # readable: a block naming a subject outside this list is the mismatch.
        subject = Subject.objects.create(label="Bangla")
        student = self._student(7)
        student.subjects.add(subject)
        self._refuse(
            refused_reason=OmrMark.Reason.WRONG_SUBJECT,
            student=student,
            scanned_roll="7",
        )
        row = self._rows(OmrMark.Reason.WRONG_SUBJECT)[0]
        # The public id, because that is what the students endpoint is addressed
        # by: the page links to this student's own page straight off this value.
        self.assertEqual(row["studentId"], str(student.pk))
        self.assertEqual(row["studentRoll"], "7")
        self.assertEqual(row["studentSubjects"], ["Bangla"])

    def test_an_admission_fee_is_not_read_as_a_subject_the_student_takes(self):
        # `Subject` is the fee table, so an admission fee sits in it under the same
        # relation as the subjects a student is taught. A "Course" fee of 20000
        # linked to a student made them look like they took a subject called
        # Course, and that name was shown on the refused row and compared against
        # the names printed on the paper. A fee is not a subject however it is
        # labelled, and one that happens to share a name with a real subject is
        # worse than one that does not: it would put a subject on the list that
        # the student is not actually taught.
        subject = Subject.objects.create(label="Bangla")
        fee = Subject.objects.create(
            label="Course",
            status=Subject.FeeType.ADMISSION,
            amount=Decimal("20000.00"),
        )
        student = self._student(7)
        student.subjects.add(subject, fee)
        self._refuse(
            refused_reason=OmrMark.Reason.WRONG_SUBJECT,
            student=student,
            scanned_roll="7",
        )
        row = self._rows(OmrMark.Reason.WRONG_SUBJECT)[0]
        # What the student is taught, and nothing else.
        self.assertEqual(row["studentSubjects"], ["Bangla"])
        # And the paper side reads the same list, so the row cannot disagree with
        # the sheet: a block naming Course is still a subject they do not take.
        self.assertNotIn("course", _taken_subject_labels(student))
        self.assertIn("bangla", _taken_subject_labels(student))

    def test_a_roll_off_by_a_digit_points_at_the_roll_that_was_meant(self):
        # The scan is usually right about the number and wrong about one bubble.
        # Offering the class's near rolls turns "no such student" into something
        # a person can act on without leaving the page.
        self._student(7)
        self._student(70, name="Karim")
        self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT, scanned_roll="0008")
        candidates = self._rows(OmrMark.Reason.NO_STUDENT)[0]["candidates"]
        # Roll 70 is in the class too, but it is 62 away from what was scanned.
        # Listing every roll that happens to exist would bury the one digit off.
        self.assertEqual([c["roll"] for c in candidates], ["7"])
        self.assertEqual(candidates[0]["name"], "Rahim")
        self.assertEqual(candidates[0]["distance"], 1)
        # Picked off this list and graded under, so it has to be the id the
        # students endpoint answers to.
        self.assertEqual(candidates[0]["id"], str(Student.objects.get(roll=7).pk))

    def test_a_roll_far_from_anything_is_offered_nobody(self):
        # Suggesting the class just because a sheet was refused would bury the
        # one roll worth looking at, so a roll with nothing near it comes back empty.
        self._student(2)
        self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT, scanned_roll="40")
        self.assertEqual(self._rows(OmrMark.Reason.NO_STUDENT)[0]["candidates"], [])

    def test_a_roll_that_is_not_a_number_offers_nobody(self):
        # There is no honest way to guess a student from a roll that is not a
        # number, and a wrong guess on the page is worse than an empty list.
        self._student(7)
        self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT, scanned_roll="A-7")
        self.assertEqual(self._rows(OmrMark.Reason.NO_STUDENT)[0]["candidates"], [])

    def test_a_roll_found_in_another_batch_is_offered_but_flagged(self):
        # Most of the "no such student" sheets are a student who sat a different
        # batch, so the near miss has to say it is out of batch rather than let a
        # reader assume the sheet belongs to the exam.
        in_batch = self._batch("A")
        elsewhere = self._batch("B")
        self.exam.batch = in_batch
        self.exam.save(update_fields=["batch"])
        self._student(7, batch=elsewhere)
        self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT, scanned_roll="7")
        candidate = self._rows(OmrMark.Reason.NO_STUDENT)[0]["candidates"][0]
        self.assertEqual(candidate["name"], "Rahim")
        self.assertFalse(candidate["inBatch"])

    def test_a_roll_match_carries_the_subjects_so_a_wrong_block_can_be_seen(self):
        # A sheet refused for a block on a subject the student does not take is
        # unreadable without the record to compare it against, and the row itself
        # has no student to read it from. Everything the page needs to point at
        # the offending block therefore has to come with the name.
        in_batch = self._batch("A")
        self.exam.batch = in_batch
        self.exam.save(update_fields=["batch"])
        student = self._student(7, name="Rima Parvin", batch=in_batch)
        student.subjects.add(Subject.objects.create(label="Bangla"))
        self._refuse(refused_reason=OmrMark.Reason.WRONG_SUBJECT, scanned_roll="7")
        match = self._rows(OmrMark.Reason.WRONG_SUBJECT)[0]["rollMatch"]
        self.assertEqual(match["subjects"], ["Bangla"])

    def test_a_student_with_nothing_on_record_carries_no_subjects(self):
        # Reported as empty rather than omitted, so the page can tell "takes
        # nothing" from "we did not look", and mark nothing in the first case.
        in_batch = self._batch("A")
        self.exam.batch = in_batch
        self.exam.save(update_fields=["batch"])
        self._student(7, batch=in_batch)
        self._refuse(refused_reason=OmrMark.Reason.WRONG_SUBJECT, scanned_roll="7")
        self.assertEqual(self._rows(OmrMark.Reason.WRONG_SUBJECT)[0]["rollMatch"]["subjects"], [])

    def test_a_roll_that_lands_on_a_student_is_named_instead_of_a_shortlist(self):
        # Rows carried over from the old refusals table were all filed without a
        # student, and for those the roll can still land exactly. Reporting "not
        # matched" there would send whoever is reading it hunting for a student
        # who is sitting right there under that number.
        in_batch = self._batch("A")
        self.exam.batch = in_batch
        self.exam.save(update_fields=["batch"])
        student = self._student(7, name="Rima Parvin", batch=in_batch)
        self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT, scanned_roll="7")
        row = self._rows(OmrMark.Reason.NO_STUDENT)[0]
        self.assertEqual(row["rollMatch"]["name"], "Rima Parvin")
        self.assertEqual(row["rollMatch"]["roll"], "7")
        # The public id, so that picking this name leads to a student rather than
        # to a link the students endpoint cannot resolve.
        self.assertEqual(row["rollMatch"]["id"], str(student.pk))
        # With the name answered, offering the rolls around it only buries it.
        self.assertEqual(row["candidates"], [])

    def test_a_roll_in_another_batch_is_not_called_a_match(self):
        # The roll is real and the class is right, but filing the sheet under
        # this exam would misattribute it, so it stays a near miss and says so.
        in_batch = self._batch("A")
        elsewhere = self._batch("B")
        self.exam.batch = in_batch
        self.exam.save(update_fields=["batch"])
        self._student(7, name="Rima Parvin", batch=elsewhere)
        self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT, scanned_roll="7")
        row = self._rows(OmrMark.Reason.NO_STUDENT)[0]
        self.assertIsNone(row["rollMatch"])
        self.assertFalse(row["candidates"][0]["inBatch"])

    def test_a_row_that_already_names_a_student_needs_no_roll_match(self):
        subject = Subject.objects.create(label="Bangla")
        student = self._student(7)
        student.subjects.add(subject)
        self._refuse(refused_reason=OmrMark.Reason.WRONG_SUBJECT, student=student, scanned_roll="7")
        row = self._rows(OmrMark.Reason.WRONG_SUBJECT)[0]
        self.assertEqual(row["studentId"], str(student.pk))
        # The row's own student is the answer; a second one from the roll would
        # only raise the question of which of the two to believe.
        self.assertIsNone(row["rollMatch"])
        self.assertEqual(row["candidates"], [])

    def test_only_the_students_in_this_exams_class_are_offered(self):
        # A roll is only read in the exam's own class, so a student of another
        # class with a matching number must never appear as a suggestion.
        # Unit carries a plain required public_id rather than a generated one, so
        # it has to be given for any unit after the first.
        elsewhere = Unit.objects.create(label="Class 10", public_id="unit-refused-elsewhere")
        self._student(7, name="Other", unit=elsewhere)
        self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT, scanned_roll="7")
        self.assertEqual(self._rows(OmrMark.Reason.NO_STUDENT)[0]["candidates"], [])

    def test_a_row_is_never_counted_twice(self):
        # The two arms of the query overlap in the numbers, so a row holding both
        # must still be one row rather than one per arm.
        self._refuse(scanned_exam_id=self.exam.pk)
        self.assertEqual(self._get()["total"], 1)

    def test_a_row_with_no_exam_number_at_all_is_left_out(self):
        self._refuse(exam=None, scanned_exam_id=None)
        self.assertEqual(self._get()["total"], 0)

    def test_several_sheets_with_no_exam_or_student_all_stack(self):
        # Refused rows carry no exam and no student far more often than not, and
        # the uniqueness rule on the marks table cannot treat those as one slot
        # or the second refusal of a batch would be lost. It has to hold on the
        # database actually in use, not just in a SQLite-sized one.
        for index in range(3):
            self._refuse(
                exam=None,
                scanned_exam_id=None,
                scanned_roll=str(index),
                refused_reason=OmrMark.Reason.NO_SET,
            )
        self.assertEqual(OmrMark.objects.count(), 3)

    def test_the_filled_sheet_is_flattened_per_block(self):
        self._refuse(
            answers={
                "answer_name": "scan_00010_result.json",
                "roll": 123465,
                "set": "A",
                "answer_block": {
                    "multiple_answer": "no",
                    "block_1": {
                        "subject": "Bangla",
                        "answer": ["2", "1", "", "4"],
                    },
                    "block_2": {"subject": "English", "answer": ["3", "", "", ""]},
                },
            }
        )
        blocks = self._rows(OmrMark.Reason.NO_STUDENT)[0]["blocks"]
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0]["subject"], "Bangla")
        self.assertEqual(blocks[0]["answers"], "2-1--4")
        self.assertEqual(blocks[0]["answered"], 3)
        self.assertEqual(blocks[0]["skipped"], 1)
        # multiple_answer is a flag beside the blocks, not one of them, so it is
        # not rendered as a subject of its own.
        self.assertEqual([b["subject"] for b in blocks], ["Bangla", "English"])

    def test_a_sheet_with_no_blocks_renders_none(self):
        self._refuse(answers={"answer_name": "x.json"})
        self.assertEqual(self._rows(OmrMark.Reason.NO_STUDENT)[0]["blocks"], [])

    def test_the_header_says_which_exam_this_is(self):
        data = self._get()
        self.assertEqual(data["examId"], self.exam.pk)
        self.assertEqual(data["examName"], "Mid-term")
        self.assertEqual(data["examDate"], "2026-09-01")

    def test_the_header_carries_the_class_as_a_public_id(self):
        # The students list filters on the class's public id, so sending this
        # exam's own relation key there matches no students at all and the search
        # for the right student comes back empty. It has to be the public id.
        self.assertEqual(self._get()["unitId"], self.unit.public_id)
        self.assertNotEqual(self._get()["unitId"], str(self.unit.pk))

    def test_the_header_carries_the_batch_as_a_public_id(self):
        self.exam.batch = self._batch("A")
        self.exam.save(update_fields=["batch"])
        self.assertEqual(self._get()["batchId"], self.exam.batch.public_id)



class RefusedGradeViewTests(TestCase):
    """Settling one refused sheet by hand, and grading it.

    This is the only place on the page that puts real marks on a student's
    record, so every refusal the scanner could not settle on its own has to be
    settleable here, and every one of the ways this can go wrong has to be caught
    before anything is written.
    """

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        for key, name, category in (
            ("scanning", "Scanning", Module.Category.SCANNING),
            ("core", "Admin Core", Module.Category.ACADEMIC),
        ):
            Module.objects.create(
                key=key, name=name, category=category, status=Module.Status.ACTIVE
            )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "scanning"]
        )
        self.admin = User.objects.create_user("boss", "pw", name="Boss", role=User.Role.ADMIN)
        self.client.force_authenticate(self.admin)
        self.unit = Unit.objects.create(label="Class 9")
        # Filed under the class, as the real ones are. Which class a subject
        # belongs to is what decides whether a block naming it is the student's
        # to answer, so a subject with no class is not a fair fixture for the
        # grading tests.
        self.maths = Subject.objects.create(label="Maths", unit=self.unit, unit_name=self.unit.label)
        self.english = Subject.objects.create(
            label="English", unit=self.unit, unit_name=self.unit.label
        )
        self.template = ExamTemplate.objects.create(name="Paper", omr_set="1", rows=10)
        ExamTemplateSubject.objects.create(
            template=self.template,
            subject="Maths",
            total_questions=10,
            starting_number=1,
            per_mcq_marks=Decimal("1"),
        )
        self.exam = Exam.objects.create(
            exam_name="Mid-term",
            exam_date=date(2026, 9, 1),
            unit=self.unit,
            template=self.template,
            answer_keys={"1": {"block_1": {"subject": "Maths", "answer": ["A"] * 10}}},
        )
        self.exam.capture_paper_totals()
        self.exam.save(update_fields=["total_mcq_marks", "updated_at"])
        self.student = Student.objects.create(
            name="Asha", roll=7, unit=self.unit
        )
        self.student.subjects.add(self.maths)

    def _sheet(self, **over):
        return {
            "exam_id": self.exam.pk,
            "roll": 7,
            "set": "A",
            "answer_name": "scan-7.png",
            "answer_block": {"block_1": {"subject": "Maths", "answer": ["A"] * 10}},
            **over,
        }

    def _refuse(self, reason=OmrMark.Reason.NO_STUDENT, **over):
        fields = {
            "exam": self.exam,
            "student": None,
            "question_set": "1",
            "roll": 7,
            "student_name": "",
            "answer_name": "scan-7.png",
            "answers": self._sheet(),
            "refused_reason": reason,
            "scanned_roll": "7",
        }
        fields.update(over)
        return OmrMark.objects.create(**fields)

    def _grade(self, row, **body):
        return self.client.post(f"/scanning/refused/{row.pk}/grade", body, format="json")

    def test_a_sheet_with_a_roll_that_matches_is_graded_against_that_student(self):
        # The refusal said the roll matched nobody; the roll is the class's, so
        # grading it needs no choosing at all. The name is worked out from the
        # roll exactly as the page read it out.
        row = self._refuse()
        response = self._grade(row)
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["studentName"], "Asha")
        self.assertFalse(data["refused"])
        self.assertEqual(Decimal(data["marksObtained"]), Decimal("10"))
        # Written into the slot the student and set own, so the row stops being
        # read as a refusal and the sheet is not left lying beside its own mark.
        self.assertEqual(OmrMark.objects.count(), 1)
        mark = OmrMark.objects.get()
        self.assertIsNone(mark.refused_reason)
        self.assertEqual(mark.student, self.student)
        self.assertEqual(mark.evaluated_by_omr, True)

    def test_the_caller_can_choose_a_different_student(self):
        # A roll one digit off is the common case, and the whole point of the
        # near-miss list is that a person can act on it.
        other = Student.objects.create(
            name="Rima", roll=8, unit=self.unit
        )
        other.subjects.add(self.maths)
        row = self._refuse()
        self.assertEqual(self._grade(row, studentId=str(other.pk)).status_code, 200)
        self.assertEqual(OmrMark.objects.get().student, other)

    def test_a_student_named_by_their_own_key_is_still_accepted(self):
        # Sheets settled before the page spoke in public ids carry the relation's
        # key in whatever was saved on them, so grading one again must not fail
        # on the id alone.
        row = self._refuse()
        self.assertEqual(self._grade(row, studentId=self.student.pk).status_code, 200)
        self.assertEqual(OmrMark.objects.get().student, self.student)

    def test_the_mark_is_reported_back_under_the_students_id(self):
        # What the page navigates on afterwards: the id it has to hand to the
        # student's own page and to the subject list. A key there is a dead end.
        row = self._refuse()
        self.assertEqual(self._grade(row, studentId=str(self.student.pk)).json()["data"]["studentId"], str(self.student.pk))

    def test_a_sheet_still_needs_a_student_nobody_is_found_for(self):
        # Nothing about the sheet says who sat it, so grading it would have to
        # invent an owner. Saying so is the only honest answer.
        row = self._refuse(scanned_roll="99", roll=None)
        response = self._grade(row)
        self.assertEqual(response.status_code, 400)
        self.assertIn("studentId", response.json()["errors"])
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)

    def test_a_student_from_another_class_cannot_be_filed_under(self):
        # The student's own roll is the only thing that puts them on a sheet; a
        # chosen id has to be checked against the exam's class like everything
        # else, or this becomes a way to file marks on an outsider.
        elsewhere = Unit.objects.create(label="Class 10", public_id="unit-grade-elsewhere")
        outsider = Student.objects.create(
            name="Outsider", roll=7, unit=elsewhere
        )
        row = self._refuse()
        self.assertEqual(self._grade(row, studentId=str(outsider.pk)).status_code, 400)
        self.assertIsNone(OmrMark.objects.get(pk=row.pk).student)

    def test_a_set_with_no_answer_key_is_refused_rather_than_scored_zero(self):
        # Grading against a missing key would put a real zero on a student's
        # record for a sheet that was never read.
        row = self._refuse()
        self.assertEqual(self._grade(row, set="2").status_code, 400)
        self.assertIn("answer key", self.client.post(
            f"/scanning/refused/{row.pk}/grade", {"set": "2"}, format="json"
        ).json()["message"])
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)

    def test_the_set_can_be_supplied_when_the_scan_could_not_read_it(self):
        row = self._refuse(
            reason=OmrMark.Reason.NO_SET, question_set="", answers=self._sheet(set="")
        )
        self.assertEqual(self._grade(row, set="A").status_code, 200)
        self.assertEqual(OmrMark.objects.get().question_set, "1")

    def test_a_published_exam_is_not_graded(self):
        # The result has already gone out. Changing a number underneath it is the
        # one mistake here a student would never be told about.
        self.exam.status = Exam.Status.PUBLISHED
        self.exam.published_at = timezone.now()
        self.exam.save(update_fields=["status", "published_at"])
        row = self._refuse()
        response = self._grade(row)
        self.assertEqual(response.status_code, 409)
        self.assertIn("published", response.json()["message"])
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)

    def test_a_mark_already_in_the_slot_is_never_graded_over(self):
        # The slot is a real graded mark and this is a guess, so the guess loses.
        OmrMark.objects.create(
            exam=self.exam,
            student=self.student,
            question_set="1",
            roll=7,
            student_name="Asha",
            refused_reason=None,
            marks_obtained=Decimal("3"),
        )
        row = self._refuse()
        response = self._grade(row)
        self.assertEqual(response.status_code, 409)
        self.assertIn("existingMark", response.json()["errors"])
        # Said where to go, because a sheet nobody can settle from here is a dead
        # end and the person holding it is the only one who can finish the job.
        self.assertIn("result sheet", response.json()["message"])
        self.assertEqual(OmrMark.objects.get(student=self.student).marks_obtained, Decimal("3"))

    def test_asking_to_overwrite_does_nothing(self):
        # There was a second press here once, behind a button, that let this page
        # delete a graded mark. It is gone: the person on this page is fixing a scan
        # the scanner could not read, not overruling a result, and the only number
        # on offer in exchange is a mark nobody has checked. Asking for it anyway
        # has to be as good as doing nothing at all — a flag left in the body must
        # not become a way back in once the button is gone.
        old = OmrMark.objects.create(
            exam=self.exam,
            student=self.student,
            question_set="1",
            roll=7,
            student_name="Asha",
            refused_reason=None,
            marks_obtained=Decimal("3"),
        )
        row = self._refuse()
        response = self._grade(row, overwriteMark=True)
        self.assertEqual(response.status_code, 409)
        # Both rows are still here, untouched: the old mark and the refused sheet.
        self.assertEqual(OmrMark.objects.filter(student=self.student).count(), 1)
        self.assertEqual(OmrMark.objects.get(pk=old.pk).marks_obtained, Decimal("3"))
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)
        # And nothing was written down, because nothing was decided.
        self.assertEqual(OmrRefusedAction.objects.count(), 0)

    def test_a_subject_the_class_teaches_is_not_added_by_grading(self):
        # The class teaches English and the student's record was simply short of
        # it, so the sheet is right. But grading a paper must not put a subject
        # on a student: that edits the student for every other exam too, and it
        # would be a subject nobody chose. So grading stops and says to add it on
        # the student's own page first.
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={"block_1": {"subject": "English", "answer": ["A"] * 10}}
            ),
        )
        response = self._grade(row)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"]["missingSubjects"], ["English"])
        # Nothing about the student or the mark has moved.
        self.assertNotIn(self.english, self.student.subjects.all())
        self.assertEqual(OmrMark.objects.get().refused_reason, OmrMark.Reason.WRONG_SUBJECT)

    def test_a_subject_the_class_teaches_grades_once_it_is_on_the_student(self):
        # The other half of the one above: once the subject is on the record, the
        # same sheet grades with no complaint, because the block and the record
        # finally agree.
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={"block_1": {"subject": "English", "answer": ["A"] * 10}}
            ),
        )
        self.student.subjects.add(self.english)
        response = self._grade(row)
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["subjectsDropped"], [])
        self.assertIsNone(OmrMark.objects.get().refused_reason)

    def _two_subject_row(self):
        """A sheet with the student's own subject and one the class teaches.

        Both blocks are on the paper and both are filled in, which is the shape a
        wrong-subject refusal usually has: the student answered everything, and
        one of the blocks is a subject they are not recorded as taking.
        """
        ExamTemplateSubject.objects.create(
            template=self.template,
            subject="English",
            total_questions=10,
            starting_number=11,
            per_mcq_marks=Decimal("1"),
        )
        self.exam.answer_keys = {
            "1": {
                "block_1": {"subject": "Maths", "answer": ["A"] * 10},
                "block_2": {"subject": "English", "answer": ["A"] * 10},
            }
        }
        self.exam.save(update_fields=["answer_keys", "updated_at"])
        return self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={
                    "block_1": {"subject": "Maths", "answer": ["A"] * 10},
                    "block_2": {"subject": "English", "answer": ["A"] * 10},
                }
            ),
        )

    def test_a_subject_can_be_left_out_of_the_mark_instead_of_being_added(self):
        # The class teaches English and Asha is not recorded as taking it, but the
        # record is right and the paper is not: she should not have been given
        # that block. Adding it would edit her for every other exam on the
        # strength of a paper, so the other way out is to leave the block out of
        # this mark and change nothing about her.
        row = self._two_subject_row()
        response = self._grade(row, leftOutSubjects=["English"])
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["subjectsLeftOut"], ["English"])
        self.assertEqual(data["subjectsDropped"], ["English"])
        # The point of the whole route: her record is exactly as it was.
        self.assertNotIn(self.english, self.student.subjects.all())
        self.assertEqual(OmrRefusedAction.objects.get().subjects_added, [])

    def test_a_left_out_subject_of_a_class_taught_one_scores_out_of_what_is_read(self):
        # Her own block still counts. Only the one nobody can account for is
        # emptied, so the mark is 10 out of the 10 that was read, not 20.
        row = self._two_subject_row()
        self._grade(row, leftOutSubjects=["English"])
        mark = OmrMark.objects.get()
        self.assertEqual(mark.correct_count, 10)
        self.assertEqual(Decimal(mark.marks_obtained), Decimal("10"))
        block = mark.answers["answer_block"]["block_2"]
        # Emptied but still there, so a mark smaller than the paper can be read
        # off the paper.
        self.assertEqual(block["subject"], "English")
        self.assertEqual(block["answer"], [])

    def test_a_left_out_subject_is_named_in_the_note_as_unchanged(self):
        # The two ways of leaving a block out are told apart on purpose. One means
        # the class never offered the subject, the other means a person overruled
        # a record they had just been shown — and whoever reads this later needs
        # to know which, because the student's record is only true in one of them.
        # The remark is written rather than typed, because the page has nowhere to
        # show a written note afterwards.
        row = self._two_subject_row()
        self._grade(row, leftOutSubjects=["English"])
        note = OmrRefusedAction.objects.get().note
        self.assertIn("English", note)
        self.assertIn("record was not changed", note)

    def test_naming_only_some_of_them_still_refuses_for_the_rest(self):
        # A paper is not all wrong or all right. One block can be accounted for and
        # another cannot, and leaving the second out says nothing about the first.
        science = Subject.objects.create(
            label="Science", unit=self.unit, unit_name=self.unit.label
        )
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={
                    "block_1": {"subject": "English", "answer": ["A"] * 10},
                    "block_2": {"subject": "Science", "answer": ["A"] * 10},
                }
            ),
        )
        response = self._grade(row, leftOutSubjects=["English"])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"]["missingSubjects"], ["Science"])
        self.assertNotIn(science, self.student.subjects.all())
        self.assertEqual(OmrMark.objects.get().refused_reason, OmrMark.Reason.WRONG_SUBJECT)

    def test_a_name_that_is_not_one_the_class_teaches_is_ignored(self):
        # Only names the server has already called missing can be left out. If any
        # string were accepted, this would be a way to blank off a block the
        # student is recorded as taking — which is not a choice anybody was given.
        row = self._two_subject_row()
        response = self._grade(row, leftOutSubjects=["Maths"])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"]["missingSubjects"], ["English"])
        mark = OmrMark.objects.get()
        self.assertEqual(mark.refused_reason, OmrMark.Reason.WRONG_SUBJECT)
        # Untouched, because nothing was written.
        self.assertEqual(mark.answers["answer_block"]["block_1"]["answer"], ["A"] * 10)

    def test_naming_a_subject_already_on_the_record_does_not_ungrade_anything(self):
        # Same reason, the other end: the student is recorded as taking it, so it
        # was never a missing subject and there is nothing to leave out. Maths has
        # to keep counting.
        row = self._two_subject_row()
        self.student.subjects.add(self.english)
        response = self._grade(row, leftOutSubjects=["Maths"])
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["subjectsLeftOut"], [])
        self.assertEqual(data["subjectsDropped"], [])
        self.assertEqual(OmrMark.objects.get().correct_count, 20)

    def test_the_note_keeps_both_reasons_when_both_kinds_are_left_out(self):
        # One block names a subject the class never offered and another one names
        # a subject it does. They are emptied the same way and said differently,
        # and a long note of the person's own must not push either out.
        other_unit = Unit.objects.create(label="Class 10", public_id="unit-class-10")
        geography = Subject.objects.create(
            label="Geography", unit=other_unit, unit_name=other_unit.label
        )
        row = self._two_subject_row()
        self.exam.answer_keys = {
            "1": {
                "block_1": {"subject": "Maths", "answer": ["A"] * 10},
                "block_2": {"subject": "English", "answer": ["A"] * 10},
                "block_3": {"subject": "Geography", "answer": ["A"] * 10},
            }
        }
        self.exam.save(update_fields=["answer_keys", "updated_at"])
        row.answers = self._sheet(
            answer_block={
                "block_1": {"subject": "Maths", "answer": ["A"] * 10},
                "block_2": {"subject": "English", "answer": ["A"] * 10},
                "block_3": {"subject": "Geography", "answer": ["A"] * 10},
            }
        )
        row.save(update_fields=["answers", "updated_at"])
        response = self._grade(row, leftOutSubjects=["English"])
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["subjectsLeftOut"], ["English"])
        self.assertEqual(data["subjectsDropped"], ["Geography", "English"])
        note = OmrRefusedAction.objects.get().note
        # Both reasons are on the entry together, and it still fits the field.
        self.assertLessEqual(len(note), 255)
        self.assertIn("does not offer", note)
        self.assertIn("record was not changed", note)
        self.assertIn("Geography", note)
        self.assertNotIn(geography, self.student.subjects.all())

    def _movable_row(self):
        """A sheet whose answers were written in the block of another subject.

        Asha takes Maths and Science. Both are on the paper and both are the
        class's to teach, but she filled in Maths and English and left Science
        blank. English is not a subject she takes, so the scan refused the sheet
        for answering a subject that is not hers, and what is actually on the
        paper is her Science written in the English block, sitting beside the
        Science block that should have been filled in and was not.

        The three keys are all different on purpose. It is the only way to tell
        afterwards whether the moved answers were read against the block they
        came from or the block they were moved into, which is the whole question
        this raises.
        """
        science = Subject.objects.create(
            label="Science", unit=self.unit, unit_name=self.unit.label
        )
        self.student.subjects.add(science)
        # On the template as well as on the paper. A block only exists to be
        # graded if the template has the subject on it, so a block put on the
        # sheet alone would be a block nothing is ever read against.
        for subject, start in ((self.english, 11), (science, 21)):
            ExamTemplateSubject.objects.create(
                template=self.template,
                subject=subject,
                total_questions=10,
                starting_number=start,
                per_mcq_marks=Decimal("1"),
            )
        self.exam.capture_paper_totals()
        self.exam.answer_keys = {
            "1": {
                "block_1": {"subject": "Maths", "answer": ["A"] * 10},
                "block_2": {"subject": "English", "answer": ["B"] * 10},
                "block_3": {"subject": "Science", "answer": ["C"] * 10},
            }
        }
        self.exam.save(
            update_fields=["answer_keys", "total_mcq_marks", "updated_at"]
        )
        return self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={
                    "block_1": {"subject": "Maths", "answer": ["A"] * 10},
                    "block_2": {"subject": "English", "answer": ["B"] * 10},
                    "block_3": {"subject": "Science", "answer": []},
                }
            ),
        )

    def _preview(self, row):
        return self.client.post(
            f"/scanning/refused/{row.pk}/subjects-preview",
            {"studentId": str(self.student.pk)},
            format="json",
        )

    def test_the_blocks_a_move_could_be_made_between_are_reported(self):
        # The page has to know which blocks it is allowed to pair up before it
        # offers the pairing, and it cannot work that out from the bubbles: what
        # is on the paper says which subjects were answered, not which block they
        # were written for.
        response = self._preview(self._movable_row())
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        # English is the only block that cannot be the student's own work in a
        # subject they take, and Science is the only one left empty that they do.
        self.assertEqual(
            [(item["block"], item["subject"]) for item in data["transferSources"]],
            [("block_2", "English")],
        )
        self.assertEqual(
            [(item["block"], item["subject"]) for item in data["transferTargets"]],
            [("block_3", "Science")],
        )
        # English is also the block the class teaches that she is short of, so it
        # is still on offer to be put on her record. The move does not replace
        # that question, it sits beside it.
        self.assertEqual(data["addable"], ["English"])

    def test_a_block_answered_for_another_subject_can_be_moved_to_the_one_left_blank(self):
        # The case the move exists for. The sheet was refused because a block
        # answered a subject Asha does not take, but the block she left empty is
        # one she does take, and the answers belong there.
        row = self._movable_row()
        response = self._grade(row, transfers=[{"from": "block_2", "to": "block_3"}])
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(
            data["transfersApplied"], [{"from": "English", "to": "Science"}]
        )
        blocks = OmrMark.objects.get().answers["answer_block"]
        # The answers are in the block they were moved to, and the block they came
        # from is empty. The subject names did not travel with them: a block is
        # still the subject it was printed as, so the mark says which subject each
        # set of answers was read as.
        self.assertEqual(blocks["block_3"]["answer"], ["B"] * 10)
        self.assertEqual(blocks["block_3"]["subject"], "Science")
        self.assertEqual(blocks["block_2"]["answer"], [])
        self.assertEqual(blocks["block_2"]["subject"], "English")

    def test_the_moved_answers_are_read_against_the_block_they_were_moved_into(self):
        # If they were still read against the block they came from, all ten would
        # be right. They are all wrong, which is the only way to show the move did
        # not carry the old subject's key along with it.
        row = self._movable_row()
        self._grade(row, transfers=[{"from": "block_2", "to": "block_3"}])
        mark = OmrMark.objects.get()
        self.assertEqual(mark.correct_count, 10)
        self.assertEqual(mark.wrong_count, 10)
        self.assertEqual(Decimal(mark.marks_obtained), Decimal("10"))
        # Science is on the mark because she is recorded as taking it and it was
        # answered. English is not, because she is not recorded as taking it.
        self.assertIn("Science", mark.subject_marks)
        self.assertNotIn("English", mark.subject_marks)

    def test_the_block_the_answers_came_from_is_left_out_of_the_mark(self):
        # Moving the answers is what leaves the block empty, and an empty block
        # for a subject she does not take cannot stay on her mark. So the move
        # settles that block the same way as naming it, without asking twice:
        # her record is still exactly as it was.
        row = self._movable_row()
        response = self._grade(row, transfers=[{"from": "block_2", "to": "block_3"}])
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["subjectsLeftOut"], ["English"])
        self.assertEqual(data["subjectsDropped"], ["English"])
        self.assertNotIn(self.english, self.student.subjects.all())
        # Taken as a record of what was decided, because a mark is not left to be
        # read off a paper that no longer looks the way the mark was made.
        action = OmrRefusedAction.objects.get()
        self.assertEqual(action.subjects_added, [])
        self.assertIn("moved the English answers into Science", action.note)

    def test_answers_cannot_be_moved_into_a_block_that_was_already_answered(self):
        # That block has already been credited to its own subject. Putting a
        # second set of answers in it would count one subject twice, and there is
        # nothing on the sheet to suggest which of the two was the real one.
        row = self._movable_row()
        response = self._grade(row, transfers=[{"from": "block_2", "to": "block_1"}])
        self.assertEqual(response.status_code, 400)
        self.assertIn("blank block", response.json()["message"])
        # Refused before anything was written, so the sheet is still a sheet
        # somebody can come back to.
        self.assertEqual(
            OmrMark.objects.get().refused_reason, OmrMark.Reason.WRONG_SUBJECT
        )
        self.assertEqual(OmrRefusedAction.objects.count(), 0)

    def test_answers_cannot_be_moved_out_of_a_block_the_student_does_take(self):
        # Maths is her own work in a subject she takes. Reading it as another
        # subject's would be moving a mark that was already right, which is a
        # correction of a result and belongs on the result sheet.
        row = self._movable_row()
        response = self._grade(row, transfers=[{"from": "block_1", "to": "block_3"}])
        self.assertEqual(response.status_code, 400)
        self.assertIn("does not take", response.json()["message"])
        self.assertEqual(OmrRefusedAction.objects.count(), 0)

    def test_answers_cannot_be_moved_into_a_block_with_no_answer_key(self):
        # The one thing a moved block cannot do without. Its answers are read
        # against the key belonging to the block they were moved into, so a block
        # with no key would take the answers and score every one of them zero,
        # with nothing on the sheet or the mark to say so.
        row = self._movable_row()
        self.exam.answer_keys = {
            "1": {
                "block_1": {"subject": "Maths", "answer": ["A"] * 10},
                "block_2": {"subject": "English", "answer": ["B"] * 10},
            }
        }
        self.exam.save(update_fields=["answer_keys", "updated_at"])
        response = self._grade(row, transfers=[{"from": "block_2", "to": "block_3"}])
        self.assertEqual(response.status_code, 400)
        self.assertIn("answer key", response.json()["message"])
        # And it is not offered in the first place.
        self.assertEqual(self._preview(row).json()["data"]["transferTargets"], [])

    def test_answers_cannot_be_moved_between_blocks_that_do_not_line_up(self):
        # Ten answers read against five questions is not a mark under a different
        # heading, it is a mark of a paper nobody sat.
        row = self._movable_row()
        self.exam.answer_keys["1"]["block_3"] = {
            "subject": "Science",
            "answer": ["C"] * 5,
        }
        self.exam.save(update_fields=["answer_keys", "updated_at"])
        response = self._grade(row, transfers=[{"from": "block_2", "to": "block_3"}])
        self.assertEqual(response.status_code, 400)
        self.assertIn("do not line up", response.json()["message"])
        self.assertEqual(OmrRefusedAction.objects.count(), 0)

    def test_one_block_cannot_be_moved_twice(self):
        # Two moves sharing a block would either empty the same answers twice or
        # fill two subjects with one set of answers, and neither is a thing a
        # person meant to ask for.
        row = self._movable_row()
        response = self._grade(
            row,
            transfers=[
                {"from": "block_2", "to": "block_3"},
                {"from": "block_2", "to": "block_1"},
            ],
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("only be used in one move", response.json()["message"])
        self.assertEqual(OmrRefusedAction.objects.count(), 0)

    def test_a_move_that_names_a_block_the_sheet_does_not_have_is_refused(self):
        # The page sends what it was given. A block that is not on the sheet is
        # either a sheet changed since the page was opened or a caller naming
        # something it cannot see, and neither may be written.
        row = self._movable_row()
        response = self._grade(row, transfers=[{"from": "block_9", "to": "block_3"}])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["errors"], {"transfers": "block_9 cannot be moved from"}
        )
        self.assertEqual(OmrRefusedAction.objects.count(), 0)

    def test_asking_for_a_move_nothing_at_all_grades_the_sheet_as_it_would_have_been(self):
        # Anything that is not a list of moves is read as no moves asked for,
        # which is the answer that leaves the sheet as it was rather than a
        # half-made mark.
        row = self._movable_row()
        response = self._grade(row, transfers="block_2")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"], {"missingSubjects": ["English"]})
        self.assertEqual(
            OmrMark.objects.get().refused_reason, OmrMark.Reason.WRONG_SUBJECT
        )

    def test_a_subject_this_class_does_not_teach_is_left_out_and_says_so(self):
        # Not this class's subject at all, so it is not the student's to answer.
        # The rest of the sheet is still good, and refusing the whole thing over
        # one block nobody can account for makes a mistyped row a dead end.
        self.english.unit = None
        self.english.unit_name = ""
        self.english.save(update_fields=["unit", "unit_name"])
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={"block_1": {"subject": "English", "answer": ["A"] * 10}}
            ),
        )
        response = self._grade(row)
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["subjectsDropped"], ["English"])
        # Not added to the student either: the class does not teach it, so
        # nothing about Asha changes.
        self.assertNotIn(self.english, self.student.subjects.all())
        self.assertEqual(OmrRefusedAction.objects.get().subjects_dropped, ["English"])

    def test_a_left_out_subject_is_emptied_off_the_sheet(self):
        # The block is emptied, not just left out of the mark: a mark smaller
        # than the paper is only explainable if the paper still shows what was
        # written on it. The subject name stays so it can be seen which block.
        self.english.unit = None
        self.english.unit_name = ""
        self.english.save(update_fields=["unit", "unit_name"])
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={"block_1": {"subject": "English", "answer": ["A"] * 10}}
            ),
        )
        self._grade(row)
        block = OmrMark.objects.get().answers["answer_block"]["block_1"]
        self.assertEqual(block["subject"], "English")
        self.assertEqual(block["answer"], [])

    def test_the_subject_split_is_reported_before_anything_is_written(self):
        # The page has to know which button to offer before anything is pressed,
        # and it must not have to guess which of the two this class teaches.
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={"block_1": {"subject": "English", "answer": ["A"] * 10}}
            ),
        )
        response = self.client.post(
            f"/scanning/refused/{row.pk}/subjects-preview",
            {"studentId": str(self.student.pk)},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["addable"], ["English"])
        # Named the way the page can act on it: this id goes into the link to the
        # student's own page, where the subject actually gets added.
        self.assertEqual(data["studentId"], str(self.student.pk))
        self.assertEqual(data["dropped"], [])
        # Reading it changes nothing.
        self.assertNotIn(self.english, self.student.subjects.all())
        self.assertEqual(OmrMark.objects.get().refused_reason, OmrMark.Reason.WRONG_SUBJECT)

    def test_the_subject_split_reports_what_the_class_does_not_teach(self):
        self.english.unit = None
        self.english.unit_name = ""
        self.english.save(update_fields=["unit", "unit_name"])
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={"block_1": {"subject": "English", "answer": ["A"] * 10}}
            ),
        )
        response = self.client.post(
            f"/scanning/refused/{row.pk}/subjects-preview",
            {"studentId": str(self.student.pk)},
            format="json",
        )
        data = response.json()["data"]
        self.assertEqual(data["addable"], [])
        self.assertEqual(data["dropped"], ["English"])

    def test_the_split_needs_a_student_it_can_name(self):
        # The roll on the sheet is the answer when the row carries no student,
        # so an empty body is only a failure when the roll names nobody. A row
        # with a student of its own never needs the body at all.
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            student=None,
            scanned_roll="not-a-roll",
            answers=self._sheet(
                answer_block={"block_1": {"subject": "English", "answer": ["A"] * 10}}
            ),
        )
        response = self.client.post(
            f"/scanning/refused/{row.pk}/subjects-preview", {}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("studentId", response.json()["errors"])

    def test_a_left_out_subject_does_not_count_towards_the_mark(self):
        # The point of leaving it out: the marks on a mark have to be marks out of
        # what was actually read. If the dropped block were scored, the student
        # would be credited with answers to a paper nobody can account for.
        self.english.unit = None
        self.english.unit_name = ""
        self.english.save(update_fields=["unit", "unit_name"])
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={"block_1": {"subject": "English", "answer": ["A"] * 10}}
            ),
        )
        self._grade(row)
        mark = OmrMark.objects.get()
        self.assertEqual(mark.correct_count, 0)
        self.assertEqual(mark.wrong_count, 0)

    def test_a_left_out_subject_is_named_in_the_note(self):
        # A mark smaller than the paper with nothing to explain it is the one
        # thing a person reading this later cannot make sense of.
        self.english.unit = None
        self.english.unit_name = ""
        self.english.save(update_fields=["unit", "unit_name"])
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={"block_1": {"subject": "English", "answer": ["A"] * 10}}
            ),
        )
        self._grade(row)
        note = OmrRefusedAction.objects.get().note
        self.assertIn("English", note)
        self.assertIn("does not offer", note)

    def test_a_subject_of_another_class_is_left_out(self):
        # Same label, different class. A Class 10 student is not taught whatever
        # a Class 9 happened to call English, and matching on the name alone
        # would put it on Asha's record.
        other_unit = Unit.objects.create(label="Class 10", public_id="unit-class-10")
        self.english.unit = other_unit
        self.english.unit_name = other_unit.label
        self.english.save(update_fields=["unit", "unit_name"])
        row = self._refuse(
            reason=OmrMark.Reason.WRONG_SUBJECT,
            answers=self._sheet(
                answer_block={"block_1": {"subject": "English", "answer": ["A"] * 10}}
            ),
        )
        self._grade(row)
        self.assertEqual(OmrRefusedAction.objects.get().subjects_dropped, ["English"])
        self.assertNotIn(self.english, self.student.subjects.all())

    def test_adding_a_subject_does_not_silently_add_a_second_one(self):
        # Maths is already on the record, so it must not be added a second time
        # into a duplicate subject row that the student would be counted twice on.
        row = self._refuse()
        self._grade(row)
        self.assertEqual(Subject.objects.filter(label="Maths").count(), 1)
        self.assertEqual(OmrRefusedAction.objects.get().subjects_added, [])


    def test_every_fix_is_written_down_with_who_did_it(self):
        # The mark only keeps its current state, so without this a corrected
        # sheet and the one it replaced would be indistinguishable afterwards.
        row = self._refuse()
        self._grade(row)
        action = OmrRefusedAction.objects.get()
        self.assertEqual(action.actor, self.admin)
        self.assertEqual(action.student, self.student)
        self.assertEqual(action.exam, self.exam)
        self.assertEqual(action.reason_before, OmrMark.Reason.NO_STUDENT)
        self.assertIsNone(action.reason_after)
        self.assertEqual(action.scanned_roll, "7")
        # Nothing was left out of this one, so there is no reason to record and
        # the field is empty rather than holding a placeholder nobody wrote.
        self.assertEqual(action.note, "")

    def test_the_trail_outlives_the_mark_it_describes(self):
        # A mark can be deleted. The record of the decision has to survive that,
        # or the audit trail only lasts as long as the thing it audits.
        row = self._refuse()
        self._grade(row)
        OmrMark.objects.all().delete()
        action = OmrRefusedAction.objects.get()
        self.assertIsNone(action.refused)
        self.assertEqual(action.student, self.student)

    def test_an_already_graded_sheet_is_not_graded_again(self):
        # Re-grading live marks is a second opinion on the result, which belongs
        # on the result sheet, not on a page of things the scanner could not read.
        mark = OmrMark.objects.create(
            exam=self.exam, student=self.student, question_set="1", refused_reason=None
        )
        response = self.client.post(f"/scanning/refused/{mark.pk}/grade", {}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("already graded", response.json()["message"])

    def test_a_sheet_naming_an_exam_that_is_gone_says_so(self):
        # There is no key and no paper config to grade against, so the sheet has
        # to go back to the scanner rather than be invented into a mark here.
        row = self._refuse(exam=None, scanned_exam_id=999999)
        response = self._grade(row)
        self.assertEqual(response.status_code, 400)
        self.assertIn("no longer exists", response.json()["message"])

    def test_a_sheet_nothing_could_be_read_against_is_not_graded_at_all(self):
        # The key is gone by the time the admin gets to the row. Correcting the
        # student must not turn a sheet nothing could be read from into a mark of
        # zero on the record, so the row is left refused and the admin is told to
        # fill the key first.
        self.exam.answer_keys = {}
        self.exam.save(update_fields=["answer_keys"])
        row = self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT)
        response = self._grade(row)
        self.assertEqual(response.status_code, 400, response.json().get("message"))
        self.assertIn("no answer key", response.json()["message"])
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)

    def test_a_blank_sheet_is_graded_as_the_zero_it_is(self):
        # The key is there and the sheet is simply empty of answers. That is the
        # student's answer, not a sheet that could not be read, so it settles as
        # a mark of zero rather than staying refused with nobody able to fix it.
        row = self._refuse(refused_reason=OmrMark.Reason.NO_STUDENT)
        row.answers = {"answer_block": {"block_1": {"subject": "Maths", "answer": []}}}
        row.save(update_fields=["answers"])
        self.assertEqual(self._grade(row).status_code, 200)
        settled = OmrMark.objects.get(pk=row.pk)
        self.assertIsNone(settled.refused_reason)
        self.assertTrue(settled.evaluated_by_omr)

    def test_a_teacher_cannot_settle_a_sheet(self):
        # Settling a sheet is an admin's call, same as reading the list.
        staff = User.objects.create_user("teach", "pw", name="Teach", role=User.Role.TEACHER)
        self.client.force_authenticate(staff)
        row = self._refuse()
        self.assertEqual(self._grade(row).status_code, 403)
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)

    def test_the_scanning_module_has_to_be_on(self):
        Subscription.objects.update(enabled_modules=["core"])
        cache.clear()
        row = self._refuse()
        self.assertEqual(self._grade(row).status_code, 403)
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)


class RefusedSheetEditTests(TestCase):
    """Correcting the bubbles on a refused sheet, and the paper behind them.

    A scan is refused for plenty of reasons, and one of them is simply that it
    read a bubble wrong: a tick on the wrong question, an option that came out
    blank, a block nobody filled that was filled on the paper. Those are fixed by
    hand, with the paper in front of the person, and the corrected sheet is what
    gets graded.

    The correction is sent as the whole sheet rather than as a list of changed
    questions, because an untick and a tick are the same kind of change and a
    list of edits cannot tell them apart. It is read *into* the stored sheet, so
    the thing that gets graded is a paper the scan found, with a person's
    corrections on it — never a paper a caller sent from somewhere else.
    """

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.admin = User.objects.create_user(
            "sheet-admin", "pw", name="Admin", role=User.Role.ADMIN
        )
        self.client.force_authenticate(self.admin)
        self.unit = Unit.objects.create(label="Class")
        self.maths = Subject.objects.create(
            label="Maths", unit=self.unit, unit_name=self.unit.label
        )
        self.template = ExamTemplate.objects.create(
            name="Paper",
            omr_set="1",
            rows=10,
            options_per_row=4,
            option_labels=["A", "B", "C", "D"],
        )
        ExamTemplateSubject.objects.create(
            template=self.template,
            subject=self.maths,
            total_questions=10,
            starting_number=1,
            per_mcq_marks=Decimal("1"),
        )
        self.student = Student.objects.create(
            name="Asha", roll=7, unit=self.unit
        )
        self.student.subjects.add(self.maths)
        self.exam = Exam.objects.create(
            exam_name="Mid",
            unit=self.unit,
            exam_date=date(2026, 1, 1),
            template=self.template,
        )
        self.exam.capture_paper_totals()
        # Two questions wrong so a corrected tick and an uncorrected wrong answer
        # can be told apart afterwards by which number they score under.
        self.exam.answer_keys = {
            "1": {"block_1": {"subject": "Maths", "answer": ["A"] * 8 + ["B", "B"]}}
        }
        self.exam.save(update_fields=["answer_keys", "total_mcq_marks", "updated_at"])

    def _refuse(self, answers=None):
        return OmrMark.objects.create(
            exam=self.exam,
            student=None,
            question_set="1",
            roll=7,
            student_name="",
            answer_name="scan-7.png",
            answers=answers
            or {
                "exam_id": self.exam.pk,
                "roll": 7,
                "set": "A",
                "answer_name": "scan-7.png",
                # The scan put B on question 9 where the key says A.
                "answer_block": {
                    "block_1": {"subject": "Maths", "answer": ["A"] * 8 + ["B", "A"]}
                },
            },
            refused_reason=OmrMark.Reason.WRONG_SUBJECT,
            scanned_roll="7",
        )

    def _grade(self, row, **body):
        return self.client.post(f"/scanning/refused/{row.pk}/grade", body, format="json")

    def _paper(self, row):
        return self.client.get(f"/scanning/refused/{row.pk}/sheet")

    def _edited(self, cells):
        """The corrected sheet, in the shape the page sends it in."""
        return {
            "exam_id": self.exam.pk,
            "set": "1",
            "answer_block": {"block_1": {"subject": "Maths", "answer": cells}},
        }

    def test_the_paper_comes_back_as_the_was_scanned_one_cell_per_question(self):
        # The refused list flattens a block's bubbles into a string, which is a
        # row's worth of detail and not a paper's. This is the other shape: one
        # cell per question, with the numbers the block occupies, so the sheet can
        # be drawn the way it was printed and a bubble can be unticked.
        response = self._paper(self._refuse())
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["rowId"], OmrMark.objects.get().pk)
        self.assertEqual(data["set"], "1")
        (block,) = data["blocks"]
        self.assertEqual(block["key"], "block_1")
        self.assertEqual(block["subject"], "Maths")
        self.assertEqual((block["start"], block["end"], block["count"]), (1, 10, 10))
        self.assertEqual(len(block["answers"]), 10)
        self.assertEqual(block["answered"], 10)

    def test_a_block_nobody_filled_is_still_shown_in_full(self):
        # A block of a subject the student takes sitting empty is how a misplaced
        # answer gets noticed, so it is sent with a cell for every question rather
        # than left off the paper because it has no bubbles on it.
        english = Subject.objects.create(
            label="English", unit=self.unit, unit_name=self.unit.label
        )
        ExamTemplateSubject.objects.create(
            template=self.template,
            subject=english,
            total_questions=10,
            starting_number=11,
            per_mcq_marks=Decimal("1"),
        )
        self.exam.capture_paper_totals()
        self.exam.answer_keys["1"]["block_2"] = {
            "subject": "English",
            "answer": ["A"] * 10,
        }
        self.exam.save(update_fields=["answer_keys", "updated_at"])
        row = self._refuse(
            answers={
                "exam_id": self.exam.pk,
                "roll": 7,
                "set": "A",
                "answer_name": "scan-7.png",
                "answer_block": {
                    "block_1": {"subject": "Maths", "answer": ["A"] * 10},
                    "block_2": {"subject": "English", "answer": []},
                },
            }
        )
        response = self._paper(row)
        self.assertEqual(response.status_code, 200)
        blocks = {b["key"]: b for b in response.json()["data"]["blocks"]}
        self.assertEqual(blocks["block_2"]["answers"], [""] * 10)
        self.assertEqual(blocks["block_2"]["answered"], 0)

    def test_a_corrected_bubble_is_what_gets_graded(self):
        # The scan read B onto question 9 where the key says A. Correcting it by
        # hand has to change the mark, and the mark has to say the sheet was
        # corrected — a mark graded from a corrected paper that reads like one
        # graded from the scan is a mark nobody can account for later.
        row = self._refuse()
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", "B"]))
        self.assertEqual(response.status_code, 200, response.json().get("message"))
        data = response.json()["data"]
        # Question 9 is now what the key says, so it is right: the correction is
        # visible in the mark, not only claimed in the mark's history.
        self.assertTrue(data["answersEdited"])
        mark = OmrMark.objects.get(pk=row.pk)
        self.assertEqual((mark.correct_count, mark.wrong_count, mark.skipped_count), (10, 0, 0))
        self.assertEqual(Decimal(mark.marks_obtained), Decimal("10"))
        action = OmrRefusedAction.objects.get()
        self.assertIn("corrected by hand", action.note)
        self.assertIsNone(OmrMark.objects.get(pk=row.pk).refused_reason)

    def test_a_unticked_bubble_is_graded_as_blank(self):
        # The other half of a correction. The scan read an answer onto question
        # 10 where the student filled nothing, and the right mark is the one that
        # counts a blank, not the one that credits a bubble nobody filled.
        row = self._refuse()
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", ""]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["data"]["answersEdited"])
        mark = OmrMark.objects.get(pk=row.pk)
        # The untick is the whole point: question 10 was scanned as A, which the
        # key does not have, so it was wrong. Blank, it is simply not answered —
        # one fewer wrong answer and one more skip, and the mark is not the same
        # number for a different reason.
        self.assertEqual((mark.correct_count, mark.wrong_count, mark.skipped_count), (9, 0, 1))
        # And the mark itself moves, which is the thing a person is here for.
        self.assertEqual(Decimal(mark.marks_obtained), Decimal("9"))

    def test_a_sheet_with_no_corrections_is_graded_exactly_as_it_would_have_been(self):
        # Sending the sheet back exactly as it was scanned is a sheet that was
        # looked at, not one that was corrected, and must not be recorded as one.
        # A mark that says it came off a corrected paper when nobody corrected
        # anything is a mark with a story attached that is not true — and the
        # history is what somebody reads when they ask why this mark is odd.
        row = self._refuse()
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", "A"]))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["data"]["answersEdited"])
        mark = OmrMark.objects.get(pk=row.pk)
        # The mark is the one the scan alone would have produced.
        self.assertEqual((mark.correct_count, mark.wrong_count), (9, 1))
        action = OmrRefusedAction.objects.get()
        self.assertNotIn("corrected by hand", action.note)

    def test_a_correction_put_back_the_way_the_scan_read_it_is_not_a_correction(self):
        # Ticking a bubble and then unticking it again leaves the paper as the
        # scan left it. The person holding it can do that by accident, and the
        # paper is the record of what was on it, not of how long it was open.
        row = self._refuse()
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", "A"]))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["data"]["answersEdited"])
        self.assertNotIn("corrected by hand", OmrRefusedAction.objects.get().note)

    def test_two_bubbles_where_the_paper_takes_one_is_refused(self):
        # The paper has room for one answer per question, so a cell holding two is
        # a paper the scanner did not read rather than a correction. Which of the
        # two was meant is something only the person holding the sheet can say,
        # and they say it by ticking one rather than by sending both.
        row = self._refuse()
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", "A-B"]))
        self.assertEqual(response.status_code, 400)
        self.assertIn("only one answer", response.json()["message"])
        # And the row is left refused, because a refused save is not a save.
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)

    def test_a_block_the_scan_read_as_blank_can_be_filled_in_by_hand(self):
        # The commonest thing on a refused sheet: the paper is full and the scan
        # came back with nothing on it. The page draws the bubbles anyway, from the
        # letters the paper was printed with, so refusing the correction would leave
        # the one block a person is standing over with no way to write on it.
        row = self._refuse(
            answers={
                "exam_id": self.exam.pk,
                "roll": 7,
                "set": "A",
                "answer_name": "scan-7.png",
                "answer_block": {
                    "multiple_answer": "no",
                    "block_1": {"subject": "Maths", "answer": [""] * 10},
                },
            }
        )
        response = self._grade(row, editedSheet=self._edited(["A"] * 10))
        self.assertEqual(response.status_code, 200)
        mark = OmrMark.objects.get(pk=row.pk)
        # What was written is what is graded, and the blank scan left no trace of
        # its own over it.
        self.assertEqual(
            mark.answers["answer_block"]["block_1"]["answer"], ["A"] * 10
        )
        self.assertEqual((mark.correct_count, mark.wrong_count), (8, 2))

    def test_a_tick_can_be_moved_onto_a_bubble_the_scan_never_read(self):
        # The wrong-bubble case: the scan read A where the paper says C, and only A
        # is on the stored sheet. Letters allowed in are read off the paper, so
        # reading them off the scan would refuse every correction to a bubble the
        # scanner happened to miss — which is the correction the page is for.
        row = self._refuse()
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", "C"]))
        self.assertEqual(response.status_code, 200)
        mark = OmrMark.objects.get(pk=row.pk)
        self.assertEqual(mark.answers["answer_block"]["block_1"]["answer"][-1], "C")

    def test_a_bubble_the_paper_was_not_printed_with_is_still_refused(self):
        # Validating against the paper is not the same as accepting anything: this
        # paper has four bubbles per question, so a fifth letter cannot be what the
        # student filled and is a typo rather than a mark.
        row = self._refuse()
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", "Z"]))
        self.assertEqual(response.status_code, 400)
        self.assertIn("not one of the bubbles", response.json()["message"])
        self.assertIn("A, B, C, D", response.json()["message"])

    def test_a_letter_is_checked_against_the_bubbles_the_page_drew(self):
        # A template whose stored labels do not cover its bubbles — a legacy row, or
        # one saved half-finished — still has one printed letter per bubble, and the
        # page draws all four of them. Reading the two stored letters instead would
        # refuse a correction to a bubble that is plainly there to be seen, which is
        # the correction the page exists to accept.
        self.template.option_labels = ["A", "B"]
        self.template.save(update_fields=["option_labels"])
        row = self._refuse()
        # The paper is drawn with four bubbles...
        paper = self._paper(row).json()["data"]
        self.assertEqual(paper["blocks"][0]["optionLabels"], ["A", "B", "C", "D"])
        # ...so a tick on the fourth one is a correction, not an impossible answer.
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", "D"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            OmrMark.objects.get(pk=row.pk).answers["answer_block"]["block_1"]["answer"][-1],
            "D",
        )

    def test_two_bubbles_where_the_paper_takes_two_are_kept(self):
        # The same two bubbles on a paper printed with two per question are the
        # correction, not a double fill. The flag is written beside the blocks,
        # because it is a fact about the whole paper, so a reader that asks the
        # block instead answers no every time and refuses a correction the paper
        # invited — on exactly the questions where a correction is most needed.
        row = self._refuse(
            answers={
                "exam_id": self.exam.pk,
                "roll": 7,
                "set": "A",
                "answer_name": "scan-7.png",
                "answer_block": {
                    "multiple_answer": "yes",
                    "block_1": {"subject": "Maths", "answer": ["A"] * 8 + ["B", "A"]},
                },
            }
        )
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", "A-B"]))
        self.assertEqual(response.status_code, 200)
        mark = OmrMark.objects.get(pk=row.pk)
        # Both bubbles are kept as sent, which is the whole claim of this test.
        self.assertEqual(mark.answers["answer_block"]["block_1"]["answer"][-1], "A-B")

    def test_a_paper_that_cannot_say_it_takes_two_still_takes_one(self):
        # No flag at all is not permission: a sheet written before the flag
        # existed, or by something that never set it, is read as one bubble per
        # question, because a second bubble that the paper did not invite has no
        # meaning anybody can guess.
        row = self._refuse(
            answers={
                "exam_id": self.exam.pk,
                "roll": 7,
                "set": "A",
                "answer_name": "scan-7.png",
                "answer_block": {
                    "block_1": {"subject": "Maths", "answer": ["A"] * 8 + ["B", "A"]},
                },
            }
        )
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", "A-B"]))
        self.assertEqual(response.status_code, 400)
        self.assertIn("only one answer", response.json()["message"])

    def test_every_question_on_the_block_is_read_and_not_only_the_first(self):
        # The read walks the whole block, so a correction late on the sheet is
        # graded like one at the top of it. A reader that stopped at the first
        # answer it saw would accept a short block and grade the paper off the
        # wrong number of questions, which is a mark that cannot be reproduced
        # from the sheet that produced it.
        row = self._refuse()
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["B", "B"]))
        self.assertEqual(response.status_code, 200)
        mark = OmrMark.objects.get(pk=row.pk)
        self.assertEqual(len(mark.answers["answer_block"]["block_1"]["answer"]), 10)
        self.assertEqual((mark.correct_count, mark.wrong_count, mark.skipped_count), (10, 0, 0))

    def test_a_block_the_paper_does_not_have_cannot_be_added_by_an_edit(self):
        # A correction is a correction of what is written on the paper. A block
        # that is not on it changes which questions are being answered, which is
        # a different thing, and one that would put answers on a paper that has
        # no such block.
        row = self._refuse()
        response = self._grade(
            row,
            editedSheet={
                "exam_id": self.exam.pk,
                "set": "1",
                "answer_block": {
                    "block_1": {"subject": "Maths", "answer": ["A"] * 10},
                    "block_9": {"subject": "Extra", "answer": ["A"] * 10},
                },
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("block_9", response.json()["message"])
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)
        self.assertEqual(OmrRefusedAction.objects.count(), 0)

    def test_a_block_left_out_of_the_edit_keeps_the_scanned_answers(self):
        # Not every block has to be corrected, and one that is not named keeps
        # what the scan read. Silently blanking it would be a correction nobody
        # made, and it would show up as a mark smaller than the paper.
        row = self._refuse()
        response = self._grade(
            row,
            editedSheet={
                "exam_id": self.exam.pk,
                "set": "1",
                "answer_block": {
                    "block_1": {"subject": "Maths", "answer": ["A"] * 8 + ["B", "A"]}
                },
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            OmrMark.objects.get(pk=row.pk).answers["answer_block"]["block_1"]["answer"],
            ["A"] * 8 + ["B", "A"],
        )

    def test_a_block_sent_with_a_different_number_of_questions_is_refused(self):
        # A block with more or fewer cells than the paper has would shift every
        # answer after it, so the tick that was meant for question 2 would land
        # on question 3. That is a different paper, not a corrected one.
        row = self._refuse()
        response = self._grade(row, editedSheet=self._edited(["A"] * 8))
        self.assertEqual(response.status_code, 400)
        self.assertIn("8 answers", response.json()["message"])
        self.assertIn("10 questions", response.json()["message"])
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)

    def test_a_cell_that_is_not_an_option_of_this_paper_is_refused(self):
        # Four options a row means a bubble can only be one of them. A cell
        # holding something else is not a bubble anybody could have filled in,
        # and reading it as an answer would score a mark against a question that
        # has no such choice.
        row = self._refuse()
        response = self._grade(row, editedSheet=self._edited(["A"] * 8 + ["Z", "A"]))
        self.assertEqual(response.status_code, 400)
        self.assertIn("'Z'", response.json()["message"])
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)
        self.assertEqual(OmrRefusedAction.objects.count(), 0)

    def test_an_edit_with_no_answer_block_on_it_is_refused(self):
        # A sheet that is not a sheet. There is nothing to read corrections out
        # of, and treating it as no corrections would grade the scan while the
        # page believes it graded a corrected paper.
        row = self._refuse()
        response = self._grade(row, editedSheet={"exam_id": self.exam.pk, "set": "1"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"], {"sheet": "no answer block"})

    def test_a_teacher_can_read_the_paper_but_not_settle_it(self):
        # Reading a sheet shows a student's answered bubbles, so it is the same
        # gate as the list. Changing one is not.
        row = self._refuse()
        staff = User.objects.create_user("teach", "pw", name="Teach", role=User.Role.TEACHER)
        self.client.force_authenticate(staff)
        self.assertEqual(self._paper(row).status_code, 403)
        self.assertEqual(
            self._grade(row, editedSheet=self._edited(["A"] * 10)).status_code, 403
        )
        self.assertIsNotNone(OmrMark.objects.get(pk=row.pk).refused_reason)

    def test_the_paper_says_which_sets_the_exam_has(self):
        # The set is written on the paper in the same hand as the answers, and a
        # scanner refusing to read it is a refusal somebody can only settle by
        # looking. So the sets go out with the paper: the page offers the exam's own
        # rather than guessing, and a set with no key behind it is recognisable
        # before it is chosen rather than as a paper of zeroes afterwards.
        self.exam.total_sets = 3
        self.exam.save(update_fields=["total_sets", "updated_at"])
        data = self._paper(self._refuse()).json()["data"]
        self.assertEqual(
            data["sets"],
            [
                {"name": "1", "hasKey": True},
                {"name": "2", "hasKey": False},
                {"name": "3", "hasKey": False},
            ],
        )

    def test_the_paper_keeps_the_set_the_scanner_wrote(self):
        # `set` reads as nothing for a set this exam does not have, which is one
        # refusal, and is nothing for an empty set bubble, which is another. The
        # raw claim comes out beside it so the page can say which it is looking at
        # rather than showing the same blank for two different faults.
        row = self._refuse()
        row.question_set = "E"
        row.save(update_fields=["question_set", "updated_at"])
        data = self._paper(row).json()["data"]
        self.assertEqual(data["set"], "")
        self.assertEqual(data["scannedSet"], "E")
        # And the set is still offered: it is the paper's claim, and the person
        # holding the paper is the one who can say which set it really is.
        self.assertIn({"name": "1", "hasKey": True}, data["sets"])

    def test_a_sheet_is_graded_against_the_set_the_person_chose(self):
        # The whole reason the set is editable on the paper page. A sheet refused
        # because the scan read the wrong set bubble is settled by reading the
        # paper, and that reading is what has to reach the mark — grading the
        # row's own set instead would throw away the only correction made on it.
        self.exam.total_sets = 2
        self.exam.answer_keys = {
            **self.exam.answer_keys,
            "2": {"block_1": {"subject": "Maths", "answer": ["B"] * 10}},
        }
        self.exam.save(update_fields=["total_sets", "answer_keys", "updated_at"])
        row = self._refuse()
        response = self._grade(row, set="2")
        self.assertEqual(response.status_code, 200, response.json().get("message"))
        self.assertEqual(response.json()["data"]["set"], "2")
        mark = OmrMark.objects.get(pk=row.pk)
        # Written onto the row, so the mark on the student's record says which key
        # read it rather than which one the scan claimed.
        self.assertEqual(mark.question_set, "2")
        # And it is the mark that key gives: only question 9 was answered B, which
        # is the sole answer set 2's key calls right. Set 1's key would have called
        # nine of the ten right, so the number itself says which key was read.
        self.assertEqual(mark.correct_count, 1)
        self.assertEqual(OmrRefusedAction.objects.get().question_set, "2")

    def test_the_move_targets_offered_are_the_ones_the_set_allows(self):
        # Which blocks a set of answers can be read into depends on which of them
        # hold a key for the set being graded, so the pairing on offer has to be the
        # one asked about for that set. A pairing worked out against the row's own
        # set would be refused at the point of grading, after the person had filled
        # it in.
        english = Subject.objects.create(
            label="English", unit=self.unit, unit_name=self.unit.label
        )
        ExamTemplateSubject.objects.create(
            template=self.template,
            subject=english,
            total_questions=10,
            starting_number=11,
            per_mcq_marks=Decimal("1"),
        )
        # Taken and left blank, which is the only shape a block can be moved into:
        # a block of the student's own work with nowhere to put it.
        self.student.subjects.add(english)
        self.exam.capture_paper_totals()
        # Set 2 has a key for English and set 1 does not.
        self.exam.total_sets = 2
        self.exam.answer_keys = {
            **self.exam.answer_keys,
            "2": {"block_2": {"subject": "English", "answer": ["A"] * 10}},
        }
        self.exam.save(update_fields=["total_sets", "answer_keys", "updated_at"])
        row = self._refuse(
            answers={
                "exam_id": self.exam.pk,
                "roll": 7,
                "set": "1",
                "answer_block": {
                    "block_1": {"subject": "Maths", "answer": ["A"] * 10},
                    "block_2": {"subject": "English", "answer": []},
                },
            }
        )
        preview = self.client.post(
            f"/scanning/refused/{row.pk}/subjects-preview",
            {"studentId": str(self.student.pk), "set": "2"},
            format="json",
        )
        self.assertEqual(preview.status_code, 200, preview.json().get("message"))
        data = preview.json()["data"]
        self.assertEqual(data["set"], "2")
        self.assertEqual(
            [item["subject"] for item in data["transferTargets"]], ["English"]
        )
        # And the same sheet asked about the row's own set has nowhere to move to,
        # because nothing there holds a key for it.
        other = self.client.post(
            f"/scanning/refused/{row.pk}/subjects-preview",
            {"studentId": str(self.student.pk)},
            format="json",
        )
        self.assertEqual(other.json()["data"]["transferTargets"], [])

    def test_the_paper_of_a_row_that_is_not_there_is_a_404(self):
        self.assertEqual(
            self.client.get("/scanning/refused/9999/sheet").status_code, 404
        )


class RefusedCountsViewTests(TestCase):
    """The exam list needs every exam's total in one request."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        for key, name, category in (
            ("scanning", "Scanning", Module.Category.SCANNING),
            ("core", "Admin Core", Module.Category.ACADEMIC),
        ):
            Module.objects.create(
                key=key, name=name, category=category, status=Module.Status.ACTIVE
            )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core", "scanning"]
        )
        self.admin = User.objects.create_user("boss", "pw", name="Boss", role=User.Role.ADMIN)
        self.client.force_authenticate(self.admin)
        self.unit = Unit.objects.create(label="Class 9")
        self.exam = Exam.objects.create(
            exam_name="Mid-term", exam_date=date(2026, 9, 1), unit=self.unit
        )
        self.other = Exam.objects.create(
            exam_name="Final", exam_date=date(2026, 9, 2), unit=self.unit
        )
        self._student_seq = 0
        self._batch_seq = 0

    def _refuse(self, exam=..., scanned_exam_id=..., reason=OmrMark.Reason.NO_STUDENT):
        return OmrMark.objects.create(
            exam=self.exam if exam is ... else exam,
            student=None,
            question_set="1",
            student_name="",
            refused_reason=reason,
            scanned_roll="1",
            scanned_exam_id=None if scanned_exam_id is ... else scanned_exam_id,
        )

    def test_nothing_refused_answers_with_no_rows(self):
        data = self.client.get("/scanning/refused/counts").json()["data"]
        self.assertEqual(data["rows"], [])
        self.assertEqual(data["total"], 0)
        self.assertEqual(data["unmatchedTotal"], 0)

    def test_counts_are_kept_per_exam_and_split_by_reason(self):
        self._refuse()
        self._refuse()
        self._refuse(reason=OmrMark.Reason.WRONG_SUBJECT)
        self._refuse(exam=self.other, scanned_exam_id=self.other.pk, reason=1)
        data = self.client.get("/scanning/refused/counts").json()["data"]
        by_exam = {row["examId"]: row for row in data["rows"]}
        self.assertEqual(by_exam[self.exam.pk]["total"], 3)
        self.assertEqual(
            by_exam[self.exam.pk]["reasons"],
            {str(OmrMark.Reason.NO_STUDENT): 2, str(OmrMark.Reason.WRONG_SUBJECT): 1},
        )
        self.assertEqual(by_exam[self.other.pk]["total"], 1)
        self.assertEqual(data["total"], 4)
        self.assertEqual(data["unmatchedTotal"], 0)

    def test_a_sheet_whose_exam_could_not_be_found_is_counted_under_that_number(self):
        # The relation is empty, so the number beside it is what the exam list has
        # to match on, or the row would show up under no exam at all.
        self._refuse(exam=None, scanned_exam_id=self.exam.pk, reason=OmrMark.Reason.NO_SET)
        data = self.client.get("/scanning/refused/counts").json()["data"]
        self.assertEqual([row["examId"] for row in data["rows"]], [self.exam.pk])
        self.assertEqual(data["unmatchedTotal"], 0)

    def test_sheets_naming_an_exam_that_is_gone_are_reported_apart(self):
        # These have no list row to sit against, so the count is the only way they
        # can be found at all. Reporting them is what keeps "kept whole" true.
        self._refuse()
        self._refuse(exam=None, scanned_exam_id=999999, reason=OmrMark.Reason.NO_SET)
        data = self.client.get("/scanning/refused/counts").json()["data"]
        self.assertEqual([row["examId"] for row in data["rows"]], [self.exam.pk])
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["unmatchedTotal"], 1)

    def test_a_graded_row_counts_for_nothing(self):
        OmrMark.objects.create(exam=self.exam, question_set="1", refused_reason=None)
        data = self.client.get("/scanning/refused/counts").json()["data"]
        self.assertEqual(data["total"], 0)


class OmrMarksResetViewTests(TestCase):
    """Clearing one exam's scanned sheets so it can be scanned afresh.

    The reset is the one button on this exam that throws away real work rather
    than a row at a time, so what it reaches, what it spares, and who may press it
    are all pinned here.
    """

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        for key, name, category in (
            ("scanning", "Scanning", Module.Category.SCANNING),
            ("core", "Admin Core", Module.Category.ACADEMIC),
            ("mcq", "MCQ", Module.Category.ACADEMIC),
        ):
            Module.objects.create(
                key=key, name=name, category=category, status=Module.Status.ACTIVE
            )
        self.subscription = Subscription.objects.create(
            status=Subscription.Status.ACTIVE,
            enabled_modules=["core", "mcq", "scanning"],
        )
        self.admin = User.objects.create_user(
            "boss", "pw", name="Boss", role=User.Role.ADMIN
        )
        self.teacher = User.objects.create_user(
            "teach", "pw", name="Teach", role=User.Role.TEACHER
        )
        self.unit = Unit.objects.create(label="Class 9")
        self.exam = Exam.objects.create(
            exam_name="Mid-term", exam_date=date(2026, 9, 1), unit=self.unit
        )
        self.other = Exam.objects.create(
            exam_name="Another", exam_date=date(2026, 9, 8), unit=self.unit
        )

    def _scan(self, exam=None, refused=None):
        return OmrMark.objects.create(
            exam=exam or self.exam,
            question_set="1",
            roll=None,
            refused_reason=refused,
        )

    def _reset(self, exam=None):
        self.client.force_authenticate(self.admin)
        return self.client.delete(f"/omr/{(exam or self.exam).pk}/marks/reset")

    def test_graded_and_refused_sheets_both_go(self):
        # The refused rows are the reason this button exists: a rescan of an
        # exam leaves the old refusals behind as stale duplicates of the same
        # students, so clearing only the graded half would leave the exam looking
        # like it still had work outstanding.
        self._scan(refused=OmrMark.Reason.NO_STUDENT)
        self._scan(refused=OmrMark.Reason.WRONG_SUBJECT)
        self._scan(refused=None)
        response = self._reset()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(OmrMark.objects.filter(exam=self.exam).count(), 0)
        data = response.json()["data"]
        self.assertEqual(data, {"deleted": 3, "graded": 1, "refused": 2})

    def test_it_reports_what_it_removed_rather_than_only_saying_done(self):
        # The counts are what tell a working press apart from one that matched
        # nothing, which is the difference between a cleared exam and a broken
        # button as far as whoever is looking at the page afterwards.
        self._scan(refused=None)
        message = self._reset().json()["message"]
        self.assertIn("1", message)

    def test_an_exam_with_nothing_scanned_still_says_so(self):
        response = self._reset()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["deleted"], 0)
        self.assertIn("no OMR rows", response.json()["message"])

    def test_another_exams_sheets_are_left_alone(self):
        self._scan(refused=OmrMark.Reason.NO_STUDENT)
        other_mark = self._scan(exam=self.other, refused=OmrMark.Reason.NO_SET)
        self._reset()
        self.assertEqual(OmrMark.objects.filter(pk=other_mark.pk).count(), 1)

    def test_a_sheet_naming_no_exam_is_left_alone(self):
        # A refused scan can point at a number the backend could not match to an
        # exam, and it keeps no exam to be reset under. Deleting those here would
        # silently destroy rows the person was told were kept whole, and would do
        # it as a side effect of clearing some other exam.
        orphan = OmrMark.objects.create(
            exam=None,
            scanned_exam_id=999999,
            question_set="1",
            refused_reason=OmrMark.Reason.NO_SET,
        )
        self._scan(refused=OmrMark.Reason.NO_STUDENT)
        self._reset()
        self.assertEqual(OmrMark.objects.filter(pk=orphan.pk).count(), 1)

    def test_the_audit_trail_outlives_the_sheet_it_describes(self):
        # OmrRefusedAction points at the mark with SET_NULL, so clearing the marks
        # must not take the record of who fixed what along with them.
        mark = self._scan(refused=OmrMark.Reason.NO_STUDENT)
        action = OmrRefusedAction.objects.create(
            refused=mark,
            exam=self.exam,
            question_set="1",
            reason_before=OmrMark.Reason.NO_STUDENT,
            actor=self.admin,
        )
        self._reset()
        self.assertEqual(OmrMark.objects.filter(pk=mark.pk).count(), 0)
        action.refresh_from_db()
        self.assertIsNone(action.refused)
        self.assertEqual(action.reason_before, OmrMark.Reason.NO_STUDENT)

    def test_a_published_exam_is_not_cleared(self):
        # The result has gone out to parents. Emptying the marks underneath it
        # would leave a published mark sheet whose numbers no longer match the
        # rows beside them, so the exam has to be moved back to pending first.
        mark = self._scan(refused=OmrMark.Reason.NO_STUDENT)
        self.exam.status = Exam.Status.PUBLISHED
        self.exam.published_at = timezone.now()
        self.exam.save(update_fields=["status", "published_at"])
        response = self._reset()
        self.assertEqual(response.status_code, 409)
        self.assertIn("published", response.json()["message"])
        self.assertEqual(OmrMark.objects.filter(pk=mark.pk).count(), 1)

    def test_an_exam_marked_published_by_timestamp_alone_is_not_cleared(self):
        # Older rows can carry the timestamp without the status, which is why the
        # grade view tests both and the reset has to as well.
        self._scan(refused=OmrMark.Reason.NO_STUDENT)
        self.exam.published_at = timezone.now()
        self.exam.save(update_fields=["published_at"])
        self.assertEqual(self._reset().status_code, 409)

    def test_an_exam_that_does_not_exist_is_not_found(self):
        self.client.force_authenticate(self.admin)
        response = self.client.delete("/omr/999999/marks/reset")
        self.assertEqual(response.status_code, 404)

    def test_a_signed_out_caller_is_refused(self):
        self._scan(refused=OmrMark.Reason.NO_STUDENT)
        self.assertEqual(self.client.delete(f"/omr/{self.exam.pk}/marks/reset").status_code, 401)

    def test_a_teacher_is_refused(self):
        # A reset empties a whole exam's marks, so it is the same two roles the
        # exam page admits and nothing wider.
        self._scan(refused=OmrMark.Reason.NO_STUDENT)
        self.client.force_authenticate(self.teacher)
        response = self.client.delete(f"/omr/{self.exam.pk}/marks/reset")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(OmrMark.objects.filter(exam=self.exam).count(), 1)

    def test_a_locked_module_is_refused_even_for_an_admin(self):
        self._scan(refused=OmrMark.Reason.NO_STUDENT)
        self.subscription.enabled_modules = ["core"]
        self.subscription.save(update_fields=["enabled_modules", "updated_at"])
        self.assertEqual(self._reset().status_code, 403)
        self.assertEqual(OmrMark.objects.filter(exam=self.exam).count(), 1)

    def test_the_marks_list_still_answers_on_the_path_beside_it(self):
        # The reset lives one segment below the marks list. If the list were
        # declared as a prefix match it would answer for this path and the button
        # would quietly return this exam's marks instead of clearing them.
        self._scan(refused=OmrMark.Reason.NO_STUDENT)
        self.client.force_authenticate(self.admin)
        response = self.client.get(f"/omr/{self.exam.pk}/marks/reset")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(OmrMark.objects.filter(exam=self.exam).count(), 1)

