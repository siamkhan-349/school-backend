"""Who may reach the platform-side settings.

The admin's own credentials and the institute's module entitlements are
platform settings, not institute settings: they decide who can log in at all and
which paid features exist. Both screens live under the super-admin area, so the
frontend already treats them as platform-only — but the frontend is a client and
can be skipped. These classes make the same rule true at the API.

This exists because the global default is ``IsAuthenticated`` plus the module
gate, and neither of those says anything about *role*. Both of these paths were
mapped to no module in ``core.permissions`` (they are platform screens, not a
locked feature), so without a class here the only thing standing between a
parent's session and the institute admin's password was being logged in at all.
"""

from rest_framework.permissions import SAFE_METHODS, BasePermission

from .models import User

SUPERADMIN_ROLES = (User.Role.SUPERADMIN,)


def _is_superadmin(user):
    return bool(
        getattr(user, "is_authenticated", False)
        and (getattr(user, "is_superuser", False) or user.role in SUPERADMIN_ROLES)
    )


def is_institute_admin(user):
    """The school's own admin (not platform staff, not a teacher/parent)."""
    return bool(
        getattr(user, "is_authenticated", False)
        and getattr(user, "role", None) == User.Role.ADMIN
    )


class IsSuperAdmin(BasePermission):
    """Only a platform super admin, for reads and writes alike.

    Nothing here is institute data, so there is no "read is fine, write is not"
    split: seeing the admin's email is the same disclosure as being able to
    replace their password.
    """

    message = "Only a super admin can do this."

    def has_permission(self, request, view):
        return _is_superadmin(getattr(request, "user", None))


class IsSuperAdminOrReadOnly(BasePermission):
    """Anyone signed in may read; only a super admin may write.

    For the entitlements endpoint, where the read half is not a platform secret:
    the whole admin panel reads it on load to decide which navigation to draw, so
    gating the read would hide the menu from every signed-in user rather than
    protect anything.
    """

    message = "Only a super admin can change this."

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            user = getattr(request, "user", None)
            return bool(user and getattr(user, "is_authenticated", False))
        return _is_superadmin(getattr(request, "user", None))


class IsSuperAdminOrAdminWriteOrReadOnly(BasePermission):
    """Anyone signed in may read; super admin and institute admin may write.

    The view enforces the field split: the institute admin may only touch its
    own school-profile fields (name, address, phone, timings), while platform
    fields (institute type, SMS mode, seat limits, maintenance, ...) stay
    super-admin only. Teachers, accountants and parents cannot write at all.
    """

    message = "Only a super admin or the institute admin can change this."

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            user = getattr(request, "user", None)
            return bool(user and getattr(user, "is_authenticated", False))
        user = getattr(request, "user", None)
        return _is_superadmin(user) or is_institute_admin(user)


class IsInstituteAdmin(BasePermission):
    """Only the institute admin (or super admin) — for user management.

    Reads and writes alike: the user list itself (names, phones, roles) is
    not for teachers/parents/accountants to browse.
    """

    message = "Only the institute admin can manage users."

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        return bool(
            getattr(user, "is_authenticated", False)
            and (_is_superadmin(user) or is_institute_admin(user))
        )


class IsWebsiteCmsUser(BasePermission):
    """Website CMS content team: the platform super admin OR the institute admin.

    The website dashboard now has two roles (WEBSITE_SPLIT_PLAN.md): the super
    admin runs the whole show (theme, home layout, pages, SEO, SMTP), while
    the institute admin contributes content — notices, news/events, gallery,
    committee, messages, about/admission copy, digital-class, the contact
    inbox. Every endpoint behind this class is content CRUD; the control
    endpoints (WebsiteConfigView, HomeContentView, Slider*/Stat*, pages,
    email settings) stay behind ``IsSuperAdmin`` so the institute admin can
    never redraw the theme, hide a home component or create a page.
    """

    message = (
        "Only a super admin or the institute admin can edit website content. "
        "Theme, layout and pages belong to the super admin."
    )

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        return bool(
            getattr(user, "is_authenticated", False)
            and (_is_superadmin(user) or is_institute_admin(user))
        )
