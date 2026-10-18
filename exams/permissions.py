"""Who may use the exam + result screens.

Exams and results are admin work: the frontend admits only the institute
admin and the platform super admin to those pages, and an accountant has no
reason to read a student's marks either.

``MANAGEMENT_ROLES`` in students.permissions would also admit an accountant.
The exam pages do not, so the exam API does not either.
"""

from rest_framework.permissions import BasePermission

from accounts.models import User

ADMIN_ROLES = (User.Role.SUPERADMIN, User.Role.ADMIN)


class IsAdminOrSuperadmin(BasePermission):
    """Only an institute admin or a platform super admin."""

    message = "Only an admin can manage exams and results."

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        return bool(user and getattr(user, "is_authenticated", False) and user.role in ADMIN_ROLES)
