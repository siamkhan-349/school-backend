"""Frontend-facing accounts API (bare routes, envelope-wrapped).

Mirrors mock ``/auth/change-password``, ``/admin/credentials`` and
``/coaching/users`` while reusing the real ``User`` model.
"""

import re

from django.db.models import Q
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.status import (
    HTTP_200_OK,
    HTTP_400_BAD_REQUEST,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
)
from rest_framework.views import APIView

from core.api import EnvelopeMixin, as_datetime_iso, ok

from .models import User
from .permissions import IsInstituteAdmin, IsSuperAdmin

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

ALLOWED_ROLES = ("teacher", "parent", "accountant")

# Which subscription module opens each login panel. Creating (or moving) an
# account into a locked panel must be refused: the login could never be used.
# Teacher and accountant panels are part of the school build itself (no
# subscription module owns them), so only the parent portal has a gate here.
ROLE_PANEL_MODULE = {
    "parent": "parent",
}


def normalize_phone(value):
    digits = re.sub(r"\D+", "", str(value or ""))
    if len(digits) == 13 and digits.startswith("88"):
        digits = digits[2:]
    return digits


def resolve_enabled_modules(enabled):
    deps = {"payroll": ("students",)}
    result = set(enabled or [])
    changed = True
    while changed:
        changed = False
        for module in list(result):
            for dependency in deps.get(module, ()):
                if dependency not in result:
                    result.add(dependency)
                    changed = True
    return list(result)


def enabled_module_keys():
    from core.models import Subscription

    # Fallback mirrors the seeded catalog (core.management.commands.seed_school);
    # used only when no active Subscription row exists (unseeded database).
    modules = [
        "core", "students", "academics", "attendance", "routine", "exam_result",
        "payment", "payroll", "sms", "notice", "parent",
    ]
    sub = Subscription.objects.filter(status=Subscription.Status.ACTIVE).first()
    raw = sub.enabled_modules if sub else modules
    return resolve_enabled_modules(raw)


def module_enabled(key):
    return key in enabled_module_keys()


def role_panel_locked(role):
    """Whether accounts of this role currently have no panel to sign into."""
    module = ROLE_PANEL_MODULE.get(str(role or ""))
    return bool(module) and not module_enabled(module)


def _link_teacher_profile(user, teacher_public_id):
    """Point a teacher-role login at its Teacher/Staff record (or unlink).

    Sets both sides: Teacher.user and User.profile (GenericFK). Passing an
    empty value clears a previous link. Unknown ids are ignored, never saved.
    """
    from django.contrib.contenttypes.models import ContentType

    from staff.models import Teacher

    if getattr(user, "pk", None) is None:
        return
    Teacher.objects.filter(user=user).update(user=None)
    teacher = None
    text = str(teacher_public_id or "").strip()
    if text:
        teacher = Teacher.objects.filter(public_id=text).first()
    if teacher is not None:
        teacher.user = user
        teacher.save(update_fields=["user"])
        user.profile_content_type = ContentType.objects.get_for_model(Teacher)
        user.profile_id = teacher.pk
    else:
        user.profile_content_type = None
        user.profile_id = None
    user.save(update_fields=["profile_content_type", "profile_id"])


class CoachingUserFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    role = serializers.CharField()
    name = serializers.CharField()
    username = serializers.CharField()
    phone = serializers.CharField()
    profileId = serializers.SerializerMethodField()
    status = serializers.CharField()
    lastLogin = serializers.SerializerMethodField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()
    children = serializers.SerializerMethodField()
    teacherId = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.public_id

    def get_profileId(self, obj):
        profile = obj.profile
        if profile and hasattr(profile, "public_id"):
            return profile.public_id
        return ""

    def get_teacherId(self, obj):
        from staff.models import Teacher

        profile = obj.profile
        if profile is not None and isinstance(profile, Teacher):
            return profile.public_id or ""
        linked = Teacher.objects.filter(user=obj).first()
        return linked.public_id if linked else ""

    def get_lastLogin(self, obj):
        if not obj.last_login:
            return ""
        return obj.last_login.strftime("%Y-%m-%d %H:%M")

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)

    def get_children(self, obj):
        from students.models import Student

        refs = obj.children_refs or []
        children = []
        for ref in refs:
            student_id = ref.get("id") if isinstance(ref, dict) else str(ref)
            child = Student.find(student_id)
            children.append(
                {
                    "id": str(child.pk) if child else student_id,
                    "name": child.name if child else (ref.get("name", "") if isinstance(ref, dict) else ""),
                    "roll": str(child.roll) if child else (ref.get("roll", "") if isinstance(ref, dict) else ""),
                }
            )
        return children


