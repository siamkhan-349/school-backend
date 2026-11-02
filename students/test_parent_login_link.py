"""The guardian-phone → parent login link across student create/update/delete.

Plan contract: admitting (or editing) a student keeps exactly one parent login
for the live guardian phone — created when absent (password left for the OTP
flow), and moved when the phone changes so no login keeps a child it no longer
owns. Deleting the student must drop the reference, not leave a dead pk behind.
"""

from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from core.models import Module, Subscription
from students.models import Guardian, Student
from students.tests import BulkStudentTestsBase


def ref_ids(refs):
    """children_refs carry either {"id": pk} rows or bare pks (legacy)."""
    return [str(r.get("id") if isinstance(r, dict) else r) for r in refs]


class ParentLoginLinkTests(BulkStudentTestsBase):
    def _create(self, **extra):
        payload = {
            "name": "Nadia",
            "gender": "female",
            "status": "active",
            "unitId": self.unit.public_id,
        }
        payload.update(extra)
        return self.client.post("/students", payload, format="json")

    def test_admit_creates_a_phone_login_with_no_password(self):
        response = self._create(guardianPhone="01700000010", guardianName="Mum")

        self.assertEqual(response.status_code, 201, response.data)
        student = Student.objects.get(name="Nadia")
        parent = User.objects.get(role=User.Role.PARENT, phone="01700000010")
        self.assertEqual(parent.username, "01700000010")
        self.assertTrue(parent.password.startswith("!"))  # unusable password
        self.assertIn(str(student.pk), ref_ids(parent.children_refs))

    def test_a_second_child_joins_the_same_login(self):
        first = Student.objects.create(name="Nadia", unit=self.unit, section=self.section)
        Guardian.objects.create(student=first, phone="01700000011")
        parent = User.objects.create_user(
            username="01700000011", password=None,
            name="Mum", role=User.Role.PARENT, phone="01700000011",
        )
        parent.set_unusable_password()
        parent.save(update_fields=["password"])

        response = self._create(guardianPhone="01700000011")
        self.assertEqual(response.status_code, 201, response.data)
        second = Student.objects.exclude(pk=first.pk).first()
        parent.refresh_from_db()
        self.assertIn(str(second.pk), ref_ids(parent.children_refs))
        self.assertEqual(User.objects.filter(role=User.Role.PARENT).count(), 1)

    def test_a_formatted_phone_still_matches_the_existing_login(self):
        Student.objects.create(name="Nadia", unit=self.unit, section=self.section)
        parent = User.objects.create_user(
            username="01700000012", password=None,
            name="Mum", role=User.Role.PARENT, phone="01700000012",
        )
        parent.set_unusable_password()
        parent.save(update_fields=["password"])

        response = self._create(guardianPhone="+8801700000012")
        self.assertEqual(response.status_code, 201, response.data)
        linked = User.objects.filter(role=User.Role.PARENT).count()
        self.assertEqual(linked, 1)  # formatted input did not spawn a twin login

    def test_a_teacher_phone_is_not_collision_crash(self):
        # Regression: teacher logins take the phone as their username; the
        # parent path must suffix its username instead of raising IntegrityError.
        User.objects.create_user(
            username="01700000013",
            password="pw-long-enough",
            name="Sir",
            role=User.Role.TEACHER,
            phone="01700000013",
        )
        response = self._create(guardianPhone="01700000013")
        self.assertEqual(response.status_code, 201, response.data)
        parent = User.objects.get(role=User.Role.PARENT, phone="01700000013")
        self.assertNotEqual(parent.username, "01700000013")

    def test_editing_the_guardian_phone_moves_the_child(self):
        student = Student.objects.create(name="Nadia", unit=self.unit, section=self.section)
        Guardian.objects.create(student=student, phone="01700000014")
        old = User.objects.create_user(
            username="01700000014", password=None,
            name="Old", role=User.Role.PARENT, phone="01700000014",
        )
        old.children_refs = [{"id": student.pk}]
        old.save(update_fields=["children_refs"])

        response = self.client.patch(
            f"/students/{student.pk}", {"guardianPhone": "01700000015"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        old.refresh_from_db()
        self.assertEqual(
            [r for r in ref_ids(old.children_refs) if r == str(student.pk)], []
        )
        new = User.objects.get(role=User.Role.PARENT, phone="01700000015")
        self.assertIn(str(student.pk), ref_ids(new.children_refs))

    def test_untouched_phone_edit_does_not_churn_the_link(self):
        student = Student.objects.create(name="Nadia", unit=self.unit, section=self.section)
        Guardian.objects.create(student=student, phone="01700000016", name="Mum")
        parent = User.objects.create_user(
            username="01700000016", password=None,
            name="Mum", role=User.Role.PARENT, phone="01700000016",
        )
        parent.set_unusable_password()
        parent.children_refs = [{"id": student.pk}]
        parent.save(update_fields=["children_refs"])

        response = self.client.patch(
            f"/students/{student.pk}", {"guardianName": "New Mum"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        parent.refresh_from_db()
        self.assertEqual(ref_ids(parent.children_refs), [str(student.pk)])

    def test_deleting_the_student_clears_every_reference(self):
        student = Student.objects.create(name="Nadia", unit=self.unit, section=self.section)
        Guardian.objects.create(student=student, phone="01700000017")
        parent = User.objects.create_user(
            username="01700000017", password=None,
            name="Mum", role=User.Role.PARENT, phone="01700000017",
        )
        parent.children_refs = [{"id": student.pk}]
        parent.save(update_fields=["children_refs"])

        response = self.client.delete(f"/students/{student.pk}")
        self.assertEqual(response.status_code, 200, response.data)
        parent.refresh_from_db()
        self.assertEqual(parent.children_refs, [])
