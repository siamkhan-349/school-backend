"""Frontend-facing teacher/employee/leave API (bare routes, envelope-wrapped)."""

from datetime import datetime, timezone

from django.db.models import Q
from rest_framework import serializers, status as http_status
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from accounts.models import User
from core.api import EnvelopeMixin, EnvelopePagination, as_date_iso, as_datetime_iso, ok
from core.permissions import ModuleGatePermission
from core.photos import delete_photo, photo_url, save_document, save_photo
from core.school import error
from students.permissions import (
    IsAdminWriteOrReadOnly,
    IsManagementRole,
    IsManagementStaffOrReadOnly,
    IsStaffWriteOrReadOnly,
)

from .models import Employee, Leave, SalaryType, Teacher, TeacherSubject


class TeacherFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    name = serializers.CharField(max_length=255)
    phone = serializers.CharField(required=False, allow_blank=True)
    # Stored contact email; blank falls back to the linked login account.
    email = serializers.EmailField(required=False, allow_blank=True, default="")
    address = serializers.SerializerMethodField()
    designation = serializers.CharField(required=False, allow_blank=True)
    kind = serializers.ChoiceField(
        choices=Teacher.Kind.choices, required=False, default="teacher"
    )
    cardId = serializers.CharField(
        source="card_id", max_length=64, required=False, allow_blank=True, default=""
    )
    # Own base time "HH:MM" (null = school start). Used while the Payroll
    # card's per-person timing toggle is on.
    baseTime = serializers.TimeField(
        source="base_time", format="%H:%M", required=False, allow_null=True
    )
    # Own end time "HH:MM" (null = school end). Used while the Payroll
    # card's per-person timing toggle is on.
    endTime = serializers.TimeField(
        source="end_time", format="%H:%M", required=False, allow_null=True
    )
    joiningDate = serializers.DateField(
        source="joining_date", required=False, allow_null=True
    )
    basicSalary = serializers.DecimalField(
        source="basic_salary", max_digits=12, decimal_places=2,
        required=False, default=0,
    )
    # Payroll master (managed from Settings): public id in, name out.
    payTypeId = serializers.CharField(required=False, allow_blank=True, allow_null=True, default="")
    payType = serializers.SerializerMethodField()
    extraAllowance = serializers.DecimalField(
        source="extra_allowance", max_digits=12, decimal_places=2,
        required=False, default=0,
    )
    workingDays = serializers.IntegerField(
        source="working_days", required=False, default=30,
    )
    perDaySalary = serializers.DecimalField(
        source="per_day_salary", max_digits=12, decimal_places=2,
        required=False, default=0,
    )
    status = serializers.ChoiceField(
        choices=Teacher.Status.choices, required=False, default="active"
    )
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()
    # Optional photo: relative path in DB ("photos/teachers/..."),
    # photoUrl is what the frontend <img> loads (/media/...).
    photo = serializers.SerializerMethodField()
    photoUrl = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.public_id

    def get_address(self, obj):
        employee = getattr(obj, "employee", None)
        return employee.address if employee else ""

    def get_payType(self, obj):
        pay_type = getattr(obj, "pay_type", None)
        return pay_type.name if pay_type else ""

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)

    def get_photo(self, obj):
        return getattr(obj, "photo", "") or ""

    def get_photoUrl(self, obj):
        from core.photos import photo_url

        return photo_url(getattr(obj, "photo", "") or "")

    @staticmethod
    def _pay_type(pay_type_id):
        """Resolve the salary-type row; blank falls back to Monthly."""
        from .models import SalaryType

        text = str(pay_type_id or "").strip()
        if text:
            row = SalaryType.objects.filter(public_id=text).first()
            if row is None and text.isdigit():
                row = SalaryType.objects.filter(pk=int(text)).first()
            if row is None:
                row = SalaryType.objects.filter(name__iexact=text).first()
            if row:
                return row
        return (
            SalaryType.objects.filter(name__iexact="monthly", is_active=True).first()
            or SalaryType.objects.filter(is_active=True).first()
        )

    def to_internal_value(self, data):
        mutable = dict(data) if isinstance(data, dict) else data
        if isinstance(mutable, dict):
            # Backward compat: old UI sent 3 split fields — merge into extra.
            legacy_total = 0.0
            legacy_found = False
            for key in ("houseRent", "medicalAllowance", "transportAllowance"):
                if key in mutable:
                    legacy_found = True
                    try:
                        legacy_total += float(mutable.pop(key) or 0)
                    except (TypeError, ValueError):
                        pass
            if legacy_found and "extraAllowance" not in mutable:
                mutable["extraAllowance"] = legacy_total
            # Tax removed totally — silently drop if old cached UI sends it.
            mutable.pop("taxPercent", None)
        return super().to_internal_value(mutable)

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        # A teacher without a typed contact email still shows the linked
        # login account's email (the pre-existing behaviour).
        if not rep.get("email"):
            employee = getattr(instance, "employee", None)
            if employee is not None and employee.user is not None:
                rep["email"] = employee.user.email
        # Backward compat for old cached UIs.
        rep["houseRent"] = rep.get("extraAllowance", 0)
        rep["medicalAllowance"] = 0
        rep["transportAllowance"] = 0
        return rep

    def validate_cardId(self, value):
        """A card/finger ID names at most one teacher or staff member."""
        text = str(value or "").strip()
        if not text:
            return ""
        qs = Teacher.objects.filter(card_id=text)
        if getattr(self, "instance", None) is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("This card ID is already assigned.")
        return text

    def create(self, validated_data):
        pay_type_id = validated_data.pop("payTypeId", "")
        validated_data.pop("payType", None)
        obj = Teacher.objects.create(
            pay_type=self._pay_type(pay_type_id), **validated_data
        )
        return obj

    def update(self, obj, validated_data):
        if "payTypeId" in (self.initial_data or {}):
            obj.pay_type = self._pay_type(validated_data.pop("payTypeId", ""))
        validated_data.pop("payType", None)
        for key, value in validated_data.items():
            setattr(obj, key, value)
        obj.save()
        return obj


