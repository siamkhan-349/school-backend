"""The rule about when a result may reach a guardian.

A result is the one message where being early and being wrong are the same
mistake, so the policy that decides when it goes out is enforced at the API
rather than on the page, and it is tested here against the two ways it can be
got wrong:

* the column that records a publish is also written by an unrelated action, so
  a test asserts that an exam nobody approved is still refused even when its
  status says "published";
* a scan and a hand-entered script are separate events, so a test asserts that
  a combined paper is not texted off its MCQ half alone, and that a second run
  over the same marks costs one message rather than two.
"""

from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from academics.models import Unit
from core.models import SystemConfig
from exams.models import Exam, ExamTemplate, ExamTemplateSubject, ResultEntry
from students.models import Guardian, Student

from .models import SmsBalance, SmsMessage, SmsTemplate
from .result_sms import (
    auto_send,
    blocks_send,
    format_mark,
    short_subject,
    student_result_variables,
)


class ResultSmsTestBase(TestCase):
    def setUp(self):
        self.config = SystemConfig.objects.create(platform_name="Test")
        self.unit = Unit.objects.create(label="KHA", public_id="unit-kha")
        self.student = Student.objects.create(
            name="Shathi Parvin", roll=6, unit=self.unit,
            phone="+8801700000001",
        )
        self.guardian = Guardian.objects.create(
            student=self.student, name="Parvin Mia", phone="+88018001260",
        )
        # The paper's subject list lives on its template, one row per subject, and
        # `Exam.subject` is a property reading those rows — so an exam cannot be
        # given a subject directly.
        self.paper = ExamTemplate.objects.create(name="Paper", omr_set="1", rows=10)
        self.set_paper_subjects("General Knowledge")
        self.exam = Exam.objects.create(
            exam_name="Final Exam 2026",
            exam_date="2026-09-28",
            unit=self.unit,
            template=self.paper,
            total_mcq_marks=Decimal("30"),
            total_written_marks=Decimal("0"),
        )
        self.template = SmsTemplate.objects.create(
            name="Result",
            type=SmsTemplate.Type.RESULT,
            body="Dear guardian, {{studentName}} ({{examName}}) result: {{resultHeadline}}",
            variables=["studentName", "examName", "resultHeadline"],
        )
        SmsBalance.objects.create(total=1000, used=0)

    def set_paper_subjects(self, *names, pass_marks="12", written_pass_marks="0"):
        """Rewrite the paper's subject rows.

        The pass bar lives here rather than on the exam: `Exam.pass_marks` sums
        these, so a paper with no pass mark on its subjects reports a pass bar of
        zero.
        """

        self.paper.subjects.all().delete()
        for name in names:
            ExamTemplateSubject.objects.create(
                template=self.paper,
                subject=name,
                total_questions=10,
                pass_marks=Decimal(str(pass_marks)),
                written_pass_marks=Decimal(str(written_pass_marks)),
            )

    def set_mode(self, mode, template=None):
        self.config.result_sms_mode = mode
        self.config.result_sms_template_id = (template or self.template).public_id
        self.config.save()

    def make_combined_paper(self):
        """Give the exam a written half, which is what makes it a combined paper.

        The type is derived from the totals rather than stored, so setting the
        totals is the only way to make a paper combined.
        """

        self.set_paper_subjects(
            "Bangla",
            "English",
            "General Knowledge",
            pass_marks="4",
            written_pass_marks="28",
        )
        self.exam.total_mcq_marks = Decimal("30")
        self.exam.total_written_marks = Decimal("70")
        self.exam.save()

    def add_entry(self, student=None, marks="24", **kwargs):
        entry = ResultEntry.objects.create(
            result=self.exam,
            student=student or self.student,
            student_name=(student or self.student).name,
            marks_obtained=Decimal(marks),
            **kwargs,
        )
        return entry


