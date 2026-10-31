"""DRF permissions for the frontend-facing API.

ModuleGatePermission enforces subscription module locks at the API level so a
locked module (e.g. Payment, Result) is not only hidden in the UI but also
rejected by the backend data endpoints. The base set — the platform shell,
students, academic setup and SMS — all maps to the single ``core`` key that
every non-empty entitlement list carries; platform-only paths (auth, meta,
modules, coaching, the dashboard contract) are not gated, and super admins
bypass every module check.

A few paths are read-open even while their module is locked, because the shell
and forms read them: the school profile (the header shows the school name and
timings on every screen) and the salary-type pickers (the teacher form
defaults to Monthly). Only their writes belong to the module — see
WRITE_GATED_PATHS. Filter options get the same treatment inside the view
itself, because fee-only rows must stay editable for fee setup even while
Settings is locked.
"""

from rest_framework.permissions import BasePermission

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

# Backend path prefix -> school module key (same keys as the Vue frontend
# MODULES catalog). Longest prefixes first so layered paths (/teachers/me
# before /teachers, /coaching/users before /coaching) resolve correctly.
MODULE_PATH_PREFIXES = [
    ("/public/site", "website"),
    ("/public/contact", "website"),
    ("/website", "website"),
    ("/public/admission-applications", "online_apply"),
    ("/public/apply", "online_apply"),
    ("/admission-applications", "online_apply"),
    ("/staff-attendance", "payroll"),
    ("/teacher-exams", "exam_result"),
    ("/teacher-subjects", "staff"),
    ("/teachers/me", None),
    ("/teachers", "staff"),
    ("/staff", "staff"),
    ("/employees", "staff"),
    ("/salary-types", "payroll"),
    ("/payment-methods", "payment"),
    ("/parent", "parent"),
    ("/school", None),
    ("/students", "core"),
    ("/leaves", "payroll"),
    ("/attendance", "attendance"),
    ("/routines", "routine"),
    ("/results", "exam_result"),
    ("/payments", "payment"),
    ("/fees", "payment"),
    ("/salary", "payroll"),
    ("/ledger-heads", "accounts"),
    ("/ledger", "accounts"),
    ("/sms", "core"),
    ("/events", "notice"),
    ("/filter-options", None),
    ("/reports", None),
    ("/modules", None),
    ("/coaching/users", "users"),
    ("/coaching", None),
    ("/system/config", "settings"),
    ("/system", None),
    ("/super-admin", None),
    ("/admin", None),
    ("/auth", None),
    ("/meta", None),
    ("/api", None),
    ("/", None),
]

# Reads of these paths stay open while their module is locked (the shell and
# every form read them); only the writes are gated. /filter-options is not
# listed: its write lock lives in the view (FilterOptionsView) so the
# fee-only rows the fee setup edits stay writable.
WRITE_GATED_PATHS = ("/system/config", "/salary-types")


def path_matches(path, prefix):
    """Segment-aware prefix match: /staff only covers /staff and /staff/<x>."""
    return path == prefix or path.startswith(prefix + "/")


def module_for_path(path):
    """Return the module key a backend request path belongs to (or None).

    Matching is segment-aware so a prefix only covers whole path segments. A
    plain startswith() would let /staff cover /staff-attendance and /teachers
    cover lookalike siblings, silently widening whichever entry sits first.
    """
    for prefix, module in MODULE_PATH_PREFIXES:
        if path_matches(path, prefix):
            return module
    return None


def is_write_gated(path):
    """Whether only the writes of this path are module-gated (reads stay open)."""
    return any(path_matches(path, prefix) for prefix in WRITE_GATED_PATHS)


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
        if request.method in SAFE_METHODS and is_write_gated(request.path):
            return True
        from core.frontend_views import module_enabled

        return module_enabled(module)
