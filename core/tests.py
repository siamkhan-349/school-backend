from django.test import TestCase

from core.frontend_views import resolve_enabled_modules
from core.permissions import ModuleGatePermission


class ModuleGateUnauthenticatedTests(TestCase):
    """Why the scanning endpoints need their own permission class.

    The shared gate lets an anonymous request through and relies on
    IsAuthenticated to stop it. Scanning has no IsAuthenticated, so reusing that
    gate would let a locked module's endpoints answer anyone.
    """

    def test_the_shared_gate_allows_an_anonymous_request(self):
        request = type("R", (), {"user": None, "path": "/scanning/status"})()
        self.assertTrue(ModuleGatePermission().has_permission(request, None))


class CoreIncludedModulesTests(TestCase):
    """Base modules (core, students, academics, sms) ride with every non-empty
    entitlement list; an empty list stays empty (suspended)."""

    def test_empty_list_stays_suspended(self):
        self.assertEqual(resolve_enabled_modules([]), [])

    def test_none_list_stays_suspended(self):
        self.assertEqual(resolve_enabled_modules(None), [])

    def test_any_module_pulls_the_base_set(self):
        self.assertEqual(
            set(resolve_enabled_modules(["payment"])),
            {"core", "students", "academics", "sms", "payment"},
        )

    def test_base_modules_cannot_be_dropped(self):
        self.assertEqual(
            set(resolve_enabled_modules(["attendance", "payroll"])),
            {"core", "students", "academics", "sms", "attendance", "payroll"},
        )
