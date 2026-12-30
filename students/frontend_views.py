"""Frontend-facing student API (bare routes, camelCase, envelope-wrapped)."""

import datetime
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.utils import timezone
from rest_framework import serializers, status as http_status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.viewsets import ModelViewSet

from accounts.frontend_views import sync_parent_login
from accounts.models import User
from academics.models import AcademicSession, Department, Section, Unit, Subject
from core.api import (
    EnvelopeMixin,
    EnvelopePagination,
    as_date_iso,
    as_datetime_iso,
    ok,
)
from core.permissions import ModuleGatePermission
from core.photos import delete_photo, photo_url, save_document, save_photo
from core.school import alias_params, error, paginated_list
from core.schooltime import local_today

from .enrollments import (
    enrollment_session,
    record_promotion_enrollment,
    sync_current_enrollment,
    sync_enrollment_status_bulk,
    sync_import_enrollments,
)
from .models import (
    Guardian,
    Student,
    StudentEnrollment,
    StudentFee,
    StudentPromotion,
    StudentSubject,
    student_pks,
)
from .permissions import IsAdminWriteOrReadOnly, IsManagementStaffOrReadOnly
from .rolls import normalize_roll, numeric_roll, order_by_roll


def resolve_subject(label, unit=None):
    subject = Subject.objects.filter(label=label).first()
    if subject is None:
        subject = Subject.objects.create(
            label=label,
            category="subject",
            unit=unit,
            unit_name=unit.label if unit else "",
        )
    return subject


def _clean_roll(value):
    """A roll as stored text ("10", "U-1"), or None for blank. Raises ValueError."""
    return normalize_roll(value)


def _next_numeric_roll(unit):
    """Highest plain-number roll in the class; alphanumeric IDs like U-1 are skipped."""
    values = Student.objects.filter(unit=unit, roll__isnull=False).values_list(
        "roll", flat=True
    )
    numbers = [n for n in (numeric_roll(v) for v in values) if n is not None]
    return max(numbers, default=0)


# Spreadsheets speak 1/0, single entry speaks words: map them first so a row
# marked 0 actually arrives inactive instead of silently falling back to active.
BULK_STATUS_ALIASES = {
    "1": "active",
    "true": "active",
    "yes": "active",
    "0": "inactive",
    "false": "inactive",
    "no": "inactive",
    "dropout": "left",
    "dropped": "left",
}


def _clean_date(value):
    """An ISO date (YYYY-MM-DD) or None for blank/unreadable.

    Returns a date, or raises ValueError with a human message for a non-blank
    value that cannot be read, so the row is reported instead of silently
    dropping the date.
    """
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.date.fromisoformat(text[:10])
    except ValueError:
        raise ValueError(f"Invalid date '{text}'. Use YYYY-MM-DD.")


# ------------------------------------------------------------ student JSON
# `Student.profile` and `Student.extra` are JSONB, so the database enforces
# no shape. These helpers are the single place that does: unknown keys are
# dropped, text is trimmed, and dates/choices are validated (same contract as
# the teacher profile/extra whitelists in staff.frontend_views).
_STUDENT_BLOOD_GROUPS = {"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"}
_PRIMARY_PHONE_SLOTS = ("father", "mother", "guardian")
_STUDENT_DOCUMENT_CATEGORIES = {
    "transfer_certificate",
    "academic_certificate",
    "transcript",
    "testimonial",
    "birth_certificate",
    "national_id",
    "previous_school_record",
    "other",
}


def _text(value, limit=255):
    if value is None:
        return ""
    return str(value).strip()[:limit]


def empty_student_profile():
    return {
        "dateOfBirth": "",
        "bloodGroup": "",
        "nationality": "",
        "presentAddress": "",
        "permanentAddress": "",
        "father": {"name": "", "occupation": "", "phone": ""},
        "mother": {"name": "", "occupation": "", "phone": ""},
        "guardian": {
            "name": "",
            "relationship": "",
            "phone": "",
            "altPhone": "",
        },
        "primaryPhone": "",
    }


def empty_student_extra():
    return {
        "schemaVersion": 1,
        "previousInstitute": {
            "name": "",
            "address": "",
        },
        "academicRecords": [],
        "documents": [],
    }


def _merge_dict(base, value):
    merged = dict(base) if isinstance(base, dict) else {}
    if isinstance(value, dict):
        merged.update(value)
    return merged


def clean_student_profile(value, base=None):
    """Whitelist + normalize the `Student.profile` JSON bag.

    A partial update merges onto `base` (the stored profile) so a PATCH that
    only names one section never wipes the others.
    """
    start = empty_student_profile()
    if isinstance(base, dict):
        for key in ("father", "mother", "guardian"):
            if isinstance(base.get(key), dict):
                start[key].update(base[key])
        for key in (
            "dateOfBirth",
            "bloodGroup",
            "nationality",
            "presentAddress",
            "permanentAddress",
            "primaryPhone",
        ):
            if base.get(key) is not None:
                start[key] = base.get(key)
    if value in (None, ""):
        return start
    if not isinstance(value, dict):
        raise serializers.ValidationError("profile must be an object.")
    father_in = _merge_dict(start["father"], value.get("father"))
    mother_in = _merge_dict(start["mother"], value.get("mother"))
    guardian_in = _merge_dict(start["guardian"], value.get("guardian"))
    father = {
        "name": _text(father_in.get("name"), 255),
        "occupation": _text(father_in.get("occupation"), 255),
        "phone": _text(father_in.get("phone"), 32),
    }
    mother = {
        "name": _text(mother_in.get("name"), 255),
        "occupation": _text(mother_in.get("occupation"), 255),
        "phone": _text(mother_in.get("phone"), 32),
    }
    guardian = {
        "name": _text(guardian_in.get("name"), 255),
        "relationship": _text(guardian_in.get("relationship"), 100),
        "phone": _text(guardian_in.get("phone"), 32),
        "altPhone": _text(guardian_in.get("altPhone"), 32),
    }
    dob = _text(value.get("dateOfBirth", start["dateOfBirth"]), 10)
    if dob:
        try:
            datetime.date.fromisoformat(dob)
        except ValueError:
            raise serializers.ValidationError("dateOfBirth must be YYYY-MM-DD.")
    blood = _text(value.get("bloodGroup", start["bloodGroup"]), 5).upper()
    if blood and blood not in _STUDENT_BLOOD_GROUPS:
        raise serializers.ValidationError("Invalid blood group.")
    primary = _text(value.get("primaryPhone", start["primaryPhone"]), 20).lower()
    if primary not in _PRIMARY_PHONE_SLOTS:
        primary = ""
    return {
        "dateOfBirth": dob,
        "bloodGroup": blood,
        "nationality": _text(value.get("nationality", start["nationality"]), 100),
        "presentAddress": _text(
            value.get("presentAddress", start["presentAddress"]), 1000
        ),
        "permanentAddress": _text(
            value.get("permanentAddress", start["permanentAddress"]), 1000
        ),
        "father": father,
        "mother": mother,
        "guardian": guardian,
        "primaryPhone": primary,
    }


def clean_student_extra(value, base=None):
    """Whitelist + normalize the `Student.extra` JSON bag."""
    start = empty_student_extra()
    if isinstance(base, dict):
        prev = base.get("previousInstitute")
        if isinstance(prev, dict):
            start["previousInstitute"].update(prev)
        if isinstance(base.get("academicRecords"), list):
            start["academicRecords"] = base["academicRecords"]
        if isinstance(base.get("documents"), list):
            start["documents"] = base["documents"]
    if value in (None, ""):
        return start
    if not isinstance(value, dict):
        raise serializers.ValidationError("extra must be an object.")
    previous_in = _merge_dict(
        start["previousInstitute"], value.get("previousInstitute")
    )
    previous = {
        "name": _text(previous_in.get("name"), 255),
        "address": _text(previous_in.get("address"), 500),
    }

    def clean_records(raw):
        if not isinstance(raw, list):
            return []
        rows = []
        for item in raw[:100]:
            if not isinstance(item, dict):
                continue
            row = {
                key: _text(
                    item.get(key),
                    500 if key in ("institution", "document") else 100,
                )
                for key in (
                    "exam",
                    "institution",
                    "board",
                    "year",
                    "roll",
                    "result",
                    "document",
                )
            }
            if any(row.values()):
                rows.append(row)
        return rows

    def clean_documents(raw):
        if not isinstance(raw, list):
            return []
        rows = []
        for item in raw[:100]:
            if not isinstance(item, dict):
                continue
            category = _text(item.get("category"), 40) or "other"
            if category not in _STUDENT_DOCUMENT_CATEGORIES:
                category = "other"
            date_text = _text(item.get("date"), 10)
            if date_text:
                try:
                    datetime.date.fromisoformat(date_text)
                except ValueError:
                    raise serializers.ValidationError(
                        "Document date must be YYYY-MM-DD."
                    )
            row = {
                "category": category,
                "title": _text(item.get("title"), 255),
                "path": _text(item.get("path"), 500),
                "date": date_text,
            }
            if row["path"] or row["title"]:
                rows.append(row)
        return rows

    records = (
        clean_records(value.get("academicRecords"))
        if "academicRecords" in value
        else list(start["academicRecords"])
    )
    documents = (
        clean_documents(value.get("documents"))
        if "documents" in value
        else list(start["documents"])
    )
    return {
        "schemaVersion": 1,
        "previousInstitute": previous,
        "academicRecords": records,
        "documents": documents,
    }


def resolved_primary_phone(profile):
    """(slot, number) for SMS + parent login from a clean profile."""
    slots = {
        "father": (profile.get("father") or {}).get("phone") or "",
        "mother": (profile.get("mother") or {}).get("phone") or "",
        "guardian": (profile.get("guardian") or {}).get("phone") or "",
    }
    slot = profile.get("primaryPhone") or ""
    if slot in slots and str(slots[slot]).strip():
        return slot, str(slots[slot]).strip()
    for candidate in ("guardian", "father", "mother"):
        if str(slots[candidate]).strip():
            return candidate, str(slots[candidate]).strip()
    return "", ""


def serialize_enrollment(enrollment):
    """The class snapshot one session row carries (``None`` for no row)."""
    if enrollment is None:
        return None
    session = getattr(enrollment, "session", None)
    unit = getattr(enrollment, "unit", None)
    section = getattr(enrollment, "section", None)
    department = getattr(enrollment, "department", None)
    return {
        "id": enrollment.public_id or f"enr_{enrollment.pk}",
        "sessionId": session.public_id if session else "",
        "sessionLabel": session.label if session else "",
        "classId": unit.public_id if unit else "",
        "className": unit.label if unit else "",
        "sectionId": section.public_id if section else None,
        "sectionName": section.label if section else "",
        "departmentId": department.public_id if department else None,
        "departmentName": department.label if department else "",
        "roll": enrollment.roll,
        "status": enrollment.status,
        "startDate": as_date_iso(enrollment.start_date),
        "endDate": as_date_iso(enrollment.end_date),
    }


