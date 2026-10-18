"""Frontend-facing platform/parent/reports API (bare routes, envelope-wrapped)."""

import re
from datetime import date
from decimal import Decimal

from django.db.models import Sum
from rest_framework import status as http_status
from rest_framework.response import Response
from rest_framework.views import APIView

from academics.models import Section, Unit, Subject
from accounts.permissions import (
    IsSuperAdmin,
    IsSuperAdminOrAdminWriteOrReadOnly,
    IsSuperAdminOrReadOnly,
)
from core.api import EnvelopeMixin, as_datetime_iso, ok

from .models import FilterOption, Module, PaymentMethod, Subscription, SystemConfig

MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def module_dependencies():
    return {
        "payroll": ("students",),
    }


def resolve_enabled_modules(enabled):
    deps = module_dependencies()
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


def active_subscription():
    return Subscription.objects.filter(status=Subscription.Status.ACTIVE).first()


def all_module_keys():
    return list(Module.objects.values_list("key", flat=True))


def module_enabled(key):
    keys = all_module_keys()
    if not keys:
        # Fresh install with no catalog yet: nothing to gate. The seed command
        # fills the catalog; until then every module reads as enabled so the
        # first admin can get in and seed.
        return True
    sub = active_subscription()
    raw = (sub.enabled_modules if sub else keys) or keys
    return key in resolve_enabled_modules(raw)


def module_status_value(module):
    return "available" if module.status == Module.Status.ACTIVE else "deprecated"


def serialize_module(module):
    return {
        "key": module.key,
        "name": module.name,
        "description": module.description,
        "category": module.category,
        "basePrice": float(module.base_price),
        "discountPercent": float(module.discount_percent),
        "isMandatory": module.is_mandatory,
        "status": module_status_value(module),
        "dependencies": module.dependencies or [],
        "updatedAt": as_datetime_iso(module.updated_at),
    }


class SuperAdminDashboardView(EnvelopeMixin, APIView):
    """Platform-wide counts: every student, teacher and employee on the install.

    Gated because these are not this institute's numbers but the whole platform's,
    and one coach counting another's roll is a small thing to hand out by
    accident. The frontend keeps this on the super-admin screen; the class is what
    makes that true at the API.
    """

    permission_classes = [IsSuperAdmin]

    def get(self, request):
        from staff.models import Employee, Teacher
        from students.models import Student

        students = Student.objects.count()
        teachers = Teacher.objects.count()
        staff = Employee.objects.filter(type="staff").count()

        enabled = resolve_enabled_modules(active_subscription().enabled_modules if active_subscription() else all_module_keys())
        module_status = [
            {"key": m.key, "name": m.name, "enabled": m.key in enabled}
            for m in Module.objects.order_by("pk")
        ]
        health = [
            {"key": "core-service", "label": "Core Service", "status": "ok", "detail": "All mock endpoints operational"},
            {"key": "sms-gateway", "label": "SMS Gateway", "status": "ok", "detail": "SMS balance available"},
            {"key": "payment-gateway", "label": "Payment Gateway", "status": "ok", "detail": "Mock payment processing online"},
            {"key": "storage", "label": "Storage", "status": "ok", "detail": "96% storage available across volumes"},
        ]
        return ok(
            {"totals": {"students": students, "teachers": teachers, "staff": staff}, "moduleStatus": module_status, "health": health},
            message="Platform dashboard retrieved",
        )


class ModulesView(EnvelopeMixin, APIView):
    """Platform module catalog (pricing). Reads are open; writes are super-admin only."""

    permission_classes = [IsSuperAdminOrReadOnly]

    def get(self, request):
        data = [serialize_module(m) for m in Module.objects.order_by("pk")]
        return ok(data, message="Modules retrieved")

    def put(self, request, key=None):
        module = Module.objects.filter(key=key).first()
        if not module:
            return ok(None, message="Module not found")
        payload = request.data
        base_price = payload.get("basePrice")
        discount = payload.get("discountPercent")
        if isinstance(base_price, (int, float)) and base_price >= 0:
            module.base_price = base_price
        if isinstance(discount, (int, float)) and 0 <= discount <= 100:
            module.discount_percent = discount
        module.save()
        return ok(serialize_module(module), message="Module updated")


# Fields the institute admin may edit from its own Settings page: the
# school's own profile only. Everything else (institute type, SMS mode,
# seat limits, maintenance, filter control, ...) is platform business and
# stays super-admin only. Modules are not even listed here — they change
# only via PUT /coaching/modules.
ADMIN_WRITABLE_CONFIG_FIELDS = {
    "schoolName",
    "address",
    "phone",
    "schoolStartTime",
    "schoolEndTime",
    "lateTime",
    "weeklyHolidays",
    "holidays",
}

