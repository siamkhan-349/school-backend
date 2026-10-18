from rest_framework.permissions import SAFE_METHODS, BasePermission

from accounts.models import User

MANAGEMENT_ROLES = (User.Role.SUPERADMIN, User.Role.ADMIN, User.Role.ACCOUNTANT)
ADMIN_ROLES = (User.Role.SUPERADMIN, User.Role.ADMIN)
STAFF_ROLES = MANAGEMENT_ROLES + (User.Role.TEACHER,)


def _has_role(user, roles):
    return bool(
        user
        and user.is_authenticated
        and user.role in roles
    )


class IsManagementStaffOrReadOnly(BasePermission):
    """Superadmin/Admin/Accountant may write; everyone else read-only."""

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return request.user and request.user.is_authenticated
        return _has_role(request.user, MANAGEMENT_ROLES)


class IsManagementRole(BasePermission):
    """Only superadmin/admin/accountant — for reads and writes alike.

    The "or read-only" classes leave reads open to every signed-in account;
    endpoints using this class carry records (SMS history, balances) that
    should not leave the management accounts at all.
    """

    message = "This is available to management staff only."

    def has_permission(self, request, view):
        return _has_role(request.user, MANAGEMENT_ROLES)


class IsAdminWriteOrReadOnly(BasePermission):
    """Superadmin/Admin may write; everyone else read-only."""

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return request.user and request.user.is_authenticated
        return _has_role(request.user, ADMIN_ROLES)


class IsStaffWriteOrReadOnly(BasePermission):
    """Superadmin/Admin/Accountant/Teacher may write; everyone else read-only."""

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return request.user and request.user.is_authenticated
        return _has_role(request.user, STAFF_ROLES)