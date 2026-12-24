"""Public, unauthenticated application endpoints.

Two views only:

* ``GET /public/apply/options`` — the small stand-alone form bootstrap:
  which classes are open.
* ``POST /public/admission-applications`` — submit an application
  (multipart, optionally with a photo) with the contact form's spam
  defences: throttle, honeypot, time trap, DB-first.

Independent of the website module on purpose: a school without the themed
site still shares ``/apply`` (Facebook / online), so these gate solely on
the ``online_apply`` module key — a disabled module 404s like a suspended
site does.
"""

import copy
import json
import re
from datetime import date, timedelta

from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from academics.models import Unit
from core.api import ok
from core.frontend_views import module_enabled
from core.photos import delete_photo, save_document, save_photo
from core.schooltime import local_today
from students.frontend_views import (
    clean_student_extra,
    clean_student_profile,
    resolved_primary_phone,
)
from website.public_views import ForgivingJWTAuthentication

from .models import AdmissionApplication


def _unavailable():
    return Response(
        {
            "success": False,
            "message": "Online application is not available.",
            "errors": {},
        },
        status=404,
    )


def _client_ip(request):
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return xff.split(",")[0].strip() if xff else request.META.get("REMOTE_ADDR")


def _clean(value, limit):
    return str(value or "").strip()[:limit]


