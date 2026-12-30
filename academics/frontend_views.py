"""Frontend-facing routines + meta endpoints (bare routes, envelope-wrapped)."""

from datetime import datetime

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.status import HTTP_400_BAD_REQUEST
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from core.api import EnvelopeMixin, as_datetime_iso, ok
from core.permissions import ModuleGatePermission
from core.school import alias_params, error
from staff.models import Teacher
from students.permissions import IsManagementStaffOrReadOnly

from .models import AcademicSession, Section, Department, Unit, Routine, Subject

DAY_MAP = {
    "saturday": "Sat",
    "sunday": "Sun",
    "monday": "Mon",
    "tuesday": "Tue",
    "wednesday": "Wed",
    "thursday": "Thu",
    "friday": "Fri",
}
DAY_MAP_REV = {v: k for k, v in DAY_MAP.items()}


def parse_day(value):
    if not value:
        return None
    day = DAY_MAP.get(str(value).strip().lower())
    if day is None:
        short = str(value).strip()[:3].title()
        if short in DAY_MAP_REV:
            day = short
    return day


def parse_time(value):
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%I:%M %p", "%H:%M", "%I%p"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


def format_time(value):
    if not value:
        return ""
    return datetime(2000, 1, 1, value.hour, value.minute).strftime("%I:%M %p")


def parse_hours(payload):
    """(start, end, error) from startTime/endTime keys — blank clears a side."""
    start_raw = str(payload.get("startTime") or "").strip()
    end_raw = str(payload.get("endTime") or "").strip()
    start_t = parse_time(start_raw) if start_raw else None
    end_t = parse_time(end_raw) if end_raw else None
    if start_raw and not start_t:
        return None, None, "Start time must be HH:MM."
    if end_raw and not end_t:
        return None, None, "End time must be HH:MM."
    return start_t, end_t, ""


def parse_late_minutes(payload):
    """(minutes, error) from the lateMinutes key — blank clears to inherit.

    Blank/absent returns (None, "") — the class then follows the school-wide
    grace. Callers check "lateMinutes" in payload themselves to tell an
    untouched key from an explicit clear.
    """
    raw = payload.get("lateMinutes")
    if raw is None or str(raw).strip() == "":
        return None, ""
    try:
        minutes = int(raw)
    except (TypeError, ValueError):
        return None, "Late after must be a whole number of minutes (0-240)."
    if minutes < 0 or minutes > 240:
        return None, "Late after must be a whole number of minutes (0-240)."
    return minutes, ""


def section_timing_updates(payload, unit, section=None):
    """Validate/collect section timing keys present in ``payload``.

    Returns ``(updates, error)`` where ``updates`` only contains keys the
    caller actually sent. Blank startTime/endTime/lateMinutes clears that
    override so the section inherits from its class (and school). The
    effective range is validated against the class fallback too, so a section
    cannot end before the inherited class start (or vice versa).
    """
    updates = {}
    start = section.start_time if section is not None else None
    end = section.end_time if section is not None else None
    if "startTime" in payload:
        raw = str(payload.get("startTime") or "").strip()
        if raw:
            parsed = parse_time(raw)
            if not parsed:
                return None, "Start time must be HH:MM."
            start = parsed
        else:
            start = None
        updates["start_time"] = start
    if "endTime" in payload:
        raw = str(payload.get("endTime") or "").strip()
        if raw:
            parsed = parse_time(raw)
            if not parsed:
                return None, "End time must be HH:MM."
            end = parsed
        else:
            end = None
        updates["end_time"] = end
    eff_start = start or unit.start_time
    eff_end = end or unit.end_time
    if not eff_start or not eff_end:
        # Match the attendance resolver, which falls back to school-wide
        # timings when the class leaves a side blank.
        from attendance.holidays import school_times

        s_raw, e_raw = school_times()
        if not eff_start:
            eff_start = parse_time(s_raw)
        if not eff_end:
            eff_end = parse_time(e_raw)
    if eff_start and eff_end and eff_end <= eff_start:
        return None, "End time must be after start time."
    if "lateMinutes" in payload:
        late_minutes, late_err = parse_late_minutes(payload)
        if late_err:
            return None, late_err
        updates["late_minutes"] = late_minutes
    return updates, ""


def find_clash(unit, section, day, start, end, room, teachers, routine_type, exclude=None, date=None):
    # Room/teacher clash is physical: a class period and an exam sitting can
    # never share a room or a teacher at overlapping times. Exam sittings sit
    # on one concrete date, so two exam rows only clash when their dates match
    # — the same weekday next week is a different sitting, not a double booking.
    qs = Routine.objects.filter(unit=unit, day=day, status="active")
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    new_ids = {t.pk for t in teachers if t is not None}
    for existing in qs:
        estart, eend = existing.start_time, existing.end_time
        if not estart or not eend:
            continue
        if end <= estart or eend <= start:
            continue
        if (
            routine_type == "exam"
            and existing.routine_type == "exam"
            and date
            and existing.date
            and existing.date != date
        ):
            continue
        same_room = bool(room and existing.room and room.strip().lower() == existing.room.strip().lower())
        same_section = bool(section and existing.section_id == section.pk)
        busy_ids = {existing.teacher_id} | set(existing.extra_teachers or [])
        # extra_teachers stores public ids while teacher_id is numeric: compare
        # both ways so a clash is caught whichever side the id sits on.
        same_teacher = bool(new_ids) and (
            existing.teacher_id in new_ids
            or busy_ids & {t.public_id for t in teachers if t is not None}
        )
        if same_section:
            return (
                f"Section already has a class on {DAY_MAP_REV.get(day, day).title()} "
                f"from {format_time(estart)}–{format_time(eend)} ({existing.subject.label})."
            )
        if same_room:
            return (
                f'Room "{room}" is already booked on {DAY_MAP_REV.get(day, day).title()} '
                f"from {format_time(estart)}–{format_time(eend)} ({existing.subject.label})."
            )
        if same_teacher:
            return (
                f"Teacher is already booked on {DAY_MAP_REV.get(day, day).title()} "
                f"from {format_time(estart)}–{format_time(eend)} ({existing.subject.label})."
            )
    return ""