# --------------------------------------------------------------- teacher JSON
# `Teacher.profile` and `Teacher.extra` are JSONB, so the database enforces no
# shape. These whitelists are the single place that does: unknown keys are
# dropped, text is trimmed, and dates/choices are validated.
_PROFILE_BLOOD_GROUPS = {"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"}
_MARITAL_STATUSES = {"single", "married", "divorced", "widowed", "other"}
_DOCUMENT_CATEGORIES = {
    "academic_certificate",
    "transcript",
    "training_certificate",
    "experience_certificate",
    "cv",
    "application",
    "appointment_letter",
    "policy_acknowledgement",
    "job_description",
    "confirmation_letter",
    "promotion_letter",
    "transfer_letter",
    "department_change",
    "designation_change",
    "national_id",
    "other",
}


def _clean_text(value, limit=255):
    if value is None:
        return ""
    return str(value).strip()[:limit]


def _clean_number(value):
    try:
        return round(float(value or 0), 2)
    except (TypeError, ValueError):
        return 0


def _clean_iso_date(value):
    text = _clean_text(value, 10)
    if not text:
        return ""
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise serializers.ValidationError("Expected a YYYY-MM-DD date.")
    return text


def _clean_object_list(value, keys, limit=100):
    """Whitelist the keys of a list of objects (qualification rows, etc.)."""
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise serializers.ValidationError("Expected a list.")
    cleaned = []
    for item in value[:limit]:
        if not isinstance(item, dict):
            continue
        row = {key: _clean_text(item.get(key), 500) for key in keys}
        if any(row.values()):
            cleaned.append(row)
    return cleaned