def sync_fee_breakdown(student, mapping, clear=True):
    """Replace the student's per-name charge snapshot.

    Only called when the caller names fees explicitly (admit / edit) —
    otherwise old rows stand, so legacy totals are never silently rewritten.
    Accepts the old {name: amount} map and the new
    [{name|feeName|feeType, amount, feeItemId?, dueFor?, source?}] list
    (one row per cycle for recurring fees).
    """
    from finance.models import FeeItem

    if mapping is None:
        return
    rows = []
    if isinstance(mapping, dict):
        rows = [{"name": k, "amount": v} for k, v in (mapping or {}).items()]
    elif isinstance(mapping, list):
        rows = mapping
    else:
        return
    if clear:
        StudentFee.objects.filter(student=student).delete()

    # Parse and resolve everything in memory first. The old loop ran two
    # queries per fee row (plus a four-query catalog lookup when feeItemId was
    # absent). On a remote server that turned admission into dozens of
    # sequential round trips, so resolve ids in bulk and insert in one query.
    parsed = []
    explicit_ids = set()
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        name = str(
            entry.get("name") or entry.get("feeName") or entry.get("feeType") or ""
        ).strip()
        if not name:
            continue
        try:
            value = float(entry.get("amount") or 0)
        except (TypeError, ValueError):
            continue
        if value <= 0:
            continue
        raw_item = str(
            entry.get("feeItemId") or entry.get("fee_item") or ""
        ).strip()
        if raw_item:
            explicit_ids.add(raw_item)
        due_for = None
        raw_due = str(entry.get("dueFor") or entry.get("due_for") or "").strip()
        if raw_due:
            try:
                due_for = datetime.date.fromisoformat(raw_due[:10])
            except ValueError:
                due_for = None
        source = str(entry.get("source") or StudentFee.Source.ADMISSION).strip()
        if source not in StudentFee.Source.values:
            source = StudentFee.Source.ADMISSION
        parsed.append((name, value, raw_item, due_for, source))

    if not parsed:
        return

    by_public_id = {}
    by_pk = {}
    public_ids = [raw for raw in explicit_ids if not raw.isdigit()]
    if public_ids:
        for item in FeeItem.objects.filter(public_id__in=public_ids):
            by_public_id[item.public_id] = item
    numeric_ids = []
    for raw in explicit_ids:
        if raw.isdigit():
            try:
                numeric_ids.append(int(raw))
            except ValueError:
                pass
    if numeric_ids:
        for item in FeeItem.objects.filter(pk__in=numeric_ids):
            by_pk[item.pk] = item
    # A numeric feeItemId may actually be a public_id (or vice versa); mirror
    # the old two-step lookup only for ids not found in the first pass.
    missing_numeric_public = [raw for raw in explicit_ids if raw.isdigit()]
    if missing_numeric_public:
        for item in FeeItem.objects.filter(public_id__in=missing_numeric_public):
            by_public_id[item.public_id] = item

    catalog_by_name = None
    to_create = []
    for name, value, raw_item, due_for, source in parsed:
        item = None
        if raw_item:
            item = by_public_id.get(raw_item)
            if item is None and raw_item.isdigit():
                try:
                    item = by_pk.get(int(raw_item))
                except ValueError:
                    item = None
        if item is None:
            if catalog_by_name is None:
                from finance.cycle import catalog_for_student

                catalog = catalog_for_student(
                    student.unit, student.department, student.section
                )
                catalog_by_name = {}
                for candidate in catalog:
                    catalog_by_name.setdefault(
                        candidate.name.strip().lower(), candidate
                    )
            item = catalog_by_name.get(name.strip().lower())
        to_create.append(
            StudentFee(
                student=student,
                fee_type=name,
                fee_name=name,
                fee_item=item,
                amount=value,
                due_for=due_for,
                source=source,
            )
        )
    if to_create:
        StudentFee.objects.bulk_create(to_create)


def sync_student_subjects(student, subjects, unit=None, clear=True):
    if clear:
        StudentSubject.objects.filter(student=student).delete()
    entries = []
    if isinstance(subjects, dict):
        for label, amount in subjects.items():
            entries.append((label, Decimal(str(amount or 0))))
    elif isinstance(subjects, list):
        # A bare list of names says nothing about money, so none is charged.
        # `Subject` holds the subjects a class teaches and the fees charged at
        # admission under one relation, and the catalogue price belongs to the
        # subject rather than to this student: stamping it here turned every
        # subject the student takes into debt they never agreed to. Prices
        # travel on the {label: amount} map, where somebody has actually
        # decided what this student owes.
        for label in subjects:
            entries.append((label, Decimal("0")))
    if not entries:
        return

    # Resolve all subject labels in one query and insert the links in one
    # query instead of two round trips per subject.
    labels = list(dict.fromkeys(label for label, _amount in entries))
    existing = {}
    for subject in Subject.objects.filter(label__in=labels).order_by("pk"):
        existing.setdefault(subject.label, subject)
    missing = [
        Subject(
            label=label,
            category="subject",
            unit=unit,
            unit_name=unit.label if unit else "",
        )
        for label in labels
        if label not in existing
    ]
    if missing:
        Subject.objects.bulk_create(missing)
        for subject in missing:
            existing[subject.label] = subject
    by_label = {}
    for label, amount in entries:
        subject = existing.get(label)
        if subject is None:
            continue
        by_label.setdefault(subject.pk, (subject, amount))
    StudentSubject.objects.bulk_create(
        [
            StudentSubject(student=student, subject=subject, amount=amount)
            for subject, amount in by_label.values()
        ]
    )


class FkPublicIdField(serializers.CharField):
    """CharField whose output reads a related object's public_id.

    The input stays keyed by the field name so create/update can pop it.
    """

    def __init__(self, fk_attr="", **kwargs):
        super().__init__(**kwargs)
        self.fk_attr = fk_attr

    def get_attribute(self, instance):
        obj = getattr(instance, self.fk_attr, None)
        if obj is None:
            return ""
        return getattr(obj, "public_id", None) or ""


class SubjectsField(serializers.JSONField):
    """Input is a {label: amount} map; the map for serialization is built manually."""

    def get_attribute(self, instance):
        return {}


def select_student_enrollment(obj, requested_session_id=""):
    """The row the caller asked for, or the student's current membership."""
    enrollments = list(obj.enrollments.all())
    if requested_session_id:
        return next(
            (
                row
                for row in enrollments
                if getattr(row.session, "public_id", "") == requested_session_id
            ),
            None,
        )
    active = [
        row
        for row in enrollments
        if row.status == StudentEnrollment.Status.ACTIVE
    ]
    candidates = active or enrollments
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda row: (
            row.session.start_date or datetime.date.min,
            row.pk or 0,
        ),
    )


class StudentFrontListSerializer(serializers.ListSerializer):
    """Batch the late-day count lookup for a whole student page/list.

    ``StudentFrontSerializer.to_representation`` needs the number of active
    late days for each late-fee due row. Computing that inside the row loop
    ran one COUNT per late row per student; collecting the months for every
    student in this list and running a single grouped query removes the N+1.
    """

    def to_representation(self, data):
        items = list(data)
        ready_ids = set()
        month_keys = set()
        for obj in items:
            cache = getattr(obj, "_prefetched_objects_cache", None) or {}
            if "fee_breakdown" not in cache:
                continue
            ready_ids.add(obj.pk)
            for row in cache["fee_breakdown"]:
                if row.source == "late_fee" and row.due_for:
                    month_keys.add(obj.pk)
        if month_keys:
            from finance.late_fees import late_day_counts_for_students

            counts = late_day_counts_for_students(list(month_keys))
        else:
            counts = {}
        self.child._late_day_counts = counts
        self.child._late_counts_ready_ids = ready_ids
        return super().to_representation(items)