def teacher_public_ids(fields):
    """Every teacher a built routine row covers — primary + extra, as public ids."""
    ids = set(fields.get("extra_teachers") or [])
    teacher = fields.get("teacher")
    if teacher is not None:
        ids.add(teacher.public_id)
    return ids


def find_batch_clash(fields, built):
    """Two rows saved in one batch must not double-book each other.

    The DB checks run each payload against rows already saved, so rows inside
    one batch would otherwise slip through: the first is not saved yet when
    the second is validated.
    """
    for index, old in enumerate(built):
        if (
            fields["routine_type"] == "exam"
            and old["routine_type"] == "exam"
            and fields.get("date")
            and old.get("date")
            and fields["date"] != old["date"]
        ):
            continue
        if fields["day"] != old["day"]:
            continue
        if fields["end_time"] <= old["start_time"] or old["end_time"] <= fields["start_time"]:
            continue
        reasons = []
        if (
            fields["room"]
            and old["room"]
            and fields["room"].strip().lower() == old["room"].strip().lower()
        ):
            reasons.append("same room")
        if fields["section"] and old["section"] and fields["section"].pk == old["section"].pk:
            reasons.append("same section")
        new_ids = teacher_public_ids(fields)
        if new_ids and new_ids & teacher_public_ids(old):
            reasons.append("same teacher")
        if reasons:
            return f"overlaps row {index + 1} in this batch ({', '.join(reasons)})."
    return ""


class RoutineFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    unitId = serializers.SerializerMethodField()
    sectionId = serializers.SerializerMethodField()
    subject = serializers.SerializerMethodField()
    subjects = serializers.SerializerMethodField()
    teacherId = serializers.SerializerMethodField()
    teacherIds = serializers.SerializerMethodField()
    room = serializers.CharField()
    title = serializers.CharField(required=False, allow_blank=True, default="")
    day = serializers.SerializerMethodField()
    startTime = serializers.SerializerMethodField()
    endTime = serializers.SerializerMethodField()
    date = serializers.SerializerMethodField()
    status = serializers.ChoiceField(choices=Routine.Status.choices)
    routineType = serializers.CharField(source="routine_type")
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.public_id or f"rtn_{obj.pk}"

    def get_unitId(self, obj):
        return obj.unit.public_id

    def get_sectionId(self, obj):
        return obj.section.public_id if obj.section else ""

    def get_subject(self, obj):
        return obj.subject.label

    def get_subjects(self, obj):
        return obj.subject_labels

    def get_teacherId(self, obj):
        return obj.teacher.public_id if obj.teacher else ""

    def get_teacherIds(self, obj):
        return obj.teacher_ids

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # School keys beside the coaching ones for the Vue frontend.
        data["classId"] = data.get("unitId") or ""
        section = data.get("sectionId") or data.get("batchId") or ""
        data["sectionId"] = section or None
        data["subjectId"] = obj.subject.public_id if obj.subject else None
        data["subjectLabel"] = (obj.subject.label if obj.subject else "")
        data["teacherName"] = obj.teacher.name if obj.teacher else (obj.teacher_name or "")
        data["teacherId"] = data.get("teacherId") or None
        return data

    def get_day(self, obj):
        # Contract: short weekday code ("Sat"), the only shape the Vue
        # frontend compares (WEEK_DAYS) and sends back (parse_day).
        return obj.day

    def get_startTime(self, obj):
        return format_time(obj.start_time)

    def get_endTime(self, obj):
        return format_time(obj.end_time)

    def get_date(self, obj):
        return obj.date.isoformat() if obj.date else ""

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)