class CoachingUserView(EnvelopeMixin, APIView):
    # Usernames, phones and roles are not for teachers/parents to browse —
    # only the institute admin (or super admin) manages logins.
    permission_classes = [IsInstituteAdmin]

    def _filter_queryset(self):
        qs = User.objects.all().order_by("created_at", "pk")
        # The superadmin owns the whole system and is managed outside this
        # screen, so its row is never listed here alongside coaching users.
        qs = qs.exclude(role=User.Role.SUPERADMIN)
        # Existing accounts stay listed even for locked panels: the admin can
        # still rename, deactivate or delete them. Only creating into (or
        # moving into) a locked panel is refused — see post/put. Parents keep
        # their historical behaviour below.
        if not module_enabled("parent"):
            qs = qs.exclude(role=User.Role.PARENT)
        params = self.request.query_params
        if params.get("role"):
            qs = qs.filter(role=params["role"])
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        search = params.get("search")
        if search:
            q = str(search)
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(username__icontains=q)
                | Q(phone__icontains=q)
            )
        return qs

    def get(self, request, public_id=None):
        if public_id:
            return self._retrieve(public_id)
        data = CoachingUserFrontSerializer(self._filter_queryset(), many=True).data
        return ok(data, message="Users retrieved")

    def _retrieve(self, public_id):
        user = User.objects.filter(public_id=public_id).first()
        if not user or (user.role == User.Role.PARENT and not module_enabled("parent")):
            return Response(
                {"success": False, "message": "User not found", "errors": {}},
                status=HTTP_404_NOT_FOUND,
            )
        return ok(CoachingUserFrontSerializer(user).data, message="User retrieved")

    def post(self, request):
        payload = request.data
        username = str(payload.get("username") or "").lower().strip()
        name = str(payload.get("name") or "")
        password = str(payload.get("password") or "")
        if not username or not name or not password:
            return Response(
                {"success": False, "message": "Name, user name and password are required", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        role = str(payload.get("role") or "parent")
        role = role if role in ALLOWED_ROLES else "parent"
        if role_panel_locked(role):
            return Response(
                {"success": False, "message": "This account type is locked. Enable its panel first.", "errors": {}},
                status=HTTP_403_FORBIDDEN,
            )
        phone = str(payload.get("phone") or "").strip()
        if User.objects.filter(username__iexact=username).exists():
            return Response(
                {"success": False, "message": "A user with this user name already exists", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        if phone and User.objects.filter(phone__iexact=normalize_phone(phone)).exists():
            return Response(
                {"success": False, "message": "A user with this phone number already exists", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        children = payload.get("children")
        if isinstance(children, list):
            children = [{"id": c if isinstance(c, str) else c.get("id")} for c in children]
            children = [c for c in children if c["id"]]
        else:
            children = []
        if role == "teacher" and not str(payload.get("teacherId") or "").strip():
            return Response(
                {"success": False, "message": "Link a teacher/staff profile — teacher logins require one", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        if role == "parent" and not children:
            return Response(
                {"success": False, "message": "Link at least one child — a parent with no child sees nothing", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        user = User.objects.create(
            username=username,
            name=name,
            role=role,
            phone=phone,
            status=payload.get("status") or User.Status.ACTIVE,
            children_refs=children,
        )
        user.set_password(password)
        user.save(update_fields=["password"])
        if role == "teacher":
            _link_teacher_profile(user, payload.get("teacherId"))
        return ok(CoachingUserFrontSerializer(user).data, message="User created", status=201)

    def put(self, request, public_id):
        user = User.objects.filter(public_id=public_id).first()
        if not user:
            return Response(
                {"success": False, "message": "User not found", "errors": {}},
                status=HTTP_404_NOT_FOUND,
            )
        payload = request.data
        new_username = str(payload.get("username") or user.username).lower().strip()
        new_phone = str(payload.get("phone") or user.phone).strip() if "phone" in payload else user.phone
        if new_username != user.username:
            if User.objects.filter(username__iexact=new_username).exclude(pk=user.pk).exists():
                return Response(
                    {"success": False, "message": "A user with this user name already exists", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
        if new_phone and normalize_phone(new_phone) != normalize_phone(user.phone):
            dup = User.objects.filter(phone__iexact=normalize_phone(new_phone)).exclude(pk=user.pk).exists()
            if dup:
                return Response(
                    {"success": False, "message": "A user with this phone number already exists", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
        if "name" in payload:
            name = payload["name"]
            user.name = name if name else user.name
        if "role" in payload:
            role = str(payload["role"])
            role = role if role in ALLOWED_ROLES else "parent"
            # Moving an account INTO a locked panel is refused; every other
            # edit (including deactivating a locked-panel account) stays
            # allowed so locked panels remain manageable.
            if role != user.role and role_panel_locked(role):
                return Response(
                    {"success": False, "message": "This account type is locked. Enable its panel first.", "errors": {}},
                    status=HTTP_403_FORBIDDEN,
                )
            user.role = role
        # Switching INTO teacher without a link creates a useless login.
        if "role" in payload and str(payload.get("role") or "") == "teacher" and user.role == "teacher":
            from staff.models import Teacher as _Teacher

            has_link = bool(payload.get("teacherId")) or _Teacher.objects.filter(user=user).exists() or bool(
                getattr(user, "profile_id", None)
            )
            if not has_link:
                return Response(
                    {"success": False, "message": "Link a teacher/staff profile — teacher logins require one", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
        # A parent login with no child lands on an empty portal — the create
        # path refuses this, so moving an account INTO the parent role (or
        # clearing its children here) must be refused too. Older childless
        # parents stay editable for anything that does not touch role/children.
        if ("role" in payload or "children" in payload) and user.role == "parent":
            incoming = payload["children"] if "children" in payload else (user.children_refs or [])
            parsed = incoming if isinstance(incoming, list) else []
            if not [c for c in parsed if (c if isinstance(c, str) else c.get("id"))]:
                return Response(
                    {"success": False, "message": "Link at least one child — a parent with no child sees nothing", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
        if "status" in payload:
            user.status = payload["status"]
        if "children" in payload:
            children = payload["children"]
            if isinstance(children, list):
                user.children_refs = [
                    {"id": c if isinstance(c, str) else c.get("id")}
                    for c in children
                    if (c if isinstance(c, str) else c.get("id"))
                ]
        user.username = new_username
        if new_phone:
            user.phone = new_phone
        else:
            user.phone = ""
        if payload.get("password"):
            user.set_password(str(payload["password"]))
        user.save()
        if "teacherId" in payload and user.role == "teacher":
            _link_teacher_profile(user, payload.get("teacherId"))
        return ok(CoachingUserFrontSerializer(user).data, message="User updated")

    def delete(self, request, public_id):
        user = User.objects.filter(public_id=public_id).first()
        if not user:
            return Response(
                {"success": False, "message": "User not found", "errors": {}},
                status=HTTP_404_NOT_FOUND,
            )
        user.delete()
        return ok(None, message="User deleted")


class AdminCredentialsView(EnvelopeMixin, APIView):
    """The institute admin's own login, read and replaced by a super admin.

    Gated because this is the one endpoint that hands over the whole system: it
    sets the admin's password outright, without the current one. Every signed-in
    user could reach it before, so a parent's session was enough to take the
    institute over.
    """

    permission_classes = [IsSuperAdmin]

    def _admin(self):
        admin = (
            User.objects.filter(role=User.Role.ADMIN)
            .exclude(is_superuser=True)
            .order_by("pk")
            .first()
        )
        if not admin:
            admin = User.objects.filter(role=User.Role.SUPERADMIN).first()
        return admin

    def get(self, request):
        admin = self._admin()
        email = (admin.username if admin else "").lower()
        return ok({"email": email, "hasPassword": bool(admin and admin.password)}, message="Admin credentials retrieved")

    def post(self, request):
        email = str(request.data.get("email") or "").lower().strip()
        password = str(request.data.get("password") or "")
        if not email or not EMAIL_PATTERN.match(email):
            return Response(
                {"success": False, "message": "A valid admin email is required", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        if len(password) < 6:
            return Response(
                {"success": False, "message": "Password must be at least 6 characters", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        admin = self._admin()
        if admin is None:
            admin = User.objects.create(
                username=email,
                name="Admin",
                role=User.Role.ADMIN,
                status=User.Status.ACTIVE,
            )
        admin.username = email
        admin.set_password(password)
        admin.save()
        return ok({"email": email}, message="Admin credentials updated", status=HTTP_200_OK)


class ChangePasswordView(EnvelopeMixin, APIView):
    """Change the signed-in user's own password.

    The account being changed comes from the session, not from the body. A
    "change my password" endpoint that names its own target is a way to aim the
    request at somebody else's account, and while the current password was still
    required so it was not a shortcut, it meant every user of the product was
    holding a reset tool pointed at the whole user table. A body that names a
    different account is now refused rather than quietly ignored, so the client
    finds out instead of getting a success for an account it did not change.
    """

    def put(self, request):
        user = request.user
        current_password = str(request.data.get("currentPassword") or "")
        new_password = str(request.data.get("newPassword") or "")

        identifier = str(
            request.data.get("username") or request.data.get("email") or request.data.get("phone") or ""
        ).lower().strip()
        if identifier:
            named = (
                User.objects.filter(username__iexact=identifier).first()
                or User.objects.filter(phone__iexact=normalize_phone(identifier)).first()
            )
            if not named or named.pk != user.pk:
                return Response(
                    {
                        "success": False,
                        "message": "You can only change your own password.",
                        "errors": {},
                    },
                    status=HTTP_403_FORBIDDEN,
                )
        if len(new_password) < 6:
            return Response(
                {"success": False, "message": "New password must be at least 6 characters", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        if user.password and not current_password:
            return Response(
                {"success": False, "message": "Current password is required", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        if user.password and not user.check_password(current_password):
            return Response(
                {"success": False, "message": "Current password is incorrect", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        user.set_password(new_password)
        user.save(update_fields=["password"])
        return ok(None, message="Password updated", status=HTTP_200_OK)