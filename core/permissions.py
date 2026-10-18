"""DRF permissions for the frontend-facing API.

ModuleGatePermission enforces subscription module locks at the API level so a
locked module (e.g. Payment, Result) is not only hidden in the UI but also
rejected by the backend data endpoints. The base set — the platform shell,
students, academic setup and SMS — all maps to the single ``core`` key that
every non-empty entitlement list carries; platform-only paths (auth, meta,
modules, coaching, super-admin, reports, filter options) are not gated, and
super admins bypass every module check.
"""

from rest_framework.permissions import BasePermission

# Backend path prefix -> school module key (same keys as the Vue frontend
# MODULES catalog). Longest prefixes first so layered paths (e.g.
# /staff-attendance before /staff) resolve correctly.
MODULE_PATH_PREFIXES = [
    ("/staff-attendance", "attendance"),
    ("/payment-methods", "payment"),
    ("/parent", "parent"),
    ("/school", None),
    ("/students", "core"),
    ("/teacher-exams", "exam_result"),
    ("/teachers", None),
    ("/staff", None),
    ("/employees", None),
    ("/leaves", "payroll"),
    ("/attendance", "attendance"),
    ("/routines", "routine"),
    ("/results", "exam_result"),
    ("/payments", "payment"),
    ("/fees", "payment"),
    ("/salary", "payroll"),
    ("/sms", "core"),
    ("/events", "notice"),
    ("/filter-options", None),
    ("/reports", None),
    ("/modules", None),
    ("/coaching", None),
    ("/system", None),
    ("/super-admin", None),
    ("/admin", None),
    ("/auth", None),
    ("/meta", None),
    ("/api", None),
    ("/", None),
]


def module_for_path(path):
    """Return the module key a backend request path belongs to (or None).

    Matching is segment-aware so a prefix only covers whole path segments. A plain
    startswith() would let /omr unlock /omr/<id>/answer-keys
    and /omr/<id>/marks, leaking the MCQ-only endpoints past the gate.
    """
    for prefix, module in MODULE_PATH_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return module
    return None


class ModuleGatePermission(BasePermission):
    """Rejects requests to module-owned endpoints while the module is locked."""

    message = "This feature is not enabled for your institute."

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if user is None or not getattr(user, "is_authenticated", False):
            return True
        if getattr(user, "is_superuser", False):
            return True
        from accounts.models import User as CoachUser

        if getattr(user, "role", None) == CoachUser.Role.SUPERADMIN:
            return True
        module = module_for_path(request.path)
        if not module:
            return True
        from core.frontend_views import module_enabled

        return module_enabled(module)