TIME_HH_MM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class SystemConfigView(EnvelopeMixin, APIView):
    """Institute configuration (school profile).

    Read is open to any signed-in user (screens display the school name).
    Writes are split: the institute admin may edit its own profile fields
    (name, address, phone, daily timings) from the admin Settings page, while
    platform fields stay super-admin only. The admin Settings page has no
    module controls — those live on the super-admin Modules page.
    """

    permission_classes = [IsSuperAdminOrAdminWriteOrReadOnly]

    def _config(self):
        config, created = SystemConfig.objects.get_or_create(
            pk=1, defaults={"platform_name": "School Management"}
        )
        return config

    def _data(self, config):
        sub = active_subscription()
        enabled = resolve_enabled_modules(sub.enabled_modules if sub else all_module_keys())
        return {
            "platformName": config.platform_name,
            "schoolName": config.platform_name,
            "address": config.school_address,
            "phone": config.school_phone,
            "schoolStartTime": config.school_start_time,
            "schoolEndTime": config.school_end_time,
            "lateTime": getattr(config, "late_time", ""),
            "cardCooldownMinutes": getattr(config, "card_cooldown_minutes", 1),
            "weeklyHolidays": list(getattr(config, "weekly_holidays", None) or []),
            "holidays": list(getattr(config, "holiday_dates", None) or []),
            "supportEmail": config.support_email,
            "defaultSeatLimit": config.default_seat_limit,
            "inviteOnly": config.invite_only,
            "maintenanceMode": config.maintenance_mode,
            "resultSmsMode": config.result_sms_mode,
            "resultSmsTemplateId": config.result_sms_template_id,
            "entrySmsEnabled": bool(getattr(config, "entry_sms_enabled", False)),
            "exitSmsEnabled": bool(getattr(config, "exit_sms_enabled", False)),
            "adminFiltersEnabled": config.admin_filters_enabled,
            "examEntryMode": getattr(config, "exam_entry_mode", "admin"),
            "examCombinedSitting": bool(getattr(config, "exam_combined_sitting", False)),
            "enabledModules": enabled,
            "updatedAt": as_datetime_iso(config.updated_at),
        }

    def get(self, request):
        return ok(self._data(self._config()), message="System configuration retrieved")

    def patch(self, request):
        return self.put(request)

    def put(self, request):
        from accounts.models import User as AccountUser

        config = self._config()
        payload = request.data
        user = getattr(request, "user", None)
        is_super = bool(
            getattr(user, "is_superuser", False)
            or getattr(user, "role", None) == AccountUser.Role.SUPERADMIN
        )
        if not is_super:
            # Institute admin: refuse platform fields outright instead of
            # silently dropping them, so the client learns the boundary.
            extra = set(payload.keys()) - ADMIN_WRITABLE_CONFIG_FIELDS
            if extra:
                return Response(
                    {
                        "success": False,
                        "message": "Only a super admin can change this.",
                        "errors": {},
                    },
                    status=http_status.HTTP_403_FORBIDDEN,
                )
        if "platformName" in payload:
            config.platform_name = payload["platformName"]
        if "schoolName" in payload:
            config.platform_name = payload["schoolName"]
        if "address" in payload:
            config.school_address = str(payload["address"] or "")
        if "phone" in payload:
            config.school_phone = str(payload["phone"] or "")
        # Daily timings ("HH:MM", blank clears). Anything else is refused so
        # a bad value can never leave every routine/notice reading garbage.
        for key, attr in (("schoolStartTime", "school_start_time"), ("schoolEndTime", "school_end_time"), ("lateTime", "late_time")):
            if key in payload:
                value = str(payload[key] or "").strip()
                if value and not TIME_HH_MM.match(value):
                    return Response(
                        {
                            "success": False,
                            "message": f"{key} must be HH:MM (24-hour).",
                            "errors": {},
                        },
                        status=http_status.HTTP_400_BAD_REQUEST,
                    )
                setattr(config, attr, value)
        # Weekly holidays (weekday codes) + fixed holiday dates. Cleaned
        # here so attendance can trust them blindly later.
        if "weeklyHolidays" in payload:
            from attendance.holidays import WEEKDAY_CODES

            days = payload["weeklyHolidays"] or []
            if not isinstance(days, list):
                return Response(
                    {"success": False, "message": "weeklyHolidays must be a list.", "errors": {}},
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            clean = []
            for d in days:
                code = str(d).strip().title()[:3]
                if code not in WEEKDAY_CODES:
                    return Response(
                        {"success": False, "message": f"Bad weekday '{d}'.", "errors": {}},
                        status=http_status.HTTP_400_BAD_REQUEST,
                    )
                if code not in clean:
                    clean.append(code)
            config.weekly_holidays = clean
        if "holidays" in payload:
            import datetime as _dt

            spans = payload["holidays"] or []
            if not isinstance(spans, list):
                return Response(
                    {"success": False, "message": "holidays must be a list.", "errors": {}},
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            clean_spans = []
            for entry in spans:
                if not isinstance(entry, dict):
                    continue
                try:
                    start = _dt.date.fromisoformat(str(entry.get("from") or "")[:10])
                except ValueError:
                    return Response(
                        {"success": False, "message": "Each holiday needs a from date.", "errors": {}},
                        status=http_status.HTTP_400_BAD_REQUEST,
                    )
                raw_to = str(entry.get("to") or "").strip()
                if raw_to:
                    try:
                        end = _dt.date.fromisoformat(raw_to[:10])
                    except ValueError:
                        return Response(
                            {"success": False, "message": "Bad holiday to date.", "errors": {}},
                            status=http_status.HTTP_400_BAD_REQUEST,
                        )
                else:
                    end = start
                if end < start:
                    start, end = end, start
                clean_spans.append(
                    {
                        "from": start.isoformat(),
                        "to": end.isoformat() if end != start else "",
                        "label": str(entry.get("label") or "").strip(),
                    }
                )
            config.holiday_dates = clean_spans
        if "supportEmail" in payload:
            config.support_email = payload["supportEmail"]
        if "defaultSeatLimit" in payload:
            try:
                config.default_seat_limit = int(payload["defaultSeatLimit"])
            except (TypeError, ValueError):
                pass
        if "inviteOnly" in payload:
            config.invite_only = bool(payload["inviteOnly"])
        if "maintenanceMode" in payload:
            config.maintenance_mode = bool(payload["maintenanceMode"])
        # Validated against the choices rather than stored as given: a mode that
        # is not one of the two would leave every send reading an unknown mode,
        # and the safe reading of an unknown mode is not to send at all.
        if "resultSmsMode" in payload:
            valid_modes = {value for value, _ in SystemConfig.ResultSmsMode.choices}
            if payload["resultSmsMode"] in valid_modes:
                config.result_sms_mode = payload["resultSmsMode"]
        if "resultSmsTemplateId" in payload:
            config.result_sms_template_id = str(payload["resultSmsTemplateId"] or "")
        if "adminFiltersEnabled" in payload:
            config.admin_filters_enabled = bool(payload["adminFiltersEnabled"])
        # Super-admin only (not in ADMIN_WRITABLE_CONFIG_FIELDS): who fills
        # each exam subject's numbers — the admin (classic), its teacher
        # (shell + fill), or the admin fills bars while the teacher enters marks.
        if "examEntryMode" in payload:
            valid_entry_modes = {value for value, _ in SystemConfig.ExamEntryMode.choices}
            if payload["examEntryMode"] not in valid_entry_modes:
                return Response(
                    {
                        "success": False,
                        "message": "examEntryMode must be admin, teacher or marks.",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            config.exam_entry_mode = payload["examEntryMode"]
        # Combined exam sittings (super-admin only — not in
        # ADMIN_WRITABLE_CONFIG_FIELDS): off keeps the standard one-subject
        # sitting; on lets the exam routine builder put several subjects into
        # one sitting (oral/mixed exams).
        if "examCombinedSitting" in payload:
            config.exam_combined_sitting = bool(payload["examCombinedSitting"])
        # Tap auto-SMS toggles (super-admin only — not in ADMIN_WRITABLE_CONFIG_FIELDS).
        if "entrySmsEnabled" in payload:
            config.entry_sms_enabled = bool(payload["entrySmsEnabled"])
        if "exitSmsEnabled" in payload:
            config.exit_sms_enabled = bool(payload["exitSmsEnabled"])
        # Super-admin only (not in ADMIN_WRITABLE_CONFIG_FIELDS, so an admin
        # PUT is refused above): minutes a fresh card stays processing.
        if "cardCooldownMinutes" in payload:
            try:
                minutes = int(payload["cardCooldownMinutes"])
                if minutes >= 0:
                    config.card_cooldown_minutes = minutes
            except (TypeError, ValueError):
                pass
        config.save()
        # NOTE: enabledModules is deliberately NOT handled here. Module
        # entitlements are changed only via SubscriptionModulesView
        # (PUT /coaching/modules, super-admin only). Accepting them here let
        # any caller with profile-write access toggle paid features, which is
        # exactly the hole the admin Settings screen used to sit on.
        return ok(self._data(config), message="System configuration updated")


class SchoolModulesView(EnvelopeMixin, APIView):
    """Tenant bootstrap for the Vue frontend: enabled modules."""

    def get(self, request):
        sub = active_subscription()
        enabled = resolve_enabled_modules(sub.enabled_modules if sub else all_module_keys())
        config = SystemConfig.objects.filter(pk=1).first()
        return ok(
            {
                "modules": enabled,
                "examEntryMode": getattr(config, "exam_entry_mode", "admin"),
                "examCombinedSitting": bool(getattr(config, "exam_combined_sitting", False)),
            },
            message="Modules",
        )


class SubscriptionModulesView(EnvelopeMixin, APIView):
    """Which modules the institute pays for, read by everyone and written by a super admin.

    The read is deliberately open to any signed-in user: the whole admin panel
    fetches this on load to decide which navigation to draw, so gating it would
    hide the menu rather than protect anything.

    The write is not. It rewrites the subscription's entitlements, which decides
    which paid features exist for the whole institute, and it sat behind nothing
    but "is logged in" — any parent's session could switch on features the
    institute had not bought. This is the one screen the platform super admin
    exists to control, so the write is now the gated half.
    """

    permission_classes = [IsSuperAdminOrReadOnly]

    def _data(self, enabled):
        return {"enabledModules": enabled, "suspended": "core" not in enabled}

    def get(self, request):
        sub = active_subscription()
        enabled = resolve_enabled_modules(sub.enabled_modules if sub else all_module_keys())
        return ok(self._data(enabled), message="Module entitlement retrieved")

    def put(self, request):
        sub = active_subscription()
        if not sub:
            return Response(
                {"success": False, "message": "No active subscription found", "errors": {}},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        requested = request.data.get("enabledModules")
        valid_keys = set(all_module_keys())
        if isinstance(requested, list):
            filtered = [str(k) for k in requested if str(k) in valid_keys]
            enabled = resolve_enabled_modules(list(dict.fromkeys(filtered)))
            sub.enabled_modules = enabled
            sub.save()
        else:
            enabled = resolve_enabled_modules(sub.enabled_modules)
        return ok(self._data(enabled), message="Module entitlements updated")


def serialize_filter_option(item):
    return {
        "id": item.public_id,
        "category": item.category,
        "label": item.label,
        "value": item.value if hasattr(item, "value") else item.public_id,
        "isActive": item.is_active,
        "createdAt": as_datetime_iso(item.created_at),
        "updatedAt": as_datetime_iso(item.updated_at),
    }


def serialize_subject(item):
    return {
        "id": item.public_id,
        "category": "subject",
        "label": item.label,
        "unitName": item.unit_name,
        "amount": float(item.amount) if item.amount is not None else 0,
        "status": item.status,
        "isActive": item.is_active,
        "createdAt": as_datetime_iso(item.created_at),
        "updatedAt": as_datetime_iso(item.updated_at),
    }


def serialize_section(item):
    return {
        "id": item.public_id,
        "category": "section",
        "label": item.label,
        "value": item.public_id,
        "unitName": item.unit.label if item.unit else "",
        "isActive": item.is_active,
        "createdAt": as_datetime_iso(item.created_at),
        "updatedAt": as_datetime_iso(item.updated_at),
    }


def _count_related(section, name):
    manager = getattr(section, name, None)
    if manager is None:
        return 0
    try:
        return manager.count()
    except Exception:
        return 0


def section_usage(section):
    """Names the records that block a section from being moved or deleted."""

    return {
        "students": _count_related(section, "students"),
        "exams": _count_related(section, "school_exams"),
        # Backward compat: very old Exam model used this related name.
        "results": _count_related(section, "result_headers"),
        "routines": _count_related(section, "routines"),
        "attendances": _count_related(section, "attendances"),
    }


def section_is_in_use(section):
    usage = section_usage(section)
    return any(usage.values())


def section_detach_for_force_delete(section):
    """Unlink a section so a super-admin force delete never cascades.

    Student/Exam/Routine/Attendance rows all allow a null section, so point
    them at None first. Without this, Section.delete() would CASCADE into
    exams, routines and attendances and wipe them with the section.
    """

    for relation in ("students", "school_exams", "result_headers", "routines", "attendances"):
        manager = getattr(section, relation, None)
        if manager is None:
            continue
        try:
            manager.update(section=None)
        except Exception:
            continue


class FilterOptionsView(EnvelopeMixin, APIView):
    def _filters_write_allowed(self, request):
        """Who may change filter options right now.

        Reading stays open to every signed-in user — every form in the product
        reads these lists. Writing is the super admin's while the platform has
        switched the admin filter page off for this centre; otherwise anyone
        signed in may write, as before.
        """
        if getattr(request.user, "is_superadmin", False):
            return True
        config = SystemConfig.objects.filter(pk=1).first()
        return bool(config is None or config.admin_filters_enabled)

    def _filters_write_denied(self):
        return Response(
            {
                "success": False,
                "message": "Filter configuration is managed by the platform team.",
                "errors": {},
            },
            status=http_status.HTTP_403_FORBIDDEN,
        )

    @staticmethod
    def _fee_only_statuses():
        # Admission (2) and Other (3) rows are pure fee configs: no dropdown
        # anywhere reads them (every subject picker filters status === 1), so
        # they stay editable even while the filter page is platform-managed.
        return {Subject.FeeType.ADMISSION, Subject.FeeType.OTHER}

    def _subject_write_exempt(self, public_id=None, payload=None):
        """Whether a subject write bypasses the platform-managed gate.

        Fee-only rows (status 2/3) are never filters, so any write to one that
        keeps it one is exempt. A subject option (status 1) doubles as a
        dropdown entry, so only a price touch is exempt: the amount is fee
        business data, while name, class, type and active state shape the
        filter set and stay gated.
        """
        payload = payload or {}
        if public_id:
            row = Subject.objects.filter(public_id=public_id).first()
            if not row:
                return False
            target = self._fee_type(payload["status"]) if "status" in payload else row.status
            if row.status in self._fee_only_statuses() and target in self._fee_only_statuses():
                return True
            return set(payload.keys()) <= {"amount"}
        if str(payload.get("category") or "") != "subject":
            return False
        if self._fee_type(payload.get("status")) in self._fee_only_statuses():
            return True
        if "isActive" in payload:
            return False
        row = Subject.objects.filter(
            unit_name=str(payload.get("unitName") or "").strip(),
            label=str(payload.get("label") or "").strip(),
            status=self._fee_type(payload.get("status")),
        ).first()
        return row is not None and row.status == Subject.FeeType.SUBJECT

    def _subjects(self, is_active=None):
        qs = Subject.objects.all()
        if is_active is not None:
            qs = qs.filter(is_active=is_active)
        return list(qs)

    def _filters(self, category=None, is_active=None):
        qs = FilterOption.objects.all()
        if category:
            qs = qs.filter(category=category)
        if is_active is not None:
            qs = qs.filter(is_active=is_active)
        return list(qs)

    def _sections(self, is_active=None):
        qs = Section.objects.select_related("unit").all()
        if is_active is not None:
            qs = qs.filter(is_active=is_active)
        return list(qs)

    @staticmethod
    def _fee_type(raw):
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = 1
        valid = {choice.value for choice in Subject.FeeType}
        return value if value in valid else 1

    def get(self, request):
        params = request.query_params
        category = params.get("category")
        is_active_raw = params.get("isActive")
        is_active = None if is_active_raw is None else (is_active_raw == "true")
        if category == "subject":
            data = [serialize_subject(s) for s in self._subjects(is_active)]
        elif category in ("section", "batch"):
            data = [serialize_section(b) for b in self._sections(is_active)]
        elif category:
            data = [serialize_filter_option(f) for f in self._filters(category, is_active)]
        else:
            data = [serialize_filter_option(f) for f in self._filters(None, is_active)]
            data += [serialize_subject(s) for s in self._subjects(is_active)]
            data += [serialize_section(b) for b in self._sections(is_active)]
        return ok(data, message="Filter options retrieved")

    def post(self, request):
        if not self._subject_write_exempt(payload=request.data) and not self._filters_write_allowed(
            request
        ):
            return self._filters_write_denied()
        payload = request.data
        category = str(payload.get("category") or "")
        is_subject = category == "subject"
        is_section = category in ("section", "batch")
        now_active = payload.get("isActive") is not False

        if is_subject:
            unit_name = str(payload.get("unitName") or "").strip()
            label = str(payload.get("label") or "").strip()
            status_value = self._fee_type(payload.get("status"))
            existing = Subject.objects.filter(
                unit_name=unit_name, label=label, status=status_value
            ).first()
            if existing:
                if "amount" in payload and payload["amount"] is not None:
                    existing.amount = payload["amount"]
                if "isActive" in payload:
                    existing.is_active = payload["isActive"] is not False
                existing.save()
                return ok(serialize_subject(existing), message="Filter option updated")
            subject = Subject.objects.create(
                category="subject",
                label=label,
                unit_name=unit_name,
                unit=Unit.objects.filter(label=unit_name).first(),
                amount=payload.get("amount"),
                status=status_value,
                is_active=now_active,
            )
            return ok(serialize_subject(subject), message="Filter option created", status=201)

        if is_section:
            label = str(payload.get("label") or "").strip()
            unit_name = str(payload.get("unitName") or "").strip()
            if not label:
                return Response(
                    {"success": False, "message": "Label is required.", "errors": {}},
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            if not unit_name:
                return Response(
                    {"success": False, "message": "Class is required.", "errors": {}},
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            unit = Unit.objects.filter(label=unit_name).first()
            if not unit:
                return Response(
                    {
                        "success": False,
                        "message": f"Class '{unit_name}' not found.",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            clash = Section.objects.filter(unit=unit, label=label).first()
            if clash:
                return Response(
                    {
                        "success": False,
                        "message": f"'{label}' already exists under {unit.label}.",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            section = Section.objects.create(
                label=label,
                unit=unit,
                is_active=now_active,
            )
            return ok(serialize_section(section), message="Section created", status=201)

        label = str(payload.get("label") or "").strip()
        value = str(payload.get("value") or label or "")
        option = FilterOption.objects.create(
            category=category or FilterOption.Category.OTHER,
            label=label,
            value=value,
            is_active=now_active,
        )
        return ok(serialize_filter_option(option), message="Filter option created", status=201)

    def put(self, request, public_id=None):
        exempt = public_id and public_id.startswith("fo_sub_") and self._subject_write_exempt(
            public_id=public_id, payload=request.data
        )
        if not exempt and not self._filters_write_allowed(request):
            return self._filters_write_denied()
        payload = request.data
        if public_id and (public_id.startswith("fo_bat_") or public_id.startswith("sec_")):
            section = Section.objects.filter(public_id=public_id).first()
            if not section:
                return Response(
                    {"success": False, "message": "Section not found", "errors": {}},
                    status=http_status.HTTP_404_NOT_FOUND,
                )
            if "label" in payload:
                label = str(payload["label"] or "").strip()
                if not label:
                    return Response(
                        {"success": False, "message": "Label is required.", "errors": {}},
                        status=http_status.HTTP_400_BAD_REQUEST,
                    )
                clash = (
                    Section.objects.filter(unit=section.unit, label=label)
                    .exclude(pk=section.pk)
                    .first()
                )
                if clash:
                    return Response(
                        {
                            "success": False,
                            "message": f"'{label}' already exists under {section.unit.label}.",
                            "errors": {},
                        },
                        status=http_status.HTTP_400_BAD_REQUEST,
                    )
                section.label = label
            if "unitName" in payload:
                unit_name = str(payload.get("unitName") or "").strip()
                if unit_name and unit_name != section.unit.label:
                    if section_is_in_use(section):
                        usage = section_usage(section)
                        exams = usage.get("exams", 0) + usage.get("results", 0)
                        return Response(
                            {
                                "success": False,
                                "message": (
                                    f"Cannot move this section: it is used by {usage['students']} "
                                    f"student(s) and {exams} exam(s)."
                                ),
                                "errors": {},
                            },
                            status=http_status.HTTP_400_BAD_REQUEST,
                        )
                    target = Unit.objects.filter(label=unit_name).first()
                    if not target:
                        return Response(
                            {
                                "success": False,
                                "message": f"Class '{unit_name}' not found.",
                                "errors": {},
                            },
                            status=http_status.HTTP_400_BAD_REQUEST,
                        )
                    section.unit = target
            if "isActive" in payload:
                section.is_active = payload["isActive"] is not False
            section.save()
            return ok(serialize_section(section), message="Section updated")
        if public_id and public_id.startswith("fo_sub_"):
            item = Subject.objects.filter(public_id=public_id).first()
            if not item:
                return Response(
                    {"success": False, "message": "Filter option not found", "errors": {}},
                    status=http_status.HTTP_404_NOT_FOUND,
                )
            if "category" in payload:
                item.category = payload["category"]
            if "label" in payload:
                item.label = payload["label"]
            if "unitName" in payload and str(payload.get("unitName") or "").strip():
                item.unit_name = str(payload["unitName"]).strip()
            if "amount" in payload and payload["amount"] is not None:
                item.amount = payload["amount"]
            if "status" in payload:
                item.status = self._fee_type(payload["status"])
            if "isActive" in payload:
                item.is_active = payload["isActive"] is not False
            item.save()
            return ok(serialize_subject(item), message="Filter option updated")
        item = FilterOption.objects.filter(public_id=public_id).first()
        if not item:
            return Response(
                {"success": False, "message": "Filter option not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        if "category" in payload:
            item.category = payload["category"]
        if "label" in payload:
            item.label = payload["label"]
        if "value" in payload and str(payload.get("value") or "").strip():
            item.value = str(payload["value"]).strip()
        if "isActive" in payload:
            item.is_active = payload["isActive"] is not False
        item.save()
        return ok(serialize_filter_option(item), message="Filter option updated")

    def delete(self, request, public_id=None):
        exempt = public_id and public_id.startswith("fo_sub_") and self._subject_write_exempt(
            public_id=public_id
        )
        if not exempt and not self._filters_write_allowed(request):
            return self._filters_write_denied()
        if public_id and (public_id.startswith("fo_bat_") or public_id.startswith("sec_")):
            section = Section.objects.filter(public_id=public_id).first()
            if not section:
                return Response(
                    {"success": False, "message": "Section not found", "errors": {}},
                    status=http_status.HTTP_404_NOT_FOUND,
                )
            if section_is_in_use(section):
                if getattr(request.user, "is_superadmin", False):
                    # Super admin may force delete. Detach first so the
                    # CASCADE on Exam/Routine/Attendance never wipes those
                    # rows with the section; students/exams simply go section-less.
                    section_detach_for_force_delete(section)
                else:
                    usage = section_usage(section)
                    exams = usage.get("exams", 0) + usage.get("results", 0)
                    return Response(
                        {
                            "success": False,
                            "message": (
                                f"Cannot delete this section: it is used by {usage['students']} "
                                f"student(s) and {exams} exam(s). "
                                "Deactivate it instead."
                            ),
                            "errors": {},
                        },
                        status=http_status.HTTP_400_BAD_REQUEST,
                    )
            section.delete()
            return ok(None, message="Section deleted")
        if public_id and public_id.startswith("fo_sub_"):
            Subject.objects.filter(public_id=public_id).delete()
            return ok(None, message="Filter option deleted")
        FilterOption.objects.filter(public_id=public_id).delete()
        return ok(None, message="Filter option deleted")


def child_refs_for(user):
    refs = user.children_refs or []
    ids = [ref.get("id") if isinstance(ref, dict) else str(ref) for ref in refs]
    return [i for i in ids if i]


def unit_label_for(unit_id):
    cls = Unit.objects.filter(public_id=unit_id).first()
    return cls.label if cls else unit_id


def section_label_for(section_id):
    from academics.models import Section

    section = Section.objects.filter(public_id=section_id).first()
    return section.label if section else section_id


def _attendance_group_label(unit_id, section_id, section_name=None):
    """The class and section a row of the attendance summary stands for.

    "Class 9 — Section A", and just "Class 9" where a section was not marked against.
    A section letter repeats across classes, so the class has to travel with it or
    two identical rows mean nothing.
    """
    cls = unit_label_for(unit_id)
    name = section_name or (section_label_for(section_id) if section_id else "")
    return f"{cls} — {name}" if name else cls


def child_summary(student):
    guardian = getattr(student, "guardian", None)
    return {
        "id": str(student.pk),
        "studentId": str(student.pk),
        "name": student.name,
        "guardianName": guardian.name if guardian else "",
        "unitId": student.unit.public_id if student.unit else "",
        "sectionId": student.section.public_id if student.section else "",
        "unitName": unit_label_for(student.unit.public_id) if student.unit else "",
        "sectionName": section_label_for(student.section.public_id) if student.section else "",
        "status": student.status,
    }


def my_students(user):
    from students.models import Student, student_pks

    ids = child_refs_for(user)
    # No fallback: a parent with no linked children sees none — leaking the
    # first students of the school would be a data breach, not a convenience.
    if not ids:
        return Student.objects.none()
    return Student.objects.filter(pk__in=student_pks(ids))


class ParentChildrenView(EnvelopeMixin, APIView):
    def get(self, request):
        children = [child_summary(s) for s in my_students(request.user)]
        return ok(children, message="Children retrieved")


class ParentDashboardView(EnvelopeMixin, APIView):
    def get(self, request):
        from attendance.models import StudentAttendance
        from events.models import Event
        from exams.models import Exam
        from finance.models import Payment
        from students.models import Student

        student_id = str(request.query_params.get("studentId") or "")
        student = Student.find(student_id)
        if not student:
            return Response(
                {"success": False, "message": "Child not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        today = date.today().isoformat()

        records = StudentAttendance.objects.filter(student=student)
        attendance_summary = None
        if records.exists():
            absent = records.filter(status="absent").count()
            late = records.filter(status="late").count()
            present = records.exclude(status__in=["absent", "late"]).count()
            total = present + absent + late
            attendance_summary = {
                "studentId": student_id,
                "present": present,
                "absent": absent,
                "late": late,
                "total": total,
                "percentage": round((present / total) * 100) if total else 0,
            }

        day_sequence = ["saturday", "sunday", "monday", "tuesday", "wednesday", "thursday", "friday"]
        routines = student.unit.routines.filter(
            section=student.section, status="active"
        ) if student.unit else []
        from academics.frontend_views import DAY_MAP, DAY_MAP_REV

        upcoming_unit = None
        if routines:
            today_index = date.today().weekday()
            ordered = day_sequence[today_index:] + day_sequence[:today_index]
            active = list(routines)
            active.sort(
                key=lambda r: (
                    ordered.index(DAY_MAP_REV.get(r.day, "")) if DAY_MAP_REV.get(r.day, "") in ordered else 99,
                    r.start_time.isoformat() if r.start_time else "",
                )
            )
            if active:
                nxt = active[0]
                upcoming_unit = {
                    "subject": nxt.subject.label,
                    "day": nxt.day,
                    "startTime": nxt.start_time.strftime("%I:%M %p") if nxt.start_time else "",
                    "endTime": nxt.end_time.strftime("%I:%M %p") if nxt.end_time else "",
                    "room": nxt.room,
                }

        my_exams = (
            Exam.objects.filter(entries__student=student)
            .select_related("unit")
            .distinct()
            if student.unit
            else Exam.objects.none()
        )
        upcoming_exams = []
        recent_results = []
        for r in my_exams:
            entries = list(r.entries.filter(student=student).select_related("subject"))
            if not entries:
                continue
            total_obtained = sum(float(e.marks_obtained or 0) for e in entries)
            item = {"examName": r.name, "subject": entries[0].subject_name if entries else "", "examDate": r.exam_date.isoformat(),
                    "fullMarks": float(r.full_marks), "passMarks": float(r.pass_marks)}
            if str(r.exam_date) >= today:
                upcoming_exams.append(item)
            if r.status == Exam.Status.PUBLISHED:
                recent_results.append({
                    "examName": r.name, "subject": entries[0].subject_name if entries else "", "examDate": r.exam_date.isoformat(),
                    "marksObtained": total_obtained, "fullMarks": float(r.full_marks),
                    "status": "approved", "remarks": "",
                })
        upcoming_exams.sort(key=lambda x: x["examDate"])
        upcoming_exams = upcoming_exams[:3]
        recent_results.sort(key=lambda x: x["examDate"], reverse=True)
        recent_results = recent_results[:3]

        payment_dues = [
            {
                "id": p.public_id or f"pay_{p.pk}",
                "feeType": p.fee_type,
                "amount": float(p.amount),
                "discount": float(p.discount),
                "paid": float(p.paid),
                "due": float(p.due),
                "status": p.status,
                "paymentDate": p.payment_date.isoformat(),
                "receiptNumber": p.receipt_number,
            }
            for p in Payment.objects.filter(student=student).exclude(status="paid").order_by("-payment_date")
        ]

        recent_news = [
            {"id": str(e.pk), "title": e.title, "eventDate": e.event_date.isoformat()}
            for e in Event.objects.filter(status=Event.Status.PUBLISHED, audience__in=["all", "parents", "students"]).order_by("-event_date")[:3]
        ]

        notifications = []
        for exam in upcoming_exams:
            notifications.append({
                "id": f"ntf_exam_{exam['examName']}",
                "title": f"{exam['subject']} — {exam['examName']} on {exam['examDate']}",
                "type": "exam",
                "date": exam["examDate"],
                "read": False,
            })
        for due in payment_dues:
            notifications.append({
                "id": f"ntf_fee_{due['id']}",
                "title": f"{due['feeType']} fee — due {due['due']}",
                "type": "fee",
                "date": due["paymentDate"],
                "read": False,
            })
        if recent_news:
            item = recent_news[0]
            notifications.append({
                "id": f"ntf_news_{item['id']}",
                "title": item["title"],
                "type": "news",
                "date": item["eventDate"],
                "read": False,
            })
        notifications.sort(key=lambda n: n["date"], reverse=True)

        return ok(
            {
                "attendanceSummary": attendance_summary,
                "upcomingUnit": upcoming_unit,
                "upcomingExams": upcoming_exams,
                "recentResults": recent_results,
                "paymentDues": payment_dues,
                "recentNews": recent_news,
                "notifications": notifications,
            },
            message="Parent dashboard retrieved",
        )


class ParentFeesView(EnvelopeMixin, APIView):
    def get(self, request):
        from finance.models import Payment
        from students.models import Student

        children = []
        for student in my_students(request.user):
            unit_name = unit_label_for(student.unit.public_id) if student.unit else ""
            fees = [
                {
                    "feeType": "subject",
                    "subject": s.label,
                    "amount": float(s.amount) if s.amount is not None else 0,
                    "dueDay": 10,
                }
                for s in Subject.objects.filter(
                        unit_name=unit_name, is_active=True, status=Subject.FeeType.SUBJECT
                    )
                if s.amount is not None and float(s.amount) > 0
            ]
            total_expected = sum(fee["amount"] for fee in fees)
            payments = Payment.objects.filter(student=student)
            dues = [
                {
                    "id": p.public_id or f"pay_{p.pk}",
                    "feeType": p.fee_type,
                    "amount": float(p.amount),
                    "discount": float(p.discount),
                    "paid": float(p.paid),
                    "due": float(p.due),
                    "status": p.status,
                    "paymentDate": p.payment_date.isoformat(),
                    "receiptNumber": p.receipt_number,
                }
                for p in payments.exclude(status="paid").order_by("-payment_date")
            ]
            total_paid = sum(float(p.paid) for p in payments) or 0
            total_due = sum(float(p.due) for p in payments) or 0
            children.append({
                "child": child_summary(student),
                "fees": fees,
                "totalExpected": total_expected,
                "totalPaid": total_paid,
                "totalDue": total_due,
                "dues": dues,
            })
        return ok({"children": children}, message="Parent fee statements retrieved")


class ReportsOverviewView(EnvelopeMixin, APIView):
    def get(self, request):
        from attendance.models import StudentAttendance
        from exams.models import Exam, ResultEntry
        from finance.models import Payment
        from staff.models import Teacher
        from students.models import Student

        now = date.today()
        month_labels = []
        for i in range(5, -1, -1):
            year = now.year
            month = now.month - i
            while month < 1:
                month += 12
                year -= 1
            key = f"{year}-{month:02d}"
            month_labels.append({"key": key, "label": MONTH_LABELS[month - 1]})

        payments_qs = Payment.objects.all()
        collected_by_month = []
        for label in month_labels:
            amount = payments_qs.filter(payment_date__startswith=label["key"]).aggregate(s=Sum("paid"))["s"] or 0
            collected_by_month.append({"month": label["key"], "label": label["label"], "amount": round(float(amount))})

        six_month_keys = {m["key"] for m in month_labels}
        fee_totals = {}
        fee_counts = {}
        for p in payments_qs.filter(payment_date__year__gte=int(now.year - 1)):
            if p.payment_date.strftime("%Y-%m") in six_month_keys:
                key = p.fee_type or "other"
                fee_totals[key] = fee_totals.get(key, 0) + float(p.paid)
                fee_counts[key] = fee_counts.get(key, 0) + 1
        collected_by_fee_type = [
            {"feeType": key, "amount": round(value), "count": fee_counts.get(key, 0)}
            for key, value in fee_totals.items()
        ]
        collected_by_fee_type.sort(key=lambda x: x["amount"], reverse=True)

        finance = {
            "collected": round(float(payments_qs.aggregate(s=Sum("paid"))["s"] or 0)),
            "due": round(float(payments_qs.aggregate(s=Sum("due"))["s"] or 0)),
            "outstandingCount": payments_qs.filter(due__gt=0).count(),
            "byFeeType": collected_by_fee_type,
        }

        unit_ids = list(
            Student.objects.exclude(unit__public_id="").values_list("unit__public_id", flat=True).distinct()
        )
        unit_ids = [c for c in unit_ids if c]

        # Attendance is marked per section, not per class: a teacher takes the roll
        # of one section on one day. So the summary is built the way the marking is
        # done — one line per section — because a single class-wide number averages
        # away the section that has been empty all term behind the ones that are
        # full, and that section is exactly the one somebody needs to see.
        attendance_rate = []
        seen = set()
        for unit_id, section_id, label in (
            StudentAttendance.objects.values_list(
                "unit__public_id", "section__public_id", "section__label"
            )
            .order_by("unit__public_id", "section__label")
            .distinct()
        ):
            if not unit_id:
                continue
            key = (unit_id, section_id)
            if key in seen:
                continue
            seen.add(key)
            records = StudentAttendance.objects.filter(unit__public_id=unit_id)
            if section_id:
                records = records.filter(section__public_id=section_id)
            # Leave and holiday are days the student was not expected in the
            # classroom, so counting them as absences would report a class worse
            # than it is. They are kept out of the denominator entirely.
            marked = records.exclude(status__in=["leave", "holiday"])
            total = marked.count()
            if not total:
                attendance_rate.append(
                    {
                        "unitId": unit_id,
                        "sectionId": section_id or "",
                        "classLabel": unit_label_for(unit_id),
                        "sectionLabel": section_id or "",
                        "groupLabel": _attendance_group_label(unit_id, section_id, label),
                        "percentage": 0,
                        "markedDays": 0,
                        "presentDays": 0,
                    }
                )
                continue
            present = marked.filter(status__in=["present", "late"]).count()
            attendance_rate.append(
                {
                    "unitId": unit_id,
                    "sectionId": section_id or "",
                    "classLabel": unit_label_for(unit_id),
                    "sectionLabel": section_id or "",
                    "groupLabel": _attendance_group_label(unit_id, section_id, label),
                    "percentage": round((present / total) * 100),
                    "markedDays": total,
                    "presentDays": present,
                }
            )

        pass_rate_by_unit = []
        for unit_id in unit_ids:
            total = 0
            passing = 0
            exam_count = 0
            exams = list(
                Exam.objects.filter(
                    unit__public_id=unit_id, status=Exam.Status.PUBLISHED
                )
            )
            for result in exams:
                exam_count += 1
                pass_marks = float(result.pass_marks) or 0
                full_marks = float(result.full_marks) or 0
                for entry in result.entries.all():
                    marks = float(entry.marks_obtained) or 0
                    total += 1
                    if marks >= pass_marks and (full_marks == 0 or marks / full_marks >= 0.4):
                        passing += 1
            pass_rate_by_unit.append({
                "unitId": unit_id,
                "classLabel": unit_label_for(unit_id),
                "percentage": round((passing / total) * 100) if total else 0,
                "exams": exam_count,
            })

        students_total = Student.objects.count()
        active_students = Student.objects.filter(status="active").count()
        active_teachers = Teacher.objects.filter(status="active").count()
        collected_this_month = collected_by_month[-1]["amount"] if collected_by_month else 0
        present_today = StudentAttendance.objects.filter(
            date=now.isoformat(), status__in=["present", "late"]
        ).count()
        dues_amount = round(
            float(
                Student.objects.aggregate(s=Sum("due_amount"))["s"] or 0
            )
        )

        return ok(
            {
                # School dashboard contract (Vue DashboardView reads these).
                "totalStudents": students_total,
                "totalTeachers": active_teachers,
                "presentToday": present_today,
                "duesAmount": dues_amount,
                "totals": {
                    "students": students_total,
                    "activeStudents": active_students,
                    "activeTeachers": active_teachers,
                    "collectedThisMonth": collected_this_month,
                    # Deprecated alias — frontend renamed revenue → collected.
                    "revenueThisMonth": collected_this_month,
                },
                "collectedByMonth": collected_by_month,
                # Deprecated alias.
                "revenueByMonth": collected_by_month,
                "attendanceRate": attendance_rate,
                "passRateByClass": pass_rate_by_unit,
                "finance": finance,
            },
            message="Reports retrieved",
        )