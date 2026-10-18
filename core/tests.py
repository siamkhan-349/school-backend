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
    """The base set rides in one "core" key: every non-empty entitlement list
    carries it; an empty list stays empty (suspended)."""

    def test_empty_list_stays_suspended(self):
        self.assertEqual(resolve_enabled_modules([]), [])

    def test_none_list_stays_suspended(self):
        self.assertEqual(resolve_enabled_modules(None), [])

    def test_any_module_pulls_core(self):
        self.assertEqual(set(resolve_enabled_modules(["payment"])), {"core", "payment"})

    def test_core_survives_an_addon_list(self):
        self.assertEqual(
            set(resolve_enabled_modules(["attendance", "payroll"])),
            {"core", "attendance", "payroll"},
        )
