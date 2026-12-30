"""Tests for the student bulk endpoints.

Two of them, and they are easy to confuse: `POST /students/bulk` brings students
in from a spreadsheet, while `POST /students/bulk-status` is the flow that marks
a whole class completed or dropped at the end of a year. Both write many rows in
one request, which is exactly where a mistake is expensive, so both are pinned
here.
"""

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import AcademicSession, Department, Section, Subject, Unit
from datetime import date
from core.models import Module, Subscription
from finance.models import FeeItem, Payment
from students.models import (
    Guardian,
    Student,
    StudentEnrollment,
    StudentFee,
    StudentPromotion,
    StudentSubject,
)


class BulkStudentTestsBase(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        Module.objects.create(
            key="core", name="Admin Core", category=Module.Category.ACADEMIC,
            status=Module.Status.ACTIVE,
        )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core"]
        )
        self.admin = User.objects.create_user(
            "boss", "pw", name="Boss", role=User.Role.ADMIN
        )
        self.client.force_authenticate(self.admin)

        # Unit.public_id is a plain unique column rather than a generated one, so
        # the seed data has to carry it and so does every fixture.
        self.unit = Unit.objects.create(label="Class 9", public_id="cls_9")
        self.section = Section.objects.create(label="Section 1", unit=self.unit)
        self.other_unit = Unit.objects.create(label="Class 8", public_id="cls_8")
        self.other_section = Section.objects.create(label="Section 1", unit=self.other_unit)

    def make_student(self, name, unit=None, section=None, roll=None, status="active"):
        return Student.objects.create(
            name=name,
            roll=roll,
            unit=unit or self.unit,
            section=section if section is not None else self.section,
            status=status,
        )


