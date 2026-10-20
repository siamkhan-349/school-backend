"""Tests for the student bulk endpoints.

Two of them, and they are easy to confuse: `POST /students/bulk` brings students
in from a spreadsheet, while `POST /students/bulk-status` is the flow that marks
a whole class completed or dropped at the end of a year. Both write many rows in
one request, which is exactly where a mistake is expensive, so both are pinned
here.
"""

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Section, Subject, Unit
from core.models import Module, Subscription
from students.models import Guardian, Student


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
        """One unreadable phone number must not cost a whole import."""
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
