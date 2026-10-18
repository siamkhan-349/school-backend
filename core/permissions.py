"""DRF permissions for the frontend-facing API.

ModuleGatePermission enforces subscription module locks at the API level so a
locked module (e.g. Payment, Result) is not only hidden in the UI but also
rejected by the backend data endpoints. Platform/core endpoints (auth, meta,
modules, coaching, super-admin, reports, sms, students, filter options) are
always reachable, and super admins bypass every module check.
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
    ("/students", "students"),
    ("/teacher-exams", "exam_result"),
    ("/teachers", None),
    ("/staff", None),
    ("/employees", None),
    ("/leaves", "payroll"),
    ("/attendance", "attendance"),
    ("/routines", "routine"),
    ("/results", "exam_result"),
    ("/payments", "payment"),
    ("/salary", "payroll"),
    ("/sms", "sms"),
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


class ScanningModulePermission(BasePermission):
    """Gates the scanning endpoints on the Scanning module alone.

    ``ModuleGatePermission`` lets an unauthenticated request through, which is
    what the rest of the API needs: a locked module only stops a signed-in user,
    and a signed-out one is already stopped by ``IsAuthenticated``. The scanning
    endpoints carry no login and no permission check at all, so for those the
    only thing left to enforce the module is this class, and it has to hold for
    anonymous callers too. Otherwise a locked Scanning module would leave both
    endpoints wide open, which is the opposite of what the module switch means.

    Super admins keep their usual bypass so the platform side can inspect it.
    """

    message = "The Scanning module is not enabled for your institute."

    def has_permission(self, request, view):
        from core.frontend_views import module_enabled

        return module_enabled("scanning")