class BulkStatusTests(BulkStudentTestsBase):
    """Marking many students with one status in a single request."""

    def test_changes_every_named_student(self):
        first = self.make_student("Asha", roll=1)
        second = self.make_student("Rahim", roll=2)
        untouched = self.make_student("Karim", roll=3)

        response = self.client.post(
            "/students/bulk-status",
            {"status": "completed", "studentIds": [str(first.pk), str(second.pk)]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        first.refresh_from_db()
        second.refresh_from_db()
        untouched.refresh_from_db()
        self.assertEqual(first.status, Student.Status.COMPLETED)
        self.assertEqual(second.status, Student.Status.COMPLETED)
        # A bulk change is a change to who was named, and nobody else.
        self.assertEqual(untouched.status, Student.Status.ACTIVE)

    def test_marks_a_whole_class_from_the_unit(self):
        self.make_student("Asha", roll=1)
        self.make_student("Rahim", roll=2)
        elsewhere = self.make_student("Karim", unit=self.other_unit, section=self.other_section)

        response = self.client.post(
            "/students/bulk-status",
            {"status": "left", "unitId": self.unit.public_id},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            Student.objects.filter(unit=self.unit, status=Student.Status.LEFT).count(), 2
        )
        elsewhere.refresh_from_db()
        self.assertEqual(elsewhere.status, Student.Status.ACTIVE)

    def test_narrows_a_class_to_one_section(self):
        """Class 9's other section must not change when only Section 1 is named."""
        second_section = Section.objects.create(label="Section 2", unit=self.unit)
        in_first = self.make_student("Asha", roll=1)
        in_second = self.make_student("Rahim", section=second_section, roll=1)

        response = self.client.post(
            "/students/bulk-status",
            {
                "status": "inactive",
                "unitId": self.unit.public_id,
                "batchId": self.section.public_id,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        in_first.refresh_from_db()
        in_second.refresh_from_db()
        self.assertEqual(in_first.status, Student.Status.INACTIVE)
        self.assertEqual(in_second.status, Student.Status.ACTIVE)

    def test_says_how_many_actually_changed_rather_than_how_many_were_named(self):
        """A request naming 40 students who are all already completed changed none."""
        already = self.make_student("Asha", roll=1, status=Student.Status.COMPLETED)
        other = self.make_student("Rahim", roll=2, status=Student.Status.COMPLETED)

        response = self.client.post(
            "/students/bulk-status",
            {"status": "completed", "studentIds": [str(already.pk), str(other.pk)]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["updated"], 0)
        self.assertEqual(response.data["data"]["unchanged"], 2)

    def test_refuses_a_status_that_is_not_one_of_the_choices(self):
        """Otherwise a typo would write a word nothing can filter or label later."""
        self.make_student("Asha", roll=1)

        response = self.client.post(
            "/students/bulk-status", {"status": "gradiuated", "unitId": self.unit.public_id},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("status", response.data["errors"])

    def test_refuses_a_request_that_names_nobody(self):
        """An empty change is not a harmless no-op: it reads as "everything"."""
        response = self.client.post("/students/bulk-status", {"status": "completed"}, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("studentIds", response.data["errors"])

    def test_accepts_a_numeric_id(self):
        """A student is named by their number."""
        student = self.make_student("Asha", roll=1)

        response = self.client.post(
            "/students/bulk-status", {"status": "completed", "studentIds": [student.pk]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        student.refresh_from_db()
        self.assertEqual(student.status, Student.Status.COMPLETED)

    def test_ignores_an_id_that_names_nobody(self):
        self.make_student("Asha", roll=1)

        response = self.client.post(
            "/students/bulk-status",
            {"status": "completed", "studentIds": ["stu_does_not_exist"]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["updated"], 0)


class BulkImportTests(BulkStudentTestsBase):
    """The spreadsheet import, which upserts by roll rather than duplicating."""

    def test_creates_students_from_rows(self):
        response = self.client.post(
            "/students/bulk",
            {
                "records": [
                    {"name": "Asha", "roll": 1, "unitId": self.unit.public_id,
                     "batchId": self.section.public_id},
                    {"name": "Rahim", "roll": 2, "unitId": self.unit.public_id,
                     "batchId": self.section.public_id},
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(response.data["data"]["created"]), 2)
        self.assertEqual(Student.objects.filter(unit=self.unit).count(), 2)

    def test_a_second_import_updates_rather_than_duplicates(self):
        self.client.post(
            "/students/bulk",
            {"records": [{"name": "Asha", "roll": 1, "unitId": self.unit.public_id}]},
            format="json",
        )

        response = self.client.post(
            "/students/bulk",
            {"records": [{"name": "Asha Begum", "roll": 1, "unitId": self.unit.public_id}]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(Student.objects.filter(unit=self.unit).count(), 1)
        self.assertEqual(len(response.data["data"]["updated"]), 1)
        self.assertEqual(Student.objects.get().name, "Asha Begum")

    def test_a_bad_row_is_reported_and_the_rest_still_arrive(self):
        """One unreadable class must not cost a whole import."""
        response = self.client.post(
            "/students/bulk",
            {
                "records": [
                    {"name": "Asha", "roll": 1, "unitId": self.unit.public_id},
                    {"name": "No Class", "roll": 2, "unitId": "cls_nope"},
                    {"name": "Rahim", "roll": 3, "unitId": self.unit.public_id},
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(response.data["data"]["created"]), 2)
        self.assertEqual(response.data["data"]["errors"], [
            {"row": 2, "message": "Class not found."},
        ])

    def test_a_row_without_a_name_is_refused_with_its_row_number(self):
        response = self.client.post(
            "/students/bulk",
            {"records": [{"name": "  ", "unitId": self.unit.public_id}]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["errors"][0]["row"], 1)
        self.assertEqual(Student.objects.count(), 0)

    def test_a_section_from_another_class_is_refused(self):
        response = self.client.post(
            "/students/bulk",
            {
                "records": [
                    {"name": "Asha", "unitId": self.unit.public_id,
                     "batchId": self.other_section.public_id},
                ]
            },
            format="json",
        )

        self.assertEqual(response.data["data"]["errors"][0]["message"], "Section does not belong to this class.")

    def test_a_guardian_is_saved_with_the_student(self):
        self.client.post(
            "/students/bulk",
            {
                "records": [
                    {"name": "Asha", "roll": 1, "unitId": self.unit.public_id,
                     "guardianName": "Jane", "guardianPhone": "01700000001"},
                ]
            },
            format="json",
        )

        student = Student.objects.get()
        self.assertEqual(student.guardian.name, "Jane")
        self.assertEqual(student.guardian.phone, "01700000001")

    def test_a_department_is_saved_with_the_student(self):
        department = Department.objects.create(label="Science", unit=self.unit)

        response = self.client.post(
            "/students/bulk",
            {
                "records": [
                    {"name": "Asha", "roll": 1, "unitId": self.unit.public_id,
                     "departmentId": department.public_id},
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Student.objects.get().department, department)

    def test_a_department_from_another_class_is_refused(self):
        other_department = Department.objects.create(label="Science", unit=self.other_unit)

        response = self.client.post(
            "/students/bulk",
            {
                "records": [
                    {"name": "Asha", "roll": 1, "unitId": self.unit.public_id,
                     "departmentId": other_department.public_id},
                ]
            },
            format="json",
        )

        self.assertEqual(
            response.data["data"]["errors"][0]["message"],
            "Department does not belong to this class.",
        )
        self.assertEqual(Student.objects.count(), 0)

    def test_reimport_without_a_department_keeps_the_saved_one(self):
        """An older sheet has no Department column; it must not wipe Science."""
        department = Department.objects.create(label="Science", unit=self.unit)
        student = self.make_student("Asha", roll=1)
        student.department = department
        student.save(update_fields=["department"])

        self.client.post(
            "/students/bulk",
            {"records": [{"name": "Asha Begum", "roll": 1, "unitId": self.unit.public_id}]},
            format="json",
        )

        student = Student.objects.get(roll=1)
        self.assertEqual(student.name, "Asha Begum")
        self.assertEqual(student.department, department)

    def test_bulk_rows_record_the_named_session(self):
        """An imported row pins its class membership to the sheet's session."""
        old = AcademicSession.objects.create(
            label="2025",
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            public_id="ses_2025",
        )

        response = self.client.post(
            "/students/bulk",
            {
                "records": [
                    {"name": "Asha", "roll": 1, "unitId": self.unit.public_id,
                     "sessionId": old.public_id},
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(roll=1)
        self.assertEqual(StudentEnrollment.objects.get(student=student).session, old)

    def test_an_unknown_session_is_reported_per_row(self):
        response = self.client.post(
            "/students/bulk",
            {
                "records": [
                    {"name": "Asha", "roll": 1, "unitId": self.unit.public_id,
                     "sessionId": "ses_nope"},
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            response.data["data"]["errors"],
            [{"row": 1, "message": "Session not found."}],
        )
        self.assertEqual(Student.objects.count(), 0)


class StudentCreateTests(BulkStudentTestsBase):
    """Creating one student keeps a guardian phone even without a name.

    Guardian name is optional at admission, but a parent's number is how an
    absence or a dues SMS reaches anybody, so a nameless guardian who still has
    a phone has to be stored rather than silently dropped.
    """

    def _create(self, **extra):
        payload = {
            "name": "Nadia",
            "gender": "female",
            "status": "active",
            "unitId": self.unit.public_id,
        }
        payload.update(extra)
        return self.client.post("/students", payload, format="json")

    def test_a_guardian_phone_is_kept_without_a_name(self):
        response = self._create(guardianPhone="01700000009")

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertEqual(student.guardian.phone, "01700000009")
        self.assertEqual(student.guardian.name, "")

    def test_no_guardian_row_is_written_without_any_guardian_detail(self):
        response = self._create()

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertFalse(Guardian.objects.filter(student=student).exists())

    def test_a_null_date_of_birth_is_accepted(self):
        # The form leaves the field empty, and an empty string is read as a
        # malformed date; the client sends null instead and the API takes it.
        response = self._create(dateOfBirth=None)

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertIsNone(student.date_of_birth)

    def test_blood_group_is_optional_but_saved_when_given(self):
        response = self._create(bloodGroup="O+")

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertEqual(student.blood_group, "O+")
        self.assertEqual(response.data["data"]["bloodGroup"], "O+")

    def test_an_empty_blood_group_is_accepted(self):
        response = self._create(bloodGroup="")

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertEqual(student.blood_group, "")


class RollFormatTests(BulkStudentTestsBase):
    """Rolls are alphanumeric text: plain numbers and IDs like U-1."""

    def setUp(self):
        super().setUp()
        # A running session so admission also writes the enrollment row the
        # roll assertion checks.
        AcademicSession.objects.create(
            label="2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_current=True,
            public_id="ses_2026",
        )

    def _create(self, **extra):
        payload = {
            "name": "Nadia",
            "gender": "female",
            "status": "active",
            "unitId": self.unit.public_id,
            "batchId": self.section.public_id,
        }
        payload.update(extra)
        return self.client.post("/students", payload, format="json")

    def test_accepts_an_alphanumeric_roll_like_u1(self):
        response = self._create(roll="U-1")

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertEqual(student.roll, "U-1")
        self.assertEqual(response.data["data"]["roll"], "U-1")
        enrollment = StudentEnrollment.objects.get(student=student)
        self.assertEqual(enrollment.roll, "U-1")

    def test_trims_whitespace_around_the_roll(self):
        response = self._create(roll="  U-1  ")

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Student.objects.get(name="Nadia").roll, "U-1")

    def test_refuses_a_duplicate_alphanumeric_roll_ignoring_case(self):
        self._create(roll="U-1")

        response = self._create(name="Other", roll="u-1")

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("roll", response.data["errors"])

    def test_refuses_symbols_that_are_not_part_of_a_roll(self):
        response = self._create(roll="U@1")

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("roll", response.data["errors"])
        self.assertEqual(Student.objects.count(), 0)

    def test_students_are_ordered_numerically_then_by_id(self):
        for name, roll in [("Ten", "10"), ("Two", "2"), ("Unit", "U-1"), ("One", "1")]:
            self._create(name=name, roll=roll)

        response = self.client.get("/students?perPage=100")

        self.assertEqual(response.status_code, 200, response.data)
        names = [row["name"] for row in response.data["data"]["items"]]
        self.assertEqual(names, ["One", "Two", "Ten", "Unit"])

    def test_numeric_roll_skips_ids_and_non_ascii_digits(self):
        from students.rolls import numeric_roll

        self.assertEqual(numeric_roll("10"), 10)
        self.assertIsNone(numeric_roll("U-1"))
        # isdigit() is true for superscripts that int() would crash on.
        self.assertIsNone(numeric_roll("²"))

    def test_explicit_roll_ordering_stays_natural(self):
        for name, roll in [("Ten", "10"), ("Two", "2"), ("Unit", "U-1"), ("One", "1")]:
            self._create(name=name, roll=roll)

        response = self.client.get("/students?perPage=100&ordering=roll")
        self.assertEqual(response.status_code, 200, response.data)
        names = [row["name"] for row in response.data["data"]["items"]]
        self.assertEqual(names, ["One", "Two", "Ten", "Unit"])

        response = self.client.get("/students?perPage=100&ordering=-roll")
        names = [row["name"] for row in response.data["data"]["items"]]
        self.assertEqual(names, ["Unit", "Ten", "Two", "One"])

    def test_bulk_import_scopes_rolls_to_the_named_section(self):
        from academics.models import Section

        second = Section.objects.create(label="Section 2", unit=self.unit)
        records = [
            {"name": "Asha", "roll": "U-1", "unitId": self.unit.public_id,
             "batchId": self.section.public_id},
            {"name": "Rahim", "roll": "U-1", "unitId": self.unit.public_id,
             "batchId": second.public_id},
        ]
        first = self.client.post("/students/bulk", {"records": records}, format="json")
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(len(first.data["data"]["created"]), 2)
        self.assertEqual(Student.objects.filter(roll="U-1").count(), 2)

        second_pass = self.client.post(
            "/students/bulk",
            {"records": [{**records[1], "name": "Rahim Uddin"}]},
            format="json",
        )
        self.assertEqual(second_pass.status_code, 200, second_pass.data)
        self.assertEqual(len(second_pass.data["data"]["updated"]), 1)
        self.assertEqual(Student.objects.get(section=self.section).name, "Asha")
        self.assertEqual(Student.objects.get(section=second).name, "Rahim Uddin")


class AdmissionSessionTests(BulkStudentTestsBase):
    """The admission form's Session dropdown decides the enrollment year.

    A school often backfills last year's intake after the new year has already
    started, so the chosen session — not whatever happens to be current when
    the request lands — is what the history row must carry.
    """

    def _session(self, label, start, end, current=False):
        return AcademicSession.objects.create(
            label=label,
            start_date=start,
            end_date=end,
            is_current=current,
            public_id=f"ses_{label}",
        )

    def _admit(self, **extra):
        payload = {
            "name": "Nadia",
            "gender": "female",
            "status": "active",
            "unitId": self.unit.public_id,
        }
        payload.update(extra)
        return self.client.post("/students", payload, format="json")

    def test_admission_records_the_chosen_session(self):
        old = self._session("2025", date(2025, 1, 1), date(2025, 12, 31))
        self._session("2026", date(2026, 1, 1), date(2026, 12, 31), current=True)

        response = self._admit(sessionId=old.public_id)

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        enrollment = StudentEnrollment.objects.get(student=student)
        self.assertEqual(enrollment.session, old)
        self.assertEqual(enrollment.unit, self.unit)
        self.assertEqual(response.data["data"]["sessionId"], old.public_id)

    def test_admission_without_a_session_uses_the_current_one(self):
        current = self._session(
            "2026", date(2026, 1, 1), date(2026, 12, 31), current=True
        )

        response = self._admit()

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertEqual(
            StudentEnrollment.objects.get(student=student).session, current
        )

    def test_the_default_session_follows_todays_date_not_a_stale_flag(self):
        """A school that forgot to flip is_current at New Year still admits
        into the year the calendar is actually in."""
        today = date.today()
        running = self._session(
            str(today.year),
            date(today.year, 1, 1),
            date(today.year, 12, 31),
        )
        self._session(
            str(today.year + 1),
            date(today.year + 1, 1, 1),
            date(today.year + 1, 12, 31),
            current=True,
        )

        response = self._admit()

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertEqual(
            StudentEnrollment.objects.get(student=student).session, running
        )

    def test_an_unknown_session_is_refused_before_the_student_is_saved(self):
        response = self._admit(sessionId="ses_missing")

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(str(response.data["errors"]["sessionId"]), "Invalid session.")
        self.assertEqual(Student.objects.count(), 0)

    def test_an_edit_keeps_the_session_chosen_at_admission(self):
        """Editing a student must not move the history row to this year."""
        old = self._session("2025", date(2025, 1, 1), date(2025, 12, 31))
        self._session("2026", date(2026, 1, 1), date(2026, 12, 31), current=True)
        self._admit(sessionId=old.public_id)
        student = Student.objects.get(name="Nadia")

        response = self.client.patch(
            f"/students/{student.pk}", {"name": "Nadia Akter"}, format="json"
        )

        self.assertEqual(response.status_code, 200, response.data)
        enrollment = StudentEnrollment.objects.get(student=student)
        self.assertEqual(enrollment.session, old)
        self.assertEqual(enrollment.status, StudentEnrollment.Status.ACTIVE)


class StudentChargingTests(BulkStudentTestsBase):
    """An admission form and the server agree on what a student owes.

    The bill is the class/department fee structure: the form sends a totalAmount
    plus one feeDues row per charge. Per-subject amounts are a study-time
    snapshot and never money owed — reading the {label: amount} subject map as
    the charge is what turned a ৳20,000 course into a ৳22,400 bill for four
    subjects nobody was asked to pay for.
    """

    def _create(self, **extra):
        payload = {
            "name": "Nadia",
            "gender": "female",
            "status": "active",
            "unitId": self.unit.public_id,
        }
        payload.update(extra)
        return self.client.post("/students", payload, format="json")

    def test_a_bare_list_of_names_charges_nothing(self):
        Subject.objects.create(label="Bangla", amount=500)

        response = self._create(subjects=["Bangla"])

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertEqual(
            [ss.subject.label for ss in student.studentsubjects.all()], ["Bangla"]
        )
        self.assertEqual(float(student.total_amount), 0)
        self.assertEqual(float(student.due_amount), 0)

    def test_only_the_prices_that_were_sent_are_charged(self):
        Subject.objects.create(label="Bangla", amount=500)
        Subject.objects.create(label="Physics", amount=700)
        Subject.objects.create(
            label="Course", status=Subject.FeeType.ADMISSION, amount=20000
        )

        response = self._create(
            subjects={"Bangla": 0, "Physics": 0, "Course": 20000},
            feeDues=[{"name": "Course", "amount": 20000}],
            totalAmount=20000,
        )

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        # The subjects are still on the record — they are what the student
        # studies — but their catalogue prices never become money owed.
        self.assertEqual(
            sorted(ss.subject.label for ss in student.studentsubjects.all()),
            ["Bangla", "Course", "Physics"],
        )
        self.assertEqual(float(student.total_amount), 20000)
        self.assertEqual(float(student.due_amount), 20000)

    def test_many_subjects_and_fees_are_written_in_bulk(self):
        """Admission query count must not grow per subject / fee row.

        Each subject and each fee row used to add its own SELECT + INSERT (and
        a per-row catalog lookup), which on a remote database turned admission
        into a minute-long sequence of round trips.
        """
        labels = [f"Subject {i}" for i in range(10)]
        fees = [
            FeeItem.objects.create(unit=self.unit, name=f"Fee {i}", amount=100)
            for i in range(8)
        ]
        payload = {
            "name": "Nadia",
            "gender": "female",
            "status": "active",
            "unitId": self.unit.public_id,
            "subjects": {label: 0 for label in labels},
            "feeDues": [
                {"name": fee.name, "amount": 100, "feeItemId": fee.public_id}
                for fee in fees
            ],
            "totalAmount": 800,
        }
        with CaptureQueriesContext(connection) as queries:
            response = self.client.post("/students", payload, format="json")

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertEqual(student.studentsubjects.count(), len(labels))
        self.assertEqual(student.fee_breakdown.count(), len(fees))
        self.assertLessEqual(
            len(queries),
            36,
            f"Admission used {len(queries)} queries for 10 subjects + 8 fees",
        )

    def test_a_price_sent_is_kept_when_the_student_is_edited(self):
        Subject.objects.create(label="Bangla", amount=500)
        Subject.objects.create(
            label="Course", status=Subject.FeeType.ADMISSION, amount=20000
        )
        self._create(
            subjects={"Bangla": 0, "Course": 20000},
            feeDues=[{"name": "Course", "amount": 20000}],
            totalAmount=20000,
        )
        student = Student.objects.get(name="Nadia")

        response = self.client.put(
            f"/students/{student.pk}",
            {
                "name": "Nadia",
                "gender": "female",
                "status": "active",
                "unitId": self.unit.public_id,
                "subjects": {"Bangla": 0, "Course": 15000},
                "feeDues": [{"name": "Course", "amount": 15000}],
                "totalAmount": 15000,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        student.refresh_from_db()
        self.assertEqual(float(student.total_amount), 15000)
        self.assertEqual(float(student.due_amount), 15000)

    def test_editing_a_student_that_has_a_payment_does_not_crash_on_totals(self):
        """paid_amount comes back from recalculate_fees as Decimal; mixing it
        with a float total crashed every edit of a student with a receipt."""
        Subject.objects.create(label="Bangla")
        self._create(subjects=["Bangla"], totalAmount=20000)
        student = Student.objects.get(name="Nadia")
        Payment.objects.create(
            student=student,
            amount=5000,
            paid=5000,
            status=Payment.Status.PAID,
            payment_date=date(2026, 1, 10),
            receipt_number="RCPT-EDIT-1",
        )
        student.recalculate_fees()
        student.refresh_from_db()
        self.assertEqual(float(student.paid_amount), 5000)

        response = self.client.patch(
            f"/students/{student.pk}",
            {
                "name": "Nadia Akter",
                "roll": "U-1",
                "totalAmount": 15000,
                "subjects": ["Bangla"],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        student.refresh_from_db()
        self.assertEqual(student.name, "Nadia Akter")
        self.assertEqual(student.roll, "U-1")
        self.assertEqual(float(student.total_amount), 15000)
        self.assertEqual(float(student.paid_amount), 5000)
        self.assertEqual(float(student.due_amount), 10000)


class BulkPromoteTests(BulkStudentTestsBase):
    """Promotion moves the student, records where they came from and charges
    only the fee cards the admin ticked.

    These are the invariants the promotion screen relies on: a single-student
    link must land that student in the target class, the history must still
    know the old section afterwards, and the fee snapshot must match the
    preview rather than the whole target catalogue.
    """

    def setUp(self):
        super().setUp()
        self.to_unit = Unit.objects.create(label="Class 10", public_id="cls_10")
        self.to_section = Section.objects.create(label="Section 1", unit=self.to_unit)
        self.student = self.make_student("Promoted Student", roll=12)
        self.source_subject = Subject.objects.create(
            label="Old Subject", unit=self.unit, category="subject"
        )
        StudentSubject.objects.create(student=self.student, subject=self.source_subject)
        # Old-class charge snapshot: the new-structure promotion replaces it.
        StudentFee.objects.create(
            student=self.student, fee_type="Old Tuition", fee_name="Old Tuition", amount=500
        )

        self.common_subject = Subject.objects.create(
            label="English", unit=self.to_unit, category="subject"
        )
        self.science = Department.objects.create(label="Science", unit=self.to_unit)
        self.science_subject = Subject.objects.create(
            label="Physics",
            unit=self.to_unit,
            category="subject",
            department=self.science,
        )
        self.inactive_subject = Subject.objects.create(
            label="Retired Subject", unit=self.to_unit, category="subject", is_active=False
        )
        self.admission_item = Subject.objects.create(
            label="Admission Fee",
            unit=self.to_unit,
            category="subject",
            status=Subject.FeeType.ADMISSION,
        )

        self.tuition = FeeItem.objects.create(
            unit=self.to_unit, name="Tuition", amount=1000
        )
        self.exam = FeeItem.objects.create(unit=self.to_unit, name="Exam", amount=200)

    def _promote(self, **overrides):
        payload = {
            "fromUnitId": self.unit.public_id,
            "toUnitId": self.to_unit.public_id,
            "studentIds": [str(self.student.pk)],
            "rollStrategy": "manual",
            "manualRolls": {str(self.student.pk): 5},
            "feeHandling": "new_structure",
            "promotionDate": "2026-01-05",
            "selectedFeeIds": [self.tuition.public_id],
            "feeOverrides": {self.tuition.public_id: 900},
            "sectionMap": {self.section.public_id: self.to_section.public_id},
            "departmentMap": {},
        }
        payload.update(overrides)
        return self.client.post("/students/bulk-promote", payload, format="json")

    def test_promotes_and_keeps_the_old_section_in_history(self):
        response = self._promote()

        self.assertEqual(response.status_code, 200, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.unit, self.to_unit)
        self.assertEqual(self.student.section, self.to_section)
        self.assertEqual(self.student.roll, "5")
        # Only the ticked fee, at the overridden amount.
        self.assertEqual(float(self.student.total_amount), 900)
        self.assertEqual(float(self.student.due_amount), 900)
        self.assertEqual(float(self.student.paid_amount), 0)

        history = StudentPromotion.objects.get(student=self.student)
        self.assertEqual(history.from_unit, self.unit)
        self.assertEqual(history.to_unit, self.to_unit)
        # Regression: these used to be read after the student row was moved,
        # so the audit trail claimed the target section was also the source.
        self.assertEqual(history.from_section, self.section)
        self.assertEqual(history.to_section, self.to_section)
        self.assertEqual(history.from_roll, "12")
        self.assertEqual(history.to_roll, "5")

        fee_rows = list(self.student.fee_breakdown.all())
        self.assertEqual(
            [(row.fee_name, float(row.amount)) for row in fee_rows],
            [("Tuition", 900)],
        )
        self.assertEqual(
            set(
                self.student.studentsubjects.values_list("subject__label", flat=True)
            ),
            {"English"},
        )

    def test_uses_same_named_section_when_no_mapping_is_sent(self):
        response = self._promote(sectionMap={})

        self.assertEqual(response.status_code, 200, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.section, self.to_section)

    def test_maps_department_by_name_and_attaches_its_subjects(self):
        from_dept = Department.objects.create(label="Science", unit=self.unit)
        self.student.department = from_dept
        self.student.save(update_fields=["department"])

        response = self._promote(sectionMap={}, departmentMap={})

        self.assertEqual(response.status_code, 200, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.department, self.science)
        self.assertEqual(
            set(
                self.student.studentsubjects.values_list("subject__label", flat=True)
            ),
            {"English", "Physics"},
        )
        # Inactive and fee pseudo-subjects must never be attached as studies.
        self.assertFalse(
            self.student.studentsubjects.filter(
                subject__in=[self.inactive_subject, self.admission_item]
            ).exists()
        )

    def test_only_ticked_target_subjects_are_attached(self):
        response = self._promote(
            selectedSubjectIds=[self.common_subject.public_id]
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            set(
                self.student.studentsubjects.values_list("subject__label", flat=True)
            ),
            {"English"},
        )

    def test_an_explicit_empty_subject_selection_attaches_none(self):
        response = self._promote(selectedSubjectIds=[])

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(self.student.studentsubjects.exists())

    def test_a_subject_from_another_class_is_rejected_before_moving(self):
        response = self._promote(
            selectedSubjectIds=[self.source_subject.public_id]
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.unit, self.unit)
        self.assertFalse(StudentPromotion.objects.filter(student=self.student).exists())

    def test_refuses_a_roll_already_used_in_the_target_section(self):
        Student.objects.create(
            name="Sitting There",
            unit=self.to_unit,
            section=self.to_section,
            roll=5,
        )

        response = self._promote()

        self.assertEqual(response.status_code, 400, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.unit, self.unit)
        self.assertFalse(StudentPromotion.objects.filter(student=self.student).exists())

    def test_teacher_cannot_promote(self):
        teacher = User.objects.create_user(
            "teacher", "pw", name="Teacher", role=User.Role.TEACHER
        )
        self.client.force_authenticate(teacher)

        response = self._promote()

        self.assertEqual(response.status_code, 403, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.unit, self.unit)

    def test_a_bad_fee_override_is_a_400_not_a_500(self):
        response = self._promote(feeOverrides={self.tuition.public_id: "not-a-number"})

        self.assertEqual(response.status_code, 400, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.unit, self.unit)

    def test_a_per_student_fee_override_wins_over_the_class_card(self):
        """Price Details edits one student without changing the class default."""
        other = self.make_student("Second Student", roll=13)

        response = self._promote(
            studentIds=[str(self.student.pk), str(other.pk)],
            manualRolls={str(self.student.pk): 5, str(other.pk): 6},
            studentFeeOverrides={str(self.student.pk): {"tuition": 700}},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.student.refresh_from_db()
        other.refresh_from_db()
        # The class card override (900) still applies to everyone else.
        self.assertEqual(float(self.student.total_amount), 700)
        self.assertEqual(float(other.total_amount), 900)
        self.assertEqual(
            [(row.fee_name, float(row.amount)) for row in self.student.fee_breakdown.all()],
            [("Tuition", 700)],
        )

    def test_charges_the_student_section_amount_not_the_common_one(self):
        # The class catalogue has a section-specific Tuition row for the target
        # section; selecting the common "Tuition" card must still charge that
        # student the section's amount, not the class-common one.
        section_tuition = FeeItem.objects.create(
            unit=self.to_unit, section=self.to_section, name="Tuition", amount=1200
        )

        response = self._promote(feeOverrides={})

        self.assertEqual(response.status_code, 200, response.data)
        self.student.refresh_from_db()
        self.assertEqual(float(self.student.total_amount), 1200)
        self.assertEqual(
            [(row.fee_name, float(row.amount)) for row in self.student.fee_breakdown.all()],
            [("Tuition", 1200)],
        )
        self.assertEqual(
            [row.fee_item for row in self.student.fee_breakdown.all()][0],
            section_tuition,
        )

    def test_promotion_does_not_reapply_old_receipts(self):
        from finance.models import Payment

        Payment.objects.create(
            student=self.student,
            amount=500,
            paid=500,
            status=Payment.Status.PAID,
            payment_date=date(2025, 12, 1),
            receipt_number="OLD-RCPT",
        )
        self.student.refresh_from_db()
        self.assertEqual(float(self.student.paid_amount), 500)

        response = self._promote()
        self.assertEqual(response.status_code, 200, response.data)
        self.student.refresh_from_db()
        self.assertEqual(float(self.student.paid_amount), 0)

        Payment.objects.create(
            student=self.student,
            amount=900,
            paid=900,
            status=Payment.Status.PAID,
            payment_date=date(2026, 1, 10),
            receipt_number="NEW-RCPT",
        )
        self.student.refresh_from_db()
        self.assertEqual(float(self.student.paid_amount), 900)
        self.assertEqual(float(self.student.due_amount), 0)

    def test_manual_promotion_accepts_an_alphanumeric_roll(self):
        response = self._promote(manualRolls={str(self.student.pk): "U-1"})

        self.assertEqual(response.status_code, 200, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.roll, "U-1")
        history = StudentPromotion.objects.get(student=self.student)
        self.assertEqual(history.to_roll, "U-1")
        self.assertEqual(history.from_roll, "12")

    def test_auto_rolls_skip_alphanumeric_ids_and_use_the_numeric_max(self):
        Student.objects.create(
            name="Alpha", unit=self.to_unit, section=self.to_section, roll="U-1"
        )
        Student.objects.create(
            name="Ten", unit=self.to_unit, section=self.to_section, roll="10"
        )
        # Merit without a published exam falls back to auto numbering.
        response = self._promote(rollStrategy="merit")

        self.assertEqual(response.status_code, 200, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.roll, "11")

    def test_target_section_is_named_explicitly_for_a_sectionless_student(self):
        self.student.section = None
        self.student.save(update_fields=["section"])

        response = self.client.post(
            "/students/bulk-promote",
            {
                "fromUnitId": self.unit.public_id,
                "toUnitId": self.to_unit.public_id,
                "studentIds": [str(self.student.pk)],
                "rollStrategy": "manual",
                "manualRolls": {str(self.student.pk): 5},
                "feeHandling": "new_structure",
                "promotionDate": "2026-01-05",
                "selectedFeeIds": [self.tuition.public_id],
                "feeOverrides": {self.tuition.public_id: 900},
                "sectionMap": {},
                "departmentMap": {},
                "targetSectionId": self.to_section.public_id,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.section, self.to_section)

    def test_merit_strategy_without_a_published_exam_does_not_crash(self):
        response = self.client.post(
            "/students/bulk-promote",
            {
                "fromUnitId": self.unit.public_id,
                "toUnitId": self.to_unit.public_id,
                "studentIds": [str(self.student.pk)],
                "rollStrategy": "merit",
                "feeHandling": "new_structure",
                "promotionDate": "2026-01-05",
                "selectedFeeIds": [self.tuition.public_id],
                "feeOverrides": {self.tuition.public_id: 900},
                "sectionMap": {self.section.public_id: self.to_section.public_id},
                "departmentMap": {},
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.student.refresh_from_db()
        self.assertEqual(self.student.unit, self.to_unit)


class ParentStudentScopeTests(BulkStudentTestsBase):
    """A parent login reads its own children only through /students (H17 F1).

    The portal's children list, child detail and payment history all call this
    endpoint, so the scope lives server-side: a child linked to another family
    must look nonexistent rather than readable.
    """

    def setUp(self):
        super().setUp()
        self.child = self.make_student("Mira", roll=7)
        self.stranger = self.make_student(
            "Farhan", roll=8, unit=self.other_unit, section=self.other_section
        )
        self.parent = User.objects.create_user(
            "mama", "pw", name="Mama", role=User.Role.PARENT
        )
        self.parent.children_refs = [{"id": str(self.child.pk)}]
        self.parent.save(update_fields=["children_refs"])
        self.client.force_authenticate(self.parent)

    def test_list_shows_only_linked_children(self):
        response = self.client.get("/students")

        self.assertEqual(response.status_code, 200, response.data)
        names = [row["name"] for row in response.data["data"]["items"]]
        self.assertEqual(names, ["Mira"])

    def test_own_child_detail_and_payments_work(self):
        detail = self.client.get(f"/students/{self.child.pk}")
        payments = self.client.get(f"/students/{self.child.pk}/payments")

        self.assertEqual(detail.status_code, 200, detail.data)
        self.assertEqual(payments.status_code, 200, payments.data)
        self.assertEqual(payments.data["data"], [])

    def test_another_family_child_looks_nonexistent(self):
        self.assertEqual(
            self.client.get(f"/students/{self.stranger.pk}").status_code, 404
        )
        self.assertEqual(
            self.client.get(f"/students/{self.stranger.pk}/payments").status_code, 404
        )


class StudentProfileExtraTests(BulkStudentTestsBase):
    """Parents / guardian / paperwork ride in JSON bags, not extra columns.

    Only searchable fields stay on the row (name, roll, class, guardian
    name/primary phone). Everything the admission form added later is kept in
    Student.profile / Student.extra and whitelisted on write, like the teacher
    profile/extra contract.
    """

    def _profile(self, **overrides):
        profile = {
            "dateOfBirth": "2012-05-04",
            "bloodGroup": "O+",
            "nationality": "Bangladeshi",
            "presentAddress": "House 12, Rampura, Dhaka",
            "permanentAddress": "Village Kazipara, Comilla",
            "father": {
                "name": "Abdul Karim",
                "occupation": "Service",
                "phone": "01700000021",
            },
            "mother": {
                "name": "Rahima Begum",
                "occupation": "Housewife",
                "phone": "01700000022",
            },
            "guardian": {
                "name": "Uncle Rahim",
                "relationship": "Uncle",
                "phone": "01700000023",
                "altPhone": "01700000024",
            },
            "primaryPhone": "father",
        }
        profile.update(overrides)
        return profile

    def _extra(self, **overrides):
        extra = {
            "previousInstitute": {
                "name": "Adarsha High School",
                "address": "Dhaka",
            },
            "academicRecords": [
                {
                    "exam": "PEC",
                    "institution": "Adarsha High School",
                    "board": "Dhaka",
                    "year": "2025",
                    "roll": "123456",
                    "result": "GPA 5.00",
                }
            ],
            "documents": [
                {
                    "category": "transfer_certificate",
                    "title": "TC 2025",
                    "path": "documents/students/tc.pdf",
                    "date": "2025-12-15",
                }
            ],
        }
        extra.update(overrides)
        return extra

    def _create(self, **extra):
        payload = {
            "name": "Nadia",
            "gender": "female",
            "status": "active",
            "unitId": self.unit.public_id,
            "profile": self._profile(),
            "extra": self._extra(),
        }
        payload.update(extra)
        return self.client.post("/students", payload, format="json")

    def test_nested_profile_and_extra_round_trip(self):
        response = self._create()

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertEqual(student.profile["father"]["name"], "Abdul Karim")
        self.assertEqual(student.profile["mother"]["occupation"], "Housewife")
        self.assertEqual(student.profile["guardian"]["relationship"], "Uncle")
        self.assertEqual(
            student.profile["presentAddress"], "House 12, Rampura, Dhaka"
        )
        self.assertEqual(student.profile["nationality"], "Bangladeshi")
        self.assertEqual(student.extra["previousInstitute"]["name"], "Adarsha High School")
        self.assertEqual(student.extra["academicRecords"][0]["exam"], "PEC")
        document = student.extra["documents"][0]
        self.assertEqual(document["category"], "transfer_certificate")
        data = response.data["data"]
        self.assertEqual(data["profile"]["father"]["phone"], "01700000021")
        self.assertEqual(data["extra"]["documents"][0]["category"], "transfer_certificate")
        self.assertIn("/media/documents/students/tc.pdf", data["extra"]["documents"][0]["url"])

    def test_primary_phone_selects_guardian_phone_and_parent_login(self):
        self._create(profile=self._profile(primaryPhone="mother"))

        student = Student.objects.get(name="Nadia")
        self.assertEqual(student.guardian.phone, "01700000022")
        self.assertEqual(student.guardian.name, "Uncle Rahim")
        self.assertTrue(
            User.objects.filter(role=User.Role.PARENT, phone="01700000022").exists()
        )
        self.assertFalse(
            User.objects.filter(role=User.Role.PARENT, phone="01700000021").exists()
        )

    def test_changing_primary_phone_moves_the_parent_login(self):
        self._create()
        student = Student.objects.get(name="Nadia")
        old = User.objects.get(role=User.Role.PARENT, phone="01700000021")

        response = self.client.patch(
            f"/students/{student.pk}",
            {"profile": self._profile(primaryPhone="guardian")},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        student.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual(student.guardian.phone, "01700000023")
        self.assertNotIn(str(student.pk), [str(r) for r in old.children_refs or []])
        new = User.objects.get(role=User.Role.PARENT, phone="01700000023")
        ids = [str(r.get("id") if isinstance(r, dict) else r) for r in new.children_refs]
        self.assertIn(str(student.pk), ids)

    def test_partial_profile_patch_keeps_other_sections(self):
        self._create()
        student = Student.objects.get(name="Nadia")

        response = self.client.patch(
            f"/students/{student.pk}",
            {"profile": {"nationality": "Bangladeshi (dual)"}},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        student.refresh_from_db()
        self.assertEqual(student.profile["nationality"], "Bangladeshi (dual)")
        self.assertEqual(student.profile["father"]["name"], "Abdul Karim")
        self.assertEqual(student.profile["primaryPhone"], "father")
        self.assertEqual(student.guardian.phone, "01700000021")

    def test_invalid_profile_values_are_rejected_not_stored(self):
        response = self._create(
            profile=self._profile(bloodGroup="ZZ", dateOfBirth="not-a-date")
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Student.objects.filter(name="Nadia").exists())

    def test_unknown_json_keys_are_dropped(self):
        profile = self._profile(secret="should not persist")
        profile["father"]["hacked"] = "x"
        extra = self._extra(schemaVersion=99)

        response = self._create(profile=profile, extra=extra)

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertNotIn("secret", student.profile)
        self.assertNotIn("hacked", student.profile["father"])
        self.assertEqual(student.extra["schemaVersion"], 1)

    def test_legacy_flat_fields_fold_into_json_and_aliases_still_respond(self):
        response = self.client.post(
            "/students",
            {
                "name": "Rafi",
                "gender": "male",
                "status": "active",
                "unitId": self.unit.public_id,
                "dateOfBirth": "2013-01-02",
                "bloodGroup": "B+",
                "address": "Uttara, Dhaka",
                "instituteName": "Old School",
                "guardianName": "Guardian Sir",
                "guardianPhone": "01700000025",
                "guardianPhone2": "01700000026",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Rafi")
        self.assertEqual(student.profile["dateOfBirth"], "2013-01-02")
        self.assertEqual(student.profile["bloodGroup"], "B+")
        self.assertEqual(student.profile["presentAddress"], "Uttara, Dhaka")
        self.assertEqual(student.extra["previousInstitute"]["name"], "Old School")
        self.assertEqual(student.guardian.name, "Guardian Sir")
        self.assertEqual(student.guardian.phone, "01700000025")
        self.assertEqual(student.guardian.phone2, "01700000026")
        data = response.data["data"]
        self.assertEqual(data["dateOfBirth"], "2013-01-02")
        self.assertEqual(data["bloodGroup"], "B+")
        self.assertEqual(data["address"], "Uttara, Dhaka")
        self.assertEqual(data["instituteName"], "Old School")
        self.assertEqual(data["guardianPhone"], "01700000025")
        self.assertEqual(data["guardianPhone2"], "01700000026")

    def test_document_upload_and_remove_on_a_saved_student(self):
        import os
        import tempfile
        from unittest.mock import patch

        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings

        student = self.make_student("Nadia", roll=1)
        upload = SimpleUploadedFile(
            "tc.pdf", b"%PDF-1.4 test", content_type="application/pdf"
        )
        with tempfile.TemporaryDirectory() as tmp, override_settings(
            MEDIA_ROOT=tmp
        ), patch.dict(os.environ, {"MEDIA_STORAGE": ""}):
            response = self.client.post(
                f"/students/{student.pk}/document",
                {
                    "document": upload,
                    "category": "transfer_certificate",
                    "title": "TC 2025",
                    "date": "2025-12-15",
                },
                format="multipart",
            )

            self.assertEqual(response.status_code, 201, response.data)
            student.refresh_from_db()
            self.assertEqual(len(student.extra["documents"]), 1)
            row = student.extra["documents"][0]
            self.assertEqual(row["category"], "transfer_certificate")
            self.assertEqual(row["title"], "TC 2025")
            self.assertTrue(row["path"].startswith("documents/students/"))
            self.assertEqual(
                response.data["data"]["extra"]["documents"][0]["url"],
                f"/media/{row['path']}",
            )

            deleted = self.client.delete(
                f"/students/{student.pk}/document?index=0"
            )
            self.assertEqual(deleted.status_code, 200, deleted.data)
            student.refresh_from_db()
            self.assertEqual(student.extra["documents"], [])

    def test_files_endpoint_returns_a_media_path(self):
        import os
        import tempfile
        from unittest.mock import patch

        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings

        upload = SimpleUploadedFile(
            "record.png", b"\x89PNG\r\n\x1a\n tiny", content_type="image/png"
        )
        with tempfile.TemporaryDirectory() as tmp, override_settings(
            MEDIA_ROOT=tmp
        ), patch.dict(os.environ, {"MEDIA_STORAGE": ""}):
            response = self.client.post(
                "/students/files", {"file": upload}, format="multipart"
            )

        self.assertEqual(response.status_code, 201, response.data)
        path = response.data["data"]["path"]
        self.assertTrue(path.startswith("documents/students/"))
        self.assertEqual(response.data["data"]["url"], f"/media/{path}")

    def test_admission_date_round_trips_on_create_and_update(self):
        response = self._create(admissionDate="2026-01-10")

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        self.assertEqual(str(student.admission_date), "2026-01-10")
        self.assertEqual(response.data["data"]["admissionDate"], "2026-01-10")

        response = self.client.patch(
            f"/students/{student.pk}",
            {"admissionDate": "2025-12-01"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        student.refresh_from_db()
        self.assertEqual(str(student.admission_date), "2025-12-01")

    def test_guardian_phone_reads_the_ticked_primary_slot_first(self):
        from sms.phone import guardian_phone

        student = self.make_student("Nadia", roll=1)
        student.profile = self._profile(primaryPhone="mother")
        student.save(update_fields=["profile"])
        Guardian.objects.create(
            student=student, name="Uncle", phone="01700000099"
        )

        phone, source = guardian_phone(student)

        self.assertEqual(phone, "01700000022")
        self.assertEqual(source, "mother")

class BulkEnrollmentSyncTests(BulkStudentTestsBase):
    """Bulk status/import keep the per-session enrollment rows in step."""

    def setUp(self):
        super().setUp()
        self.session = AcademicSession.objects.create(
            label="2026",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            is_current=True,
            public_id="ses_2026",
        )

    def _enrollment(self, student, session=None, status="active", end_date=None):
        return StudentEnrollment.objects.create(
            student=student,
            session=session or self.session,
            unit=student.unit,
            section=student.section,
            roll=student.roll,
            status=status,
            start_date=date(2026, 1, 1),
            end_date=end_date,
        )

    def test_bulk_status_closes_active_enrollments_in_one_pass(self):
        first = self.make_student("Asha", roll=1)
        second = self.make_student("Babul", roll=2)
        first_enrollment = self._enrollment(first)
        second_enrollment = self._enrollment(
            second, end_date=date(2026, 6, 30)
        )

        response = self.client.post(
            "/students/bulk-status",
            {
                "status": "left",
                "studentIds": [str(first.pk), str(second.pk)],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        first_enrollment.refresh_from_db()
        second_enrollment.refresh_from_db()
        self.assertEqual(first_enrollment.status, StudentEnrollment.Status.LEFT)
        self.assertIsNotNone(first_enrollment.end_date)
        self.assertEqual(second_enrollment.status, StudentEnrollment.Status.LEFT)
        self.assertEqual(second_enrollment.end_date, date(2026, 6, 30))

    def test_bulk_status_back_to_active_clears_end_date(self):
        student = self.make_student("Asha", roll=1)
        enrollment = self._enrollment(
            student, end_date=date(2026, 6, 30)
        )

        response = self.client.post(
            "/students/bulk-status",
            {"status": "inactive", "studentIds": [str(student.pk)]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, StudentEnrollment.Status.ACTIVE)
        self.assertIsNone(enrollment.end_date)

    def test_bulk_import_updates_guardian_profile_and_moves_enrollment(self):
        old = AcademicSession.objects.create(
            label="2025",
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            public_id="ses_2025",
        )
        first = self.client.post(
            "/students/bulk",
            {
                "records": [
                    {
                        "name": "Asha",
                        "roll": 1,
                        "unitId": self.unit.public_id,
                        "batchId": self.section.public_id,
                        "sessionId": old.public_id,
                        "guardianName": "Jane",
                        "guardianPhone": "01700000001",
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(first.status_code, 201, first.data)
        student = Student.objects.get(roll=1)
        guardian_id = student.guardian.pk

        second = self.client.post(
            "/students/bulk",
            {
                "records": [
                    {
                        "name": "Asha Begum",
                        "roll": 1,
                        "unitId": self.unit.public_id,
                        "batchId": self.section.public_id,
                        "sessionId": self.session.public_id,
                        "guardianName": "Janet",
                        "guardianPhone": "01799999999",
                        "address": "Dhaka",
                        "dateOfBirth": "2010-05-01",
                        "bloodGroup": "b+",
                        "admissionDate": "2026-01-10",
                    }
                ]
            },
            format="json",
        )

        self.assertEqual(second.status_code, 200, second.data)
        self.assertEqual(len(second.data["data"]["updated"]), 1)
        self.assertEqual(second.data["data"]["errors"], [])
        student.refresh_from_db()
        self.assertEqual(student.name, "Asha Begum")
        self.assertEqual(student.profile["dateOfBirth"], "2010-05-01")
        self.assertEqual(student.profile["bloodGroup"], "B+")
        self.assertEqual(student.profile["presentAddress"], "Dhaka")
        self.assertEqual(student.admission_date, date(2026, 1, 10))
        self.assertEqual(student.guardian.pk, guardian_id)
        self.assertEqual(student.guardian.name, "Janet")
        self.assertEqual(student.guardian.phone, "01799999999")

        old_enrollment = StudentEnrollment.objects.get(
            student=student, session=old
        )
        new_enrollment = StudentEnrollment.objects.get(
            student=student, session=self.session
        )
        self.assertEqual(old_enrollment.status, StudentEnrollment.Status.COMPLETED)
        self.assertIsNotNone(old_enrollment.end_date)
        self.assertEqual(new_enrollment.status, StudentEnrollment.Status.ACTIVE)
        self.assertEqual(new_enrollment.roll, "1")
        self.assertEqual(new_enrollment.section, self.section)

    def test_bulk_import_handles_duplicate_rows_in_the_same_payload(self):
        response = self.client.post(
            "/students/bulk",
            {
                "records": [
                    {
                        "name": "Asha",
                        "roll": 1,
                        "unitId": self.unit.public_id,
                        "batchId": self.section.public_id,
                    },
                    {
                        "name": "Asha Updated",
                        "roll": 1,
                        "unitId": self.unit.public_id,
                        "batchId": self.section.public_id,
                    },
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(response.data["data"]["created"]), 1)
        self.assertEqual(len(response.data["data"]["updated"]), 1)
        self.assertEqual(Student.objects.count(), 1)
        self.assertEqual(Student.objects.get().name, "Asha Updated")
        self.assertEqual(StudentEnrollment.objects.count(), 1)
        self.assertEqual(
            StudentEnrollment.objects.get().roll, "1"
        )

    def test_bulk_import_writes_in_batches(self):
        records = [
            {
                "name": f"Student {i}",
                "roll": i,
                "unitId": self.unit.public_id,
                "batchId": self.section.public_id,
                "sessionId": self.session.public_id,
                "guardianName": f"Guardian {i}",
                "guardianPhone": f"0170000000{i}",
            }
            for i in range(1, 4)
        ]

        with CaptureQueriesContext(connection) as ctx:
            response = self.client.post(
                "/students/bulk", {"records": records}, format="json"
            )

        self.assertEqual(response.status_code, 201, response.data)
        inserts = [
            q["sql"]
            for q in ctx.captured_queries
            if q["sql"].lstrip().upper().startswith("INSERT")
        ]
        self.assertEqual(
            sum('"students_student"' in sql for sql in inserts), 1
        )
        self.assertEqual(
            sum('"students_guardian"' in sql for sql in inserts), 1
        )
        self.assertEqual(
            sum('"students_studentenrollment"' in sql for sql in inserts), 1
        )
