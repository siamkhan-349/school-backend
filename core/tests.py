from django.test import TestCase

from core.frontend_views import resolve_enabled_modules
from core.permissions import ModuleGatePermission


class ModuleGateUnauthenticatedTests(TestCase):
    """The shared gate defers anonymous requests to IsAuthenticated.

    The gate returns True when no user is signed in and lets the view's
    IsAuthenticated layer stop the request. Any module-gated endpoint that is
    not IsAuthenticated-protected would therefore answer anyone — which is why
    such views must pair the gate with their own check.
    """

    def test_the_shared_gate_allows_an_anonymous_request(self):
        request = type("R", (), {"user": None, "path": "/attendance"})()
        self.assertTrue(ModuleGatePermission().has_permission(request, None))


class CoreIncludedModulesTests(TestCase):
    """The base set rides in one "core" key: every non-empty entitlement list
    carries it; an empty list stays empty (suspended); a dependent module
    pulls its data modules along (dependency closure)."""

    def test_empty_list_stays_suspended(self):
        self.assertEqual(resolve_enabled_modules([]), [])

    def test_none_list_stays_suspended(self):
        self.assertEqual(resolve_enabled_modules(None), [])

    def test_any_module_pulls_core(self):
        self.assertEqual(set(resolve_enabled_modules(["payment"])), {"core", "payment"})

    def test_core_survives_an_addon_list(self):
        # Payroll reads teacher/staff records (salary sheets and staff
        # attendance), so the closure pulls `staff` in as well.
        self.assertEqual(
            set(resolve_enabled_modules(["attendance", "payroll"])),
            {"core", "attendance", "payroll", "staff"},
        )

    def test_a_dependent_module_pulls_its_data_module(self):
        # The salary sheet lists staff records, so Payroll pulls Staff in.
        self.assertEqual(
            set(resolve_enabled_modules(["payroll"])),
            {"core", "payroll", "staff"},
        )

    def test_screens_with_optional_staff_features_stay_independent(self):
        # Routine, exams, notices and user logins pause only their
        # Teachers & Staff options — the modules themselves run without it.
        for key in ("routine", "exam_result", "notice", "users"):
            self.assertEqual(set(resolve_enabled_modules([key])), {"core", key})

    def test_dependencies_close_transitively(self):
        # Monitor streams student Attendance — that pull is the whole chain.
        self.assertEqual(
            set(resolve_enabled_modules(["monitor"])),
            {"core", "monitor", "attendance"},
        )

    def test_staff_alone_pulls_nothing(self):
        self.assertEqual(set(resolve_enabled_modules(["staff"])), {"core", "staff"})