class TeacherDetailFrontSerializer(TeacherFrontSerializer):
    """List/write shape plus the `profile` and `extra` JSON bags.

    The list endpoint keeps the lighter parent serializer: personal details,
    NID and document paths are only sent on retrieve / create / update / me.
    """

    profile = serializers.JSONField(required=False)
    extra = serializers.JSONField(required=False)

    # (extra list, path key) pairs whose media link is resolved for the client.
    # The URL is computed per response, never stored: switching disk ↔ bucket
    # changes where /media points without rewriting every teacher row.
    _MEDIA_ROWS = (
        ("documents", "path"),
        ("qualifications", "document"),
        ("trainings", "document"),
        ("experiences", "document"),
    )

    def to_representation(self, instance):
        data = super().to_representation(instance)
        extra = data.get("extra")
        if isinstance(extra, dict):
            for list_key, path_key in self._MEDIA_ROWS:
                rows = extra.get(list_key)
                if not isinstance(rows, list):
                    continue
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    path = row.get(path_key)
                    if path:
                        row["url"] = photo_url(path)
        return data

    def validate_profile(self, value):
        if value in (None, ""):
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("profile must be an object.")
        emergency = value.get("emergency") or {}
        if not isinstance(emergency, dict):
            emergency = {}
        blood_group = _clean_text(value.get("bloodGroup"), 5).upper()
        if blood_group and blood_group not in _PROFILE_BLOOD_GROUPS:
            raise serializers.ValidationError("Invalid blood group.")
        marital_status = _clean_text(value.get("maritalStatus"), 20).lower()
        if marital_status and marital_status not in _MARITAL_STATUSES:
            raise serializers.ValidationError("Invalid marital status.")
        return {
            "fatherName": _clean_text(value.get("fatherName")),
            "motherName": _clean_text(value.get("motherName")),
            "dateOfBirth": _clean_iso_date(value.get("dateOfBirth")),
            "nationalId": _clean_text(value.get("nationalId"), 32),
            "bloodGroup": blood_group,
            "maritalStatus": marital_status,
            "presentAddress": _clean_text(value.get("presentAddress"), 1000),
            "permanentAddress": _clean_text(value.get("permanentAddress"), 1000),
            "emergency": {
                "name": _clean_text(emergency.get("name")),
                "relation": _clean_text(emergency.get("relation")),
                "phone": _clean_text(emergency.get("phone"), 32),
            },
        }

    def validate_extra(self, value):
        if value in (None, ""):
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("extra must be an object.")
        payroll = value.get("payroll") or {}
        if not isinstance(payroll, dict):
            payroll = {}
        salary_type = _clean_text(payroll.get("salaryType"), 20).lower()
        if salary_type not in {choice[0] for choice in Teacher.SalaryType.choices}:
            salary_type = "fixed"
        custom = value.get("custom")
        documents = _clean_object_list(
            value.get("documents"), ("category", "title", "path", "date")
        )
        for doc in documents:
            if doc["category"] not in _DOCUMENT_CATEGORIES:
                doc["category"] = "other"
            doc["date"] = _clean_iso_date(doc["date"]) if doc["date"] else ""
        return {
            "schemaVersion": 1,
            "qualifications": _clean_object_list(
                value.get("qualifications"),
                ("level", "degree", "institution", "board", "year", "result", "document"),
            ),
            "trainings": _clean_object_list(
                value.get("trainings"), ("title", "provider", "year", "document")
            ),
            "experiences": _clean_object_list(
                value.get("experiences"),
                ("organization", "designation", "from", "to", "document"),
            ),
            "documents": documents,
            "payroll": {
                "salaryType": salary_type,
                "overtimeRate": _clean_number(payroll.get("overtimeRate")),
                "pfPercent": _clean_number(payroll.get("pfPercent")),
                "loanDeduction": _clean_number(payroll.get("loanDeduction")),
            },
            "custom": custom if isinstance(custom, dict) else {},
        }


class EmployeeFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    name = serializers.CharField(max_length=255)
    email = serializers.SerializerMethodField()
    phone = serializers.CharField(required=False, allow_blank=True)
    address = serializers.CharField(required=False, allow_blank=True)
    role = serializers.CharField(required=False, allow_blank=True)
    joiningDate = serializers.DateField(
        source="joining_date", required=False, allow_null=True
    )
    salaryType = serializers.CharField(source="salary_type", required=False, default="fixed")
    basicSalary = serializers.SerializerMethodField()
    status = serializers.ChoiceField(choices=Employee.Status.choices)
    type = serializers.SerializerMethodField()
    teacherId = serializers.SerializerMethodField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.public_id

    def get_email(self, obj):
        return obj.user.email if obj.user else ""

    def get_basicSalary(self, obj):
        return f"{obj.basic_salary:.2f}"

    def get_type(self, obj):
        return obj.type

    def get_teacherId(self, obj):
        return obj.teacher.public_id if obj.teacher else ""

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)

    def create(self, validated_data):
        return Employee.objects.create(**validated_data)

    def update(self, obj, validated_data):
        for key, value in validated_data.items():
            setattr(obj, key, value)
        obj.save()
        return obj