def _valid_phone(raw):
    """Bangladesh mobile shape: 01XXXXXXXXX, optionally +88/88 prefixed."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("88"):
        digits = digits[2:]
    if digits and not digits.startswith("0"):
        digits = "0" + digits
    return digits if re.fullmatch(r"01[3-9]\d{8}", digits) else ""


def _parse_date(value):
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _bad_request(errors):
    return Response(
        {
            "success": False,
            "message": "Please correct the highlighted fields.",
            "errors": errors,
        },
        status=400,
    )


def _nested_object(raw):
    """Parse a multipart JSON string or accept a dict; None when malformed."""
    if raw in (None, ""):
        return {}
    if isinstance(raw, dict):
        return copy.deepcopy(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _sub_dict(container, key):
    value = container.get(key)
    return dict(value) if isinstance(value, dict) else {}


def _dict_list(raw, limit=20):
    """Only dict rows from an untrusted list, capped to keep uploads bounded."""
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw[:limit] if isinstance(item, dict)]


def _first_present(payload, *keys):
    """First non-empty alias value (blank flat aliases never wipe JSON)."""
    for key in keys:
        if key in payload:
            value = payload.get(key)
            if value not in (None, ""):
                return value
    return None


def _first_validation_message(exc):
    detail = getattr(exc, "detail", None)
    if isinstance(detail, dict) and detail:
        first = next(iter(detail.values()))
        return str(first[0] if isinstance(first, list) else first)
    if isinstance(detail, list) and detail:
        return str(detail[0])
    return str(detail or "Invalid application data.")


def _next_application_no():
    """APP-<year>-<4-digit series>. The unique constraint plus the exists()
    retry loop keeps a two-browsers-at-once tie from colliding."""
    year = local_today().year
    prefix = f"APP-{year}-"
    last = (
        AdmissionApplication.objects.filter(application_no__startswith=prefix)
        .order_by("-application_no")
        .values_list("application_no", flat=True)
        .first()
    )
    seq = int(last.rsplit("-", 1)[1]) + 1 if last else 1
    while AdmissionApplication.objects.filter(
        application_no=f"{prefix}{seq:04d}"
    ).exists():
        seq += 1
    return f"{prefix}{seq:04d}"


class ApplyOptionsView(APIView):
    """``GET /public/apply/options`` — form bootstrap: classes + school name.

    The name is best-effort branding for the standalone /apply page: the
    website site_title wins when the site has one, else the school profile
    name from SystemConfig — so the page works with the website module off.
    """

    permission_classes = [AllowAny]
    authentication_classes = [ForgivingJWTAuthentication]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "public_site"  # same generous scope as the site payload

    def get(self, request):
        if not module_enabled("online_apply"):
            return _unavailable()
        from django.db.models import Prefetch

        from academics.models import Department, Section
        from core.models import SystemConfig
        from website.models import WebsiteConfig

        config = WebsiteConfig.objects.filter(pk=1).first()
        system = SystemConfig.objects.filter(pk=1).first()
        school_name = (
            (config.site_title if config and config.site_title else "")
            or (system.platform_name if system else "")
        )
        # Order inside the Prefetch queryset: calling .order_by() on the
        # prefetched manager bypasses the prefetch cache and re-queries per
        # unit (16 units x 2 relations on the form bootstrap).
        units = Unit.objects.prefetch_related(
            Prefetch("departments", queryset=Department.objects.order_by("label")),
            Prefetch("sections", queryset=Section.objects.order_by("label")),
        ).order_by("sort_order", "id")
        classes = [
            {
                "id": unit.public_id,
                "label": unit.label,
                "hasDepartments": unit.has_departments,
                "departments": [
                    {"id": d.public_id, "label": d.label}
                    for d in unit.departments.all()
                ],
                "sections": [
                    {"id": s.public_id, "label": s.label}
                    for s in unit.sections.all()
                ],
            }
            for unit in units
        ]
        return ok(
            {"classes": classes, "schoolName": school_name},
            message="Apply options retrieved",
        )


class AdmissionApplicationPublicView(APIView):
    """``POST /public/admission-applications`` — the public form submit."""

    permission_classes = [AllowAny]
    authentication_classes = [ForgivingJWTAuthentication]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "apply"

    def post(self, request):
        if not module_enabled("online_apply"):
            return _unavailable()
        payload = request.data or {}

        # Honeypot (a filled "website" field) and time trap: respond 200 and
        # drop — a bot that receives an error learns what tripped it (same
        # defences as /public/contact, slightly á la carte on the timer).
        if str(payload.get("website") or "").strip():
            return ok(None, message="Application received")
        try:
            elapsed = int(payload.get("elapsedMs") or 0)
        except (TypeError, ValueError):
            elapsed = 0
        if elapsed and elapsed < 2000:
            return ok(None, message="Application received")

        name = _clean(payload.get("name"), 255)
        gender = str(payload.get("gender") or "").strip().lower()

        profile_in = _nested_object(payload.get("profile"))
        if profile_in is None:
            return _bad_request({"profile": "Invalid profile payload."})
        extra_in = _nested_object(payload.get("extra"))
        if extra_in is None:
            return _bad_request({"extra": "Invalid extra payload."})

        profile = {
            "dateOfBirth": profile_in.get("dateOfBirth") or "",
            "bloodGroup": profile_in.get("bloodGroup") or "",
            "nationality": profile_in.get("nationality") or "",
            "presentAddress": profile_in.get("presentAddress") or "",
            "permanentAddress": profile_in.get("permanentAddress") or "",
            "father": _sub_dict(profile_in, "father"),
            "mother": _sub_dict(profile_in, "mother"),
            "guardian": _sub_dict(profile_in, "guardian"),
            "primaryPhone": profile_in.get("primaryPhone") or "",
        }
        # Legacy flat aliases (older clients / simple clients) fill or
        # override the matching nested slot; blank aliases never wipe JSON.
        legacy_map = (
            (("dateOfBirth", "date_of_birth"), "dateOfBirth", None),
            (("bloodGroup", "blood_group"), "bloodGroup", None),
            (("nationality",), "nationality", None),
            (("address", "presentAddress", "present_address"), "presentAddress", None),
            (("permanentAddress", "permanent_address"), "permanentAddress", None),
            (("primaryPhone", "primary_phone"), "primaryPhone", None),
            (("guardianName", "guardian_name"), "guardian", "name"),
            (("guardianPhone", "guardian_phone"), "guardian", "phone"),
            (("guardianPhone2", "guardian_phone2"), "guardian", "altPhone"),
        )
        for keys, target, sub in legacy_map:
            value = _first_present(payload, *keys)
            if value is None:
                continue
            if sub is None:
                profile[target] = str(value).strip()
            else:
                profile[target][sub] = str(value).strip()

        extra = {
            "schemaVersion": 1,
            "previousInstitute": _sub_dict(extra_in, "previousInstitute"),
            "academicRecords": _dict_list(extra_in.get("academicRecords")),
            "documents": _dict_list(extra_in.get("documents")),
        }
        institute_name_in = _first_present(payload, "instituteName", "institute_name")
        if institute_name_in is not None:
            extra["previousInstitute"]["name"] = str(institute_name_in).strip()
        institute_addr_in = _first_present(
            payload, "instituteAddress", "institute_address"
        )
        if institute_addr_in is not None:
            extra["previousInstitute"]["address"] = str(institute_addr_in).strip()

        # Coerce nested text so a stray JSON value can never crash validation.
        for slot in ("father", "mother"):
            section = profile[slot]
            for key in ("name", "occupation"):
                section[key] = str(section.get(key) or "").strip()
            section["phone"] = str(section.get("phone") or "").strip()
        guardian_in = profile["guardian"]
        for key in ("name", "relationship", "phone", "altPhone"):
            guardian_in[key] = str(guardian_in.get(key) or "").strip()

        errors = {}
        if len(name) < 2:
            errors["name"] = "Student name is required."
        if gender not in AdmissionApplication.Gender.values:
            errors["gender"] = "Please select a gender."

        birth = _parse_date(profile.get("dateOfBirth"))
        profile["dateOfBirth"] = birth.isoformat() if birth else ""
        if birth is None:
            errors["dateOfBirth"] = "A valid date of birth is required."
        elif birth > local_today():
            errors["dateOfBirth"] = "Date of birth cannot be in the future."
        class_id = _clean(payload.get("classId") or payload.get("class_id"), 64)
        unit = Unit.objects.filter(public_id=class_id).first()
        if unit is None:
            errors["classId"] = "Please choose the class you are applying for."

        # Normalize / validate the phone numbers in each profile slot.
        for slot, field_key in (
            ("father", "fatherPhone"),
            ("mother", "motherPhone"),
            ("guardian", "guardianPhone"),
        ):
            raw_phone = profile[slot]["phone"]
            if not raw_phone:
                profile[slot]["phone"] = ""
                continue
            valid_phone = _valid_phone(raw_phone)
            if valid_phone:
                profile[slot]["phone"] = valid_phone
            else:
                profile[slot]["phone"] = ""
                errors[field_key] = (
                    "A valid guardian phone number is required."
                    if slot == "guardian"
                    else "Enter a valid mobile number (01XXXXXXXXX)."
                )
        alt_raw = guardian_in["altPhone"]
        if alt_raw:
            alt_phone = _valid_phone(alt_raw)
            if alt_phone:
                guardian_in["altPhone"] = alt_phone
            else:
                guardian_in["altPhone"] = ""
                errors["guardianPhone2"] = "Enter a valid mobile number (01XXXXXXXXX)."
        else:
            guardian_in["altPhone"] = ""

        if len(guardian_in["name"]) < 2:
            errors["guardianName"] = "Guardian name is required."
        if not guardian_in["phone"] and "guardianPhone" not in errors:
            errors["guardianPhone"] = "A valid guardian phone number is required."

        blood = str(profile.get("bloodGroup") or "").strip().upper()
        if blood and blood not in AdmissionApplication.BLOOD_GROUPS:
            errors["bloodGroup"] = "Select a valid blood group."
        profile["bloodGroup"] = blood if blood in AdmissionApplication.BLOOD_GROUPS else ""

        present = _clean(profile.get("presentAddress"), 2000)
        profile["presentAddress"] = present
        if len(present) < 4:
            errors["address"] = "Please provide the full address."
        profile["permanentAddress"] = _clean(profile.get("permanentAddress"), 2000)

        # Primary phone tick: an explicit slot wins, otherwise fall back to
        # guardian → father → mother (same order as students).
        primary = str(profile.get("primaryPhone") or "").strip().lower()
        slot_phones = {
            slot: profile[slot]["phone"] for slot in ("father", "mother", "guardian")
        }
        if primary and primary not in slot_phones:
            errors["primaryPhone"] = "Primary phone must be father, mother or guardian."
            primary = ""
        elif primary and not slot_phones[primary]:
            errors["primaryPhone"] = "Tick a phone number that has been entered."
            primary = ""
        if not primary:
            primary = next(
                (slot for slot in ("guardian", "father", "mother") if slot_phones[slot]),
                "",
            )
        profile["primaryPhone"] = primary

        if errors:
            return _bad_request(errors)

        # Attach applicant files to the extra rows. Client-supplied media
        # paths are dropped first so an application can only reference files
        # uploaded in this very request.
        uploaded_paths = []
        for index, row in enumerate(extra["academicRecords"]):
            row.pop("document", None)
            row.pop("url", None)
            upload = request.FILES.get(f"recordFile_{index}")
            if not upload:
                continue
            try:
                rel = save_document(
                    upload, "applications", f"{name}-academic-{index + 1}"
                )
            except ValueError as exc:
                errors[f"recordFile_{index}"] = str(exc)
            else:
                row["document"] = rel
                uploaded_paths.append(rel)
        for index, row in enumerate(extra["documents"]):
            row.pop("path", None)
            row.pop("url", None)
            upload = request.FILES.get(f"documentFile_{index}")
            if not upload:
                continue
            try:
                rel = save_document(
                    upload, "applications", f"{name}-document-{index + 1}"
                )
            except ValueError as exc:
                errors[f"documentFile_{index}"] = str(exc)
            else:
                row["path"] = rel
                uploaded_paths.append(rel)

        def _cleanup_uploads():
            for rel_path in uploaded_paths:
                delete_photo(rel_path)

        if errors:
            _cleanup_uploads()
            return _bad_request(errors)

        try:
            profile = clean_student_profile(profile, None)
        except ValidationError as exc:
            _cleanup_uploads()
            return _bad_request({"profile": _first_validation_message(exc)})
        try:
            extra = clean_student_extra(extra, None)
        except ValidationError as exc:
            _cleanup_uploads()
            return _bad_request({"extra": _first_validation_message(exc)})
        resolved_slot, primary_phone = resolved_primary_phone(profile)
        profile["primaryPhone"] = resolved_slot if primary_phone else ""

        note = _clean(payload.get("note"), 1000)

        photo_rel = ""
        upload = request.FILES.get("photo")
        if upload:
            try:
                photo_rel = save_photo(upload, "applications", name)
            except ValueError as exc:
                _cleanup_uploads()
                return Response(
                    {"success": False, "message": str(exc), "errors": {"photo": str(exc)}},
                    status=400,
                )

        # Duplicate guard: same name + same primary phone within a week is
        # almost surely the same child re-submitted (a sibling shares the
        # phone too, hence name match as well). Keep the row — flag it.
        is_duplicate = AdmissionApplication.objects.filter(
            guardian_phone=primary_phone,
            name__iexact=name,
            created_at__gte=timezone.now() - timedelta(days=7),
        ).exists()

        from academics.models import Department, Section

        dept_id = str(payload.get("departmentId") or payload.get("department_id") or "").strip()
        department = None
        if dept_id and unit:
            department = Department.objects.filter(public_id=dept_id, unit=unit).first()

        sec_id = str(payload.get("sectionId") or payload.get("section_id") or "").strip()
        section = None
        if sec_id and unit:
            section = Section.objects.filter(public_id=sec_id, unit=unit).first()

        guardian = profile["guardian"]
        row = AdmissionApplication.objects.create(
            application_no=_next_application_no(),
            name=name,
            gender=gender,
            date_of_birth=birth,
            blood_group=profile["bloodGroup"],
            photo=photo_rel,
            address=profile["presentAddress"],
            institute_name=extra["previousInstitute"]["name"],
            note=note,
            profile=profile,
            extra=extra,
            guardian_name=guardian["name"],
            guardian_phone=primary_phone,
            guardian_phone2=guardian["altPhone"],
            unit=unit,
            department=department,
            section=section,
            is_duplicate=is_duplicate,
            ip=_client_ip(request) or None,
            user_agent=request.META.get("HTTP_USER_AGENT", "")[:255],
        )
        return ok(
            {
                "id": row.pk,
                "applicationNo": row.application_no,
                "status": row.status,
            },
            message="Application received",
            status=201,
        )


class AdmissionApplicationStatusCheckView(APIView):
    """``POST /public/admission-applications/status-check``.

    Applicants save the application number; the office's phone stays free.
    Two matching details — number + guardian phone — keep strangers from
    reading each other's status. The response shares the status and the
    page copy, never the review notes (those can carry internal remarks).
    """

    permission_classes = [AllowAny]
    authentication_classes = [ForgivingJWTAuthentication]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "public_site"  # status checks should not share submit's 3/h cap

    def post(self, request):
        if not module_enabled("online_apply"):
            return _unavailable()
        payload = request.data or {}
        application_no = _clean(payload.get("applicationNo"), 20)
        phone = _valid_phone(payload.get("phone"))
        if not application_no or not phone:
            return Response(
                {
                    "success": False,
                    "message": "Enter the application number and the guardian phone.",
                    "errors": {},
                },
                status=400,
            )
        row = (
            AdmissionApplication.objects.filter(
                application_no__iexact=application_no,
                guardian_phone=phone,
            )
            .select_related("unit", "department", "section")
            .first()
        )
        if row is None:
            return Response(
                {
                    "success": False,
                    "message": "No application matches that number and phone. "
                    "Check both and try again.",
                    "errors": {},
                },
                status=404,
            )
        return ok(
            {
                "applicationNo": row.application_no,
                "name": row.name,
                "classLabel": row.unit.label if row.unit else "",
                "departmentLabel": row.department.label if row.department else "",
                "sectionLabel": row.section.label if row.section else "",
                "status": row.status,
                "createdAt": row.created_at.isoformat(timespec="seconds"),
            },
            message="Application status",
        )
