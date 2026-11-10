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

import re
from datetime import date, timedelta

from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from academics.models import Unit
from core.api import ok
from core.frontend_views import module_enabled
from core.photos import save_photo
from core.schooltime import local_today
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
        from core.models import SystemConfig
        from website.models import WebsiteConfig

        config = WebsiteConfig.objects.filter(pk=1).first()
        system = SystemConfig.objects.filter(pk=1).first()
        school_name = (
            (config.site_title if config and config.site_title else "")
            or (system.platform_name if system else "")
        )
        classes = [
            {
                "id": unit.public_id,
                "label": unit.label,
                "hasDepartments": unit.has_departments,
                "departments": [
                    {"id": d.public_id, "label": d.label}
                    for d in unit.departments.all().order_by("label")
                ],
                "sections": [
                    {"id": s.public_id, "label": s.label}
                    for s in unit.sections.all().order_by("label")
                ],
            }
            for unit in Unit.objects.prefetch_related("departments", "sections").order_by("sort_order", "id")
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
        guardian_name = _clean(
            payload.get("guardianName") or payload.get("guardian_name"), 255
        )
        guardian_phone = _valid_phone(
            payload.get("guardianPhone") or payload.get("guardian_phone")
        )
        address = _clean(payload.get("address"), 2000)

        errors = {}
        if len(name) < 2:
            errors["name"] = "Student name is required."
        if gender not in AdmissionApplication.Gender.values:
            errors["gender"] = "Please select a gender."
        birth = _parse_date(
            payload.get("dateOfBirth") or payload.get("date_of_birth")
        )
        if birth is None:
            errors["dateOfBirth"] = "A valid date of birth is required."
        elif birth > local_today():
            errors["dateOfBirth"] = "Date of birth cannot be in the future."
        class_id = _clean(payload.get("classId") or payload.get("class_id"), 64)
        unit = Unit.objects.filter(public_id=class_id).first()
        if unit is None:
            errors["classId"] = "Please choose the class you are applying for."
        if len(guardian_name) < 2:
            errors["guardianName"] = "Guardian name is required."
        if not guardian_phone:
            errors["guardianPhone"] = "A valid guardian phone number is required."
        if len(address) < 4:
            errors["address"] = "Please provide the full address."
        if errors:
            return Response(
                {
                    "success": False,
                    "message": "Please correct the highlighted fields.",
                    "errors": errors,
                },
                status=400,
            )

        # Optional fields only the listed shapes are accepted.
        blood = str(
            payload.get("bloodGroup") or payload.get("blood_group") or ""
        ).strip()
        if blood not in AdmissionApplication.BLOOD_GROUPS:
            blood = ""
        guardian_phone2 = _valid_phone(
            payload.get("guardianPhone2") or payload.get("guardian_phone2")
        )
        institute_name = _clean(
            payload.get("instituteName") or payload.get("institute_name"), 255
        )
        note = _clean(payload.get("note"), 1000)

        photo_rel = ""
        upload = request.FILES.get("photo")
        if upload:
            try:
                photo_rel = save_photo(upload, "applications", name)
            except ValueError as exc:
                return Response(
                    {"success": False, "message": str(exc), "errors": {"photo": str(exc)}},
                    status=400,
                )

        # Duplicate guard: same name + same guardian phone within a week is
        # almost surely the same child re-submitted (a sibling shares the
        # phone too, hence name match as well). Keep the row — flag it.
        is_duplicate = AdmissionApplication.objects.filter(
            guardian_phone=guardian_phone,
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

        row = AdmissionApplication.objects.create(
            application_no=_next_application_no(),
            name=name,
            gender=gender,
            date_of_birth=birth,
            blood_group=blood,
            photo=photo_rel,
            address=address,
            institute_name=institute_name,
            note=note,
            guardian_name=guardian_name,
            guardian_phone=guardian_phone,
            guardian_phone2=guardian_phone2,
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