class StudentFrontSerializer(serializers.Serializer):
    class Meta:
        # DRF reads list_serializer_class from Meta (class attribute is ignored).
        list_serializer_class = StudentFrontListSerializer

    id = serializers.SerializerMethodField()
    name = serializers.CharField(max_length=255)
    cardId = serializers.CharField(
        source="card_id", max_length=64, required=False, allow_blank=True
    )
    email = serializers.SerializerMethodField()
    # Legacy flat inputs kept for older clients / imports: they are folded
    # into `profile` / `extra` on save and re-emitted as read aliases in
    # to_representation (the data no longer lives in dedicated columns).
    dateOfBirth = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, write_only=True
    )
    gender = serializers.ChoiceField(choices=Student.Gender.choices)
    bloodGroup = serializers.CharField(
        required=False, allow_blank=True, write_only=True
    )
    address = serializers.CharField(required=False, allow_blank=True, write_only=True)
    guardianName = serializers.CharField(
        required=False, allow_blank=True, write_only=True
    )
    guardianPhone = serializers.CharField(
        required=False, allow_blank=True, write_only=True
    )
    guardianPhone2 = serializers.CharField(
        required=False, allow_blank=True, write_only=True
    )
    instituteName = serializers.CharField(
        required=False, allow_blank=True, write_only=True
    )
    roll = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )
    admissionDate = serializers.DateField(
        source="admission_date", required=False, allow_null=True
    )
    # The year this admission belongs to. Write-only: the response's sessionId
    # is read from the enrollment row, so a stale request cannot echo back.
    sessionId = serializers.CharField(
        required=False, allow_blank=True, write_only=True
    )
    unitId = FkPublicIdField(fk_attr="unit", required=True)
    batchId = FkPublicIdField(fk_attr="section", required=False, allow_blank=True, allow_null=True)
    departmentId = FkPublicIdField(fk_attr="department", required=False, allow_blank=True, allow_null=True)
    subjects = SubjectsField(required=False, default=list)
    feeBreakdown = serializers.DictField(
        child=serializers.FloatField(), required=False, default=dict
    )
    feeDues = serializers.ListField(
        child=serializers.DictField(), required=False, default=list
    )
    admissionId = serializers.SerializerMethodField()
    status = serializers.ChoiceField(choices=Student.Status.choices)
    totalAmount = serializers.SerializerMethodField()
    paidAmount = serializers.SerializerMethodField()
    dueAmount = serializers.SerializerMethodField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()
    # Optional photo: relative path in DB ("photos/students/..."),
    # photoUrl is what the frontend <img> loads (/media/...).
    photo = serializers.SerializerMethodField()
    photoUrl = serializers.SerializerMethodField()

    def get_email(self, obj):
        return ""

    def get_id(self, obj):
        return str(obj.pk)

    def get_admissionId(self, obj):
        return f"adm_{obj.pk}"

    def get_totalAmount(self, obj):
        return float(obj.total_amount or 0)

    def get_paidAmount(self, obj):
        return float(obj.paid_amount or 0)

    def get_dueAmount(self, obj):
        return float(obj.due_amount or 0)

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)

    def get_photo(self, obj):
        return getattr(obj, "photo", "") or ""

    def get_photoUrl(self, obj):
        return photo_url(getattr(obj, "photo", "") or "")

    def _requested_session_id(self):
        request = self.context.get("request")
        if request is None:
            return ""
        return str(request.query_params.get("sessionId") or "").strip()

    def _enrollment_for(self, obj):
        """The row the caller asked for, or the student's current membership."""
        return select_student_enrollment(obj, self._requested_session_id())

    def to_representation(self, obj):
        data = super().to_representation(obj)
        data["subjects"] = {
            ss.subject.label: float(ss.amount or 0)
            for ss in obj.studentsubjects.all()
            if getattr(ss, "subject", None)
        }
        dues = []
        summed = {}
        # In-memory sort of prefetched fee_breakdown rows (preserves prefetch cache, prevents N+1 query)
        fee_rows = sorted(
            obj.fee_breakdown.all(),
            key=lambda r: (r.due_for or datetime.date.min, r.id or 0),
        )
        ready_ids = getattr(self, "_late_counts_ready_ids", None)
        late_counts = (
            getattr(self, "_late_day_counts", None)
            if ready_ids is not None and obj.pk in ready_ids
            else None
        )
        if late_counts is None:
            needed = [
                row for row in fee_rows
                if row.source == "late_fee" and row.due_for
            ]
            if needed:
                from finance.late_fees import late_day_counts_for_students

                late_counts = late_day_counts_for_students([obj.pk])
            else:
                late_counts = {}
        for row in fee_rows:
            label = (row.fee_name or row.fee_type or "").strip() or row.fee_type
            original = float(row.amount or 0)
            waived = float(getattr(row, "waived_amount", 0) or 0)
            net = round(max(0.0, original - waived), 2)
            if net > 0:
                summed[label] = round((summed.get(label) or 0) + net, 2)
            fee_item = getattr(row, "fee_item", None)
            late_days = 0
            if row.source == "late_fee" and row.due_for:
                late_days = late_counts.get(
                    (obj.pk, row.due_for.year, row.due_for.month), 0
                )
            dues.append(
                {
                    "id": row.pk,
                    "name": label,
                    "amount": net,
                    "originalAmount": original,
                    "waivedAmount": waived,
                    "waiverReason": getattr(row, "waiver_reason", "") or "",
                    "waivedAt": as_datetime_iso(row.waived_at)
                    if getattr(row, "waived_at", None)
                    else "",
                    "dueFor": row.due_for.isoformat() if row.due_for else "",
                    "source": row.source or "admission",
                    "feeItemId": (
                        fee_item.public_id if fee_item else ""
                    ),
                    "lateDays": late_days,
                }
            )
        data["feeBreakdown"] = summed
        data["feeDues"] = dues
        data["cardAssignedAt"] = (
            obj.card_assigned_at.isoformat() if obj.card_assigned_at else ""
        )
        profile = getattr(obj, "profile", None)
        if not isinstance(profile, dict):
            profile = {}
        extra = getattr(obj, "extra", None)
        if not isinstance(extra, dict):
            extra = {}
        guardian_json = (
            profile.get("guardian") if isinstance(profile.get("guardian"), dict) else {}
        )
        previous = (
            extra.get("previousInstitute")
            if isinstance(extra.get("previousInstitute"), dict)
            else {}
        )
        # Read aliases for the flat keys older screens/tools still consume;
        # the stored values now live inside profile / extra.
        data["dateOfBirth"] = profile.get("dateOfBirth") or None
        data["bloodGroup"] = profile.get("bloodGroup") or ""
        data["address"] = profile.get("presentAddress") or ""
        data["instituteName"] = previous.get("name") or ""
        guardian = getattr(obj, "guardian", None)
        if guardian:
            data["guardianName"] = guardian.name or guardian_json.get("name") or ""
            data["guardianPhone"] = guardian.phone or ""
        else:
            data["guardianName"] = guardian_json.get("name") or ""
            data["guardianPhone"] = ""
        data["guardianPhone2"] = guardian_json.get("altPhone") or ""
        # School keys beside the coaching ones: the Vue frontend reads classId
        # / sectionId / sessionId, the data layer stores unit / section.
        data["classId"] = data.get("unitId") or ""
        section = data.get("batchId") or ""
        data["sectionId"] = section or None
        department = getattr(obj, "department", None)
        data["departmentId"] = data.get("departmentId") or None
        data["department"] = department.label if department else ""
        enrollment = self._enrollment_for(obj)
        data["sessionId"] = (
            enrollment.session.public_id if enrollment is not None else ""
        )
        data["sessionLabel"] = (
            enrollment.session.label if enrollment is not None else ""
        )
        data["enrollment"] = serialize_enrollment(enrollment)
        return data

    def validate_roll(self, value):
        try:
            return normalize_roll(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    def validate_cardId(self, value):
        """A card number names at most one student (blank = no card yet)."""
        text = str(value or "").strip()
        if not text:
            return ""
        qs = Student.objects.filter(card_id=text)
        if getattr(self, "instance", None) is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("This attendance ID is already assigned.")
        return text

    def validate_dateOfBirth(self, value):
        text = str(value or "").strip()
        if not text:
            return ""
        try:
            return datetime.date.fromisoformat(text[:10]).isoformat()
        except ValueError:
            raise serializers.ValidationError("Invalid date. Use YYYY-MM-DD.")

    def validate_bloodGroup(self, value):
        text = str(value or "").strip().upper()
        if text and text not in _STUDENT_BLOOD_GROUPS:
            raise serializers.ValidationError("Invalid blood group.")
        return text

    def validate(self, attrs):
        """One roll per class + section (the DB constraint is the last line).

        Without this check the unique (unit, section, roll) constraint turns a
        duplicate into an unhandled IntegrityError (500); the caller deserves
        the same 400 it gets for a duplicate card.
        """
        instance = self.instance
        unit_obj = instance.unit if instance is not None else None
        section_obj = instance.section if instance is not None else None
        if "unitId" in attrs:
            unit_obj = self._get_unit(attrs.get("unitId"))
        if "batchId" in attrs:
            section_obj = self._get_section(attrs.get("batchId"))
        elif "unitId" in attrs:
            # update() drops the section when the class changes without one.
            section_obj = None
        roll = attrs.get("roll") if "roll" in attrs else (
            instance.roll if instance is not None else None
        )
        if unit_obj and section_obj and roll:
            qs = Student.objects.filter(
                unit=unit_obj, section=section_obj, roll__iexact=roll
            )
            if instance is not None:
                qs = qs.exclude(pk=instance.pk)
            if qs.exists():
                raise serializers.ValidationError(
                    {"roll": f"Roll {roll} is already taken in this class and section."}
                )
        return attrs

    def _get_unit(self, unit_id):
        cache = getattr(self, "_unit_lookup_cache", None)
        if cache is None:
            cache = {}
            self._unit_lookup_cache = cache
        key = str(unit_id or "").strip()
        if key not in cache:
            cache[key] = Unit.objects.filter(public_id=key).first()
        return cache[key]

    def _get_section(self, section_id):
        key = str(section_id or "").strip()
        if not key:
            return None
        cache = getattr(self, "_section_lookup_cache", None)
        if cache is None:
            cache = {}
            self._section_lookup_cache = cache
        if key not in cache:
            cache[key] = Section.objects.filter(public_id=key).first()
        return cache[key]

    def _unit_section(self, unit_id, section_id):
        unit = self._get_unit(unit_id)
        if not unit:
            raise serializers.ValidationError({"unitId": "Invalid class."})
        section = self._get_section(section_id) if section_id else None
        if section and section.unit_id != unit.id:
            raise serializers.ValidationError(
                {"batchId": "Section does not belong to this class."}
            )
        return unit, section

    def _admission_session(self, session_id):
        """The session named at admission, or None for the default.

        A blank value keeps the old behaviour (current, then latest), so a
        client that predates the admission-session dropdown still works.
        """
        text = str(session_id or "").strip()
        if not text:
            return None
        cache = getattr(self, "_session_lookup_cache", None)
        if cache is None:
            cache = {}
            self._session_lookup_cache = cache
        if text not in cache:
            cache[text] = AcademicSession.objects.filter(public_id=text).first()
        session = cache[text]
        if session is None:
            raise serializers.ValidationError({"sessionId": "Invalid session."})
        return session

    def _department(self, department_id, unit):
        if not department_id:
            return None
        text = str(department_id).strip()
        cache = getattr(self, "_department_lookup_cache", None)
        if cache is None:
            cache = {}
            self._department_lookup_cache = cache
        if text not in cache:
            cache[text] = Department.objects.filter(public_id=text).first()
        department = cache[text]
        if not department:
            raise serializers.ValidationError({"departmentId": "Invalid department."})
        if department.unit_id != unit.id:
            raise serializers.ValidationError(
                {"departmentId": "Department does not belong to this class."}
            )
        return department

    @staticmethod
    def _fold_legacy_profile(profile, extra, validated_data, instance=None):
        """Fold legacy flat inputs (dateOfBirth/bloodGroup/address/...) into JSON.

        Keys only apply when the client actually sent them (DRF omits absent
        optional fields), so a PATCH never wipes a sibling value.
        """
        if "dateOfBirth" in validated_data:
            profile["dateOfBirth"] = str(validated_data.pop("dateOfBirth") or "").strip()
        if "bloodGroup" in validated_data:
            profile["bloodGroup"] = (
                str(validated_data.pop("bloodGroup") or "").strip().upper()
            )
        if "address" in validated_data:
            profile["presentAddress"] = str(validated_data.pop("address") or "").strip()
        if "instituteName" in validated_data:
            extra["previousInstitute"]["name"] = str(
                validated_data.pop("instituteName") or ""
            ).strip()[:255]
        legacy_guardian = {
            "name": validated_data.pop("guardianName", None),
            "phone": validated_data.pop("guardianPhone", None),
            "phone2": validated_data.pop("guardianPhone2", None),
        }
        if legacy_guardian["name"] is not None:
            profile["guardian"]["name"] = str(legacy_guardian["name"] or "").strip()
        if legacy_guardian["phone"] is not None:
            profile["guardian"]["phone"] = str(legacy_guardian["phone"] or "").strip()
            if profile["guardian"]["phone"] and not profile.get("primaryPhone"):
                profile["primaryPhone"] = "guardian"
        if legacy_guardian["phone2"] is not None:
            profile["guardian"]["altPhone"] = str(
                legacy_guardian["phone2"] or ""
            ).strip()
        return legacy_guardian

    @transaction.atomic
    def create(self, validated_data):
        unit_id = validated_data.pop("unitId")
        section_id = validated_data.pop("batchId", "")
        department_id = validated_data.pop("departmentId", "")
        subjects = validated_data.pop("subjects", []) or []
        fee_breakdown = validated_data.pop("feeBreakdown", None)
        # Always pop the list forms too — DictField's default fills {} for
        # omitted keys, so a conditional pop would leave feeDues inside
        # validated_data and crash Student.objects.create() with an
        # unexpected keyword argument.
        fee_dues = validated_data.pop("feeDues", None)
        fee_items_extra = validated_data.pop("feeItems", None)
        if fee_dues or fee_items_extra:
            # List form wins: it carries feeItemId + dueFor per cycle.
            fee_breakdown = fee_dues or fee_items_extra
        profile_in = validated_data.pop("profile", None)
        profile = (
            profile_in if isinstance(profile_in, dict) else empty_student_profile()
        )
        extra_in = validated_data.pop("extra", None)
        extra = extra_in if isinstance(extra_in, dict) else empty_student_extra()
        self._fold_legacy_profile(profile, extra, validated_data)
        guardian_name = profile["guardian"].get("name") or ""
        slot, primary_phone = resolved_primary_phone(profile)
        profile["primaryPhone"] = slot if primary_phone else ""
        roll = validated_data.pop("roll", None)
        session = self._admission_session(validated_data.pop("sessionId", ""))
        unit, section = self._unit_section(unit_id, section_id)
        obj = Student.objects.create(
            unit=unit,
            section=section,
            department=self._department(department_id, unit),
            roll=roll,
            profile=profile,
            extra=extra,
            **validated_data,
        )
        if obj.card_id:
            # Fresh card at admit: processing cooldown starts now.
            from django.utils import timezone

            obj.card_assigned_at = timezone.now()
            obj.save(update_fields=["card_assigned_at"])
        if guardian_name or primary_phone:
            Guardian.objects.create(
                student=obj, name=guardian_name, phone=primary_phone
            )
        # Auto-link/create parent login by the selected primary phone
        # (no password; set via forgot-password).
        sync_parent_login(obj, primary_phone, guardian_name)
        # The student row is brand new: there are no old subject/fee rows to
        # delete first, and the whole admission commits once in one transaction.
        sync_student_subjects(obj, subjects, unit, clear=False)
        sync_fee_breakdown(obj, fee_breakdown, clear=False)
        # A just-created student has no receipts to sum: the view's
        # _apply_fee_totals computes total/paid/due from the payload. Skipping
        # recalculate_fees() avoids its receipt SUM + extra student UPDATE.
        sync_current_enrollment(obj, session=session, is_new=True)
        return obj

    def update(self, obj, validated_data):
        old_card = (obj.card_id or "").strip()
        # Session is fixed at admission: an edit changes the live class, not
        # the year that class belongs to. Drop the key so it cannot land on
        # the model as a junk attribute.
        validated_data.pop("sessionId", None)
        unit_id = validated_data.pop("unitId", None)
        section_id = validated_data.pop("batchId", None)
        department_id = validated_data.pop("departmentId", None)
        subjects = validated_data.pop("subjects", None)
        fee_breakdown = validated_data.pop("feeBreakdown", None)
        # Same unconditional pop as create(): leftover list keys would
        # otherwise land on setattr(obj, ...) below as junk attributes.
        fee_dues = validated_data.pop("feeDues", None)
        fee_items_extra = validated_data.pop("feeItems", None)
        if fee_dues or fee_items_extra:
            fee_breakdown = fee_dues or fee_items_extra
        if "feeBreakdown" not in (self.initial_data or {}) and "feeDues" not in (
            self.initial_data or {}
        ) and "feeItems" not in (self.initial_data or {}):
            # Field default fills {} for omitted keys — only an explicitly
            # sent map may rewrite the snapshot (edit page sends none).
            fee_breakdown = None
        profile_in = validated_data.pop("profile", None)
        profile_touched = profile_in is not None
        profile = (
            profile_in
            if isinstance(profile_in, dict)
            else clean_student_profile(obj.profile or {}, None)
        )
        extra_in = validated_data.pop("extra", None)
        extra_touched = extra_in is not None
        extra = (
            extra_in
            if isinstance(extra_in, dict)
            else clean_student_extra(obj.extra or {}, None)
        )
        legacy_keys_before = {
            key
            for key in (
                "dateOfBirth",
                "bloodGroup",
                "address",
                "instituteName",
                "guardianName",
                "guardianPhone",
                "guardianPhone2",
            )
            if key in validated_data
        }
        self._fold_legacy_profile(profile, extra, validated_data)
        if legacy_keys_before:
            if legacy_keys_before & {"dateOfBirth", "bloodGroup", "address", "guardianName", "guardianPhone", "guardianPhone2"}:
                profile_touched = True
            if "instituteName" in legacy_keys_before:
                extra_touched = True
        old_guardian = Guardian.objects.filter(student=obj).first()
        previous_phone = old_guardian.phone if old_guardian else ""
        if profile_touched:
            # Direct-created / legacy rows may have a Guardian row but an
            # empty profile; seed the fallback from the row before resolving.
            slots = (
                profile["father"].get("phone") or "",
                profile["mother"].get("phone") or "",
                profile["guardian"].get("phone") or "",
            )
            if old_guardian is not None:
                if not any(str(x).strip() for x in slots) and old_guardian.phone:
                    profile["guardian"]["phone"] = old_guardian.phone
                    if not profile.get("primaryPhone"):
                        profile["primaryPhone"] = "guardian"
                if (
                    not profile["guardian"].get("name")
                    and old_guardian.name
                    and "guardianName" not in (self.initial_data or {})
                ):
                    profile["guardian"]["name"] = old_guardian.name
            slot, primary_phone = resolved_primary_phone(profile)
            profile["primaryPhone"] = slot if primary_phone else ""
        else:
            primary_phone = previous_phone
        if unit_id is not None:
            unit, section = self._unit_section(unit_id, section_id or "")
            obj.unit = unit
            obj.section = section
        if department_id is not None:
            obj.department = self._department(department_id, obj.unit)
        if "roll" in validated_data:
            obj.roll = self.validate_roll(validated_data.pop("roll"))
        if profile_touched:
            obj.profile = profile
        if extra_touched:
            obj.extra = extra
        for key, value in validated_data.items():
            setattr(obj, key, value)
        # validated_data keys follow `source`, so the card lives on the
        # object already — compare against the pre-edit value.
        new_card = (obj.card_id or "").strip()
        if new_card and new_card != old_card:
            # Freshly (re)issued card: processing cooldown starts now.
            from django.utils import timezone

            obj.card_assigned_at = timezone.now()
        obj.save()
        if profile_touched:
            guardian_name = profile["guardian"].get("name") or ""
            if guardian_name or primary_phone or old_guardian is not None:
                Guardian.objects.update_or_create(
                    student=obj,
                    defaults={"name": guardian_name, "phone": primary_phone},
                )
            # Keep the parent login in step with the selected primary phone
            # (moving the child between logins when the number changes).
            if primary_phone:
                sync_parent_login(
                    obj,
                    primary_phone,
                    guardian_name,
                    previous_phone=previous_phone,
                )
        if subjects is not None:
            sync_student_subjects(obj, subjects, obj.unit)
            obj.recalculate_fees()
        if fee_breakdown is not None:
            sync_fee_breakdown(obj, fee_breakdown)
        sync_current_enrollment(obj)
        return obj


class StudentDetailFrontSerializer(StudentFrontSerializer):
    """List/write shape plus the `profile` and `extra` JSON bags.

    The list endpoint keeps the lighter parent serializer; personal details
    (father/mother/guardian, addresses, nationality, documents) are only sent
    on retrieve / create / update / files / document. Same split as
    TeacherDetailFrontSerializer.
    """

    profile = serializers.JSONField(required=False)
    extra = serializers.JSONField(required=False)

    # (extra list, path key) pairs whose media link is resolved per response.
    _MEDIA_ROWS = (
        ("documents", "path"),
        ("academicRecords", "document"),
    )

    def validate_profile(self, value):
        return clean_student_profile(
            value,
            base=self.instance.profile if self.instance is not None else None,
        )

    def validate_extra(self, value):
        return clean_student_extra(
            value,
            base=self.instance.extra if self.instance is not None else None,
        )

    def to_representation(self, instance):
        data = super().to_representation(instance)
        profile = clean_student_profile(getattr(instance, "profile", None) or {}, None)
        extra = clean_student_extra(getattr(instance, "extra", None) or {}, None)
        for list_key, path_key in self._MEDIA_ROWS:
            rows = extra.get(list_key)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, dict) and row.get(path_key):
                    row["url"] = photo_url(row[path_key])
        data["profile"] = profile
        data["extra"] = extra
        return data


