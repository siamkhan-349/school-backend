from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from academics.models import Department, Section, Subject, Unit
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
        self.assertEqual(row["classId"], "cls_ka")

    def test_the_same_subject_in_two_classes_comes_back_twice_with_different_classes(self):
        self._subject("English", unit=self.ka_unit)
        self._subject("English", unit=self.ga_unit)
        rows = self._rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["classId"] for row in rows}, {"cls_ka", "cls_ga"})

    def test_a_subject_with_no_class_is_still_listed(self):
        # Dropping it would quietly remove a subject an admin can no longer pick.
        self._subject("Elective English", unit=None, unit_name="")
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["classId"])

    def test_a_subject_carries_its_department(self):
        department = Department.objects.create(unit=self.ka_unit, label="Science")
        self._subject("Physics", unit=self.ka_unit, department=department)
        row = self._rows()[0]
        self.assertEqual(row["departmentId"], department.public_id)
        self.assertEqual(row["department"], "Science")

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


class MetaSectionsTimingTests(TestCase):
    """Sections can override class hours, with a one-call apply-to-all."""

    def setUp(self):
        self.client = APIClient()
        Subscription.objects.all().delete()
        Module.objects.all().delete()
        Module.objects.create(key="core", name="Admin Core", status=Module.Status.ACTIVE)
        Subscription.objects.create(
            status=Subscription.Status.ACTIVE, enabled_modules=["core"]
        )
        self.user = User.objects.create_user("admin", "pw", name="Admin")
        self.client.force_authenticate(self.user)
        self.unit = Unit.objects.create(label="Class Six", public_id="cls_six")
        self.other = Unit.objects.create(label="Class Seven", public_id="cls_seven")

    def _create(self, label, **timing):
        response = self.client.post(
            "/meta/sections",
            {"classId": "cls_six", "label": label, **timing},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()["data"]

    def _put(self, section_id, payload):
        return self.client.put(
            f"/meta/sections/{section_id}", payload, format="json"
        )

    def test_section_create_and_list_carry_timing_fields(self):
        created = self._create(
            "A", startTime="09:00", endTime="12:00", lateMinutes=10
        )
        self.assertEqual(created["startTime"], "09:00")
        self.assertEqual(created["endTime"], "12:00")
        self.assertEqual(created["lateMinutes"], 10)
        rows = self.client.get("/meta/sections", {"classId": "cls_six"}).json()["data"]
        row = next(r for r in rows if r["id"] == created["id"])
        self.assertEqual(row["startTime"], "09:00")
        self.assertEqual(row["lateMinutes"], 10)

    def test_section_put_updates_and_clears_overrides(self):
        section = self._create("A", startTime="09:00", endTime="12:00")
        response = self._put(section["id"], {"lateMinutes": 5})
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]
        self.assertEqual(data["startTime"], "09:00")
        self.assertEqual(data["lateMinutes"], 5)
        cleared = self._put(
            section["id"],
            {"startTime": "", "endTime": "", "lateMinutes": None},
        ).json()["data"]
        self.assertEqual(cleared["startTime"], "")
        self.assertEqual(cleared["endTime"], "")
        self.assertIsNone(cleared["lateMinutes"])

    def test_section_put_apply_to_all_updates_every_section_of_the_class(self):
        first = self._create("A", startTime="09:00", endTime="12:00")
        second = self._create("B")
        foreign = Section.objects.create(unit=self.other, label="A")
        response = self._put(
            first["id"],
            {
                "startTime": "10:00",
                "endTime": "13:00",
                "lateMinutes": 15,
                "applyToAll": True,
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        for section_id in (first["id"], second["id"]):
            row = Section.objects.get(public_id=section_id)
            self.assertEqual(row.start_time.strftime("%H:%M"), "10:00")
            self.assertEqual(row.end_time.strftime("%H:%M"), "13:00")
            self.assertEqual(row.late_minutes, 15)
        foreign.refresh_from_db()
        self.assertIsNone(foreign.start_time)
        self.assertIsNone(foreign.late_minutes)

    def test_section_rejects_inverted_or_inherited_invalid_range(self):
        Unit.objects.filter(pk=self.unit.pk).update(
            start_time="08:00", end_time="12:00"
        )
        bad = self.client.post(
            "/meta/sections",
            {
                "classId": "cls_six",
                "label": "Bad",
                "startTime": "13:00",
                "endTime": "12:00",
            },
            format="json",
        )
        self.assertEqual(bad.status_code, 400)
        early_end = self.client.post(
            "/meta/sections",
            {"classId": "cls_six", "label": "Early", "endTime": "07:00"},
            format="json",
        )
        self.assertEqual(early_end.status_code, 400)
        bad_late = self.client.post(
            "/meta/sections",
            {"classId": "cls_six", "label": "Late", "lateMinutes": 999},
            format="json",
        )
        self.assertEqual(bad_late.status_code, 400)