def apply_teacher_filters(qs, params):
    search = params.get("search")
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(phone__icontains=search)
            | Q(designation__icontains=search)
            | Q(card_id__icontains=search)
        )
    if params.get("designation"):
        qs = qs.filter(designation__icontains=params["designation"])
    if params.get("kind") in ("teacher", "staff"):
        qs = qs.filter(kind=params["kind"])
    return qs


class TeacherViewSet(EnvelopeMixin, ModelViewSet):
    queryset = Teacher.objects.select_related("employee__user", "pay_type").order_by("name")
    serializer_class = TeacherFrontSerializer
    pagination_class = EnvelopePagination
    lookup_field = "public_id"

    def get_serializer_class(self):
        # The list stays light — no profile/NID/document paths in a paginated
        # list. Every other action uses the detail shape.
        if self.action == "list":
            return TeacherFrontSerializer
        return TeacherDetailFrontSerializer

    def get_permissions(self):
        # Teacher records are admin work; teachers themselves only read their
        # own profile (/teachers/me). The list/retrieve rows carry payroll
        # fields (basicSalary, allowances, deductions) and personal contacts,
        # so management accounts are the only readers.
        if self.action in ("create", "update", "destroy", "photo", "document", "files"):
            return [IsAdminWriteOrReadOnly(), ModuleGatePermission()]
        if self.action in ("list", "retrieve"):
            return [IsManagementRole(), ModuleGatePermission()]
        return super().get_permissions()

    @action(detail=False, methods=["get"], url_path="me")
    def me(self, request):
        """The signed-in teacher/staff member's own profile.

        Resolved via the user→teacher link (set from the admin Users page).
        Unlinked logins get 404 with directions instead of someone else's row.
        """
        user = getattr(request, "user", None)
        teacher = None
        if user is not None and getattr(user, "is_authenticated", False):
            profile = getattr(user, "profile", None)
            from staff.models import Teacher as TeacherModel

            if profile is not None and isinstance(profile, TeacherModel):
                teacher = profile
            else:
                teacher = TeacherModel.objects.filter(user=user).first()
        if teacher is None:
            return error(
                "No teacher/staff profile is linked to this login. Ask the admin to link one from Users.",
                status=404,
            )
        return ok(TeacherDetailFrontSerializer(teacher).data, message="My profile")

    def get_queryset(self):
        return apply_teacher_filters(self.queryset.all(), self.request.query_params)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        # Auto-create/link teacher login by phone (no password; set via forgot-password).
        if getattr(obj, "phone", "") and getattr(obj, "user", None) is None:
            from accounts.frontend_views import ensure_role_user_by_phone

            user, _created = ensure_role_user_by_phone(
                obj.phone, User.Role.TEACHER, obj.name
            )
            if user is not None:
                obj.user = user
                obj.save(update_fields=["user"])
        return ok(serializer.data, message="Teacher created successfully", status=201)

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return ok(serializer.data, message="Teacher updated successfully")

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        # A deleted teacher's login must not keep working — its token would
        # still read data. Deactivate the linked account; the admin decides
        # to reactivate or remove it from the Users page.
        from accounts.models import User

        linked = getattr(instance, "user", None)
        if linked is not None:
            linked.status = User.Status.INACTIVE
            linked.save(update_fields=["status"])
        instance.delete()
        return ok(None, message="Teacher deleted successfully")

    @action(
        detail=True,
        methods=["post", "delete"],
        url_path="photo",
        parser_classes=[MultiPartParser, FormParser],
    )
    def photo(self, request, public_id=None):
        """Upload / remove the teacher's photo (multipart key ``photo``).

        Stored under media/photos/teachers/ with a unique renamed file;
        the relative path is saved on the record.
        """
        teacher = self.get_object()
        if request.method == "DELETE":
            delete_photo(getattr(teacher, "photo", "") or "")
            teacher.photo = ""
            teacher.save(update_fields=["photo"])
            return ok(TeacherDetailFrontSerializer(teacher).data, message="Photo removed")
        upload = request.FILES.get("photo")
        if not upload:
            return error("No photo file received. Send it as 'photo'.")
        try:
            rel_path = save_photo(upload, "teachers", teacher.name)
        except ValueError as exc:
            return error(str(exc))
        delete_photo(getattr(teacher, "photo", "") or "")
        teacher.photo = rel_path
        teacher.save(update_fields=["photo"])
        return ok(TeacherDetailFrontSerializer(teacher).data, message="Photo uploaded")

    @action(
        detail=False,
        methods=["post"],
        url_path="files",
        parser_classes=[MultiPartParser, FormParser],
    )
    def files(self, request):
        """Store one certificate / supporting file and return its path.

        Used by the qualification / training / experience rows: the file is
        uploaded first (even before the teacher exists on the add page), and
        only the returned relative path is kept in ``extra``. Orphan files
        from an abandoned form are harmless — media cleanup is a separate job.
        """
        upload = request.FILES.get("file")
        if not upload:
            return error("No file received. Send it as 'file'.")
        try:
            rel_path = save_document(upload, "teachers", "certificate")
        except ValueError as exc:
            return error(str(exc))
        return ok(
            {"path": rel_path, "url": photo_url(rel_path)},
            message="File uploaded",
            status=201,
        )

    @action(
        detail=True,
        methods=["post", "delete"],
        url_path="document",
        parser_classes=[MultiPartParser, FormParser],
    )
    def document(self, request, public_id=None):
        """Upload / remove one teacher document, kept in ``extra.documents``.

        POST multipart keys: ``document`` (file), ``category``, ``title``,
        ``date``. DELETE takes ``?index=N``. The file itself lands in media
        storage; the JSON only carries the relative path.
        """
        teacher = self.get_object()
        extra = dict(teacher.extra or {})
        documents = list(extra.get("documents") or [])

        if request.method == "DELETE":
            try:
                index = int(request.query_params.get("index", "-1"))
            except (TypeError, ValueError):
                index = -1
            if index < 0 or index >= len(documents):
                return error("Document not found.")
            delete_photo(documents[index].get("path", ""))
            documents.pop(index)
            extra["documents"] = documents
            teacher.extra = extra
            teacher.save(update_fields=["extra"])
            return ok(TeacherDetailFrontSerializer(teacher).data, message="Document removed")

        upload = request.FILES.get("document")
        if not upload:
            return error("No document file received. Send it as 'document'.")
        category = _clean_text(request.data.get("category"), 40) or "other"
        if category not in _DOCUMENT_CATEGORIES:
            category = "other"
        title = _clean_text(request.data.get("title"), 255) or upload.name
        try:
            date_text = _clean_iso_date(request.data.get("date"))
        except serializers.ValidationError as exc:
            return error(exc.detail[0])
        try:
            rel_path = save_document(upload, "teachers", teacher.name)
        except ValueError as exc:
            return error(str(exc))
        documents.append(
            {"category": category, "title": title, "path": rel_path, "date": date_text}
        )
        extra["documents"] = documents
        teacher.extra = extra
        teacher.save(update_fields=["extra"])
        return ok(
            TeacherDetailFrontSerializer(teacher).data,
            message="Document uploaded",
            status=201,
        )


class SalaryTypeFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    name = serializers.CharField(max_length=64)
    description = serializers.CharField(required=False, allow_blank=True, default="")

    def get_id(self, obj):
        return obj.public_id

    def validate_name(self, value):
        text = str(value or "").strip()
        if not text:
            raise serializers.ValidationError("Name is required.")
        qs = SalaryType.objects.filter(name__iexact=text)
        if getattr(self, "instance", None) is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("This salary type already exists.")
        return text

    def create(self, validated_data):
        return SalaryType.objects.create(**validated_data)


class SalaryTypeViewSet(EnvelopeMixin, ModelViewSet):
    """Payroll master list (Monthly, Daily, ...) managed from Settings."""

    queryset = SalaryType.objects.filter(is_active=True).order_by("name")
    serializer_class = SalaryTypeFrontSerializer
    pagination_class = EnvelopePagination
    lookup_field = "public_id"

    def get_permissions(self):
        if self.action in ("create", "update", "destroy"):
            return [IsAdminWriteOrReadOnly(), ModuleGatePermission()]
        return super().get_permissions()

    def list(self, request, *args, **kwargs):
        return ok(
            SalaryTypeFrontSerializer(self.get_queryset(), many=True).data,
            message="Salary types fetched",
        )

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        return ok(
            SalaryTypeFrontSerializer(obj).data,
            message="Salary type created",
            status=201,
        )

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if Teacher.objects.filter(pay_type=instance).exists():
            return error("This salary type is used by teachers and cannot be removed.")
        instance.delete()
        return ok(None, message="Salary type removed")


