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
    IsSuperAdminOrAdminWriteOrReadOnly,
    IsSuperAdminOrReadOnly,
)
from core.api import EnvelopeMixin, as_datetime_iso, ok
from core.permissions import ModuleGatePermission
from core.schooltime import local_today
from students.permissions import IsManagementRole

from .models import FilterOption, Module, PaymentMethod, Subscription, SystemConfig

MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# A module's screens read records another module owns, so enabling the first
# pulls the second in automatically. The Modules page can drop any key, but
# resolution re-adds a dependency while a dependent is still on. Screens that
# can degrade gracefully (routine, exams, notices, logins) stay independent —
# they pause their Teachers & Staff options instead of pulling the module in.
MODULE_DEPENDENCIES = {
    "payroll": {"staff"},      # salary sheets + staff attendance list the teachers/staff
    "monitor": {"attendance"},  # the live screen streams attendance
}


def resolve_enabled_modules(enabled):
    """The base set rides in one key: every non-empty list carries ``core``.

    ``core`` is the whole base — the platform shell, students, academic setup
    and the free SMS module. The Modules page locks it; the resolver re-adds
    it on every write so a raw API call cannot switch the base off. An empty
    list stays empty — that is the suspended / total-lockout state, and it
    never pulls dependencies back on.

    Non-empty lists also close over MODULE_DEPENDENCIES: a dependent module
    cannot run without its data module (the salary sheet lists staff records,
    the monitor screen streams attendance), so resolution re-adds the
    dependency while a dependent is still on.
    """
    result = set(enabled or [])
    if not result:
        return []
    result.add("core")
    pending = list(result)
    while pending:
        for dep in MODULE_DEPENDENCIES.get(pending.pop(), ()):
            if dep not in result:
                result.add(dep)
                pending.append(dep)
    return list(result)


def active_subscription():
    return Subscription.objects.filter(status=Subscription.Status.ACTIVE).first()


def all_module_keys():
    return list(Module.objects.values_list("key", flat=True))


def enabled_module_keys():
    """The subscription's module list, or every catalog key with none yet.

    No subscription row (or a null list) means a fresh install: fail open so
    the first admin can get in and seed. An existing subscription's list is
    the truth even when it is empty — [] means every module is off
    ("suspended"). The old ``or keys`` fallback used to flip that state back
    to "everything enabled" at the API while /coaching/modules was already
    reporting the empty list, so the screen said locked and the gate said
    open. The gate and the screen now read the same list.
    """
    sub = active_subscription()
    if sub is None or sub.enabled_modules is None:
        return all_module_keys()
    return list(sub.enabled_modules)


def module_enabled(key, subscription=None):
    # The normal path (subscription row with an explicit list) needs one query:
    # ModuleGatePermission runs on almost every API call, so checking the
    # module catalogue separately on every request doubled the DB round trips
    # for no benefit. Only an unseeded / list-less install consults the
    # catalogue (the fresh-install fail-open rule).
    sub = subscription or active_subscription()
    if sub is None or sub.enabled_modules is None:
        keys = all_module_keys()
        if not keys:
            return True
        return key in resolve_enabled_modules(keys)
    return key in resolve_enabled_modules(list(sub.enabled_modules))


# Fields the institute admin may edit from its own Settings page: the
# school's own profile only. Everything else (institute type, SMS mode,
# seat limits, maintenance, filter control, ...) is platform business and
# stays super-admin only. Modules are not even listed here — they change
# only via PUT /coaching/modules.
ADMIN_WRITABLE_CONFIG_FIELDS = {
    "schoolName",
    "address",
    "phone",
    "eiinNumber",
    "schoolStartTime",
    "schoolEndTime",
    "lateTime",
    "weeklyHolidays",
    "holidays",
    # Student late fee global rule (Settings page card, owned by the admin).
    "lateFeeEnabled",
    "lateFeeAmount",
    "lateFeeFreeDays",
    "lateFeeMonthlyCap",
    "lateFeeEffectiveFrom",
}

