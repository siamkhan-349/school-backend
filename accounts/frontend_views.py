"""Frontend-facing accounts API (bare routes, envelope-wrapped).

Serves ``/auth/change-password``, the school's ``/coaching/users`` screen and
the super-admin System page's single ``/system/admin`` login on top of the real
``User`` model.
"""

import re

from django.conf import settings
from django.db.models import Q
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.status import (
    HTTP_200_OK,
    HTTP_400_BAD_REQUEST,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
)
from rest_framework.views import APIView

from core.api import EnvelopeMixin, as_datetime_iso, ok
from core.permissions import ModuleGatePermission

from .models import User, PasswordResetOTP
from .permissions import IsInstituteAdmin, IsSuperAdmin
from .throttles import LoginRateThrottle, OTPRateThrottle


ALLOWED_ROLES = ("teacher", "parent", "accountant")

# Platform-owned logins never appear on the school's Users screen. The super
# admin manages admins from its own panel; an institute admin must not even be
# able to read another admin row there.
PLATFORM_ROLES = (User.Role.SUPERADMIN, User.Role.ADMIN)

# Which subscription module opens each login panel. Creating (or moving) an
# account into a locked panel must be refused: the login could never be used.
# Monitor logins are not created through this API, but the map still records
# which module owns that panel (the shell block is the Vue router's).
ROLE_PANEL_MODULE = {
    "teacher": "teacher",
    "parent": "parent",
    "accountant": "accountant",
    "monitor": "monitor",
}


def normalize_phone(value):
    digits = re.sub(r"\D+", "", str(value or ""))
    if len(digits) == 13 and digits.startswith("88"):
        digits = digits[2:]
    return digits


def distinct_username(base):
    """A free username derived from ``base`` (the normalized phone).

    Auto-created logins use the phone as username. Two roles can legitimately
    share one phone (a teacher whose own child is admitted), and both paths
    independently default to ``username=phone`` — without this fallback the
    second creation dies on the unique constraint as a 500 during student
    admission, so the suffix ladder keeps the request alive instead.
    """
    candidate = base
    suffix = 0
    while User.objects.filter(username__iexact=candidate).exists():
        suffix += 1
        candidate = f"{base}{suffix}"
    return candidate


def ensure_role_user_by_phone(phone, role, name="", previously=None):
    """Find-or-create the school login that owns ``phone`` for a given role.

    The account lookup uses the normalized digits, and the stored phone is
    written normalized too — "01712-345678" typed at admission and
    "01712345678" typed on the Users page must mean one account, not two.

    Returns ``(user, created)``; ``(None, False)`` when the number is empty.
    An existing account of ANY role keeps its username; only a fresh row may
    claim the phone as its login id (see ``distinct_username``).
    """
    norm = normalize_phone(phone)
    if not norm:
        return None, False
    user = User.objects.filter(role=role, phone=norm).first()
    if user is not None:
        return user, False
    user = User.objects.create_user(
        username=distinct_username(norm),
        password=None,
        name=name or norm,
        role=role,
        phone=norm,
    )
    user.set_unusable_password()
    user.save(update_fields=["password"])
    # no password on purpose: the parent/teacher sets one through OTP.
    return user, True


def sync_parent_login(student, phone, guardian_name="", previous_phone=""):
    """Point the student's parent login at the live guardian phone.

    Create/admit and every later edit funnel here: the guardian gains the
    student once, and a phone change moves the link — the login that held the
    previous phone loses the child, the one holding the new phone (created if
    absent) gains it, so ``children_refs`` never keeps a stale claim.
    """
    norm = normalize_phone(phone)
    if not norm:
        return None
    parent, _created = ensure_role_user_by_phone(norm, User.Role.PARENT, guardian_name)
    if parent is None:
        return None

    def holds(ref):
        # children_refs rows are {"id": pk} dicts, with bare pks from older rows.
        if isinstance(ref, dict):
            return str(ref.get("id", "")) == str(student.pk)
        return str(ref) == str(student.pk)

    previous = normalize_phone(previous_phone)
    if previous and previous != norm:
        for stale in User.objects.filter(role=User.Role.PARENT, phone=previous):
            refs = [r for r in (stale.children_refs or []) if not holds(r)]
            if len(refs) != len(stale.children_refs or []):
                stale.children_refs = refs
                stale.save(update_fields=["children_refs"])
    refs = list(parent.children_refs or [])
    if not any(holds(r) for r in refs):
        refs.append(student.pk)
        parent.children_refs = refs
        parent.save(update_fields=["children_refs"])
    return parent