def apply_employee_filters(qs, params):
    search = params.get("search")
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(phone__icontains=search)
            | Q(role__icontains=search)
        )
    if params.get("type"):
        qs = qs.filter(type=params["type"])
    if params.get("role"):
        qs = qs.filter(role__icontains=params["role"])
    return qs


class StaffViewSet(EnvelopeMixin, ModelViewSet):
    queryset = Employee.objects.select_related("teacher", "user").order_by("name")
    serializer_class = EmployeeFrontSerializer
    pagination_class = EnvelopePagination
    lookup_field = "public_id"

    def get_permissions(self):
        if self.action in ("create", "update", "destroy"):
            return [IsAdminWriteOrReadOnly(), ModuleGatePermission()]
        if self.action in ("list", "retrieve"):
            # Staff rows carry salary + contact details: management reads
            # only, the same contract as the teacher list above.
            return [IsManagementRole(), ModuleGatePermission()]
        return super().get_permissions()

    def get_queryset(self):
        qs = Employee.objects.filter(type="staff").select_related("teacher", "user")
        return apply_employee_filters(qs, self.request.query_params)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return ok(serializer.data, message="Staff created successfully", status=201)

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return ok(serializer.data, message="Staff updated successfully")

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.delete()
        return ok(None, message="Staff deleted successfully")


class EmployeeViewSet(EnvelopeMixin, ModelViewSet):
    queryset = Employee.objects.select_related("teacher", "user").order_by("name")
    serializer_class = EmployeeFrontSerializer
    lookup_field = "public_id"

    def get_permissions(self):
        if self.action in ("create", "update", "destroy"):
            return [IsAdminWriteOrReadOnly(), ModuleGatePermission()]
        if self.action in ("list", "retrieve"):
            # Employee rows expose basicSalary and contact details: reads
            # stay with the management accounts only.
            return [IsManagementRole(), ModuleGatePermission()]
        return super().get_permissions()

    def list(self, request, *args, **kwargs):
        qs = apply_employee_filters(self.get_queryset(), request.query_params)
        return ok(EmployeeFrontSerializer(qs, many=True).data, message="Employees retrieved")

    def destroy(self, request, *args, **kwargs):
        self.get_object().delete()
        return ok(None, message="Employee deleted successfully")


class LeaveFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField(read_only=True)
    teacherId = serializers.SerializerMethodField(read_only=True)
    teacherName = serializers.SerializerMethodField(read_only=True)
    teacherDesignation = serializers.SerializerMethodField(read_only=True)
    type = serializers.CharField()
    startDate = serializers.DateField(source="start_date")
    endDate = serializers.DateField(source="end_date")
    days = serializers.IntegerField(read_only=True)
    reason = serializers.CharField(required=False, allow_blank=True)
    status = serializers.SerializerMethodField(read_only=True)
    salaryDeductible = serializers.BooleanField(
        source="salary_deductible", required=False, default=False
    )
    note = serializers.CharField(required=False, allow_blank=True)
    createdAt = serializers.SerializerMethodField()
    resolvedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.public_id

    def get_teacherId(self, obj):
        return obj.teacher.public_id if obj.teacher else ""

    def get_teacherName(self, obj):
        return obj.teacher.name if obj.teacher else ""

    def get_teacherDesignation(self, obj):
        return (obj.teacher.designation if obj.teacher else "") or ""

    def get_status(self, obj):
        return obj.status

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_resolvedAt(self, obj):
        return as_datetime_iso(obj.resolved_at)

    def validate(self, attrs):
        # A reversed range would compute negative `days` (Leave.save) and blow
        # up on the model's positive-days check constraint as a 500.
        start = attrs.get("start_date", getattr(self.instance, "start_date", None))
        end = attrs.get("end_date", getattr(self.instance, "end_date", None))
        if start and end and end < start:
            raise serializers.ValidationError("End date cannot be before start date.")
        return attrs

    def create(self, validated_data):
        return Leave.objects.create(**validated_data)

    def update(self, obj, validated_data):
        for key, value in validated_data.items():
            setattr(obj, key, value)
        obj.save()
        return obj


class IsLeaveReader(BasePermission):
    """Reads follow the leave screen's audience.

    Management sees every request, teachers their own (scoped in the
    queryset); the parent portal has no leave screen, so it gets nothing.
    """

    message = "Leave records are staff business."

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "role", "") != User.Role.PARENT
        )


