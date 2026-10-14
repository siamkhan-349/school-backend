"""Frontend-facing routines + meta endpoints (bare routes, envelope-wrapped)."""

from datetime import datetime

from django.db import IntegrityError
from django.db.models import Q
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.status import HTTP_400_BAD_REQUEST
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from core.api import EnvelopeMixin, as_datetime_iso, ok
from core.school import alias_params, error
from staff.models import Teacher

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


def find_clash(unit, section, day, start, end, room, teachers, routine_type, exclude=None):
    # Room/teacher clash is physical: a class period and an exam sitting can
    # never share a room or a teacher at overlapping times, so both types
    # are checked together (routine_type kept in the signature for callers).
    qs = Routine.objects.filter(unit=unit, day=day, status="active")
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    new_ids = {t.pk for t in teachers if t is not None}
    for existing in qs:
        estart, eend = existing.start_time, existing.end_time
        if not estart or not eend:
            continue
        if not (end <= estart or eend <= start):
            same_room = bool(room and existing.room and room.strip().lower() == existing.room.strip().lower())
            busy_ids = {existing.teacher_id} | set(existing.extra_teachers or [])
            # extra_teachers stores public ids while teacher_id is numeric: compare
            # both ways so a clash is caught whichever side the id sits on.
            same_teacher = bool(new_ids) and (
                existing.teacher_id in new_ids
                or busy_ids & {t.public_id for t in teachers if t is not None}
            )
            if same_room or same_teacher:
                if same_room:
                    return (
                        f'Room "{room}" is already booked on {DAY_MAP_REV.get(day, day)} '
                        f"from {format_time(estart)}–{format_time(eend)} ({existing.subject.label})."
                    )
                return (
                    f"Teacher already has a class on {DAY_MAP_REV.get(day, day)} "
                    f"from {format_time(estart)}–{format_time(eend)} ({existing.subject.label})."
                )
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
        data["teacherName"] = (obj.teacher.name if obj.teacher else "")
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
            single = str(payload.get("teacherId", "")).strip()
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
        labels = payload.get("subjects")
        if not isinstance(labels, list) or not labels:
            single = str(payload.get("subject", "")).strip()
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
        if not day or not start:
            return None, "Day and start time are required."
        if not end:
            return None, "End time is required."
        if end <= start:
            return None, "End time must be after start time."
        room = str(payload.get("room", "")).strip()
        routine_type = str(payload.get("routineType", "class")).strip().lower()
        if routine_type not in ("class", "exam"):
            return None, "routineType must be class or exam."
        if routine_type == "class":
            # Class periods live inside school hours (Settings). Exams can
            # run past them (evening/model-test sittings), so only class rows
            # are fenced in.
            from attendance.holidays import school_times
            s_raw, e_raw = school_times()
            s_lim, e_lim = parse_time(s_raw), parse_time(e_raw)
            if s_lim and start < s_lim:
                return None, f"Class starts {s_raw}: period cannot begin before school time."
            if e_lim and end > e_lim:
                return None, f"School ends {e_raw}: period cannot run past school time."
        status_value = str(payload.get("status", "active")).strip().lower()
        if status_value not in ("active", "inactive"):
            return None, "status must be active or inactive."
        title = str(payload.get("title", "") or "").strip()
        exam_date = None
        if routine_type == "exam":
            if not title:
                return None, "Exam name is required."
            raw_date = str(payload.get("date", "") or "").strip()[:10]
            if not raw_date:
                return None, "Exam date is required."
            try:
                from datetime import date as _date
                exam_date = _date.fromisoformat(raw_date)
            except ValueError:
                return None, "Exam date must be YYYY-MM-DD."
            # Weekday always follows the date — a hand-passed day that
            # disagrees with it is a typo, not a second opinion.
            derived = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][exam_date.weekday()]
            if day and day != derived:
                return None, f"Day mismatch: {raw_date} is a {DAY_MAP_REV.get(derived, derived)}."
            day = derived
        clash = find_clash(
            unit, section, day, start, end, room, teachers, routine_type, exclude=instance
        )
        if clash:
            return None, clash
        fields = {
            "unit": unit,
            "section": section,
            "subject": subject,
            "extra_subjects": extras,
            "teacher": teacher,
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
        raw_days = payload.get("days")
        if isinstance(raw_days, list) and raw_days:
            # One class held on several weekdays, same time/teacher/room: save
            # once, fan out to one row per day. Validate everything first so a
            # clash on one day does not leave a half-saved set behind.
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
            built: list[dict] = []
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
        try:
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
        fields, clash = self._build(request)
        if clash:
            return Response(
                {"success": False, "message": clash, "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        try:
            obj = Routine.objects.create(**fields)
        except IntegrityError:
            return Response(
                {"success": False, "message": "This slot is already taken (same class, room, day and start).", "errors": {}},
                status=HTTP_400_BAD_REQUEST,
            )
        return ok(RoutineFrontSerializer(obj).data, message="Routine created", status=201)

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


def serialize_class(unit):
    from core.school import unit_session_id

    return {
        "id": unit.public_id,
        "sessionId": unit_session_id(unit),
        "label": unit.label,
        "hasDepartments": unit.has_departments,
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

    return {
        "id": session.public_id or f"ses_{session.pk}",
        "label": session.label,
        "startDate": as_date_iso(session.start_date),
        "endDate": as_date_iso(session.end_date),
        "isActive": session.is_active,
    }


class MetaClassesView(EnvelopeMixin, APIView):
    """Classes are global — one "Class 6" for every session, never duplicated
    per year. A stray sessionId in the query/body is ignored (kept accepted so
    older clients do not break)."""

    def get(self, request):
        qs = Unit.objects.all()
        return ok([serialize_class(c) for c in qs.order_by("label")], message="Classes retrieved")

    def post(self, request):
        payload = alias_params(request.data)
        label = str(payload.get("label") or "").strip()
        if not label:
            return error("Class label is required.")
        if Unit.objects.filter(label__iexact=label).exists():
            return error("This class already exists.")
        unit = Unit.objects.create(
            label=label,
            public_id=_new_public_id("cls"),
            has_departments=bool(payload.get("hasDepartments")),
        )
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
        if "hasDepartments" in payload:
            unit.has_departments = bool(payload["hasDepartments"])
        unit.save()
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

    def get(self, request):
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


class MetaBatchesView(EnvelopeMixin, APIView):
    def get(self, request):
        include_inactive = request.query_params.get("includeInactive") == "true"
        qs = Section.objects.select_related("unit").filter(is_active=True)
        if include_inactive:
            qs = Section.objects.select_related("unit").all()
        data = [
            {
                "id": s.public_id,
                "name": s.label,
                "unitId": s.unit.public_id if s.unit else "",
                "isActive": s.is_active,
            }
            for s in qs
        ]
        return ok(data, message="Sections retrieved")


class MetaSectionsView(EnvelopeMixin, APIView):
    """Sections of a class (A, B, C…)."""

    def get(self, request):
        params = alias_params(request.query_params)
        qs = Section.objects.select_related("unit").all()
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
        if Section.objects.filter(unit=unit, label=label).exists():
            return error("This section already exists in the class.")
        section = Section.objects.create(unit=unit, label=label, is_active=True)
        return ok(serialize_section(section), message="Section created", status=201)

    def delete(self, request, public_id=None):
        section = Section.objects.filter(public_id=public_id).first()
        if not section:
            return error("Section not found.", status=404)
        if section.students.exists():
            return error("Cannot delete: students exist in this section.")
        section.delete()
        return ok(None, message="Section removed")


class MetaSessionsView(EnvelopeMixin, APIView):
    def get(self, request):
        return ok(
            [serialize_session(s) for s in AcademicSession.objects.all()],
            message="Sessions retrieved",
        )

    def post(self, request):
        payload = request.data if isinstance(request.data, dict) else dict(request.data)
        label = str(payload.get("label") or "").strip()
        if not label:
            return error("Session label is required.")
        if AcademicSession.objects.filter(label=label).exists():
            return error("This session already exists.")
        session = AcademicSession.objects.create(
            label=label,
            start_date=payload.get("startDate") or None,
            end_date=payload.get("endDate") or None,
            is_active=False,
        )
        return ok(serialize_session(session), message="Session created", status=201)

    def put(self, request, public_id=None):
        session = AcademicSession.objects.filter(public_id=public_id).first()
        if not session:
            return error("Session not found.", status=404)
        payload = request.data if isinstance(request.data, dict) else dict(request.data)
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
        session.save()
        return ok(serialize_session(session), message="Session updated")

    def delete(self, request, public_id=None):
        session = AcademicSession.objects.filter(public_id=public_id).first()
        if not session:
            return error("Session not found.", status=404)
        # Sessions are plain year records now — classes no longer hang off
        # them, so there is nothing that blocks a delete.
        session.delete()
        return ok(None, message="Session removed")


class MetaSubjectsView(EnvelopeMixin, APIView):
    def get(self, request):
        """Every subject, carrying the class it belongs to.

        Subject labels repeat across classes -- "English" is taught in more than
        one -- so a bare list of names gave an editor three identical rows and no
        way to tell which one they were picking. The unit travels with the name so
        the caller can say so.
        """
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