def _truthy_flag(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


class StudentSlimFrontSerializer(serializers.Serializer):
    """Picker/roster shape for ``GET /students?slim=1``.

    Skips the per-student subjects/fee rows/enrollment snapshot the full list
    serializer emits — 70%+ of the old payload was ``feeDues`` rows that
    dropdowns and rosters never read. Every field here is read straight off
    the row or its prefetched ``enrollments`` (only session/status needed).
    """

    id = serializers.SerializerMethodField()
    name = serializers.CharField(max_length=255)
    cardId = serializers.CharField(source="card_id")
    roll = serializers.CharField(allow_null=True, required=False)
    gender = serializers.CharField()
    status = serializers.CharField()
    classId = serializers.SerializerMethodField()
    unitId = serializers.SerializerMethodField()
    sectionId = serializers.SerializerMethodField()
    batchId = serializers.SerializerMethodField()
    departmentId = serializers.SerializerMethodField()
    department = serializers.SerializerMethodField()
    cardAssignedAt = serializers.SerializerMethodField()
    admissionDate = serializers.DateField(
        source="admission_date", format="%Y-%m-%d", allow_null=True
    )
    guardianName = serializers.SerializerMethodField()
    guardianPhone = serializers.SerializerMethodField()
    guardianPhone2 = serializers.SerializerMethodField()
    totalAmount = serializers.SerializerMethodField()
    paidAmount = serializers.SerializerMethodField()
    dueAmount = serializers.SerializerMethodField()
    photo = serializers.SerializerMethodField()
    photoUrl = serializers.SerializerMethodField()
    sessionId = serializers.SerializerMethodField()
    sessionLabel = serializers.SerializerMethodField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return str(obj.pk)

    def get_classId(self, obj):
        unit = getattr(obj, "unit", None)
        return getattr(unit, "public_id", "") or ""

    get_unitId = get_classId

    def get_sectionId(self, obj):
        section = getattr(obj, "section", None)
        return getattr(section, "public_id", None) or None

    def get_batchId(self, obj):
        section = getattr(obj, "section", None)
        return getattr(section, "public_id", "") or ""

    def get_departmentId(self, obj):
        department = getattr(obj, "department", None)
        return getattr(department, "public_id", None) or None

    def get_department(self, obj):
        department = getattr(obj, "department", None)
        return department.label if department else ""

    def get_cardAssignedAt(self, obj):
        when = getattr(obj, "card_assigned_at", None)
        return when.isoformat() if when else ""

    def _guardian_json(self, obj):
        profile = getattr(obj, "profile", None)
        if not isinstance(profile, dict):
            return {}
        guardian = profile.get("guardian")
        return guardian if isinstance(guardian, dict) else {}

    def get_guardianName(self, obj):
        guardian = getattr(obj, "guardian", None)
        if guardian:
            return guardian.name or self._guardian_json(obj).get("name") or ""
        return self._guardian_json(obj).get("name") or ""

    def get_guardianPhone(self, obj):
        guardian = getattr(obj, "guardian", None)
        return (guardian.phone or "") if guardian else ""

    def get_guardianPhone2(self, obj):
        return self._guardian_json(obj).get("altPhone") or ""

    def get_totalAmount(self, obj):
        return float(obj.total_amount or 0)

    def get_paidAmount(self, obj):
        return float(obj.paid_amount or 0)

    def get_dueAmount(self, obj):
        return float(obj.due_amount or 0)

    def get_photo(self, obj):
        return getattr(obj, "photo", "") or ""

    def get_photoUrl(self, obj):
        return photo_url(getattr(obj, "photo", "") or "")

    def _enrollment_for(self, obj):
        request = self.context.get("request")
        requested = ""
        if request is not None:
            requested = str(request.query_params.get("sessionId") or "").strip()
        return select_student_enrollment(obj, requested)

    def get_sessionId(self, obj):
        enrollment = self._enrollment_for(obj)
        return (
            enrollment.session.public_id
            if enrollment is not None and enrollment.session is not None
            else ""
        )

    def get_sessionLabel(self, obj):
        enrollment = self._enrollment_for(obj)
        return (
            enrollment.session.label
            if enrollment is not None and enrollment.session is not None
            else ""
        )

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)


def apply_student_filters(qs, params):
    params = alias_params(params)
    search = str(params.get("search") or "").strip()
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(roll__icontains=search)
            | Q(card_id__icontains=search)
            | Q(guardian__name__icontains=search)
            | Q(guardian__phone__icontains=search)
        )
    unit_id = params.get("unitId")
    section_id = params.get("batchId")
    department_id = params.get("departmentId")
    session_id = str(params.get("sessionId") or "").strip()
    if session_id:
        # Historical view: the class/section/department filters must apply to
        # the enrollment for that session, not to the student's current class.
        qs = qs.filter(enrollments__session__public_id=session_id)
        if unit_id:
            qs = qs.filter(enrollments__unit__public_id=unit_id)
        if section_id:
            qs = qs.filter(enrollments__section__public_id=section_id)
        if department_id:
            qs = qs.filter(enrollments__department__public_id=department_id)
    else:
        if unit_id:
            qs = qs.filter(unit__public_id=unit_id)
        if section_id:
            qs = qs.filter(section__public_id=section_id)
        if department_id:
            qs = qs.filter(department__public_id=department_id)
    if params.get("gender"):
        qs = qs.filter(gender=params["gender"])
    if params.get("status"):
        qs = qs.filter(status=params["status"])
    if str(params.get("hasDue") or "").lower() in ("1", "true", "yes"):
        qs = qs.filter(due_amount__gt=0)
    # Card-ID management page: "yes" = card issued, "no" = still missing.
    has_card = str(params.get("hasCard") or "").lower()
    if has_card in ("1", "true", "yes"):
        qs = qs.exclude(card_id="")
    elif has_card in ("0", "false", "no"):
        qs = qs.filter(card_id="")
    return qs


def student_front_queryset():
    """Student rows with every relation the front serializer reads prefetched.

    Shared by the roster endpoints and /payments/dues so a custom student
    queryset cannot silently lose the enrollments prefetch (each student used
    to run 5+ lazy queries there: enrollment + session/unit/section/dept).
    """
    return Student.objects.select_related(
        "unit", "section", "department", "guardian"
    ).prefetch_related(
        # Prefetch with select_related: one query per relation instead of a
        # separate query for every nested FK (subject, fee item, session...).
        Prefetch(
            "studentsubjects",
            queryset=StudentSubject.objects.select_related("subject"),
        ),
        Prefetch(
            "fee_breakdown",
            queryset=StudentFee.objects.select_related("fee_item"),
        ),
        Prefetch(
            "enrollments",
            queryset=StudentEnrollment.objects.select_related(
                "session", "unit", "section", "department"
            ),
        ),
    )


def student_slim_queryset():
    """Picker/roster rows: no subjects, fee rows or enrollment snapshots.

    Only the enrollment's session is joined (needed for sessionId/sessionLabel
    and the session filter); this drops two prefetch queries and the heavy
    per-row serialization of ``student_front_queryset``.
    """
    return Student.objects.select_related(
        "unit", "section", "department", "guardian"
    ).prefetch_related(
        Prefetch(
            "enrollments",
            queryset=StudentEnrollment.objects.select_related("session"),
        ),
    )