class LeaveViewSet(EnvelopeMixin, ModelViewSet):
    queryset = Leave.objects.select_related("teacher").order_by("-start_date")
    serializer_class = LeaveFrontSerializer
    lookup_field = "public_id"

    def get_permissions(self):
        # Teachers file their own leave requests; editing and status changes
        # stay on the payroll screen (management only).
        if self.action == "create":
            return [IsStaffWriteOrReadOnly(), ModuleGatePermission()]
        if self.action == "update":
            return [IsManagementStaffOrReadOnly(), ModuleGatePermission()]
        if self.action in ("list", "retrieve"):
            return [IsLeaveReader(), ModuleGatePermission()]
        return super().get_permissions()

    def get_queryset(self):
        qs = self.queryset.all()
        user = getattr(self.request, "user", None)
        if getattr(user, "role", None) == User.Role.TEACHER:
            # A teacher's list is their own record; the payroll screen
            # (management) keeps reading everyone's.
            teacher = getattr(user, "profile", None)
            if not isinstance(teacher, Teacher):
                teacher = Teacher.objects.filter(user=user).first()
            if teacher is None:
                return qs.none()
            qs = qs.filter(teacher=teacher)
        if self.request.query_params.get("teacherId"):
            qs = qs.filter(teacher__public_id=self.request.query_params["teacherId"])
        if self.request.query_params.get("status"):
            qs = qs.filter(status=self.request.query_params["status"])
        search = str(self.request.query_params.get("search") or "").strip()
        if search:
            qs = qs.filter(
                Q(teacher__name__icontains=search)
                | Q(type__icontains=search)
                | Q(reason__icontains=search)
                | Q(note__icontains=search)
            )
        return qs

    def create(self, request, *args, **kwargs):
        user = getattr(request, "user", None)
        if getattr(user, "role", None) == User.Role.TEACHER:
            # A teacher's leave is their own record only — the payload must
            # point at their linked Teacher profile.
            own = getattr(user, "profile", None)
            if not isinstance(own, Teacher):
                own = Teacher.objects.filter(user=user).first()
            requested = str(request.data.get("teacherId", ""))
            # An empty payload falls through to the "Invalid teacher" 400.
            if own is None or (requested and own.public_id != requested):
                return error("Teachers can only file their own leave.", status=403)
        teacher = Teacher.objects.filter(
            public_id=request.data.get("teacherId", "")
        ).first()
        if not teacher:
            return Response(
                {"success": False, "message": "Invalid teacher.", "errors": {}},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        serializer = self.get_serializer(
            data={**request.data, "teacher": teacher}
        )
        serializer.is_valid(raise_exception=True)
        # `teacher` rides in the payload but is not a writable serializer
        # field, so it has to be handed to save() explicitly — otherwise the
        # row is created with no teacher and the database refuses it.
        serializer.save(teacher=teacher)
        return ok(LeaveFrontSerializer(serializer.instance).data, message="Leave request created", status=201)

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        payload = request.data if isinstance(request.data, dict) else dict(request.data)
        # `status` is read-only on the serializer, so a bare status PATCH
        # (approve/reject from the payroll screen) is applied here directly.
        if payload.get("status") in ("approved", "rejected", "pending"):
            instance.status = payload["status"]
            # Payroll quick-approve may also carry a salaryDeductible flag so an
            # approved leave can be marked deductible in the same call (the
            # status-only path used to skip it).
            if "salaryDeductible" in payload:
                instance.salary_deductible = bool(payload["salaryDeductible"])
            instance.resolved_at = datetime.now(timezone.utc)
            instance.save(update_fields=["status", "salary_deductible", "resolved_at"])
            return ok(LeaveFrontSerializer(instance).data, message="Leave updated")
        serializer = self.get_serializer(instance, data=payload, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return ok(LeaveFrontSerializer(serializer.instance).data, message="Leave updated")


def serialize_teacher_subject(row):
    subject = getattr(row, "subject", None)
    unit = getattr(subject, "unit", None) if subject else None
    department = getattr(subject, "department", None) if subject else None
    return {
        "id": row.public_id,
        "teacherId": row.teacher.public_id if row.teacher else "",
        "teacherName": row.teacher.name if row.teacher else "",
        "subjectId": subject.public_id if subject else "",
        "subjectLabel": subject.label if subject else "",
        "classId": unit.public_id if unit else None,
        "classLabel": unit.label if unit else "",
        "department": department.label if department else "",
    }


class TeacherSubjectViewSet(EnvelopeMixin, ModelViewSet):
    """Direct teacher-subject mapping (assignable without a routine)."""

    def get_permissions(self):
        if self.action in ("create", "update", "destroy"):
            return [IsAdminWriteOrReadOnly(), ModuleGatePermission()]
        return super().get_permissions()

    queryset = TeacherSubject.objects.select_related(
        "teacher", "subject__unit", "subject__department"
    ).order_by("subject__label")
    lookup_field = "public_id"

    def get_queryset(self):
        qs = self.queryset.all()
        teacher_id = self.request.query_params.get("teacherId")
        if teacher_id:
            qs = qs.filter(teacher__public_id=teacher_id)
        subject_id = self.request.query_params.get("subjectId")
        if subject_id:
            qs = qs.filter(subject__public_id=subject_id)
        class_id = self.request.query_params.get("classId")
        if class_id:
            qs = qs.filter(subject__unit__public_id=class_id)
        return qs

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset()
        return ok(
            [serialize_teacher_subject(r) for r in qs],
            message="Teacher subjects retrieved",
        )

    def create(self, request, *args, **kwargs):
        from academics.models import Subject

        payload = request.data if isinstance(request.data, dict) else dict(request.data)
        teacher = Teacher.objects.filter(
            public_id=str(payload.get("teacherId") or "")
        ).first()
        if not teacher:
            return error("Invalid teacher.")
        subject = Subject.objects.filter(
            public_id=str(payload.get("subjectId") or "")
        ).first()
        if not subject:
            return error("Invalid subject.")
        # One teacher per subject: a subject that already has a (different)
        # teacher must be unassigned before it can be handed to someone else.
        existing = (
            TeacherSubject.objects.filter(subject=subject)
            .exclude(teacher=teacher)
            .select_related("teacher")
            .first()
        )
        if existing:
            return error(
                f"{subject.label} already has a teacher ({existing.teacher.name}). "
                "Remove that assignment first."
            )
        row, _ = TeacherSubject.objects.get_or_create(
            teacher=teacher, subject=subject
        )
        return ok(
            serialize_teacher_subject(row),
            message="Subject assigned",
            status=201,
        )

    def destroy(self, request, *args, **kwargs):
        self.get_object().delete()
        return ok(None, message="Subject unassigned")