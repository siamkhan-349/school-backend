from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

User = get_user_model()

ALLOWED = [10, 15, 25, 50, 75, 100, 150, 200]


def make_user(**extra):
    return User.objects.create_user(
        username=extra.pop("username", "pref_user"),
        password="pw-preference-12345",
        name="Pref User",
        role=User.Role.ADMIN,
        **extra,
    )


class TablePreferenceTests(APITestCase):
    url = "/api/auth/me/preferences/"

    def test_requires_authentication(self):
        response = self.client.patch(self.url, {"table_page_size": 50}, format="json")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_starts_unset_so_screens_keep_their_own_defaults(self):
        user = make_user()
        self.assertIsNone(user.table_page_size)

    def test_reads_the_current_value_from_me(self):
        user = make_user(username="pref_read")
        self.client.force_authenticate(user=user)
        response = self.client.get("/api/auth/me/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("table_page_size", response.data)
        self.assertIsNone(response.data["table_page_size"])

    def test_persists_each_allowed_size(self):
        user = make_user(username="pref_patch")
        self.client.force_authenticate(user=user)
        for size in ALLOWED:
            with self.subTest(size=size):
                response = self.client.patch(
                    self.url, {"table_page_size": size}, format="json"
                )
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                user.refresh_from_db()
                self.assertEqual(user.table_page_size, size)

    def test_refuses_a_size_that_is_not_offered_in_the_ui(self):
        user = make_user(username="pref_bad")
        self.client.force_authenticate(user=user)
        for bad in [0, 1, 7, 20, 500, -10]:
            with self.subTest(size=bad):
                response = self.client.patch(
                    self.url, {"table_page_size": bad}, format="json"
                )
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                user.refresh_from_db()
                self.assertIsNone(user.table_page_size)

    def test_refuses_a_non_integer(self):
        user = make_user(username="pref_str")
        self.client.force_authenticate(user=user)
        response = self.client.patch(
            self.url, {"table_page_size": "many"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_does_not_leak_other_user_fields(self):
        user = make_user(username="pref_massassign", table_page_size=None)
        self.client.force_authenticate(user=user)
        response = self.client.patch(
            self.url,
            {"table_page_size": 25, "role": "superadmin", "is_staff": True},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        user.refresh_from_db()
        self.assertEqual(user.table_page_size, 25)
        self.assertEqual(user.role, User.Role.ADMIN)
        self.assertFalse(user.is_staff)

    def test_is_scoped_to_the_calling_user(self):
        user = make_user(username="pref_owner", table_page_size=10)
        other = make_user(username="pref_other", table_page_size=10)
        self.client.force_authenticate(user=other)
        self.client.patch(self.url, {"table_page_size": 200}, format="json")
        user.refresh_from_db()
        self.assertEqual(user.table_page_size, 10)

    def test_rejects_write_methods_other_than_patch(self):
        user = make_user(username="pref_wrongverb")
        self.client.force_authenticate(user=user)
        for verb in ("post", "put", "delete"):
            with self.subTest(verb=verb):
                response = getattr(self.client, verb)(
                    self.url, {"table_page_size": 50}, format="json"
                )
                self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_url_name_resolves(self):
        # The trailing slash is optional in the pattern, so reverse() yields the
        # bare form; both are routed.
        self.assertEqual(reverse("auth-me-preferences"), "/api/auth/me/preferences")
        user = make_user(username="pref_url")
        self.client.force_authenticate(user=user)
        for path in ("/api/auth/me/preferences", "/api/auth/me/preferences/"):
            with self.subTest(path=path):
                response = self.client.patch(path, {"table_page_size": 50}, format="json")
                self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_duplicate_choice_values_are_rejected_by_the_field(self):
        # Guards the IntegerChoices list itself against an accidental dup.
        self.assertEqual(len(ALLOWED), len(User.TablePageSize.choices))
        self.assertEqual(sorted(User.TablePageSize.values), ALLOWED)