TIME_HH_MM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class SystemConfigView(EnvelopeMixin, APIView):
    """Institute configuration (school profile).

    Read is open to any signed-in user (screens display the school name).
    Writes are split: the institute admin may edit its own profile fields
    (name, address, phone, daily timings) from the admin Settings page, while
    platform fields stay super-admin only. The admin Settings page has no
    module controls — those live on the super-admin Modules page.

    The module gate rides along: the Settings module owns the writes while
    reads stay open (see WRITE_GATED_PATHS in core.permissions) — every
    screen shows the school name and the routine forms read the timings, but
    editing them belongs to the Settings module (super admin still edits
    everything, gate bypass).
    """

    permission_classes = [IsSuperAdminOrAdminWriteOrReadOnly, ModuleGatePermission]

    def _config(self):
        config, created = SystemConfig.objects.get_or_create(
            pk=1, defaults={"platform_name": "School Management"}
        )
        return config

    def _data(self, config):
        enabled = resolve_enabled_modules(enabled_module_keys())
        from finance.late_fees import serialize_late_fee_rule
        from finance.models import LateFeeRule

        late_rule = (
            LateFeeRule.objects.filter(
                unit__isnull=True, section__isnull=True
            )
            .order_by("pk")
            .first()
        )
        late_rule = serialize_late_fee_rule(late_rule)
        return {
            "platformName": config.platform_name,
            "schoolName": config.platform_name,
            "address": config.school_address,
            "phone": config.school_phone,
            "eiinNumber": getattr(config, "eiin_number", ""),
            "schoolStartTime": config.school_start_time,
            "schoolEndTime": config.school_end_time,
            "lateTime": getattr(config, "late_time", ""),
            "lateMinutes": int(getattr(config, "late_minutes", 0) or 0),
            "staffLateMinutes": int(getattr(config, "staff_late_minutes", 0) or 0),
            "staffOwnTimes": bool(getattr(config, "staff_own_times", False)),
            "staffLateDaysPerCut": int(
                getattr(config, "staff_late_days_per_cut", 0) or 0
            ),
            "staffLateCutMode": getattr(config, "staff_late_cut_mode", "month"),
            # Global student late fee rule (Settings > Late fee).
            "lateFeeEnabled": bool(late_rule and late_rule["isEnabled"]),
            "lateFeeAmount": float(late_rule["amountPerLate"]) if late_rule else 0,
            "lateFeeFreeDays": int(late_rule["freeLateDays"]) if late_rule else 0,
            "lateFeeMonthlyCap": float(late_rule["monthlyCap"]) if late_rule else 0,
            "lateFeeEffectiveFrom": late_rule["effectiveFrom"] if late_rule else "",
            "cardCooldownMinutes": getattr(config, "card_cooldown_minutes", 1),
            "autoCloseEnabled": bool(getattr(config, "auto_close_enabled", False)),
            "autoCloseMinutes": int(getattr(config, "auto_close_minutes", 60) or 0),
            "staffAutoCloseEnabled": bool(
                getattr(config, "staff_auto_close_enabled", False)
            ),
            "staffAutoCloseMinutes": int(
                getattr(config, "staff_auto_close_minutes", 60) or 0
            ),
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
        # EIIN letters/digits from the school's own Settings page; trimmed so
        # a stray space never splits the board's id across the payload.
        if "eiinNumber" in payload:
            config.eiin_number = str(payload["eiinNumber"] or "").strip()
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
        # Student late grace (super-admin only — the Attendance card owns it
        # now). Minutes — not a clock time — so every class's own start time
        # gets the same grace (09:00 classes are late from 09:15, not from a
        # fixed 08:15).
        if "lateMinutes" in payload:
            try:
                minutes = int(payload["lateMinutes"])
            except (TypeError, ValueError):
                minutes = -1
            if minutes < 0 or minutes > 240:
                return Response(
                    {
                        "success": False,
                        "message": "lateMinutes must be a whole number between 0 and 240.",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            config.late_minutes = minutes
        # Staff late grace (super-admin only — the Payroll card owns it).
        # Deliberately its own value: a teacher's late time does not have to
        # match the students'. Counted from the school start.
        if "staffLateMinutes" in payload:
            try:
                minutes = int(payload["staffLateMinutes"])
            except (TypeError, ValueError):
                minutes = -1
            if minutes < 0 or minutes > 240:
                return Response(
                    {
                        "success": False,
                        "message": "staffLateMinutes must be a whole number between 0 and 240.",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            config.staff_late_minutes = minutes
        # Per-person staff timing (super-admin only — the Payroll card owns
        # it). On: each teacher's own base time counts for late; off: the
        # school start counts for everyone.
        if "staffOwnTimes" in payload:
            config.staff_own_times = bool(payload["staffOwnTimes"])
        # Staff late → hajira cut (super-admin only — the Payroll card owns
        # it). 0 = no late cut; N = every N late days cuts one day's pay on
        # the monthly sheet, repeating in N-day blocks.
        if "staffLateDaysPerCut" in payload:
            try:
                days = int(payload["staffLateDaysPerCut"])
            except (TypeError, ValueError):
                days = -1
            if days < 0 or days > 31:
                return Response(
                    {
                        "success": False,
                        "message": "staffLateDaysPerCut must be a whole number between 0 and 31.",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            config.staff_late_days_per_cut = days
        # Which late days feed that cut: any days in the month (default) or
        # only consecutive ones. Unknown values are refused, never stored.
        if "staffLateCutMode" in payload:
            valid_modes = {value for value, _ in SystemConfig.StaffLateCutMode.choices}
            if payload["staffLateCutMode"] not in valid_modes:
                return Response(
                    {
                        "success": False,
                        "message": "staffLateCutMode must be 'month' or 'consecutive'.",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            config.staff_late_cut_mode = payload["staffLateCutMode"]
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
        # Validated against the choices instead of stored as given: an unknown
        # mode would leave every send reading garbage. Refused with a 400
        # rather than silently dropped, so the caller learns the write did not
        # happen.
        if "resultSmsMode" in payload:
            valid_modes = {value for value, _ in SystemConfig.ResultSmsMode.choices}
            if payload["resultSmsMode"] not in valid_modes:
                return Response(
                    {
                        "success": False,
                        "message": "resultSmsMode must be one of: " + ", ".join(sorted(valid_modes)) + ".",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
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
            except (TypeError, ValueError):
                minutes = -1
            if minutes < 0:
                return Response(
                    {
                        "success": False,
                        "message": "cardCooldownMinutes must be a whole number (0 or more).",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            config.card_cooldown_minutes = minutes
        # Auto day close (super-admin only): when on, each working day is
        # closed automatically — school end + these minutes — and students
        # with no row are stamped absent. Off keeps the manual button only.
        if "autoCloseEnabled" in payload:
            config.auto_close_enabled = bool(payload["autoCloseEnabled"])
        if "autoCloseMinutes" in payload:
            try:
                minutes = int(payload["autoCloseMinutes"])
            except (TypeError, ValueError):
                minutes = -1
            if minutes < 0 or minutes > 720:
                return Response(
                    {
                        "success": False,
                        "message": "autoCloseMinutes must be a whole number between 0 and 720.",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            config.auto_close_minutes = minutes
        # Staff day close (super-admin only, Payroll card): its own switch,
        # never tied to the student one above.
        if "staffAutoCloseEnabled" in payload:
            config.staff_auto_close_enabled = bool(payload["staffAutoCloseEnabled"])
        if "staffAutoCloseMinutes" in payload:
            try:
                minutes = int(payload["staffAutoCloseMinutes"])
            except (TypeError, ValueError):
                minutes = -1
            if minutes < 0 or minutes > 720:
                return Response(
                    {
                        "success": False,
                        "message": "staffAutoCloseMinutes must be a whole number between 0 and 720.",
                        "errors": {},
                    },
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            config.staff_auto_close_minutes = minutes
        # Global student late fee rule (stored in finance.LateFeeRule, not on
        # SystemConfig, so class/section overrides share one table/validation).
        late_fee_keys = (
            "lateFeeEnabled",
            "lateFeeAmount",
            "lateFeeFreeDays",
            "lateFeeMonthlyCap",
            "lateFeeEffectiveFrom",
        )
        if any(key in payload for key in late_fee_keys):
            from finance.late_fees import save_late_fee_rule

            data = {}
            if "lateFeeEnabled" in payload:
                data["isEnabled"] = payload["lateFeeEnabled"]
            if "lateFeeAmount" in payload:
                data["amountPerLate"] = payload["lateFeeAmount"]
            if "lateFeeFreeDays" in payload:
                data["freeLateDays"] = payload["lateFeeFreeDays"]
            if "lateFeeMonthlyCap" in payload:
                data["monthlyCap"] = payload["lateFeeMonthlyCap"]
            if "lateFeeEffectiveFrom" in payload:
                data["effectiveFrom"] = payload["lateFeeEffectiveFrom"]
            try:
                save_late_fee_rule(data, user=user)
            except ValueError as exc:
                return Response(
                    {"success": False, "message": str(exc), "errors": {}},
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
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
        enabled = resolve_enabled_modules(enabled_module_keys())
        config = SystemConfig.objects.filter(pk=1).first()
        return ok(
            {
                "modules": enabled,
                "examEntryMode": getattr(config, "exam_entry_mode", "admin"),
                "examCombinedSitting": bool(getattr(config, "exam_combined_sitting", False)),
                "staffOwnTimes": bool(getattr(config, "staff_own_times", False)),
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
        enabled = resolve_enabled_modules(enabled_module_keys())
        return ok(self._data(enabled), message="Module entitlement retrieved")

    def put(self, request):
        requested = request.data.get("enabledModules")
        if not isinstance(requested, list):
            # Nothing to write: answer the same resolved view the GET does
            # instead of failing a read-back with a 400.
            return ok(
                self._data(resolve_enabled_modules(enabled_module_keys())),
                message="Module entitlement retrieved",
            )

        valid_keys = set(all_module_keys())
        if not valid_keys:
            # No catalog means migrations/seed never ran. Accepting the write
            # would filter every key out and silently "suspend" the institute;
            # refuse it with something the operator can act on instead.
            return Response(
                {
                    "success": False,
                    "message": (
                        "The module catalogue is empty. Run migrations (or "
                        "seed_school) on the server first."
                    ),
                    "errors": {},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        keys = [str(k) for k in requested]
        unknown = sorted({k for k in keys if k not in valid_keys})
        if unknown:
            # A key the frontend knows but this database does not is almost
            # always a missed migration. Dropping it silently was why a toggle
            # could look like it "did nothing"; name it instead.
            return Response(
                {
                    "success": False,
                    "message": (
                        "Unknown module key(s): "
                        + ", ".join(unknown)
                        + ". Run migrations on the server first."
                    ),
                    "errors": {"enabledModules": unknown},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        enabled = resolve_enabled_modules(list(dict.fromkeys(keys)))
        sub = active_subscription()
        if sub is None:
            # Older installs were seeded without a Subscription row: the read
            # fails open (every catalog key counts as enabled), but there was
            # nothing to write a lock into, so every toggle answered "No active
            # subscription found". Create the row on the first edit, seeded
            # with the state the caller sent.
            Subscription.objects.create(
                status=Subscription.Status.ACTIVE, enabled_modules=enabled
            )
        else:
            sub.enabled_modules = enabled
            sub.save()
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
        reads these lists. Writing is the super admin's while the Settings
        module is locked or the platform has switched the admin filter page
        off for this centre; otherwise anyone signed in may write, as before.
        Fee-only rows bypass this check entirely (see _subject_write_exempt):
        the fee setup edits them through this same view, so locking Settings
        must not lock fee configuration.
        """
        if getattr(request.user, "is_superadmin", False):
            return True
        if not module_enabled("settings"):
            return False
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


def my_students(user):
    from students.models import Student, student_pks

    ids = child_refs_for(user)
    # No fallback: a parent with no linked children sees none — leaking the
    # first students of the school would be a data breach, not a convenience.
    if not ids:
        return Student.objects.none()
    return Student.objects.filter(pk__in=student_pks(ids))


class ReportsOverviewView(EnvelopeMixin, APIView):
    """Dashboard aggregates (collections, dues, counts) — finance data.

    Phase-12 audit: this view had no role rule, so any signed-in account
    (teacher/parent/monitor) could read the institute's money picture by
    calling the API directly. The dashboard screens that consume it are
    management-only, so the endpoint is management-only too.

    Despite the name, this endpoint feeds the admin dashboard (the Reports
    PAGE composes the module-gated data endpoints itself), so it stays
    outside the ``reports`` module's lock — locking Reports must not blank
    the core dashboard.
    """

    permission_classes = [IsManagementRole]

    def get(self, request):
        from academics.models import Section, Unit
        from attendance.models import StudentAttendance
        from exams.models import Exam, ResultEntry
        from finance.models import Payment
        from staff.models import Teacher
        from students.models import Student
        from django.db.models import Count, Q

        now = local_today()
        month_labels = []
        for i in range(5, -1, -1):
            year = now.year
            month = now.month - i
            while month < 1:
                month += 12
                year -= 1
            key = f"{year}-{month:02d}"
            month_labels.append({"key": key, "label": MONTH_LABELS[month - 1]})

        import datetime as _dt

        payments_qs = Payment.objects.all()
        # One grouped query for the six-month trend, one for the fee-type mix
        # and one aggregate for the whole ledger (used to be 6 + full-row scan
        # + 3 separate SUM/COUNT queries).
        first_year, first_month = (int(p) for p in month_labels[0]["key"].split("-"))
        range_start = _dt.date(first_year, first_month, 1)
        range_end = _dt.date(now.year, now.month, 1) + _dt.timedelta(days=32)
        range_end = range_end.replace(day=1) - _dt.timedelta(days=1)
        monthly_rows = (
            payments_qs.filter(payment_date__gte=range_start, payment_date__lte=range_end)
            .values("payment_date__year", "payment_date__month")
            .annotate(total=Sum("paid"))
        )
        month_totals = {}
        for row in monthly_rows:
            year_part = row["payment_date__year"]
            month_part = row["payment_date__month"]
            if year_part and month_part:
                month_totals[f"{year_part}-{int(month_part):02d}"] = row["total"] or 0
        collected_by_month = [
            {
                "month": label["key"],
                "label": label["label"],
                "amount": round(float(month_totals.get(label["key"]) or 0)),
            }
            for label in month_labels
        ]

        fee_totals = {}
        fee_counts = {}
        fee_rows = (
            payments_qs.filter(payment_date__gte=range_start, payment_date__lte=range_end)
            .values("fee_type")
            .annotate(amount=Sum("paid"), count=Count("pk"))
        )
        for row in fee_rows:
            key = row["fee_type"] or "other"
            fee_totals[key] = fee_totals.get(key, 0.0) + float(row["amount"] or 0)
            fee_counts[key] = fee_counts.get(key, 0) + int(row["count"] or 0)
        collected_by_fee_type = [
            {"feeType": key, "amount": round(value), "count": fee_counts.get(key, 0)}
            for key, value in fee_totals.items()
        ]
        collected_by_fee_type.sort(key=lambda x: x["amount"], reverse=True)

        finance_totals = payments_qs.aggregate(
            total_paid=Sum("paid"),
            total_due=Sum("due"),
            outstanding_count=Count("pk", filter=Q(due__gt=0)),
        )
        finance = {
            "collected": round(float(finance_totals["total_paid"] or 0)),
            "due": round(float(finance_totals["total_due"] or 0)),
            "outstandingCount": finance_totals["outstanding_count"] or 0,
            "byFeeType": collected_by_fee_type,
        }

        unit_map = {u.public_id: u.label for u in Unit.objects.all()}
        section_map = {s.public_id: s.label for s in Section.objects.all()}

        unit_ids = list(
            Student.objects.exclude(unit__public_id="").values_list("unit__public_id", flat=True).distinct()
        )
        unit_ids = [c for c in unit_ids if c]

        attendance_stats = (
            StudentAttendance.objects.exclude(status__in=["leave", "holiday"])
            .values("unit__public_id", "section__public_id", "section__label")
            .annotate(
                total=Count("id"),
                present=Count("id", filter=Q(status__in=["present", "late"])),
            )
            .order_by("unit__public_id", "section__label")
        )
        attendance_rate = []
        seen = set()
        for row in attendance_stats:
            unit_id = row["unit__public_id"]
            section_id = row["section__public_id"]
            label = row["section__label"]
            if not unit_id:
                continue
            key = (unit_id, section_id)
            if key in seen:
                continue
            seen.add(key)
            total = row["total"]
            present = row["present"]
            cls_label = unit_map.get(unit_id, unit_id)
            sec_name = label or (section_map.get(section_id, section_id) if section_id else "")
            grp_label = f"{cls_label} — {sec_name}" if sec_name else cls_label
            attendance_rate.append({
                "unitId": unit_id,
                "sectionId": section_id or "",
                "classLabel": cls_label,
                "sectionLabel": section_id or "",
                "groupLabel": grp_label,
                "percentage": round((present / total) * 100) if total else 0,
                "markedDays": total,
                "presentDays": present,
            })

        pass_rate_by_unit = []
        published_exams = list(
            Exam.objects.filter(status=Exam.Status.PUBLISHED).select_related("unit").prefetch_related("entries")
        )
        exams_by_unit = {}
        for ex in published_exams:
            u_id = ex.unit.public_id if ex.unit else None
            if u_id:
                exams_by_unit.setdefault(u_id, []).append(ex)

        for unit_id in unit_ids:
            total = 0
            passing = 0
            exams = exams_by_unit.get(unit_id, [])
            for result in exams:
                pass_marks = float(result.pass_marks) or 0
                full_marks = float(result.full_marks) or 0
                for entry in result.entries.all():
                    marks = float(entry.marks_obtained) or 0
                    total += 1
                    if marks >= pass_marks and (full_marks == 0 or marks / full_marks >= 0.4):
                        passing += 1
            pass_rate_by_unit.append({
                "unitId": unit_id,
                "classLabel": unit_map.get(unit_id, unit_id),
                "percentage": round((passing / total) * 100) if total else 0,
                "exams": len(exams),
            })

        student_totals = Student.objects.aggregate(
            total=Count("pk"),
            active=Count("pk", filter=Q(status="active")),
            due=Sum("due_amount"),
        )
        students_total = student_totals["total"] or 0
        active_students = student_totals["active"] or 0
        active_teachers = Teacher.objects.filter(status="active").count()
        collected_this_month = collected_by_month[-1]["amount"] if collected_by_month else 0
        present_today = StudentAttendance.objects.filter(
            date=now.isoformat(), status__in=["present", "late"]
        ).count()
        dues_amount = round(float(student_totals["due"] or 0))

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