"""School exam marks-entry tests: batched admin entries and teacher marks."""

from datetime import date

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from academics.models import Section, Subject, Unit
from accounts.models import User
from core.models import Module, Subscription, SystemConfig
from exams.models import Exam, ExamSubject, ResultEntry
from staff.models import Teacher, TeacherSubject
from students.models import Student


class ExamTestBase(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        for key, category in (
            ("core", Module.Category.ACADEMIC),
            ("exam_result", Module.Category.ACADEMIC),
            ("staff", Module.Category.ACADEMIC),
        ):
            Module.objects.create(
                key=key,
                name=key.title(),
                category=category,
                status=Module.Status.ACTIVE,
            )
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE,
            enabled_modules=["core", "exam_result", "staff"],
        )
        self.admin = User.objects.create_user(
            "boss", "pw", name="Boss", role=User.Role.ADMIN
        )
        self.client.force_authenticate(self.admin)

        self.unit = Unit.objects.create(label="Class 9", public_id="cls_9")
        self.section = Section.objects.create(label="A", unit=self.unit)
        self.student_a = Student.objects.create(
            name="Asha", unit=self.unit, section=self.section, roll=1
        )
        self.student_b = Student.objects.create(
            name="Babul", unit=self.unit, section=self.section, roll=2
        )

    def make_exam(self, status=Exam.Status.ACTIVE):
        exam = Exam.objects.create(
            name="1st Term",
            exam_date=date(2026, 10, 1),
            unit=self.unit,
            section=self.section,
            status=status,
        )
        math = ExamSubject.objects.create(
            exam=exam,
            name="Math",
            full_marks=100,
            pass_marks=33,
            cq_full=70,
            cq_pass=23,
            mcq_full=30,
            mcq_pass=10,
        )
        science = ExamSubject.objects.create(
            exam=exam,
            name="Science",
            full_marks=50,
            pass_marks=20,
            cq_full=50,
            cq_pass=20,
        )
        exam.full_marks = 150
        exam.pass_marks = 53
        exam.save(update_fields=["full_marks", "pass_marks"])
        return exam, math, science