class StudentViewSet(EnvelopeMixin, ModelViewSet):
    queryset = student_front_queryset().order_by(
        "unit__label", "section__label", "roll"
    )
    serializer_class = StudentFrontSerializer
    pagination_class = EnvelopePagination
    lookup_field = "pk"

    def get_serializer_class(self):
        # The list stays light — no profile/extra details in a paginated list.
        # Every other action (retrieve/create/update/files/document) uses the
        # detail shape carrying the JSON bags.
        if self.action == "list":
            return StudentFrontSerializer
        return StudentDetailFrontSerializer
    # Newest-first for the dashboard's "recent students" (`?ordering=-created_at`).
    # Without the param the queryset's own order (class, section, roll) stands,
    # so the students list page is untouched. list() must run the queryset
    # through filter_queryset for OrderingFilter to see the param.
    filter_backends = [OrderingFilter]
    ordering_fields = ["created_at", "name", "roll", "due_amount"]

    def get_permissions(self):
        # Deletes are admin-only (the UI hides the button from the accountant);
        # adds/edits are the accountant's daily work. Promotion moves a whole
        # class into the next year and rewrites fees, so it is admin-only too —
        # the frontend route already asks for admin.students.promote, and the
        # API must not be the weaker lock.
        if self.action in ("destroy", "bulk_promote"):
            return [IsAdminWriteOrReadOnly(), ModuleGatePermission()]
        if self.action in (
            "create",
            "update",
            "photo",
            "files",
            "document",
            "bulk",
            "bulk_status",
        ):
            return [IsManagementStaffOrReadOnly(), ModuleGatePermission()]
        return super().get_permissions()

    def _slim_requested(self):
        return self.action == "list" and _truthy_flag(
            self.request.query_params.get("slim")
        )

    def get_queryset(self):
        user = getattr(self.request, "user", None)
        base_queryset = student_slim_queryset() if self._slim_requested() else self.queryset
        if getattr(user, "role", None) == User.Role.PARENT:
            # The parent portal reads through this endpoint (children list,
            # child detail, payment history). Only the children linked to that
            # login may show up; with none linked the answer is empty, never
            # the school roster (the same contract my_students() carries).
            from core.frontend_views import my_students

            qs = base_queryset.filter(pk__in=my_students(user).values("pk"))
        else:
            qs = base_queryset.all()
        qs = apply_student_filters(qs, self.request.query_params)
        # Natural roster order: 2 before 10, numeric rolls before IDs like U-1.
        return order_by_roll(qs, before=["unit__label", "section__label"])

    def list(self, request, *args, **kwargs):
        base = self.get_queryset()
        qs = self.filter_queryset(base)
        ordering = str(request.query_params.get("ordering") or "").strip()
        if ordering in ("roll", "-roll"):
            # OrderingFilter would sort the CharField textually ("10" before "2");
            # keep the natural roster order (numbers numerically, then IDs).
            qs = order_by_roll(
                base,
                before=["unit__label", "section__label"],
                descending=ordering.startswith("-"),
            )
        serializer_class = (
            StudentSlimFrontSerializer
            if self._slim_requested()
            else StudentFrontSerializer
        )
        return paginated_list(
            self,
            qs,
            serializer_class,
            message="Students fetched",
        )

    @staticmethod
    def _apply_fee_totals(obj, payload):
        """Admission-time totals the school frontend sends outright.

        School semantics: the total comes from the class/department fee
        structure (FeeStructure rows), never from per-subject amounts.
        The frontend prefills it; if a caller omits totalAmount entirely,
        fall back to the merged structure sum here so the API and the UI
        can never disagree.
        """
        def _decimal(value):
            try:
                return Decimal(str(value or 0))
            except (InvalidOperation, TypeError, ValueError):
                return None

        changed = False
        if payload.get("totalAmount") is not None:
            amount = _decimal(payload["totalAmount"])
            if amount is not None:
                obj.total_amount = amount
                changed = True
        elif not (obj.total_amount or 0):
            struct_total = StudentViewSet._structure_total(obj)
            if struct_total:
                obj.total_amount = struct_total
                changed = True
        if payload.get("paidAmount") is not None:
            amount = _decimal(payload["paidAmount"])
            if amount is not None:
                obj.paid_amount = amount
                changed = True
        if changed:
            # Both columns are DecimalField: keep the in-memory values as
            # Decimal too. Mixing float + Decimal here crashed edits on any
            # student who already had a payment (paid_amount came back as
            # Decimal from recalculate_fees, total_amount was set as float).
            total = _decimal(obj.total_amount) or Decimal(0)
            paid = _decimal(obj.paid_amount) or Decimal(0)
            obj.total_amount = total
            obj.paid_amount = paid
            obj.due_amount = round(total - paid, 2)
            obj.save(update_fields=["total_amount", "paid_amount", "due_amount"])
        return obj

    @staticmethod
    def _structure_total(obj):
        """Catalog sum for the student's class/department/section scope.

        Same merge rule as GET /fees/catalog?merged=true (most specific
        scope wins per name) — the fallback when a caller omits totalAmount.
        """
        from finance.cycle import catalog_for_student

        if not getattr(obj, "unit_id", None):
            return Decimal(0)
        return sum(
            (
                item.amount or Decimal(0)
                for item in catalog_for_student(
                    obj.unit, obj.department, obj.section
                )
            ),
            Decimal(0),
        )

    def create(self, request, *args, **kwargs):
        payload = alias_params(request.data)
        serializer = self.get_serializer(data=payload)
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        self._apply_fee_totals(obj, payload)
        # Re-read through the view's prefetch/select_related queryset: the
        # serializer.save() instance has no prefetch cache, so serializing it
        # directly ran one query per subject, fee row and enrollment relation.
        detail = self.queryset.get(pk=obj.pk)
        return ok(
            StudentDetailFrontSerializer(
                detail, context=self.get_serializer_context()
            ).data,
            message="Student created successfully",
            status=201,
        )

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", True)
        instance = self.get_object()
        payload = alias_params(request.data)
        serializer = self.get_serializer(instance, data=payload, partial=partial)
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        self._apply_fee_totals(obj, payload)
        detail = self.queryset.get(pk=obj.pk)
        return ok(
            StudentDetailFrontSerializer(
                detail, context=self.get_serializer_context()
            ).data,
            message="Student updated successfully",
        )

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        delete_photo(getattr(instance, "photo", "") or "")
        # The parent login keeps the student only as a pk reference
        # (children_refs) — with no FK, deleting here would leave every login
        # pointing at a dead row, so the claim is cleaned up eagerly.
        for parent in User.objects.filter(role=User.Role.PARENT, children_refs__isnull=False):
            refs = parent.children_refs or []
            kept = [
                r
                for r in refs
                if str((r.get("id") if isinstance(r, dict) else r) or "") != str(instance.pk)
            ]
            if len(kept) != len(refs):
                parent.children_refs = kept
                parent.save(update_fields=["children_refs"])
        instance.delete()
        return ok(None, message="Student deleted successfully")

    @action(
        detail=True,
        methods=["post", "delete"],
        url_path="photo",
        parser_classes=[MultiPartParser, FormParser],
    )
    def photo(self, request, pk=None):
        """Upload / remove the student's photo (multipart key ``photo``).

        The file is renamed to ``<name>_<timestamp>_<unique><ext>`` and
        stored under media/photos/students/; the relative path is saved
        on the record and returned as photo/photoUrl.
        """
        student = self.get_object()
        if request.method == "DELETE":
            delete_photo(getattr(student, "photo", "") or "")
            student.photo = ""
            student.save(update_fields=["photo"])
            return ok(StudentDetailFrontSerializer(student).data, message="Photo removed")
        upload = request.FILES.get("photo")
        if not upload:
            return error("No photo file received. Send it as 'photo'.")
        try:
            rel_path = save_photo(upload, "students", student.name)
        except ValueError as exc:
            return error(str(exc))
        delete_photo(getattr(student, "photo", "") or "")
        student.photo = rel_path
        student.save(update_fields=["photo"])
        return ok(StudentDetailFrontSerializer(student).data, message="Photo uploaded")

    @action(
        detail=False,
        methods=["post"],
        url_path="files",
        parser_classes=[MultiPartParser, FormParser],
    )
    def files(self, request):
        """Store one student document and return its media path.

        Used by academic-record / document rows on the add page: the file is
        uploaded before the student row exists, and only the returned path is
        kept in `extra`. Orphan files from an abandoned form are harmless.
        """
        upload = request.FILES.get("file")
        if not upload:
            return error("No file received. Send it as 'file'.")
        try:
            rel_path = save_document(upload, "students", "document")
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
    def document(self, request, pk=None):
        """Upload / remove one student document, kept in `extra.documents`.

        POST multipart keys: `document` (file), `category`, `title`, `date`.
        DELETE takes `?index=N`. The file lands in media storage; the JSON
        only carries the relative path.
        """
        student = self.get_object()
        extra = clean_student_extra(student.extra or {}, None)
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
            student.extra = extra
            student.save(update_fields=["extra"])
            return ok(
                StudentDetailFrontSerializer(student).data,
                message="Document removed",
            )

        upload = request.FILES.get("document")
        if not upload:
            return error("No document file received. Send it as 'document'.")
        category = _text(request.data.get("category"), 40) or "other"
        if category not in _STUDENT_DOCUMENT_CATEGORIES:
            category = "other"
        title = _text(request.data.get("title"), 255) or upload.name
        date_text = _text(request.data.get("date"), 10)
        if date_text:
            try:
                datetime.date.fromisoformat(date_text)
            except ValueError:
                return error("Date must be YYYY-MM-DD.")
        try:
            rel_path = save_document(upload, "students", student.name)
        except ValueError as exc:
            return error(str(exc))
        documents.append(
            {
                "category": category,
                "title": title,
                "path": rel_path,
                "date": date_text,
            }
        )
        extra["documents"] = documents
        student.extra = extra
        student.save(update_fields=["extra"])
        return ok(
            StudentDetailFrontSerializer(student).data,
            message="Document uploaded",
            status=201,
        )

    @action(detail=True, methods=["get"], url_path="payments")
    def payments(self, request, pk=None):
        from django.shortcuts import get_object_or_404

        from finance.frontend_views import PaymentFrontSerializer
        from finance.models import Payment

        # Do not route this through get_queryset(): that prefetches subjects,
        # fee rows and full enrollments for a student whose payment list only
        # needs the id. Keep the parent-ownership rule identical to it.
        students = Student.objects.all()
        user = getattr(request, "user", None)
        if getattr(user, "role", None) == User.Role.PARENT:
            from core.frontend_views import my_students

            students = students.filter(pk__in=my_students(user).values("pk"))
        student = get_object_or_404(students, pk=pk)
        rows = (
            Payment.objects.filter(student=student)
            .select_related("payment_method", "student", "student__unit")
            .order_by("-payment_date")
        )
        return ok(PaymentFrontSerializer(rows, many=True).data, message="Payments fetched")

    @action(detail=True, methods=["get"], url_path="enrollments")
    def enrollments(self, request, pk=None):
        """Every session this student was enrolled in, newest first."""
        student = self.get_object()
        rows = (
            student.enrollments.select_related(
                "session", "unit", "section", "department"
            )
            .order_by("-session__start_date", "-pk")
        )
        return ok(
            [serialize_enrollment(row) for row in rows],
            message="Enrollments fetched",
        )

    def bulk(self, request):
        """Create or update many students from one import.

        Rows are upserted by roll within the class: a centre re-imports a
        corrected sheet every exam season, and without the upsert a second import
        would either duplicate every student or have to be all-or-nothing. A row
        that cannot be read is reported against its row number and the rest still
        go in, because one bad row should not cost a whole import.

        A row may name the session it belongs to, so a sheet can backfill an
        older year; without one the enrollment falls back to the student's
        active session or the current one.
        """
        records = request.data.get("records") or []
        try:
            return self._bulk_batched(records)
        except IntegrityError:
            # Unexpected constraint collision (e.g. a concurrent writer or a
            # data shape the in-memory index cannot resolve): fall back to the
            # one-row-at-a-time writer so per-row IntegrityError handling and
            # partial success keep their exact contract.
            return self._bulk_sequential(records)

    def _bulk_batched(self, records):
        """Import rows using preloaded lookup maps + batched writes.

        Fixed number of lookup queries (sessions/units/sections/departments +
        existing students with rolls in the touched classes), then students,
        guardians and enrollments are written with bulk_create/bulk_update and
        the response is serialized from one prefetched student fetch.
        """
        session_ids = set()
        unit_ids = set()
        section_ids = set()
        department_ids = set()
        for row in records:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("sessionId") or row.get("session_id") or "").strip()
            if sid:
                session_ids.add(sid)
            uid = str(row.get("unitId") or "").strip()
            if uid:
                unit_ids.add(uid)
            bid = str(row.get("batchId") or "").strip()
            if bid:
                section_ids.add(bid)
            if "departmentId" in row or "department_id" in row:
                did = str(
                    row.get("departmentId") or row.get("department_id") or ""
                ).strip()
                if did:
                    department_ids.add(did)
        sessions_map = {
            session.public_id: session
            for session in AcademicSession.objects.filter(
                public_id__in=session_ids
            )
        }
        units_map = {
            unit.public_id: unit
            for unit in Unit.objects.filter(public_id__in=unit_ids)
        }
        sections_map = {
            section.public_id: section
            for section in Section.objects.filter(public_id__in=section_ids)
        }
        departments_map = {
            department.public_id: department
            for department in Department.objects.filter(
                public_id__in=department_ids
            )
        }
        unit_pks = {unit.pk for unit in units_map.values()}
        unit_index = {}
        section_index = {}
        if unit_pks:
            # Default model ordering (unit, section, roll) mirrors .first()
            # in the old per-row lookup; the first matching candidate wins.
            for student in Student.objects.filter(
                unit_id__in=unit_pks, roll__isnull=False
            ):
                key = (student.roll or "").lower()
                if not key:
                    continue
                unit_index.setdefault((student.unit_id, key), []).append(student)
                if student.section_id is not None:
                    section_index.setdefault(
                        (student.unit_id, student.section_id, key), []
                    ).append(student)

        new_students = []
        updated_students = {}
        new_obj_ids = set()
        guardian_ops = {}
        enrollment_plans = []
        row_entries = []
        errors = []

        def find_existing(unit, section, roll):
            if roll is None:
                return None
            key = roll.lower()
            if section is not None:
                # The same roll may exist in another section of the class; a
                # sheet that names its section only touches that section.
                for candidate in section_index.get(
                    (unit.pk, section.pk, key), ()
                ):
                    if (
                        candidate.unit_id == unit.pk
                        and candidate.section_id == section.pk
                        and (candidate.roll or "").lower() == key
                    ):
                        return candidate
                return None
            for candidate in unit_index.get((unit.pk, key), ()):
                if (
                    candidate.unit_id == unit.pk
                    and (candidate.roll or "").lower() == key
                ):
                    return candidate
            return None

        for index, row in enumerate(records):
            row_number = index + 1
            try:
                if not isinstance(row, dict):
                    raise ValueError("Each record must be an object.")
                name = str(row.get("name") or "").strip()
                if not name:
                    raise ValueError("Student name is required.")
                session_id = str(
                    row.get("sessionId") or row.get("session_id") or ""
                ).strip()
                session = None
                if session_id:
                    session = sessions_map.get(session_id)
                    if session is None:
                        raise ValueError("Session not found.")
                unit = units_map.get(str(row.get("unitId") or "").strip())
                if not unit:
                    raise ValueError("Class not found.")
                section = None
                section_id = str(row.get("batchId") or "").strip()
                if section_id:
                    section = sections_map.get(section_id)
                    if section is not None and section.unit_id != unit.pk:
                        raise ValueError(
                            "Section does not belong to this class."
                        )
                department_given = (
                    "departmentId" in row or "department_id" in row
                )
                department = None
                if department_given:
                    dept_id = str(
                        row.get("departmentId")
                        or row.get("department_id")
                        or ""
                    ).strip()
                    if dept_id:
                        department = departments_map.get(dept_id)
                        if (
                            department is None
                            or department.unit_id != unit.pk
                        ):
                            raise ValueError(
                                "Department does not belong to this class."
                            )
                roll = _clean_roll(row.get("roll"))
                student = find_existing(unit, section, roll)
                profile = clean_student_profile(
                    (student.profile if student is not None else {}) or {}, None
                )
                extra = clean_student_extra(
                    (student.extra if student is not None else {}) or {}, None
                )
                address = str(row.get("address") or "").strip()
                if address:
                    profile["presentAddress"] = address[:1000]
                institute = str(
                    row.get("instituteName", row.get("institute_name", "")) or ""
                ).strip()
                if institute:
                    extra["previousInstitute"]["name"] = institute[:255]
                # Single entry collects these optionally; bulk used to drop them.
                dob_raw = row.get("dateOfBirth", row.get("date_of_birth", ""))
                if str(dob_raw or "").strip():
                    profile["dateOfBirth"] = _clean_date(dob_raw).isoformat()
                blood = str(
                    row.get("bloodGroup", row.get("blood_group", "")) or ""
                ).strip().upper()
                if blood and blood in _STUDENT_BLOOD_GROUPS:
                    profile["bloodGroup"] = blood
                admission_raw = row.get(
                    "admissionDate", row.get("admission_date", "")
                )
                admission_given = bool(str(admission_raw or "").strip())
                admission_date = (
                    _clean_date(admission_raw) if admission_given else None
                )
                guardian_fields = {
                    "name": str(
                        row.get("guardianName", row.get("guardian_name", ""))
                        or ""
                    ).strip(),
                    "phone": str(
                        row.get("guardianPhone", row.get("guardian_phone", ""))
                        or ""
                    ).strip(),
                    "phone2": str(
                        row.get(
                            "guardianPhone2",
                            row.get(
                                "guardian_phone2", row.get("guardianphone2", "")
                            ),
                        )
                        or ""
                    ).strip(),
                }
                if guardian_fields["name"]:
                    profile["guardian"]["name"] = guardian_fields["name"][:255]
                if guardian_fields["phone"]:
                    profile["guardian"]["phone"] = guardian_fields["phone"][:20]
                    if not profile.get("primaryPhone"):
                        profile["primaryPhone"] = "guardian"
                if guardian_fields["phone2"]:
                    profile["guardian"]["altPhone"] = guardian_fields["phone2"][
                        :20
                    ]
                status_raw = str(row.get("status") or "").strip().lower()
                # Spreadsheets speak 1/0: map them to words first, so a row
                # marked 0 actually arrives inactive instead of silently
                # falling back to active.
                status = BULK_STATUS_ALIASES.get(status_raw, status_raw)
                if status not in Student.Status.values:
                    status = None
                gender_raw = str(row.get("gender") or "").strip().lower()
                gender = (
                    gender_raw if gender_raw in Student.Gender.values else None
                )
                # Validation is complete: only now mutate in-memory objects so
                # a bad row never leaks a half-applied change.
                if student is None:
                    student = Student(
                        unit=unit,
                        section=section,
                        roll=roll,
                        name=name,
                    )
                    new_students.append(student)
                    new_obj_ids.add(id(student))
                    is_new_row = True
                    if roll is not None:
                        key = roll.lower()
                        unit_index.setdefault((unit.pk, key), []).append(student)
                        if section is not None:
                            section_index.setdefault(
                                (unit.pk, section.pk, key), []
                            ).append(student)
                else:
                    is_new_row = False
                    student.name = name
                    student.section = section
                    if id(student) not in new_obj_ids:
                        updated_students[id(student)] = student
                    if roll is not None and section is not None:
                        key = roll.lower()
                        section_index.setdefault(
                            (unit.pk, section.pk, key), []
                        ).append(student)
                # Only touch the department when the sheet carries a Department
                # column: a re-import of an older sheet without one must not wipe
                # Science/Arts off every student.
                if department_given:
                    student.department = department
                if status is not None:
                    student.status = status
                if gender is not None:
                    student.gender = gender
                if admission_given:
                    student.admission_date = admission_date
                student.profile = profile
                student.extra = extra
                if any(guardian_fields.values()):
                    _slot, primary_phone = resolved_primary_phone(profile)
                    entry = guardian_ops.get(id(student))
                    if entry is None:
                        entry = (student, [])
                        guardian_ops[id(student)] = entry
                    entry[1].append(
                        (profile["guardian"].get("name") or "", primary_phone)
                    )
                row_entries.append((is_new_row, student))
                enrollment_plans.append((student, session))
            except ValueError as exc:
                errors.append({"row": row_number, "message": str(exc)})
            except serializers.ValidationError as exc:
                errors.append(
                    {"row": row_number, "message": str(exc.messages[0])}
                )

        if row_entries:
            now = timezone.now()
            for student in updated_students.values():
                student.updated_at = now
            with transaction.atomic():
                if new_students:
                    Student.objects.bulk_create(new_students, batch_size=500)
                if updated_students:
                    Student.objects.bulk_update(
                        list(updated_students.values()),
                        [
                            "name",
                            "section",
                            "department",
                            "status",
                            "gender",
                            "admission_date",
                            "profile",
                            "extra",
                            "updated_at",
                        ],
                        batch_size=500,
                    )
                if guardian_ops:
                    ops_list = list(guardian_ops.values())
                    existing_pks = [
                        student.pk
                        for student, _ops in ops_list
                        if student.pk is not None
                        and id(student) not in new_obj_ids
                    ]
                    guardians_by_student = {
                        guardian.student_id: guardian
                        for guardian in Guardian.objects.filter(
                            student_id__in=existing_pks
                        )
                    }
                    new_guardians = []
                    updated_guardians = {}
                    for student, ops in ops_list:
                        guardian = guardians_by_student.get(student.pk)
                        if guardian is None:
                            guardian = Guardian(
                                student_id=student.pk, name="", phone=""
                            )
                            new_guardians.append(guardian)
                        else:
                            guardian.updated_at = now
                            updated_guardians[id(guardian)] = guardian
                        for gname, primary_phone in ops:
                            guardian.name = gname
                            if primary_phone:
                                guardian.phone = primary_phone
                    if new_guardians:
                        Guardian.objects.bulk_create(
                            new_guardians, batch_size=500
                        )
                    if updated_guardians:
                        Guardian.objects.bulk_update(
                            list(updated_guardians.values()),
                            ["name", "phone", "updated_at"],
                            batch_size=500,
                        )
                sync_import_enrollments(enrollment_plans)

        created_ids = [
            student.pk for is_new, student in row_entries if is_new
        ]
        updated_ids = [
            student.pk for is_new, student in row_entries if not is_new
        ]
        all_pks = list(dict.fromkeys(created_ids + updated_ids))
        data_by_pk = {}
        if all_pks:
            fetched = list(student_front_queryset().filter(pk__in=all_pks))
            serialized = StudentFrontSerializer(fetched, many=True).data
            data_by_pk = {
                obj.pk: row for obj, row in zip(fetched, serialized)
            }
        created = [data_by_pk[pk] for pk in created_ids if pk in data_by_pk]
        updated = [data_by_pk[pk] for pk in updated_ids if pk in data_by_pk]
        return ok(
            {"created": created, "updated": updated, "errors": errors},
            message=(
                f"{len(created)} student(s) added, {len(updated)} updated"
                + (f", {len(errors)} skipped" if errors else "")
            ),
            status=201 if created else 200,
        )

    def _bulk_sequential(self, records):
        """One-row-at-a-time fallback writer (original per-row contract)."""
        created = []
        updated = []
        errors = []
        for index, row in enumerate(records):
            row_number = index + 1
            try:
                if not isinstance(row, dict):
                    raise ValueError("Each record must be an object.")
                name = str(row.get("name") or "").strip()
                if not name:
                    raise ValueError("Student name is required.")
                session = self._bulk_session(row)
                unit, section = self._bulk_unit_section(row)
                department_given, department = self._bulk_department(row, unit)
                roll = _clean_roll(row.get("roll"))
                student = None
                if roll is not None:
                    matches = Student.objects.filter(unit=unit, roll__iexact=roll)
                    if section is not None:
                        # The same roll may exist in another section of the
                        # class; a sheet that names its section must only
                        # update/upsert inside that section.
                        matches = matches.filter(section=section)
                    student = matches.first()
                if student is None:
                    student = Student(
                        unit=unit,
                        section=section,
                        roll=roll,
                        name=name,
                    )
                else:
                    student.name = name
                    student.section = section
                # Only touch the department when the sheet carries a Department
                # column: a re-import of an older sheet without one must not wipe
                # Science/Arts off every student.
                if department_given:
                    student.department = department
                status = str(row.get("status") or "").strip().lower()
                # Spreadsheets speak 1/0: map them to words first, so a row
                # marked 0 actually arrives inactive instead of silently
                # falling back to active.
                status = BULK_STATUS_ALIASES.get(status, status)
                if status in Student.Status.values:
                    student.status = status
                gender = str(row.get("gender") or "").strip().lower()
                if gender in Student.Gender.values:
                    student.gender = gender
                # Flat import columns now live in the profile/extra JSON bags.
                profile = clean_student_profile(student.profile or {}, None)
                extra = clean_student_extra(student.extra or {}, None)
                address = str(row.get("address") or "").strip()
                if address:
                    profile["presentAddress"] = address[:1000]
                institute = str(
                    row.get("instituteName", row.get("institute_name", "")) or ""
                ).strip()
                if institute:
                    extra["previousInstitute"]["name"] = institute[:255]
                # Single entry collects these optionally; bulk used to drop them.
                dob_raw = row.get("dateOfBirth", row.get("date_of_birth", ""))
                if str(dob_raw or "").strip():
                    profile["dateOfBirth"] = _clean_date(dob_raw).isoformat()
                blood = str(
                    row.get("bloodGroup", row.get("blood_group", "")) or ""
                ).strip().upper()
                if blood and blood in _STUDENT_BLOOD_GROUPS:
                    profile["bloodGroup"] = blood
                admission_raw = row.get(
                    "admissionDate", row.get("admission_date", "")
                )
                if str(admission_raw or "").strip():
                    student.admission_date = _clean_date(admission_raw)
                guardian_fields = {
                    "name": str(
                        row.get("guardianName", row.get("guardian_name", ""))
                        or ""
                    ).strip(),
                    "phone": str(
                        row.get("guardianPhone", row.get("guardian_phone", ""))
                        or ""
                    ).strip(),
                    "phone2": str(
                        row.get(
                            "guardianPhone2",
                            row.get("guardian_phone2", row.get("guardianphone2", "")),
                        )
                        or ""
                    ).strip(),
                }
                if guardian_fields["name"]:
                    profile["guardian"]["name"] = guardian_fields["name"][:255]
                if guardian_fields["phone"]:
                    profile["guardian"]["phone"] = guardian_fields["phone"][:20]
                    if not profile.get("primaryPhone"):
                        profile["primaryPhone"] = "guardian"
                if guardian_fields["phone2"]:
                    profile["guardian"]["altPhone"] = guardian_fields["phone2"][:20]
                student.profile = profile
                student.extra = extra
                is_new = student.pk is None
                student.save()
                if any(guardian_fields.values()):
                    _slot, primary_phone = resolved_primary_phone(profile)
                    guardian, _ = Guardian.objects.get_or_create(student=student)
                    guardian.name = profile["guardian"].get("name") or ""
                    if primary_phone:
                        guardian.phone = primary_phone
                    guardian.save()
                sync_current_enrollment(student, session=session)
                (created if is_new else updated).append(
                    StudentFrontSerializer(student).data
                )
            except ValueError as exc:
                errors.append({"row": row_number, "message": str(exc)})
            except serializers.ValidationError as exc:
                errors.append({"row": row_number, "message": str(exc.messages[0])})
            except IntegrityError:
                errors.append(
                    {
                        "row": row_number,
                        "message": f"Roll {roll} is already taken in this class and section.",
                    }
                )
        return ok(
            {"created": created, "updated": updated, "errors": errors},
            message=(
                f"{len(created)} student(s) added, {len(updated)} updated"
                + (f", {len(errors)} skipped" if errors else "")
            ),
            status=201 if created else 200,
        )

    @staticmethod
    def _bulk_session(row):
        """The session this import row belongs to, or None for the default.

        A named session pins the enrollment history to that year, so a school
        can backfill last year's intake. A blank or missing key keeps the old
        behaviour (the student's active session, or the current one), so older
        API clients still work.
        """
        public_id = str(row.get("sessionId") or row.get("session_id") or "").strip()
        if not public_id:
            return None
        session = AcademicSession.objects.filter(public_id=public_id).first()
        if session is None:
            raise ValueError("Session not found.")
        return session

    def _bulk_unit_section(self, row):
        unit = Unit.objects.filter(
            public_id=str(row.get("unitId") or "").strip()
        ).first()
        if not unit:
            raise ValueError("Class not found.")
        section = None
        section_id = str(row.get("batchId") or "").strip()
        if section_id:
            section = Section.objects.filter(public_id=section_id).first()
            if section and section.unit_id != unit.id:
                raise ValueError("Section does not belong to this class.")
        return unit, section

    @staticmethod
    def _bulk_department(row, unit):
        """(was a department named?, that Department or None).

        A blank Department cell means "no department"; a row that never mentions
        the column leaves an existing department alone, so re-importing an older
        sheet cannot strip Science/Arts off every student.
        """
        if "departmentId" not in row and "department_id" not in row:
            return False, None
        public_id = str(
            row.get("departmentId") or row.get("department_id") or ""
        ).strip()
        if not public_id:
            return True, None
        department = Department.objects.filter(
            unit=unit, public_id=public_id
        ).first()
        if department is None:
            raise ValueError("Department does not belong to this class.")
        return True, department

    @action(detail=False, methods=["post"])
    def bulk_status(self, request):
        """Set one status across many students in a single save.

        This is the flow a centre needs at the end of a year: when a whole class
        finishes or is dropped, every student on it changes at once, and doing it
        one edit form at a time is not a thing anybody can actually do.
        """
        new_status = str(request.data.get("status") or "").strip()
        if new_status not in Student.Status.values:
            raise serializers.ValidationError(
                {"status": "Choose one of: "
                + ", ".join(Student.Status.values) + "."}
            )
        raw_ids = request.data.get("studentIds")
        unit_id = str(request.data.get("unitId") or "").strip()
        section_id = str(request.data.get("batchId") or "").strip()
        if not raw_ids and not unit_id:
            raise serializers.ValidationError(
                {"studentIds": "Pick students, or name a class to change."}
            )

        targets = self._bulk_status_targets(raw_ids, unit_id, section_id)
        # Counted before the write so the response can say how many actually
        # changed: a request that names 40 students of which 38 are already
        # completed has changed 0, and saying 40 would be a lie about the work.
        changed = [s for s in targets if s.status != new_status]
        for student in changed:
            student.status = new_status
        if changed:
            Student.objects.bulk_update(changed, ["status"])
            sync_enrollment_status_bulk([student.pk for student in changed], new_status)
        return ok(
            {
                "updated": len(changed),
                "unchanged": len(targets) - len(changed),
                "status": new_status,
            },
            message=(
                f"{len(changed)} student(s) marked {dict(Student.Status.choices)[new_status]}"
                + (
                    f", {len(targets) - len(changed)} already were"
                    if len(targets) - len(changed)
                    else ""
                )
            ),
        )

    def _bulk_status_targets(self, raw_ids, unit_id, section_id):
        queryset = self.queryset.all()
        if raw_ids:
            ids = [str(i) for i in raw_ids if str(i).strip()]
            return list(self.queryset.filter(pk__in=student_pks(ids)).distinct())
        queryset = queryset.filter(unit__public_id=unit_id)
        if section_id:
            queryset = queryset.filter(section__public_id=section_id)
        return list(queryset)

    def _calculate_merit_rolls(self, to_unit, targets, to_sections, to_depts, section_map, dept_map, default_section):
        """
        Calculate merit-based roll assignments for students being promoted.

        Uses the most recent PUBLISHED exam result for the target class (to_unit).
        Ranks students by total marks (descending), tie-breaks by subject order.
        Assigns rolls 1, 2, 3... based on merit rank.
        Optionally balances across sections (round-robin).
        """
        from exams.models import Exam, ResultEntry
        from django.db.models import Sum, Q

        # Find the most recent published exam for the target class
        latest_exam = Exam.objects.filter(
            unit=to_unit, status=Exam.Status.PUBLISHED
        ).order_by('-exam_date', '-pk').first()

        if not latest_exam:
            # No published exam - fallback to auto
            return None

        # Get all students currently in target class (existing + promoting)
        # We need their exam totals from the latest exam
        existing_students = Student.objects.filter(unit=to_unit)
        all_student_ids = set(existing_students.values_list('pk', flat=True))
        for stu in targets:
            all_student_ids.add(stu.pk)

        # Fetch exam results for all relevant students
        exam_results = ResultEntry.objects.filter(
            exam=latest_exam,
            student_id__in=all_student_ids
        ).values('student_id').annotate(
            total_marks=Sum('marks_obtained')
        )

        # Build marks map: student_id -> total_marks
        marks_map = {r['student_id']: float(r['total_marks'] or 0) for r in exam_results}

        # Sort targets by merit (marks desc, then name for tie-break)
        # Students with no marks get 0 (bottom of merit list)
        sorted_targets = sorted(
            targets,
            key=lambda s: (-marks_map.get(s.pk, 0), s.name or '')
        )

        # Assign rolls based on merit rank
        # Start from max existing numeric roll + 1
        max_roll = _next_numeric_roll(to_unit)

        merit_rolls = {}
        for i, stu in enumerate(sorted_targets):
            max_roll += 1
            merit_rolls[stu.pk] = max_roll

        return merit_rolls

    @action(detail=False, methods=["post"])
    def bulk_promote(self, request):
        """Promote a cohort of students from one class to the next.

        Validates, assigns new rolls, applies fee structure, records history.
        """
        from academics.models import Department
        from finance.cycle import catalog_for_student
        from finance.models import FeeItem

        # --- 1. Parse & validate input ---
        from_unit = Unit.objects.filter(
            public_id=str(request.data.get("fromUnitId") or "").strip()
        ).first()
        to_unit = Unit.objects.filter(
            public_id=str(request.data.get("toUnitId") or "").strip()
        ).first()
        if not from_unit or not to_unit:
            return error("fromUnitId and toUnitId are required.")
        if from_unit == to_unit:
            return error("From and to class must differ.")

        # Section mapping: from_section_id -> to_section_id (both public_ids)
        section_map = request.data.get("sectionMap") or {}
        # Normalize keys/values to strings
        section_map = {
            str(k).strip(): str(v).strip() for k, v in section_map.items() if str(k).strip() and str(v).strip()
        }
        # Department mapping (optional)
        dept_map = request.data.get("departmentMap") or {}
        dept_map = {
            str(k).strip(): str(v).strip() for k, v in dept_map.items() if str(k).strip() and str(v).strip()
        }
        # Single-student promotions may name the target scope outright. This
        # also covers a student who has no current section/department: there is
        # no source id to key a map entry on.
        target_section_id = str(request.data.get("targetSectionId") or "").strip()
        target_department_id = str(
            request.data.get("targetDepartmentId") or ""
        ).strip()

        # Student filter
        student_ids = request.data.get("studentIds") or []
        if not isinstance(student_ids, list):
            student_ids = []
        student_ids = [str(s).strip() for s in student_ids if str(s).strip()]

        # Roll strategy
        roll_strategy = str(request.data.get("rollStrategy") or "merit").strip()
        if roll_strategy not in ("merit", "manual"):
            return error("rollStrategy must be merit or manual.")

        # Fee handling
        fee_handling = str(request.data.get("feeHandling") or "new_structure").strip()
        if fee_handling not in ("new_structure", "carry_forward", "custom"):
            return error("feeHandling must be new_structure, carry_forward, or custom.")
        custom_total = request.data.get("customTotalAmount")

        # Manual rolls (for manual roll strategy)
        manual_rolls = request.data.get("manualRolls") or {}
        if not isinstance(manual_rolls, dict):
            manual_rolls = {}
        # Normalize keys to strings and values to roll text ("5", "U-1").
        # A blank/cleared or unreadable input must not crash the request.
        normalized_rolls = {}
        for key, value in manual_rolls.items():
            key = str(key).strip()
            if not key:
                continue
            try:
                roll = normalize_roll(value)
            except ValueError:
                continue
            if roll:
                normalized_rolls[key] = roll
        manual_rolls = normalized_rolls
        if fee_handling == "custom":
            try:
                custom_total = float(custom_total) if custom_total is not None else None
            except (TypeError, ValueError):
                return error("customTotalAmount must be a number when feeHandling=custom.")
            if custom_total is None or custom_total < 0:
                return error("customTotalAmount is required and must be >= 0 when feeHandling=custom.")

        promotion_date = str(request.data.get("promotionDate") or "").strip()
        if not promotion_date:
            promotion_date = local_today().isoformat()
        # Validate date format
        try:
            from datetime import date as _date
            promotion_date_obj = _date.fromisoformat(promotion_date)
        except ValueError:
            return error("promotionDate must be YYYY-MM-DD.")

        # The target session is where the new class membership is recorded.
        # A missing key keeps older clients working: use the current session
        # (or the latest one during the is_current transition).
        target_session = None
        target_session_id = str(
            request.data.get("targetSessionId")
            or request.data.get("sessionId")
            or ""
        ).strip()
        if target_session_id:
            target_session = AcademicSession.objects.filter(
                public_id=target_session_id
            ).first()
            if target_session is None:
                return error("Target session not found.")
        else:
            target_session = enrollment_session()

        # Fee overrides (for manual amount adjustment in new_structure mode).
        # A malformed value is a caller error, not a reason to 500 the whole
        # promotion: report which amount could not be read.
        raw_overrides = request.data.get("feeOverrides") or {}
        if not isinstance(raw_overrides, dict):
            raw_overrides = {}
        fee_overrides = {}
        for key, value in raw_overrides.items():
            key = str(key).strip()
            if not key or value is None:
                continue
            try:
                amount = float(value)
            except (TypeError, ValueError):
                return error(f"Fee override for {key} must be a number.")
            if amount < 0:
                return error("Fee overrides cannot be negative.")
            fee_overrides[key] = amount

        # Per-student amounts: {studentId: {fee name: amount}}. The promotion
        # screen edits a single student's line without touching the class
        # default, so these win over both the card and the scope amount.
        raw_student_overrides = request.data.get("studentFeeOverrides") or {}
        if not isinstance(raw_student_overrides, dict):
            raw_student_overrides = {}
        student_fee_overrides = {}
        for student_key, rows in raw_student_overrides.items():
            student_key = str(student_key).strip()
            if not student_key or not isinstance(rows, dict):
                continue
            clean_rows = {}
            for name, value in rows.items():
                name_key = str(name or "").strip().lower()
                if not name_key or value is None:
                    continue
                try:
                    amount = float(value)
                except (TypeError, ValueError):
                    return error(
                        f"Fee override for {name_key} must be a number."
                    )
                if amount < 0:
                    return error("Fee overrides cannot be negative.")
                clean_rows[name_key] = amount
            if clean_rows:
                student_fee_overrides[student_key] = clean_rows

        # Which fee cards the admin actually ticked. An empty list means "none"
        # and must charge 0; a missing key means an older client that sends no
        # selection, so the whole class catalogue is used.
        raw_selected = request.data.get("selectedFeeIds")
        selected_fee_ids = None
        if isinstance(raw_selected, list):
            selected_fee_ids = {
                str(item).strip() for item in raw_selected if str(item).strip()
            }

        # Which target-class subjects the admin ticked. Same contract as the
        # fees: missing = older client, keep every eligible subject; empty =
        # the admin unticked all, attach none.
        raw_subjects = request.data.get("selectedSubjectIds")
        selected_subject_ids = None
        if isinstance(raw_subjects, list):
            selected_subject_ids = {
                str(item).strip() for item in raw_subjects if str(item).strip()
            }

        # --- 2. Build target student queryset ---
        base_qs = Student.objects.filter(unit=from_unit).select_related("section", "department")
        if student_ids:
            targets = list(base_qs.filter(pk__in=student_pks(student_ids)))
        else:
            targets = list(base_qs)
        if not targets:
            return error("No students found to promote.")

        # --- 3. Pre-checks ---
        # Fee validation: if new_structure is using the whole catalogue (an
        # older client that does not send selectedFeeIds), the target class
        # must have at least one active fee. When the caller sends a selection,
        # the selection itself is validated below.
        if (
            fee_handling == "new_structure"
            and selected_fee_ids is None
            and not FeeItem.objects.filter(unit=to_unit, is_active=True).exists()
        ):
            return error(
                f"Class {to_unit.label} has no fee structure defined. Configure fees first."
            )
        # A ticked subject must actually exist in the target class. Validate
        # before any student is moved so a stale picker cannot half-promote.
        if selected_subject_ids is not None and selected_subject_ids:
            if not Subject.objects.filter(
                unit=to_unit,
                public_id__in=selected_subject_ids,
                is_active=True,
                category="subject",
                status=Subject.FeeType.SUBJECT,
            ).exists():
                return error(
                    "None of the selected subjects exist in the target class."
                )
        # Check for students with unpaid dues (optional warning, not blocking)
        # Could add a warning flag if needed.

        # --- 4. Resolve section/department mappings ---
        to_section_list = list(Section.objects.filter(unit=to_unit))
        to_sections = {s.public_id: s for s in to_section_list}
        to_dept_list = list(Department.objects.filter(unit=to_unit))
        to_depts = {d.public_id: d for d in to_dept_list}
        if target_section_id and target_section_id not in to_sections:
            return error("Target section does not belong to the target class.")
        if target_department_id and target_department_id not in to_depts:
            return error("Target department does not belong to the target class.")
        # A section belongs to exactly one class, so matching source and target
        # by public id can never work. "Same section" means the same label
        # (Section A in Class 9 -> Section A in Class 10); if the target class
        # has no such label, its first section is the documented default.
        sections_by_label = {s.label.strip().lower(): s for s in to_section_list}
        depts_by_label = {d.label.strip().lower(): d for d in to_dept_list}
        from_sections = {s.public_id: s for s in from_unit.sections.all()}
        from_depts = {d.public_id: d for d in from_unit.departments.all()}
        default_section = (
            to_sections.get(target_section_id) if target_section_id else None
        )
        if default_section is None and to_section_list:
            default_section = to_section_list[0]
        default_department = (
            to_depts.get(target_department_id) if target_department_id else None
        )

        # Resolve each student's target scope once, so the roll pre-check and
        # the write loop cannot disagree about where a student is going.
        resolved_sections = {}
        resolved_departments = {}
        for stu in targets:
            from_sec_id = stu.section.public_id if stu.section_id else None
            to_sec_id = section_map.get(from_sec_id) if from_sec_id else None
            to_section = to_sections.get(to_sec_id) if to_sec_id else None
            if to_section is None and from_sec_id:
                source_section = from_sections.get(from_sec_id)
                if source_section:
                    to_section = sections_by_label.get(
                        source_section.label.strip().lower()
                    )
            resolved_sections[stu.pk] = to_section or default_section

            from_dept_id = stu.department.public_id if stu.department_id else None
            to_dept_id = dept_map.get(from_dept_id) if from_dept_id else None
            to_department = to_depts.get(to_dept_id) if to_dept_id else None
            if to_department is None and from_dept_id:
                source_dept = from_depts.get(from_dept_id)
                if source_dept:
                    to_department = depts_by_label.get(
                        source_dept.label.strip().lower()
                    )
            resolved_departments[stu.pk] = to_department or default_department

        # --- 5. Roll assignment ---
        # Pre-calculate merit rolls if needed
        merit_rolls = None
        if roll_strategy == "merit":
            merit_rolls = self._calculate_merit_rolls(to_unit, targets, to_sections, to_depts, section_map, dept_map, default_section)
            if merit_rolls is None:
                # No published exam - fallback to auto
                roll_strategy = "auto"

        # Manual strategy: every student needs a roll, and two students may not
        # land on the same roll in the same target section. Checked before any
        # write so a bad row never leaves half the class promoted.
        if roll_strategy == "manual":
            used_rolls = set()
            for stu in targets:
                roll = manual_rolls.get(str(stu.pk))
                if not roll:
                    return error(f"Enter a new Student ID/Roll for {stu.name}.")
                to_section = resolved_sections[stu.pk]
                key = (to_section.pk if to_section else None, roll.lower())
                if key in used_rolls:
                    return error(
                        f"Roll {roll} is used more than once in the target section."
                    )
                used_rolls.add(key)
                if Student.objects.filter(
                    unit=to_unit, section=to_section, roll__iexact=roll
                ).exists():
                    return error(
                        f"Roll {roll} already exists in target class/section "
                        f"for student {stu.name}."
                    )

        # Find max existing numeric roll in to_unit (for auto/continue fallback)
        max_roll = _next_numeric_roll(to_unit)

        # The fee cards the admin ticked are the contract: charge exactly those
        # fee names, at each student's own section/department amount. A legacy
        # caller that sends no selectedFeeIds keeps the whole-catalogue
        # behaviour. A blank fee id can never name a real row, so a selection
        # that resolves to nothing is reported before any student is moved.
        selected_fee_items = []
        selected_fee_names = set()
        name_overrides = {}
        if fee_handling == "new_structure" and selected_fee_ids is not None:
            selected_fee_items = (
                list(
                    FeeItem.objects.filter(
                        unit=to_unit,
                        public_id__in=selected_fee_ids,
                        is_active=True,
                    )
                )
                if selected_fee_ids
                else []
            )
            if selected_fee_ids and not selected_fee_items:
                return error("None of the selected fees exist in the target class.")
            selected_fee_names = {
                item.name.strip().lower() for item in selected_fee_items
            }
            # A card is a fee NAME, not one scope row. When the admin edits the
            # common "Monthly Fee" card, the same amount applies to every
            # student whose section/department overrides that name.
            for item in selected_fee_items:
                override = fee_overrides.get(item.public_id)
                if override is not None:
                    name_overrides[item.name.strip().lower()] = override

        # --- 6. Execute in transaction ---
        from django.db import transaction

        promoted = []
        skipped = []

        with transaction.atomic():
            for stu in targets:
                to_section = resolved_sections[stu.pk]
                to_department = resolved_departments[stu.pk]

                # Assign roll
                if roll_strategy == "merit":
                    to_roll = merit_rolls.get(stu.pk) if merit_rolls else None
                    if to_roll is None:
                        max_roll += 1
                        to_roll = max_roll
                elif roll_strategy == "manual":
                    to_roll = manual_rolls[str(stu.pk)]
                else:  # auto fallback when merit has no published exam
                    max_roll += 1
                    to_roll = max_roll

                # Compute fee. The history below needs the old section/roll,
                # so capture them before the student row is moved.
                from_roll = stu.roll
                from_section = stu.section if stu.section_id else None
                from_department = stu.department if stu.department_id else None

                if fee_handling == "new_structure":
                    # The target scope decides the amount: a section can
                    # override the common "Monthly Fee", and a department can
                    # add Laboratory/Practical fees. Filtering the student's
                    # own catalogue by the ticked names keeps the preview,
                    # the snapshot and the recurring cycle on the same rows.
                    scoped_catalog = catalog_for_student(
                        to_unit, to_department, to_section
                    )
                    if selected_fee_ids is None:
                        fee_items = scoped_catalog
                    elif selected_fee_ids:
                        fee_items = [
                            item
                            for item in scoped_catalog
                            if item.name.strip().lower() in selected_fee_names
                        ]
                    else:
                        fee_items = []
                    total = Decimal("0")
                    fee_rows = []
                    personal_overrides = student_fee_overrides.get(str(stu.pk), {})
                    for item in fee_items:
                        name_key = item.name.strip().lower()
                        amount = personal_overrides.get(name_key)
                        if amount is None:
                            amount = fee_overrides.get(item.public_id)
                        if amount is None:
                            amount = name_overrides.get(name_key)
                        value = Decimal(str(amount if amount is not None else (item.amount or 0)))
                        if value < 0:
                            value = Decimal("0")
                        total += value
                        if value > 0:
                            fee_rows.append(
                                StudentFee(
                                    student=stu,
                                    fee_type=item.name,
                                    fee_name=item.name,
                                    fee_item=item,
                                    amount=value,
                                    due_for=None,
                                    source=StudentFee.Source.ADMISSION,
                                )
                            )
                    paid = Decimal("0")
                    due = total
                    # Replace only the class-fee snapshot. ExtraFee rows are
                    # ad-hoc charges for this student and survive promotion.
                    StudentFee.objects.filter(
                        student=stu, extra_fee__isnull=True
                    ).delete()
                    StudentFee.objects.bulk_create(fee_rows)
                elif fee_handling == "carry_forward":
                    total = Decimal(str(stu.total_amount or 0))
                    paid = Decimal(str(stu.paid_amount or 0))
                    due = Decimal(str(stu.due_amount or 0))
                else:  # custom
                    total = Decimal(str(custom_total))
                    paid = Decimal("0")
                    due = total

                # Update student
                stu.unit = to_unit
                stu.section = to_section
                stu.department = to_department
                stu.roll = to_roll
                stu.total_amount = total
                stu.paid_amount = paid
                stu.due_amount = due
                # Subject M2M will be rebuilt from new class subjects below
                stu.save(update_fields=["unit", "section", "department", "roll", "total_amount", "paid_amount", "due_amount"])

                # Reassign subjects: new class's common + dept subjects. The
                # subject picker only ever offers active, real subjects, so the
                # promotion must not attach inactive rows or fee pseudo-items.
                # An explicit selection narrows this to the ticked target-class
                # subjects; each student still gets only the common rows and
                # their own department's rows.
                new_subjects = Subject.objects.filter(
                    unit=to_unit,
                    is_active=True,
                    category="subject",
                    status=Subject.FeeType.SUBJECT,
                )
                if to_department:
                    new_subjects = new_subjects.filter(
                        Q(department__isnull=True) | Q(department=to_department)
                    )
                else:
                    new_subjects = new_subjects.filter(department__isnull=True)
                if selected_subject_ids is not None:
                    new_subjects = new_subjects.filter(
                        public_id__in=selected_subject_ids
                    )

                StudentSubject.objects.filter(student=stu).delete()
                StudentSubject.objects.bulk_create(
                    [StudentSubject(student=stu, subject=sub, amount=0) for sub in new_subjects],
                    ignore_conflicts=True,
                )

                # Close the source session's membership and open the target
                # one. The student row above already carries the new class.
                record_promotion_enrollment(stu, target_session, promotion_date_obj)

                # Record promotion history
                StudentPromotion.objects.create(
                    student=stu,
                    from_unit=from_unit,
                    to_unit=to_unit,
                    from_section=from_section,
                    to_section=to_section,
                    from_department=from_department,
                    to_department=to_department,
                    from_roll=from_roll,
                    to_roll=to_roll,
                    promotion_date=promotion_date,
                    fee_handling=fee_handling,
                    custom_total_amount=custom_total if fee_handling == "custom" else None,
                    promoted_by=request.user if hasattr(request, "user") and request.user.is_authenticated else None,
                )

                promoted.append({
                    "studentId": str(stu.pk),
                    "name": stu.name,
                    "fromRoll": from_roll,
                    "toRoll": to_roll,
                    "toSection": to_section.label if to_section else None,
                    "toDepartment": to_department.label if to_department else None,
                })

        return ok(
            {
                "promoted": promoted,
                "count": len(promoted),
                "fromClass": from_unit.label,
                "toClass": to_unit.label,
            },
            message=f"{len(promoted)} student(s) promoted from {from_unit.label} to {to_unit.label}",
        )
