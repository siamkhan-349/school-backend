from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Subject, Unit
from core.models import Module, Subscription


class MetaSubjectsViewTests(TestCase):
    """The subject picker has to be able to tell two subjects apart.

    A subject label is not unique across the centre -- English is taught in more
    than one class -- and a template stores subjects as plain names. Returning a
    bare list of labels gave whoever was building a sheet several identical rows
    and no way of telling which class they were picking.
    """

    def setUp(self):
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        Module.objects.create(key="core", name="Admin Core", status=Module.Status.ACTIVE)
        self.subscription = Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core"]
        )
        self.user = User.objects.create_user("admin", "pw", name="Admin")
        self.client.force_authenticate(self.user)
        self.ka_unit = Unit.objects.create(label="KA Unit", public_id="cls_ka")
        self.ga_unit = Unit.objects.create(label="GA Unit", public_id="cls_ga")

    def _subject(self, label, unit=None, **kwargs):
        return Subject.objects.create(
            label=label,
            unit=unit,
            category=kwargs.pop("category", "subject"),
            status=kwargs.pop("status", Subject.FeeType.SUBJECT),
            **kwargs,
        )

    def _rows(self):
        response = self.client.get("/meta/subjects")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        return response.json()["data"]

    def test_a_subject_carries_the_class_it_is_taught_in(self):
        self._subject("English", unit=self.ka_unit)
        row = self._rows()[0]
        self.assertEqual(row["label"], "English")
        self.assertEqual(row["unitName"], "KA Unit")
        self.assertEqual(row["unitId"], "cls_ka")

    def test_the_same_subject_in_two_classes_comes_back_twice_with_different_classes(self):
        self._subject("English", unit=self.ka_unit)
        self._subject("English", unit=self.ga_unit)
        rows = self._rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["unitName"] for row in rows}, {"KA Unit", "GA Unit"})

    def test_a_subject_with_no_class_is_still_listed(self):
        # Dropping it would quietly remove a subject an admin can no longer pick.
        self._subject("Elective English", unit=None, unit_name="")
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["unitName"], "")
        self.assertEqual(rows[0]["unitId"], "")

    def test_the_class_name_falls_back_to_the_stored_text(self):
        # Seeded rows carry the class name as text, which is all there is to show.
        self._subject("Bangla", unit=None, unit_name="KHA Unit")
        self.assertEqual(self._rows()[0]["unitName"], "KHA Unit")

    def test_inactive_and_non_subject_rows_are_left_out(self):
        self._subject("Retired", unit=self.ka_unit, is_active=False)
        self._subject("Admission Form", unit=self.ka_unit, category="admission")
        self._subject("Bus Fee", unit=self.ka_unit, status=Subject.FeeType.OTHER)
        self._subject("English", unit=self.ka_unit)
        self.assertEqual([row["label"] for row in self._rows()], ["English"])

    def test_the_rows_carry_their_own_public_id(self):
        # The picker groups on it, and two subjects sharing a label must not share
        # a key or Vue will reuse one row's DOM for the other.
        first = self._subject("English", unit=self.ka_unit)
        second = self._subject("English", unit=self.ga_unit)
        ids = {row["id"] for row in self._rows()}
        self.assertEqual(ids, {first.public_id, second.public_id})