class RoutineViewSet(EnvelopeMixin, ModelViewSet):
    queryset = Routine.objects.select_related("unit", "section", "subject", "teacher")
    serializer_class = RoutineFrontSerializer
    lookup_field = "public_id"
    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get_queryset(self):
        qs = self.queryset.all()
        params = alias_params(self.request.query_params)
        if params.get("unitId"):
            qs = qs.filter(unit__public_id=params["unitId"])
        if params.get("batchId"):
            qs = qs.filter(section__public_id=params["batchId"])
        if params.get("teacherId"):
            qs = qs.filter(
                Q(teacher__public_id=params["teacherId"])
                | Q(extra_teachers__contains=params["teacherId"])
            )
        if params.get("day"):
            day = parse_day(params["day"])
            if day:
                qs = qs.filter(day=day)
        if params.get("routineType"):
            qs = qs.filter(routine_type=params["routineType"])
        return qs.order_by("day", "start_time")

    def list(self, request, *args, **kwargs):
        return ok(
            RoutineFrontSerializer(self.get_queryset(), many=True).data,
            message="Routines retrieved",
        )

    def _build(self, request, instance=None, day_override=None):
        payload = request.data
        return self._build_from_payload(payload, instance=instance, day_override=day_override)

    def _build_from_payload(self, payload, instance=None, day_override=None):
        payload = alias_params(payload)
        # School key styles: one subject label, one teacher id.
        if payload.get("subjectLabel") and not payload.get("subjects"):
            payload["subjects"] = [payload["subjectLabel"]]
        if payload.get("subjectId") and not payload.get("subjects"):
            subject_row = Subject.objects.filter(public_id=payload["subjectId"]).first()
            if subject_row:
                payload["subjects"] = [subject_row.label]
        if payload.get("teacherId") and not payload.get("teacherIds"):
            payload["teacherIds"] = [payload["teacherId"]]
        unit = Unit.objects.filter(
            public_id=payload.get("unitId", "")
        ).first()
        if not unit:
            return None, "Class not found"
        section = None
        if payload.get("batchId"):
            section = Section.objects.filter(public_id=payload["batchId"]).first()
            if not section:
                return None, "Section not found"
            if section.unit_id != unit.id:
                return None, "Section does not belong to this class"
        # Teachers are often assigned later (or several invigilate one exam),
        # so an empty list is a slot waiting for teachers, not an error.
        pids = payload.get("teacherIds")
        if not isinstance(pids, list) or not pids:
            single = str(payload.get("teacherId") or "").strip()
            pids = [single] if single else []
        seen_pids = []
        for pid in pids:
            pid = str(pid or "").strip()
            if pid and pid not in seen_pids:
                seen_pids.append(pid)
        teachers = []
        for pid in seen_pids:
            row = Teacher.objects.filter(public_id=pid).first()
            if not row:
                return None, "Teacher not found"
            teachers.append(row)
        teacher = teachers[0] if teachers else None
        extra_teacher_ids = [t.public_id for t in teachers[1:]]
        # Free-text fallback while Teachers & Staff is off: with no teacher
        # rows the form sends the typed name instead of an id.
        teacher_name = str(payload.get("teacherName") or "").strip()[:255]
        labels = payload.get("subjects")
        if not isinstance(labels, list) or not labels:
            single = str(payload.get("subject") or "").strip()
            labels = [single] if single else []
        labels = [str(label).strip() for label in labels if str(label).strip()]
        if not labels:
            return None, "At least one subject is required."
        seen = []
        for label in labels:
            if label not in seen:
                seen.append(label)
        subject = None
        for label in seen:
            # Match inside this class first — a bare-label match borrows a
            # same-named subject from another class and typo duplicates pile up.
            row = Subject.objects.filter(unit=unit, label__iexact=label).first()
            if not row:
                row = Subject.objects.create(
                    label=label,
                    category="subject",
                    unit=unit,
                    unit_name=unit.label,
                )
            if subject is None:
                subject = row
        extras = [label for label in seen if label.lower() != subject.label.lower()]
        day = parse_day(day_override) if day_override else parse_day(payload.get("day"))
        start = parse_time(payload.get("startTime"))
        end = parse_time(payload.get("endTime"))
        if not start:
            return None, "Start time is required."
        if not end:
            return None, "End time is required."
        if end <= start:
            return None, "End time must be after start time."
        room = str(payload.get("room") or "").strip()
        routine_type = str(payload.get("routineType") or "class").strip().lower()
        if routine_type not in ("class", "exam"):
            return None, "routineType must be class or exam."
        status_value = str(payload.get("status") or "active").strip().lower()
        if status_value not in ("active", "inactive"):
            return None, "status must be active or inactive."
        title = str(payload.get("title", "") or "").strip()
        exam_date = None
        if routine_type == "class":
            if not day:
                return None, "Day is required."
            # Class periods live inside the class's own hours (falling back to
            # the school-wide timings in Settings). Exams can run past them
            # (evening/model-test sittings), so only class rows are fenced in.
            from attendance.holidays import class_times

            s_raw, e_raw = class_times(unit, section=section)
            s_lim, e_lim = parse_time(s_raw), parse_time(e_raw)
            if s_lim and start < s_lim:
                return None, f"Class starts {s_raw}: period cannot begin before that."
            if e_lim and end > e_lim:
                return None, f"Class ends {e_raw}: period cannot run past that."
        else:
            if not title:
                return None, "Exam name is required."
            if len(seen) > 1:
                from core.models import SystemConfig

                config = SystemConfig.objects.filter(pk=1).first()
                if not bool(getattr(config, "exam_combined_sitting", False)):
                    return None, "Combined sittings are off: keep one subject per exam sitting."
            raw_date = str(payload.get("date", "") or "").strip()[:10]
            if not raw_date:
                return None, "Exam date is required."
            try:
                from datetime import date as _date
                exam_date = _date.fromisoformat(raw_date)
            except ValueError:
                return None, "Exam date must be YYYY-MM-DD."
            # The date is the single source of truth for an exam sitting: the
            # weekday always follows it and the payload's day is ignored, so a
            # stale form value can never block a legitimate date.
            day = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][exam_date.weekday()]
        clash = find_clash(
            unit, section, day, start, end, room, teachers, routine_type,
            exclude=instance, date=exam_date,
        )
        if clash:
            return None, clash
        fields = {
            "unit": unit,
            "section": section,
            "subject": subject,
            "extra_subjects": extras,
            "teacher": teacher,
            "teacher_name": "" if teachers else teacher_name,
            "extra_teachers": extra_teacher_ids,
            "room": room,
            "title": title,
            "day": day,
            "date": exam_date,
            "start_time": start,
            "end_time": end,
            "status": status_value,
            "routine_type": routine_type,
        }
        return fields, None

    def create(self, request, *args, **kwargs):
        payload = request.data if isinstance(request.data, dict) else {}
        if "entries" in payload:
            # Exam routine builder: one payload carries every sitting of the
            # series. Each row is validated against the DB and then against
            # the rows already built in this batch, and all are saved
            # atomically so a bad last row cannot leave half a routine behind.
            entries = payload.get("entries")
            routine_type = str(payload.get("routineType") or "class").strip().lower()
            if routine_type != "exam":
                return Response(
                    {
                        "success": False,
                        "message": "Batch entries are only supported for exam routines.",
                        "errors": {},
                    },
                    status=HTTP_400_BAD_REQUEST,
                )
            if not isinstance(entries, list) or not entries:
                return Response(
                    {"success": False, "message": "At least one exam row is required.", "errors": {}},
                    status=HTTP_400_BAD_REQUEST,
                )
            built: list[dict] = []
            for index, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    return Response(
                        {"success": False, "message": f"Row {index + 1}: invalid entry.", "errors": {}},
                        status=HTTP_400_BAD_REQUEST,
                    )
                merged = {**payload, **entry}
                merged.pop("entries", None)
                fields, clash = self._build_from_payload(merged)
                if not clash:
                    clash = find_batch_clash(fields, built)
                if clash:
                    return Response(
                        {"success": False, "message": f"Row {index + 1}: {clash}", "errors": {}},
                        status=HTTP_400_BAD_REQUEST,
                    )
                built.append(fields)
        else:
            raw_days = payload.get("days")
            if isinstance(raw_days, list) and raw_days:
                # One class held on several weekdays, same time/teacher/room:
                # save once, fan out to one row per day. Validate everything
                # first so a clash on one day does not leave a half-saved set.
                seen_days: list[str] = []
                for raw in raw_days:
                    parsed = parse_day(raw)
                    if parsed and parsed not in seen_days:
                        seen_days.append(parsed)
                if not seen_days:
                    return Response(
                        {"success": False, "message": "Pick at least one day.", "errors": {}},
                        status=HTTP_400_BAD_REQUEST,
                    )
                built = []
                for day in seen_days:
                    fields, clash = self._build_from_payload(payload, day_override=day)
                    if clash:
                        day_label = DAY_MAP_REV.get(day, day)
                        return Response(
                            {
                                "success": False,
                                "message": f"{day_label}: {clash}",
                                "errors": {},
                            },
                            status=HTTP_400_BAD_REQUEST,
                        )
                    built.append(fields)
            else:
                fields, clash = self._build_from_payload(payload)
                if clash:
                    return Response(
                        {"success": False, "message": clash, "errors": {}},
                        status=HTTP_400_BAD_REQUEST,
                    )
                built = [fields]
        try:
            with transaction.atomic():
                objs = [Routine.objects.create(**fields) for fields in built]
        except IntegrityError:
            return Response(
                {"success": False, "message": "This slot is already taken (same class, room, day and start).", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        return ok(
            RoutineFrontSerializer(objs, many=True).data,
            message=f"{len(objs)} routine entries created",
            status=201,
        )

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        fields, clash = self._build(request, instance=instance)
        if clash:
            return Response(
                {"success": False, "message": clash, "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        for key, value in fields.items():
            setattr(instance, key, value)
        try:
            instance.save()
        except IntegrityError:
            return Response(
                {"success": False, "message": "This slot is already taken (same class, room, day and start).", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        return ok(RoutineFrontSerializer(instance).data, message="Routine updated")

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.delete()
        return ok(None, message="Routine deleted")


def _new_public_id(prefix):
    import uuid

    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def apply_late_fee_rule_payload(payload, *, unit=None, section=None, user=None):
    """Apply the optional ``lateFeeRule`` key from a class/section update.

    ``null`` or ``{"inherit": true}`` clears this scope's override so it
    inherits again; an object with rule fields creates/updates the override.
    Returns an error message ('' on success).
    """
    if "lateFeeRule" not in payload:
        return ""
    from finance.late_fees import clear_late_fee_override, save_late_fee_rule

    raw = payload.get("lateFeeRule")
    if raw is None or (
        isinstance(raw, dict)
        and str(raw.get("inherit") or "").strip().lower() in ("1", "true", "yes", "on")
    ):
        clear_late_fee_override(unit=unit, section=section)
        return ""
    if not isinstance(raw, dict):
        return "lateFeeRule must be an object or null."
    try:
        save_late_fee_rule(raw, unit=unit, section=section, user=user)
    except ValueError as exc:
        return str(exc)
    return ""


def _class_late_fee_rule(unit):
    from finance.late_fees import serialize_late_fee_rule
    from finance.models import LateFeeRule

    # Use the prefetched reverse cache on list endpoints (no N+1 queries).
    cached = getattr(unit, "_prefetched_objects_cache", {}).get("late_fee_rules")
    if cached is not None:
        rule = next((r for r in cached if r.section_id is None), None)
    else:
        rule = LateFeeRule.objects.filter(unit=unit, section__isnull=True).first()
    return serialize_late_fee_rule(rule)


def _section_late_fee_rule(section):
    from finance.late_fees import serialize_late_fee_rule
    from finance.models import LateFeeRule

    cached = getattr(section, "_prefetched_objects_cache", {}).get("late_fee_rules")
    if cached is not None:
        rule = next(iter(cached), None)
    else:
        rule = LateFeeRule.objects.filter(section=section).first()
    return serialize_late_fee_rule(rule)


def serialize_class(unit):
    from core.school import unit_session_id

    return {
        "id": unit.public_id,
        "sessionId": unit_session_id(unit),
        "label": unit.label,
        "sortOrder": unit.sort_order,
        "hasDepartments": unit.has_departments,
        "startTime": unit.start_time.strftime("%H:%M") if unit.start_time else "",
        "endTime": unit.end_time.strftime("%H:%M") if unit.end_time else "",
        "lateMinutes": unit.late_minutes,
        "lateFeeRule": _class_late_fee_rule(unit),
    }


def serialize_department(department):
    return {
        "id": department.public_id,
        "classId": department.unit.public_id if department.unit else "",
        "label": department.label,
        "isActive": department.is_active,
    }


def serialize_section(section):
    return {
        "id": section.public_id,
        "classId": section.unit.public_id if section.unit else "",
        "label": section.label,
        "isActive": section.is_active,
        "startTime": section.start_time.strftime("%H:%M") if section.start_time else "",
        "endTime": section.end_time.strftime("%H:%M") if section.end_time else "",
        "lateMinutes": section.late_minutes,
        "lateFeeRule": _section_late_fee_rule(section),
    }


SUBJECT_CATEGORY_MAP = {1: "subject", 2: "admission", 3: "other"}


def serialize_subject(subject):
    department = getattr(subject, "department", None)
    return {
        "id": subject.public_id,
        "classId": subject.unit.public_id if subject.unit else None,
        "departmentId": department.public_id if department else None,
        "department": department.label if department else "",
        "label": subject.label,
        "category": SUBJECT_CATEGORY_MAP.get(subject.status, "subject"),
        "amount": float(subject.amount or 0),
    }


def serialize_session(session):
    from core.api import as_date_iso

    student_count = getattr(session, "student_count", None)
    if student_count is None:
        student_count = session.enrollments.count()
    return {
        "id": session.public_id or f"ses_{session.pk}",
        "label": session.label,
        "startDate": as_date_iso(session.start_date),
        "endDate": as_date_iso(session.end_date),
        "isCurrent": bool(session.is_current),
        "studentCount": student_count,
    }


class MetaClassesView(EnvelopeMixin, APIView):
    """Classes are global — one "Class 6" for every session, never duplicated
    per year. A stray sessionId in the query/body is ignored (kept accepted so
    older clients do not break)."""

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request, public_id=None):
        if public_id is not None:
            # The detail URL carries put/delete/post only (never GET).
            return self.http_method_not_allowed(request)
        qs = Unit.objects.prefetch_related("late_fee_rules")
        return ok(
            [serialize_class(c) for c in qs.order_by("sort_order", "label")],
            message="Classes retrieved",
        )

    @staticmethod
    def _move(request, public_id):
        unit = Unit.objects.filter(public_id=public_id).first()
        if not unit:
            return error("Class not found.", status=404)
        direction = str((request.data or {}).get("direction") or "").strip().lower()
        if direction not in ("up", "down"):
            return error("Direction must be 'up' or 'down'.")
        with transaction.atomic():
            ordered = list(Unit.objects.order_by("sort_order", "label"))
            index = next(i for i, u in enumerate(ordered) if u.pk == unit.pk)
            target = index - 1 if direction == "up" else index + 1
            if target < 0:
                return ok(serialize_class(unit), message="Already at the top")
            if target >= len(ordered):
                return ok(serialize_class(unit), message="Already at the bottom")
            ordered[index], ordered[target] = ordered[target], ordered[index]
            for position, u in enumerate(ordered, start=1):
                if u.sort_order != position:
                    u.sort_order = position
                    u.save(update_fields=["sort_order"])
        return ok(serialize_class(unit), message="Class moved")

    @staticmethod
    def _reorder(request):
        ids = (request.data or {}).get("ids")
        if not isinstance(ids, list) or not ids:
            return error("ids must be a non-empty list.")
        ids = [str(i) for i in ids]
        units = {u.public_id: u for u in Unit.objects.filter(public_id__in=ids)}
        if len(units) != len(set(ids)):
            return error("One or more classes not found.", status=404)
        with transaction.atomic():
            for position, pid in enumerate(ids, start=1):
                unit = units[pid]
                if unit.sort_order != position:
                    unit.sort_order = position
                    unit.save(update_fields=["sort_order"])
            position = len(ids)
            for unit in Unit.objects.exclude(public_id__in=ids).order_by("sort_order", "label"):
                position += 1
                if unit.sort_order != position:
                    unit.sort_order = position
                    unit.save(update_fields=["sort_order"])
        return ok(
            [
                serialize_class(c)
                for c in Unit.objects.prefetch_related("late_fee_rules").order_by(
                    "sort_order", "label"
                )
            ],
            message="Classes reordered",
        )

    def post(self, request, public_id=None):
        if public_id == "reorder":
            return self._reorder(request)
        if public_id:
            return self._move(request, public_id)
        payload = alias_params(request.data)
        label = str(payload.get("label") or "").strip()
        if not label:
            return error("Class label is required.")
        if Unit.objects.filter(label__iexact=label).exists():
            return error("This class already exists.")
        sort_order = None
        if payload.get("sortOrder") not in (None, ""):
            try:
                sort_order = int(payload["sortOrder"])
            except (TypeError, ValueError):
                return error("Sort order must be a number.")
            if sort_order < 0:
                return error("Sort order must be a number.")
        explicit_order = sort_order is not None
        if sort_order is None:
            # No explicit position: append at the end of the ladder.
            last = (
                Unit.objects.order_by("-sort_order")
                .values_list("sort_order", flat=True)
                .first()
                or 0
            )
            sort_order = last + 1
        raw_sections = payload.get("sections")
        section_names = []
        if raw_sections not in (None, ""):
            if not isinstance(raw_sections, list):
                return error("Sections must be a list of names.")
            seen = set()
            for raw in raw_sections:
                name = str(raw or "").strip()
                if not name or name.lower() in seen:
                    continue
                seen.add(name.lower())
                section_names.append(name)
        raw_departments = payload.get("departments")
        department_names = []
        if raw_departments not in (None, ""):
            if not isinstance(raw_departments, list):
                return error("Departments must be a list of names.")
            seen = set()
            for raw in raw_departments:
                name = str(raw or "").strip()
                if not name or name.lower() in seen:
                    continue
                seen.add(name.lower())
                department_names.append(name)
        start_t = end_t = None
        if "startTime" in payload or "endTime" in payload:
            start_t, end_t, err = parse_hours(payload)
            if err:
                return error(err)
            if start_t and end_t and end_t <= start_t:
                return error("End time must be after start time.")
        late_minutes, late_err = parse_late_minutes(payload)
        if late_err:
            return error(late_err)
        with transaction.atomic():
            if explicit_order:
                # Picked position = insert: classes at/below the spot step one
                # rung down so the new class takes the slot.
                Unit.objects.filter(sort_order__gte=sort_order).update(
                    sort_order=F("sort_order") + 1
                )
            unit = Unit.objects.create(
                label=label,
                public_id=_new_public_id("cls"),
                sort_order=sort_order,
                has_departments=bool(payload.get("hasDepartments")) or bool(department_names),
                start_time=start_t,
                end_time=end_t,
                late_minutes=late_minutes,
            )
            for name in section_names:
                Section.objects.create(unit=unit, label=name)
            for name in department_names:
                Department.objects.create(unit=unit, label=name)
        return ok(serialize_class(unit), message="Class created", status=201)

    def put(self, request, public_id=None):
        unit = Unit.objects.filter(public_id=public_id).first()
        if not unit:
            return error("Class not found.", status=404)
        payload = alias_params(request.data)
        if "label" in payload:
            label = str(payload["label"] or "").strip()
            if not label:
                return error("Class label is required.")
            if Unit.objects.filter(label__iexact=label).exclude(pk=unit.pk).exists():
                return error("This class already exists.")
            unit.label = label
        if "sortOrder" in payload:
            try:
                sort_order = int(payload["sortOrder"])
            except (TypeError, ValueError):
                return error("Sort order must be a number.")
            if sort_order < 0:
                return error("Sort order must be a number.")
            unit.sort_order = sort_order
        if "hasDepartments" in payload:
            unit.has_departments = bool(payload["hasDepartments"])
        if "startTime" in payload or "endTime" in payload:
            start_t, end_t, err = parse_hours(payload)
            if err:
                return error(err)
            eff_start = start_t if "startTime" in payload else unit.start_time
            eff_end = end_t if "endTime" in payload else unit.end_time
            if eff_start and eff_end and eff_end <= eff_start:
                return error("End time must be after start time.")
            unit.start_time = eff_start
            unit.end_time = eff_end
        if "lateMinutes" in payload:
            late_minutes, late_err = parse_late_minutes(payload)
            if late_err:
                return error(late_err)
            unit.late_minutes = late_minutes
        with transaction.atomic():
            unit.save()
            rule_err = apply_late_fee_rule_payload(
                payload, unit=unit, user=getattr(request, "user", None)
            )
            if rule_err:
                transaction.set_rollback(True)
                return error(rule_err)
        return ok(serialize_class(unit), message="Class updated")

    def delete(self, request, public_id=None):
        unit = Unit.objects.filter(public_id=public_id).first()
        if not unit:
            return error("Class not found.", status=404)
        if unit.students.exists():
            return error("Cannot delete: students exist in this class.")
        unit.sections.all().delete()
        unit.delete()
        return ok(None, message="Class removed")


class MetaDepartmentsView(EnvelopeMixin, APIView):
    """Departments/groups inside one class (Science, Arts, Commerce)."""

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request, public_id=None):
        if public_id is not None:
            # The detail URL carries put/delete/post only (never GET).
            return self.http_method_not_allowed(request)
        params = alias_params(request.query_params)
        qs = Department.objects.select_related("unit").all()
        if params.get("unitId"):
            qs = qs.filter(unit__public_id=params["unitId"])
        return ok(
            [serialize_department(d) for d in qs.order_by("label")],
            message="Departments retrieved",
        )

    def post(self, request):
        payload = alias_params(request.data)
        label = str(payload.get("label") or "").strip()
        if not label:
            return error("Department label is required.")
        unit = Unit.objects.filter(public_id=str(payload.get("unitId") or "")).first()
        if not unit:
            return error("Class not found.")
        if Department.objects.filter(unit=unit, label__iexact=label).exists():
            return error("This department already exists in the class.")
        department = Department.objects.create(unit=unit, label=label, is_active=True)
        if not unit.has_departments:
            unit.has_departments = True
            unit.save(update_fields=["has_departments"])
        return ok(serialize_department(department), message="Department created", status=201)

    def delete(self, request, public_id=None):
        department = Department.objects.filter(public_id=public_id).first()
        if not department:
            return error("Department not found.", status=404)
        if department.students.exists():
            return error("Cannot delete: students exist in this department.")
        department.delete()
        return ok(None, message="Department removed")


class MetaSectionsView(EnvelopeMixin, APIView):
    """Sections of a class (A, B, C… or themed names like Rose)."""

    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request, public_id=None):
        if public_id is not None:
            # The detail URL carries put/delete/post only (never GET).
            return self.http_method_not_allowed(request)
        params = alias_params(request.query_params)
        qs = Section.objects.select_related("unit").prefetch_related("late_fee_rules")
        if params.get("unitId"):
            qs = qs.filter(unit__public_id=params["unitId"])
        if str(params.get("withStudents") or "").lower() in ("1", "true", "yes"):
            # Only sections that actually hold students — empty shells
            # (created ahead or left behind) stay out of filter dropdowns.
            qs = qs.filter(students__isnull=False).distinct()
        return ok(
            [serialize_section(b) for b in qs.order_by("label")],
            message="Sections retrieved",
        )

    def post(self, request):
        payload = alias_params(request.data)
        label = str(payload.get("label") or "").strip()
        if not label:
            return error("Section label is required.")
        unit = Unit.objects.filter(public_id=str(payload.get("unitId") or "")).first()
        if not unit:
            return error("Class not found.")
        if Section.objects.filter(unit=unit, label__iexact=label).exists():
            return error("This section already exists in the class.")
        timing, timing_err = section_timing_updates(payload, unit)
        if timing_err:
            return error(timing_err)
        section = Section.objects.create(
            unit=unit, label=label, is_active=True, **timing
        )
        return ok(serialize_section(section), message="Section created", status=201)

    def put(self, request, public_id=None):
        section = (
            Section.objects.select_related("unit")
            .filter(public_id=public_id)
            .first()
        )
        if not section:
            return error("Section not found.", status=404)
        payload = alias_params(request.data)
        if "label" in payload:
            label = str(payload.get("label") or "").strip()
            if not label:
                return error("Section label is required.")
            if (
                Section.objects.filter(unit=section.unit, label__iexact=label)
                .exclude(pk=section.pk)
                .exists()
            ):
                return error("This section already exists in the class.")
            section.label = label
        timing, timing_err = section_timing_updates(
            payload, section.unit, section=section
        )
        if timing_err:
            return error(timing_err)
        apply_to_all = str(
            payload.get("applyToAll") or payload.get("applyToAllSections") or ""
        ).strip().lower() in ("1", "true", "yes", "on")
        applied = 1
        with transaction.atomic():
            for key, value in timing.items():
                setattr(section, key, value)
            section.save()
            rule_err = apply_late_fee_rule_payload(
                payload,
                unit=section.unit,
                section=section,
                user=getattr(request, "user", None),
            )
            if rule_err:
                transaction.set_rollback(True)
                return error(rule_err)
            if apply_to_all:
                # Same timing for every section of this class in one atomic
                # save: the common case where all sections share one shift.
                fields = timing or {
                    "start_time": section.start_time,
                    "end_time": section.end_time,
                    "late_minutes": section.late_minutes,
                }
                siblings = Section.objects.filter(unit=section.unit).exclude(
                    pk=section.pk
                )
                if siblings.exists():
                    siblings.update(**fields)
                    applied = siblings.count() + 1
        message = (
            f"Timing applied to all {applied} sections"
            if apply_to_all
            else "Section updated"
        )
        return ok(serialize_section(section), message=message)

    def delete(self, request, public_id=None):
        section = Section.objects.filter(public_id=public_id).first()
        if not section:
            return error("Section not found.", status=404)
        if section.students.exists():
            return error("Cannot delete: students exist in this section.")
        section.delete()
        return ok(None, message="Section removed")


class MetaSessionsView(EnvelopeMixin, APIView):
    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    @staticmethod
    def _truthy(value):
        return str(value or "").strip().lower() in ("1", "true", "yes", "on")

    def get(self, request, public_id=None):
        if public_id is not None:
            # The detail URL carries put/delete/post only (never GET).
            return self.http_method_not_allowed(request)
        sessions = AcademicSession.objects.annotate(
            student_count=Count("enrollments")
        )
        return ok(
            [serialize_session(s) for s in sessions],
            message="Sessions retrieved",
        )

    def post(self, request):
        payload = request.data if isinstance(request.data, dict) else dict(request.data)
        label = str(payload.get("label") or "").strip()
        if not label:
            return error("Session label is required.")
        if AcademicSession.objects.filter(label=label).exists():
            return error("This session already exists.")
        make_current = self._truthy(payload.get("isCurrent"))
        if not make_current and not AcademicSession.objects.filter(
            is_current=True
        ).exists():
            # The first session is the current one by default; otherwise a
            # fresh install would admit students without any history row.
            make_current = True
        with transaction.atomic():
            if make_current:
                AcademicSession.objects.update(is_current=False)
            session = AcademicSession.objects.create(
                label=label,
                start_date=payload.get("startDate") or None,
                end_date=payload.get("endDate") or None,
                is_current=make_current,
            )
        return ok(serialize_session(session), message="Session created", status=201)

    def put(self, request, public_id=None):
        session = AcademicSession.objects.filter(public_id=public_id).first()
        if not session:
            return error("Session not found.", status=404)
        payload = request.data if isinstance(request.data, dict) else dict(request.data)
        with transaction.atomic():
            if "label" in payload:
                label = str(payload["label"] or "").strip()
                if not label:
                    return error("Session label is required.")
                if AcademicSession.objects.filter(label=label).exclude(pk=session.pk).exists():
                    return error("This session already exists.")
                session.label = label
            if "startDate" in payload:
                session.start_date = payload["startDate"] or None
            if "endDate" in payload:
                session.end_date = payload["endDate"] or None
            if "isCurrent" in payload:
                make_current = self._truthy(payload.get("isCurrent"))
                if make_current:
                    AcademicSession.objects.exclude(pk=session.pk).update(
                        is_current=False
                    )
                session.is_current = make_current
            session.save()
        return ok(serialize_session(session), message="Session updated")

    def delete(self, request, public_id=None):
        session = AcademicSession.objects.filter(public_id=public_id).first()
        if not session:
            return error("Session not found.", status=404)
        if session.enrollments.exists():
            return error(
                "This session has student enrollment history and cannot be deleted."
            )
        # Classes no longer hang off sessions, so an unused year record is safe
        # to remove. A session with any enrollment row is history and stays.
        session.delete()
        return ok(None, message="Session removed")


class MetaSubjectsView(EnvelopeMixin, APIView):
    permission_classes = [IsManagementStaffOrReadOnly, ModuleGatePermission]

    def get(self, request, public_id=None):
        """Every subject, carrying the class it belongs to.

        Subject labels repeat across classes -- "English" is taught in more than
        one -- so a bare list of names gave an editor three identical rows and no
        way to tell which one they were picking. The unit travels with the name so
        the caller can say so.
        """
        if public_id is not None:
            # The detail URL carries put/delete/post only (never GET).
            return self.http_method_not_allowed(request)
        params = alias_params(request.query_params)
        subjects = (
            Subject.objects.filter(
                is_active=True, category="subject", status=Subject.FeeType.SUBJECT
            )
            .select_related("unit", "department")
            .order_by("label", "unit__label")
        )
        if params.get("unitId"):
            subjects = subjects.filter(unit__public_id=params["unitId"])
        if params.get("departmentId"):
            subjects = subjects.filter(department__public_id=params["departmentId"])
        return ok([serialize_subject(s) for s in subjects], message="Subjects retrieved")

    def post(self, request):
        payload = alias_params(request.data)
        label = str(payload.get("label") or "").strip()
        if not label:
            return error("Subject label is required.")
        unit = None
        if payload.get("unitId"):
            unit = Unit.objects.filter(public_id=payload["unitId"]).first()
            if not unit:
                return error("Class not found.")
        department = None
        if payload.get("departmentId"):
            department = Department.objects.filter(
                public_id=payload["departmentId"]
            ).first()
            if not department:
                return error("Department not found.")
            if unit and department.unit_id != unit.id:
                return error("Department does not belong to this class.")
            unit = unit or department.unit
        subject = Subject.objects.create(
            label=label,
            category="subject",
            unit=unit,
            unit_name=unit.label if unit else "",
            department=department,
            status=Subject.FeeType.SUBJECT,
            is_active=True,
        )
        return ok(serialize_subject(subject), message="Subject created", status=201)

    def delete(self, request, public_id=None):
        subject = Subject.objects.filter(public_id=public_id).first()
        if not subject:
            return error("Subject not found.", status=404)
        subject.delete()
        return ok(None, message="Subject removed")