def resolve_enabled_modules(enabled):
    """Same resolution as the core mirror: base key + dependency closure.

    Delegates instead of copying so the two resolvers cannot drift apart — a
    drift here would make a panel look locked while the gate disagrees.
    Imported lazily to avoid an import cycle at module load.
    """
    from core.frontend_views import resolve_enabled_modules as resolve

    return resolve(enabled)


def enabled_module_keys():
    from core.models import Subscription

    # Fallback mirrors the seeded catalog (core.management.commands.seed_school);
    # used only when no active Subscription row exists (unseeded database).
    modules = [
        "core", "attendance", "routine", "exam_result", "staff", "payment",
        "payroll", "accounts", "notice", "teacher", "accountant", "monitor",
        "parent", "reports", "users", "settings",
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
    # only the institute admin (or super admin) manages logins. The module
    # gate rides along: the Users module owns this screen wholesale.
    permission_classes = [IsInstituteAdmin, ModuleGatePermission]

    def _filter_queryset(self):
        qs = User.objects.all().order_by("created_at", "pk")
        # Superadmin and school-admin logins are platform/super-admin property,
        # managed on their own screens — never listed here.
        qs = qs.exclude(role__in=PLATFORM_ROLES)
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

    def _managed_user(self, public_id):
        """A school login this screen may edit — never superadmin or admin.

        Returning ``None`` for a platform account makes the caller answer
        "not found", so a school admin cannot aim a password reset at another
        admin (or at the super admin) by guessing an id.
        """
        return (
            User.objects.filter(public_id=public_id)
            .exclude(role__in=PLATFORM_ROLES)
            .first()
        )

    def _retrieve(self, public_id):
        user = self._managed_user(public_id)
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
        if role not in ALLOWED_ROLES:
            return Response(
                {"success": False, "message": "Choose teacher, accountant or parent for a school login", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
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
        user = self._managed_user(public_id)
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
            if role not in ALLOWED_ROLES:
                return Response(
                    {"success": False, "message": "Choose teacher, accountant or parent for a school login", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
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
        user = self._managed_user(public_id)
        if not user:
            return Response(
                {"success": False, "message": "User not found", "errors": {}},
                status=HTTP_404_NOT_FOUND,
            )
        # Deletion is only available once nothing depends on the login; a
        # linked login is blocked (deactivated) instead so the decision stays
        # reversible and the dependent rows never dangle.
        from staff.models import Teacher

        if user.role == User.Role.PARENT and (user.children_refs or []):
            return Response(
                {
                    "success": False,
                    "message": "This parent login still has linked children — remove them from the login (or deactivate it) before deleting.",
                    "errors": {},
                },
                status=HTTP_400_BAD_REQUEST,
            )
        if user.role == User.Role.TEACHER and (
            Teacher.objects.filter(user=user).exists()
            or (
                user.profile is not None
                and isinstance(user.profile, Teacher)
            )
        ):
            return Response(
                {
                    "success": False,
                    "message": "This login is still linked to a teacher/staff profile — unlink it from the login (or deactivate it) before deleting.",
                    "errors": {},
                },
                status=HTTP_400_BAD_REQUEST,
            )
        user.delete()
        return ok(None, message="User deleted")


class SchoolAdminView(EnvelopeMixin, APIView):
    """The single school-admin login, edited from the super-admin System page.

    This product serves one school, so there is exactly one admin account. The
    super admin sets its username and password; the admin itself can change
    only its own password from My Profile. The school's Users screen hides this
    row (see ``PLATFORM_ROLES``), so it cannot be renamed or reset there.
    """

    permission_classes = [IsSuperAdmin]

    @staticmethod
    def _error(message, status=HTTP_400_BAD_REQUEST):
        return Response(
            {"success": False, "message": message, "errors": {}}, status=status
        )

    def _admin(self):
        # Oldest row wins if a database ever carries more than one from an
        # earlier install; the product screen manages one admin, not a list.
        return (
            User.objects.filter(role=User.Role.ADMIN)
            .order_by("created_at", "pk")
            .first()
        )

    def get(self, request):
        user = self._admin()
        if not user:
            return ok(None, message="No school-admin login yet")
        return ok(
            CoachingUserFrontSerializer(user).data,
            message="School admin retrieved",
        )

    def put(self, request):
        user = self._admin()
        payload = request.data

        username = str(
            payload.get("username") or (user.username if user else "")
        ).lower().strip()
        name = str(payload.get("name") or (user.name if user else "")).strip()
        if not username or not name:
            return self._error("Name and user name are required")

        duplicate = User.objects.filter(username__iexact=username)
        if user is not None:
            duplicate = duplicate.exclude(pk=user.pk)
        if duplicate.exists():
            return self._error("A user with this user name already exists")

        phone = str(payload.get("phone") or (user.phone if user else "")).strip()
        if phone:
            phone_duplicate = User.objects.filter(
                phone__iexact=normalize_phone(phone)
            )
            if user is not None:
                phone_duplicate = phone_duplicate.exclude(pk=user.pk)
            if phone_duplicate.exists():
                return self._error("A user with this phone number already exists")

        status = str(
            payload.get("status") or (user.status if user else User.Status.ACTIVE)
        )
        if status not in User.Status.values:
            return self._error("Invalid status")

        password = str(payload.get("password") or "")
        if password and len(password) < 6:
            return self._error("Password must be at least 6 characters")
        if user is None and not password:
            return self._error("A password is required for the first admin login")

        if user is None:
            user = User.objects.create(
                username=username,
                name=name,
                role=User.Role.ADMIN,
                phone=phone,
                status=status,
            )
        else:
            user.username = username
            user.name = name
            user.phone = phone
            user.status = status
        if password:
            user.set_password(password)
        user.save()
        return ok(CoachingUserFrontSerializer(user).data, message="School admin saved")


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


def _resolve_account(identifier):
    """The login a forgot-password request names: username or phone digits.

    Returns ``(user, matched_field)`` where ``matched_field`` is ``"username"``
    or ``"phone"`` — the OTP is only deliverable when a phone exists on the
    account, so an unknown identifier must look identical to a known one whose
    number is missing (anti-enumeration).
    """
    text = str(identifier or "").strip()
    if not text:
        return None, ""
    norm = normalize_phone(text)
    named = (
        User.objects.filter(username__iexact=text).first()
        or User.objects.filter(phone__iexact=text).first()
    )
    if named is not None:
        return named, "username"
    if norm:
        byphone = User.objects.filter(phone__iexact=norm).first()
        if byphone is not None:
            return byphone, "phone"
    return None, ""


def _otp_generic():
    """The one response every unknown-number request gets.

    Revealing "no such number" would let anyone sweep the login table by
    phone, so the message is fixed and the delivery fact simply omitted.
    """
    return Response(
        {
            "success": True,
            "message": "If this number is registered as a login, an OTP has been sent to it.",
            "data": None,
            "errors": {},
        },
        status=HTTP_200_OK,
    )


def _otp_sms_row(user, raw_code):
    """Record the OTP delivery on the SMS log (the school's audit trail).

    There is no live SMS gateway yet — the sms module keeps SmsMessage rows.
    The raw code is deliberately not written here: the log is readable by
    every management account, and an OTP anyone can read is no OTP at all
    (``PasswordResetOTP`` keeps the code as a one-way hash — this row must
    not become the plaintext copy). A future gateway plum should hand the
    raw code to the provider at send time, not read it back from the log.
    Returns ``True`` when a row was created.
    """
    try:
        from sms.models import SmsMessage

        SmsMessage.objects.create(
            recipient_type="forgot_password",
            recipient_id=str(user.pk),
            recipient_name=user.name,
            phone=user.phone,
            message=(
                "A login password reset code was issued for this number. "
                "The code itself is never stored in the log. "
                "It expires in 10 minutes."
            ),
            status=SmsMessage.Status.SENT,
        )
        return True
    except Exception:
        # Record-keeping must never break the request: the code is still
        # valid in the table, and SMS_DEV_MODE surfaces it in the response.
        return False


class ForgotPasswordOTPRequestView(APIView):
    """POST /auth/forgot-password — issue an OTP against a known login.

    Public, throttled, and deliberately vague: the answer does not change
    whether the number exists, so the flow cannot be used to enumerate
    logins. The OTP lands as a message in the school's SMS log (no gateway
    is wired yet); while the SMS_DEV_MODE switch is on, the code rides in
    the response so a developer can complete the flow without a gateway.
    """

    permission_classes = [AllowAny]
    authentication_classes = ()
    throttle_classes = (OTPRateThrottle,)
    throttle_scope = "otp"

    def post(self, request):
        user, _matched = _resolve_account(request.data.get("identifier") or request.data.get("phone"))
        if not user or not user.phone:
            # Only phone-deliverable passwords reset here — the OTP has to
            # reach the number stored on the login, not a guessed one.
            return _otp_generic()
        if user.status != User.Status.ACTIVE:
            return _otp_generic()
        _row, raw = PasswordResetOTP.issue(user)
        _otp_sms_row(user, raw)
        # The code rides the response only while the explicit SMS_DEV_MODE
        # switch is on (developer convenience with no gateway wired) — never
        # keyed off DEBUG, and the SMS log row never carries it on any mode.
        if settings.SMS_DEV_MODE:
            return Response(
                {
                    "success": True,
                    "message": "If this number is registered as a login, an OTP has been sent to it.",
                    "data": {"devCode": raw},
                    "errors": {},
                },
                status=HTTP_200_OK,
            )
        return _otp_generic()


class ForgotPasswordOTPConfirmView(APIView):
    """POST /auth/reset-password — verify the OTP and set a new password.

    Runs against the newest unused OTP for the resolved account; wrong
    guesses count on that row up to ``PasswordResetOTP.MAX_ATTEMPTS`` then it
    must be reissued. A success consumes the row, sets the password and (for
    previously password-less parent/teacher logins) that is the login's
    first real password.
    """

    permission_classes = [AllowAny]
    authentication_classes = ()
    throttle_classes = (OTPRateThrottle,)
    throttle_scope = "otp"

    @staticmethod
    def _error(message):
        return Response(
            {"success": False, "message": message, "errors": {}},
            status=HTTP_400_BAD_REQUEST,
        )

    def post(self, request):
        code = str(request.data.get("code") or "").strip()
        new_password = str(request.data.get("newPassword") or "")
        if not code:
            return self._error("Enter the OTP you received.")
        user, _matched = _resolve_account(
            request.data.get("identifier") or request.data.get("phone")
        )
        if user is None:
            return self._error("This code is not valid. Request a new OTP.")
        otp = (
            PasswordResetOTP.objects.filter(user=user, is_used=False)
            .order_by("-created_at", "-pk")
            .first()
        )
        if otp is None:
            return self._error("This code is not valid. Request a new OTP.")
        if otp.is_expired:
            return self._error("This OTP has expired. Request a new one.")
        if otp.attempts >= PasswordResetOTP.MAX_ATTEMPTS:
            return self._error("Too many wrong attempts. Request a new OTP.")
        if not otp.matches(code):
            otp.attempts += 1
            otp.save(update_fields=["attempts"])
            left = PasswordResetOTP.MAX_ATTEMPTS - otp.attempts
            return self._error(
                f"Incorrect OTP. {left} attempt(s) remaining before a new code is needed."
            )
        if len(new_password) < 6:
            return self._error("New password must be at least 6 characters")
        otp.is_used = True
        otp.save(update_fields=["is_used"])
        user.set_password(new_password)
        user.save(update_fields=["password"])
        return ok(None, message="Password updated — sign in with your new password.")