class PublishGateTests(ResultSmsTestBase):
    """`after_publish` is the default and must mean what it says."""

    def test_an_unpublished_result_is_refused(self):
        reason = blocks_send(self.exam)
        self.assertIsNotNone(reason)
        self.assertIn("Final Exam 2026", reason)

    def test_a_published_result_may_be_sent(self):
        self.exam.published_at = timezone.now()
        self.assertIsNone(blocks_send(self.exam))

    def test_an_exam_that_merely_says_published_is_still_refused(self):
        # The bug this guards: the OMR page maps its own "Ongoing" onto the same
        # word the results page reads as "a moderator approved this". Checking
        # `status` instead of `published_at` would let an open scan's half-entered
        # marks out to guardians as though they had been signed off.
        self.exam.status = Exam.Status.PUBLISHED
        self.assertIsNone(self.exam.published_at)
        self.assertIsNotNone(blocks_send(self.exam))

    def test_per_student_mode_does_not_wait_for_a_publish(self):
        self.set_mode(SystemConfig.ResultSmsMode.PER_STUDENT)
        self.assertIsNone(blocks_send(self.exam))


class SendEndpointGateTests(ResultSmsTestBase):
    """The gate has to hold at the API, or the page is the only thing enforcing it."""

    def _post(self, exam_id):
        return self.client.post(
            "/sms/send",
            {
                "examId": exam_id,
                "body": "Result for {{studentName}}",
                "variables": {"examName": self.exam.exam_name},
                "recipients": [
                    {"recipientId": str(self.student.pk), "recipientType": "guardian"}
                ],
            },
            content_type="application/json",
        )

    def setUp(self):
        super().setUp()
        from accounts.models import User

        self.user = User.objects.create_user(
            username="boss", password="pw-long-enough", name="Boss", role=User.Role.SUPERADMIN
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_an_unpublished_result_is_refused_by_the_api(self):
        response = self._post(str(self.exam.pk))
        self.assertEqual(response.status_code, 400)
        self.assertIn("published", response.json()["message"])
        self.assertEqual(SmsMessage.objects.count(), 0)

    def test_a_published_result_is_sent_and_recorded_against_the_exam(self):
        self.exam.published_at = timezone.now()
        self.exam.save(update_fields=["published_at"])
        response = self._post(str(self.exam.pk))
        self.assertEqual(response.status_code, 200)
        sms = SmsMessage.objects.get()
        self.assertEqual(sms.exam_id, self.exam.pk)
        self.assertIn("Shathi Parvin", sms.message)

    def test_an_unknown_exam_is_refused_rather_than_sent_as_plain_text(self):
        response = self._post("exam_nope")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(SmsMessage.objects.count(), 0)


class PerStudentAutoSendTests(ResultSmsTestBase):
    def test_a_mcq_paper_is_texted_when_the_marks_land(self):
        self.set_mode(SystemConfig.ResultSmsMode.PER_STUDENT)
        self.add_entry()
        report = auto_send(self.exam, written_available=True)
        self.assertEqual(report["sent"], 1)
        sms = SmsMessage.objects.get()
        self.assertIn("Shathi Parvin", sms.message)
        self.assertIn("24/30", sms.message)

    def test_the_same_marks_are_never_texted_twice(self):
        # A re-scan or a second sync is something an operator does on purpose. It
        # has to report and carry on, not fail the run, and above all it must not
        # charge the institute a second time for the same result.
        self.set_mode(SystemConfig.ResultSmsMode.PER_STUDENT)
        self.add_entry()
        auto_send(self.exam, written_available=True)
        report = auto_send(self.exam, written_available=True)
        self.assertEqual(report["sent"], 0)
        self.assertEqual(report["skippedAlreadySent"], 1)
        self.assertEqual(SmsMessage.objects.count(), 1)
        self.assertEqual(SmsBalance.objects.get().used, 1)

    def test_a_combined_paper_waits_for_the_written_half(self):
        # An OMR sync carries no written marks, so texting on it would tell a
        # guardian the MCQ score is the whole paper.
        self.make_combined_paper()
        self.set_mode(SystemConfig.ResultSmsMode.PER_STUDENT)
        self.add_entry(marks="24")
        report = auto_send(self.exam, written_available=False)
        self.assertTrue(report["waitingForWritten"])
        self.assertEqual(report["sent"], 0)
        self.assertEqual(SmsMessage.objects.count(), 0)

    def test_a_combined_paper_goes_out_once_the_script_is_entered(self):
        self.make_combined_paper()
        self.set_mode(SystemConfig.ResultSmsMode.PER_STUDENT)
        self.add_entry(marks="80", written_marks=Decimal("56"))
        report = auto_send(self.exam, written_available=True)
        self.assertEqual(report["sent"], 1)
        self.assertIn("80/100", SmsMessage.objects.get().message)

    def test_nothing_is_sent_while_the_mode_is_after_publish(self):
        self.set_mode(SystemConfig.ResultSmsMode.AFTER_PUBLISH)
        self.add_entry()
        report = auto_send(self.exam, written_available=True)
        self.assertEqual(report["sent"], 0)
        self.assertEqual(SmsMessage.objects.count(), 0)

    def test_per_student_mode_without_a_template_sends_nothing_and_says_so(self):
        # Reported rather than silent: an operator who turned this on and never
        # picked a template would otherwise conclude the feature is broken.
        self.config.result_sms_mode = SystemConfig.ResultSmsMode.PER_STUDENT
        self.config.result_sms_template_id = ""
        self.config.save()
        self.add_entry()
        report = auto_send(self.exam, written_available=True)
        self.assertEqual(report["sent"], 0)
        self.assertIn("no result template", report["reason"])

    def test_a_student_with_no_number_is_counted_not_sent(self):
        self.guardian.phone = ""
        self.guardian.phone2 = ""
        self.guardian.save()
        self.student.phone = ""
        self.student.save()
        self.set_mode(SystemConfig.ResultSmsMode.PER_STUDENT)
        self.add_entry()
        report = auto_send(self.exam, written_available=True)
        self.assertEqual(report["sent"], 0)
        self.assertEqual(report["skippedNoPhone"], 1)


class MessageWordingTests(ResultSmsTestBase):
    """The worded result has to match what the page would have said."""

    def test_a_single_subject_paper_leads_with_its_marks(self):
        entry = self.add_entry(marks="24")
        variables = student_result_variables(self.exam, entry)
        self.assertEqual(variables["marks"], "24")
        self.assertEqual(variables["total"], "24")
        self.assertEqual(variables["fullMarks"], "30")
        self.assertIn("Total 24/30", variables["resultHeadline"])
        self.assertEqual(variables["resultStatus"], "Pass")

    def test_a_multi_subject_paper_sums_the_full_marks(self):
        # Using the paper's own per-subject full marks as the denominator would
        # report a four-subject paper as 400%.
        self.set_paper_subjects("Bangla", "English", "General Knowledge")
        self.exam.save()
        entry = self.add_entry(
            marks="70",
            subject_marks={
                "Bangla": {"marksObtained": 20, "fullMarks": 25, "grade": "A"},
                "English": {"marksObtained": 30, "fullMarks": 30, "grade": "A+"},
                "GK": {"marksObtained": 20, "fullMarks": 25, "grade": "B"},
            },
        )
        variables = student_result_variables(self.exam, entry)
        self.assertEqual(variables["fullMarks"], "80")
        self.assertIn("Total 70/80", variables["resultHeadline"])

    def test_a_failed_subject_is_named(self):
        entry = self.add_entry(
            marks="40",
            subject_marks={
                "Bangla": {"marksObtained": 40, "fullMarks": 40, "grade": "A"},
                "Chemistry": {"marksObtained": 0, "fullMarks": 40, "grade": "F"},
            },
        )
        variables = student_result_variables(self.exam, entry)
        self.assertEqual(variables["failedSubjects"], "Chemistry")
        self.assertIn("Failed in: Chemistry.", variables["resultNote"])

    def test_a_half_mark_keeps_its_half(self):
        self.assertEqual(format_mark(Decimal("47.0")), "47")
        self.assertEqual(format_mark(Decimal("4.50")), "4.5")
        self.assertEqual(format_mark(None), "0")
        self.assertEqual(format_mark("not a number"), "0")

    def test_a_long_subject_is_abbreviated_not_cut(self):
        # Cutting "Higher Mathematics" at the space leaves "Higher", which names
        # nothing a guardian can act on.
        self.assertEqual(short_subject("Higher Mathematics"), "Higher M.")
        self.assertEqual(short_subject("Bangla"), "Bangla")


class HistoryAuditColumnTests(ResultSmsTestBase):
    """The history table is the only place that can answer "who was told what?".

    The message body cannot answer it: two exams through one template produce the
    same text for the same student, and a student who sat four exams looks the
    same as one who sat four attendance reminders.
    """

    def setUp(self):
        super().setUp()
        from accounts.models import User

        self.user = User.objects.create_user(
            username="boss", password="pw-long-enough", name="Boss", role=User.Role.SUPERADMIN
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _history(self, **params):
        response = self.client.get("/sms/messages", params)
        self.assertEqual(response.status_code, 200)
        return response.json()["data"]

    def test_a_result_message_names_the_exam_it_belongs_to(self):
        self.set_mode(SystemConfig.ResultSmsMode.PER_STUDENT)
        self.add_entry()
        auto_send(self.exam, written_available=True)
        row = self._history()[0]
        self.assertEqual(row["examId"], str(self.exam.pk))
        self.assertEqual(row["examName"], self.exam.exam_name)

    def test_a_message_with_no_exam_reports_none_rather_than_guessing(self):
        # Attendance, payment and admission messages make up most of this table,
        # and an exam id invented for them would make the audit lie.
        SmsMessage.objects.create(
            phone="01700000000",
            recipient_name="Shathi Parvin",
            message="Shathi Parvin was absent on Monday.",
            status=SmsMessage.Status.SENT,
        )
        row = self._history()[0]
        self.assertEqual(row["examId"], "")
        self.assertEqual(row["examName"], "")

    def test_the_history_can_be_narrowed_to_one_exam(self):
        other = Exam.objects.create(
            exam_name="Half Yearly",
            exam_date=self.exam.exam_date,
            unit=self.unit,
            template=self.paper,
            total_mcq_marks=Decimal("30"),
            total_written_marks=Decimal("0"),
        )
        SmsMessage.objects.create(
            exam=self.exam,
            phone="01700000000",
            recipient_name="Shathi Parvin",
            message="Result for Shathi Parvin",
            status=SmsMessage.Status.SENT,
        )
        SmsMessage.objects.create(
            exam=other,
            phone="01700000000",
            recipient_name="Shathi Parvin",
            message="Result for Shathi Parvin",
            status=SmsMessage.Status.SENT,
        )
        rows = self._history(exam=str(other.pk))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["examId"], str(other.pk))

    def test_the_history_can_be_searched_by_exam_name(self):
        self.exam.exam_name = "Weekly Quiz Bangla"
        self.exam.save(update_fields=["exam_name"])
        SmsMessage.objects.create(
            exam=self.exam,
            phone="01700000000",
            recipient_name="Shathi Parvin",
            message="Result for Shathi Parvin",
            status=SmsMessage.Status.SENT,
        )
        SmsMessage.objects.create(
            phone="01700000000",
            recipient_name="Someone Else",
            message="Absent today",
            status=SmsMessage.Status.SENT,
        )
        rows = self._history(search="quiz")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["examName"], "Weekly Quiz Bangla")

    def test_an_unusable_exam_filter_hides_rows_rather_than_erroring(self):
        SmsMessage.objects.create(
            exam=self.exam,
            phone="01700000000",
            recipient_name="Shathi Parvin",
            message="Result for Shathi Parvin",
            status=SmsMessage.Status.SENT,
        )
        self.assertEqual(self._history(exam="exam_nope"), [])