class SchoolEntriesPostTests(ExamTestBase):
    def test_entries_post_bulk_saves_and_reports_rejected_rows(self):
        exam, math, science = self.make_exam()
        response = self.client.post(
            f"/results/{exam.pk}/entries",
            {
                "entries": [
                    {
                        "studentId": str(self.student_a.pk),
                        "marks": [
                            {"subjectId": str(math.pk), "cq": 30, "mcq": 15},
                            {"subjectId": str(science.pk), "cq": 20},
                        ],
                    },
                    {
                        "studentId": str(self.student_a.pk),
                        "marks": [{"subjectId": str(math.pk), "cq": 40, "mcq": 20}],
                    },
                    {
                        "studentId": str(self.student_b.pk),
                        "marks": [{"subjectId": str(math.pk), "cq": 50}],
                    },
                    {
                        "studentId": str(self.student_b.pk),
                        "marks": [{"subjectId": "999999", "cq": 10}],
                    },
                    {
                        "studentId": "999999",
                        "marks": [{"subjectId": str(math.pk), "cq": 10}],
                    },
                    {
                        "studentId": str(self.student_b.pk),
                        "marks": [{"subjectId": str(science.pk), "cq": 60}],
                    },
                    "not-an-object",
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        data = response.data["data"]
        self.assertEqual(data["saved"], 4)
        self.assertEqual(len(data["errors"]), 4)
        self.assertEqual(
            [error["row"] for error in data["errors"]], [4, 5, 6, 7]
        )
        self.assertEqual(data["errors"][0]["message"], "Subject not found.")
        self.assertEqual(data["errors"][1]["message"], "Student not found.")
        self.assertEqual(data["errors"][2]["message"], "CQ marks are out of range.")
        self.assertEqual(
            data["errors"][3]["message"], "Each entry must be an object."
        )
        self.assertIn("4 rejected", response.data["message"])

        # Duplicate student/subject rows collapse last-wins instead of duplicating.
        self.assertEqual(ResultEntry.objects.filter(exam=exam).count(), 3)
        math_a = ResultEntry.objects.get(
            exam=exam, student=self.student_a, subject=math
        )
        self.assertEqual(float(math_a.cq_marks), 40)
        self.assertEqual(float(math_a.mcq_marks), 20)
        self.assertEqual(float(math_a.marks_obtained), 60)
        science_a = ResultEntry.objects.get(
            exam=exam, student=self.student_a, subject=science
        )
        self.assertEqual(float(science_a.marks_obtained), 20)
        math_b = ResultEntry.objects.get(
            exam=exam, student=self.student_b, subject=math
        )
        self.assertEqual(float(math_b.marks_obtained), 50)

        # GET entries still reads the saved marks back on the roster contract.
        listing = self.client.get(f"/results/{exam.pk}/entries")
        self.assertEqual(listing.status_code, 200, listing.data)
        rows = {row["studentId"]: row for row in listing.data["data"]}
        marks_a = {m["subjectId"]: m for m in rows[str(self.student_a.pk)]["subjects"]}
        self.assertTrue(marks_a[str(math.pk)]["entered"])
        self.assertEqual(marks_a[str(math.pk)]["total"], 60.0)
        marks_b = {m["subjectId"]: m for m in rows[str(self.student_b.pk)]["subjects"]}
        self.assertFalse(marks_b[str(science.pk)]["entered"])

    def test_entries_post_accepts_subject_name_and_updates_existing_mark(self):
        exam, math, science = self.make_exam()
        existing = ResultEntry.objects.create(
            exam=exam,
            student=self.student_a,
            subject=math,
            student_name="Asha",
            subject_name="Math",
            cq_marks=10,
            mcq_marks=5,
            marks_obtained=15,
        )
        response = self.client.post(
            f"/results/{exam.pk}/entries",
            {
                "entries": [
                    {
                        "studentId": str(self.student_a.pk),
                        "marks": [
                            {"name": "Math", "total": 55},
                            {"name": "Science", "absent": True},
                        ],
                    }
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["saved"], 2)
        self.assertEqual(response.data["data"]["errors"], [])
        self.assertEqual(ResultEntry.objects.filter(exam=exam).count(), 2)
        existing.refresh_from_db()
        self.assertEqual(float(existing.cq_marks), 55)
        self.assertEqual(float(existing.marks_obtained), 55)
        absent = ResultEntry.objects.get(
            exam=exam, student=self.student_a, subject=science
        )
        self.assertTrue(absent.absent)
        self.assertEqual(float(absent.marks_obtained), 0)


class TeacherMarksSaveTests(ExamTestBase):
    def setUp(self):
        super().setUp()
        SystemConfig.objects.create(
            pk=1,
            platform_name="Test School",
            exam_entry_mode=SystemConfig.ExamEntryMode.TEACHER,
        )
        self.teacher_user = User.objects.create_user(
            "mina", "pw", name="Mina", role=User.Role.TEACHER
        )
        self.teacher = Teacher.objects.create(
            name="Mina", user=self.teacher_user
        )
        self.subject = Subject.objects.create(
            label="Math", unit=self.unit, category="subject"
        )
        TeacherSubject.objects.create(
            teacher=self.teacher, subject=self.subject
        )
        self.client.force_authenticate(self.teacher_user)
        self.exam, _math, _science = self.make_exam()
        self.math = ExamSubject.objects.get(exam=self.exam, name="Math")

    def test_teacher_marks_save_in_bulk_and_duplicate_latest_wins(self):
        response = self.client.post(
            f"/teacher-exams/{self.exam.pk}/marks",
            {
                "subjectId": str(self.math.pk),
                "marks": [
                    {
                        "studentId": str(self.student_a.pk),
                        "cq": 30,
                        "mcq": 15,
                    },
                    {
                        "studentId": str(self.student_a.pk),
                        "cq": 35,
                        "mcq": 25,
                    },
                    {"studentId": str(self.student_b.pk), "absent": True},
                    {"studentId": "999999", "cq": 10},
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["saved"], 3)
        self.assertEqual(ResultEntry.objects.filter(exam=self.exam).count(), 2)
        entry_a = ResultEntry.objects.get(
            exam=self.exam, student=self.student_a, subject=self.math
        )
        self.assertEqual(float(entry_a.cq_marks), 35)
        self.assertEqual(float(entry_a.mcq_marks), 25)
        self.assertEqual(float(entry_a.marks_obtained), 60)
        entry_b = ResultEntry.objects.get(
            exam=self.exam, student=self.student_b, subject=self.math
        )
        self.assertTrue(entry_b.absent)
        self.assertEqual(float(entry_b.marks_obtained), 0)

        # A second save updates existing rows in place.
        response = self.client.post(
            f"/teacher-exams/{self.exam.pk}/marks",
            {
                "subjectId": str(self.math.pk),
                "marks": [
                    {
                        "studentId": str(self.student_a.pk),
                        "cq": 40,
                        "mcq": 20,
                    }
                ],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(ResultEntry.objects.filter(exam=self.exam).count(), 2)
        entry_a.refresh_from_db()
        self.assertEqual(float(entry_a.marks_obtained), 60)
        self.assertEqual(float(entry_a.cq_marks), 40)
        self.assertEqual(float(entry_a.mcq_marks), 20)

    def test_teacher_marks_validation_aborts_before_any_write(self):
        response = self.client.post(
            f"/teacher-exams/{self.exam.pk}/marks",
            {
                "subjectId": str(self.math.pk),
                "marks": [
                    {
                        "studentId": str(self.student_a.pk),
                        "cq": 30,
                        "mcq": 15,
                    },
                    {
                        "studentId": str(self.student_b.pk),
                        "cq": 90,
                        "mcq": 0,
                    },
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(ResultEntry.objects.filter(exam=self.exam).exists())
