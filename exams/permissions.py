"""Who may read the refused-scan list.

A refused sheet is a submission the backend could not grade, kept whole so
nothing the scanner handed over is lost. Reading one means seeing a student's
answered bubbles, so the gate is deliberately narrow: the same two roles that
reach the exam page at all, and nothing wider.

``MANAGEMENT_ROLES`` in students.permissions would also admit an accountant.
An accountant has no reason to read a student's marked sheet, and the exams
pages do not admit them either, so the refused list does not either. The
frontend hides these endpoints behind the admin panel's own path check; this
class is what makes the same rule true at the API.
"""

from rest_framework.permissions import BasePermission

from accounts.models import User

ADMIN_ROLES = (User.Role.SUPERADMIN, User.Role.ADMIN)


class IsAdminOrSuperadmin(BasePermission):
    """Only an institute admin or a platform super admin."""

    message = "Only an admin can view refused OMR sheets."

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        return bool(user and getattr(user, "is_authenticated", False) and user.role in ADMIN_ROLES)
