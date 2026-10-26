"""Frontend-facing attendance API (bare routes, envelope-wrapped)."""

from django.db.models.functions import TruncMonth
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.viewsets import GenericViewSet, ModelViewSet

from academics.models import Unit
from core.api import EnvelopeMixin, as_datetime_iso, ok
from core.permissions import ModuleGatePermission
from core.school import alias_params, error
from students.models import Student, student_pks
from students.permissions import (
    IsAdminWriteOrReadOnly,
    IsManagementRole,
    IsStaffWriteOrReadOnly,
    IsTapAllowed,
)

from .models import StaffAttendance, StudentAttendance


def student_day_record(student, day, unit=None):
    """The single daily row for a student, shared by taps and sheet saves.

    The card reader and the roster save both key on (student, date) — with
    ``section`` stored purely as the student's snapshot — so a morning punch
    and a later "All sections" sheet save always merge into one row.

    Returns ``(record, created)`` so callers can tell a fresh row from a
    merged save (bulk save reports 201 only when something was created).
    """
    record = (
        StudentAttendance.objects.filter(student=student, date=day)
        .order_by("pk")
        .first()
    )
    created = False
    if record is None:
        record = StudentAttendance.objects.create(
            student=student,
            unit=unit or student.unit,
            section=student.section,
            date=day,
            status=StudentAttendance.Status.PRESENT,
        )
        created = True
    return record, created


class StudentAttendanceFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    studentId = serializers.SerializerMethodField()
    studentName = serializers.SerializerMethodField()
    roll = serializers.SerializerMethodField()
    unitId = serializers.SerializerMethodField()
    classLabel = serializers.SerializerMethodField()
    classStart = serializers.SerializerMethodField()
    sectionId = serializers.SerializerMethodField()
    sectionLabel = serializers.SerializerMethodField()
    date = serializers.DateField(format="%Y-%m-%d")
    status = serializers.ChoiceField(choices=StudentAttendance.Status.choices)
    entryTime = serializers.TimeField(source="entry_time", format="%H:%M", required=False, allow_null=True)
    exitTime = serializers.TimeField(source="exit_time", format="%H:%M", required=False, allow_null=True)
    note = serializers.SerializerMethodField()
    lastAction = serializers.SerializerMethodField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.public_id or f"att_{obj.pk}"

    def get_studentId(self, obj):
        return str(obj.student_id)

    def get_studentName(self, obj):
        return obj.student.name

    def get_roll(self, obj):
        return obj.student.roll

    def get_unitId(self, obj):
        return obj.unit.public_id

    def get_classLabel(self, obj):
        return obj.unit.label

    def get_classStart(self, obj):
        """The record's class start "HH:MM" ("" = the class has no hours)."""
        start = obj.unit.start_time if obj.unit else None
        return start.strftime("%H:%M") if start else ""

    def get_sectionId(self, obj):
        return obj.section.public_id if obj.section else ""

    def get_sectionLabel(self, obj):
        return obj.section.label if obj.section else ""

    def get_note(self, obj):
        return ""

    def get_lastAction(self, obj):
        """The latest card state for this daily row: in -> out.

        One row holds both punches, so an exit time means the newest action
        was an exit; otherwise the row is still waiting on its exit.
        """
        if obj.exit_time:
            return "out"
        if obj.entry_time:
            return "in"
        return ""

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)


def serialize_list(queryset):
    return StudentAttendanceFrontSerializer(queryset, many=True).data


def maybe_tap_sms(kind, student, when_hhmm, day_iso):
    """Guardian SMS on card-tap entry/exit, gated by super-admin toggles.

    Entry → "present + entry time", exit → "exit time". Template bodies come
    from SMS Control (Entry Alert / Exit Alert); missing template or disabled
    toggle = silent skip — a tap must never fail because of SMS.
    """
    try:
        from core.models import SystemConfig
        from sms.models import SmsBalance, SmsMessage, SmsTemplate
        from sms.phone import guardian_phone
        from sms.render import render_body

        config = SystemConfig.objects.filter(pk=1).first()
        if kind == "entry" and not (config and config.entry_sms_enabled):
            return
        if kind == "exit" and not (config and config.exit_sms_enabled):
            return
        want = "entry alert" if kind == "entry" else "exit alert"
        template = (
            SmsTemplate.objects.filter(type="attendance", name__iexact=want).first()
            or SmsTemplate.objects.filter(type="attendance", name__icontains=kind).first()
        )
        if template is None:
            return
        phone, _source = guardian_phone(student, "guardian")
        if not phone:
            return
        variables = {
            "studentName": student.name,
            "roll": "" if student.roll is None else str(student.roll),
            "className": student.unit.label if getattr(student, "unit", None) else "",
            "entryTime": when_hhmm if kind == "entry" else "",
            "exitTime": when_hhmm if kind == "exit" else "",
            "absentDate": day_iso,
        }
        balance = SmsBalance.objects.first()
        if balance and balance.total - balance.used < 1:
            # Same credit rule as the bulk send: no message goes out past the
            # purchased quota. The tap itself still succeeds — a card tap must
            # never fail because of SMS, it just stops alerting.
            return
        sms = SmsMessage.objects.create(
            template=template,
            template_name=template.name,
            template_type=template.type,
            recipient_type="guardian",
            recipient_id=str(student.pk),
            recipient_name=student.name,
            phone=phone,
            message=render_body(template.body, variables),
            status=SmsMessage.Status.SENT,
        )
        from django.utils import timezone as _tz

        sms.sent_at = _tz.now()
        sms.save(update_fields=["sent_at"])
        if balance:
            balance.used = balance.used + 1
            balance.save()
    except Exception:
        pass


class StudentAttendanceViewSet(EnvelopeMixin, ModelViewSet):
    queryset = StudentAttendance.objects.select_related(
        "student", "unit", "section"
    ).order_by("date")
    serializer_class = StudentAttendanceFrontSerializer
    lookup_field = "public_id"

    def get_permissions(self):
        # Card taps come from the RFID agent (front-office tool: staff roles
        # plus the live-display monitor); roster saves and day closing are
        # the admin attendance screens.
        if self.action == "tap":
            return [IsTapAllowed(), ModuleGatePermission()]
        if self.action in ("bulk", "create", "close_day", "update", "destroy"):
            return [IsAdminWriteOrReadOnly(), ModuleGatePermission()]
        return super().get_permissions()

    def get_queryset(self):
        qs = self.queryset.all()
        params = alias_params(self.request.query_params)
        if params.get("date"):
            qs = qs.filter(date=params["date"])
        if params.get("unitId"):
            qs = qs.filter(unit__public_id=params["unitId"])
        if params.get("batchId"):
            qs = qs.filter(section__public_id=params["batchId"])
        if params.get("departmentId"):
            qs = qs.filter(student__department__public_id=params["departmentId"])
        if params.get("studentId"):
            qs = qs.filter(student_id__in=student_pks([params["studentId"]]))
        if params.get("status") in ("present", "absent", "late", "leave", "holiday"):
            qs = qs.filter(status=params["status"])
        if params.get("teacherId"):
            teacher_units = (
                qs.exclude(routines__isnull=True)
                .filter(routines__teacher__public_id=params["teacherId"])
                .distinct()
            )
            del teacher_units
            from staff.models import Teacher

            teacher = Teacher.objects.filter(public_id=params["teacherId"]).first()
            if teacher:
                unit_ids = set(
                    teacher.routines.filter(status="active").values_list(
                        "unit_id", flat=True
                    )
                )
                qs = qs.filter(unit_id__in=unit_ids)
        return qs

    def list(self, request, *args, **kwargs):
        params = alias_params(request.query_params)
        # Live feed contract (dashboard): latest punched records first, capped.
        # `updated_at` moves an existing row to the top when its exit punch
        # lands — ordering by date/id alone would leave that student buried.
        if params.get("limit") and not (params.get("date") and params.get("unitId")):
            try:
                n = max(1, min(int(params["limit"]), 100))
            except (TypeError, ValueError):
                n = 10
            return ok(
                serialize_list(
                    self.get_queryset().order_by("-updated_at", "-date", "-id")[:n]
                ),
                message="Attendance retrieved",
            )
        # Marking screen contract: the whole class roster
        # for the day, each row carrying its saved status (default present).
        if params.get("date") and params.get("unitId"):
            roster = Student.objects.filter(unit__public_id=params["unitId"])
            if params.get("batchId"):
                roster = roster.filter(section__public_id=params["batchId"])
            if params.get("departmentId"):
                roster = roster.filter(department__public_id=params["departmentId"])
            roster = roster.order_by("roll", "name")
            saved = {
                str(a.student_id): a
                for a in self.get_queryset()
            }
            marks = []
            for s in roster:
                rec = saved.get(str(s.pk))
                marks.append(
                    {
                        "studentId": str(s.pk),
                        "status": rec.status if rec else "present",
                        "entryTime": rec.entry_time.strftime("%H:%M") if rec and rec.entry_time else "",
                        "exitTime": rec.exit_time.strftime("%H:%M") if rec and rec.exit_time else "",
                    }
                )
            return ok(marks, message="Attendance retrieved")
        return ok(serialize_list(self.get_queryset()), message="Attendance retrieved")

    def create(self, request, *args, **kwargs):
        return self.bulk(request)

    @action(detail=False, methods=["post"])
    def bulk(self, request):
        from .holidays import holiday_on

        payload = request.data if isinstance(request.data, dict) else dict(request.data)
        payload = alias_params(payload)
        date = payload.get("date")
        unit_id = payload.get("unitId")
        unit = Unit.objects.filter(public_id=unit_id).first()
        if not unit:
            return error("Class not found.")
        entries = payload.get("marks") or payload.get("records") or []
        forced_holiday = ""
        if date:
            import datetime as _dt

            try:
                forced_holiday = holiday_on(_dt.date.fromisoformat(str(date)[:10]))
            except ValueError:
                forced_holiday = ""
        created = []
        created_count = 0
        for entry in entries:
            student = Student.find(entry.get("studentId", ""))
            if not student:
                continue
            status = entry.get("status", "present")
            if forced_holiday and not payload.get("force"):
                # Holidays record themselves: a roster save landing on a
                # weekly/fixed holiday writes holiday for everyone, unless
                # the teacher explicitly forces the sheet through.
                status = StudentAttendance.Status.HOLIDAY
            defaults = {"status": status}
            if status == StudentAttendance.Status.ABSENT:
                defaults["entry_time"] = None
                defaults["exit_time"] = None
            else:
                entry_time = _parse_time(entry.get("entryTime"))
                if entry_time is not None:
                    defaults["entry_time"] = entry_time
                exit_time = _parse_time(entry.get("exitTime"))
                if exit_time is not None:
                    defaults["exit_time"] = exit_time
            record, was_created = student_day_record(student, date, unit=unit)
            created_count += 1 if was_created else 0
            for field, value in defaults.items():
                setattr(record, field, value)
            record.save()
            created.append(record)
        message = "Attendance saved"
        if forced_holiday and not payload.get("force"):
            message = f"{forced_holiday} — marked holiday for everyone."
        return ok(
            {"saved": len(created), "records": serialize_list(created)},
            message=message,
            status=201 if created_count else 200,
        )

    @action(detail=False, methods=["post"], url_path="tap")
    def tap(self, request):
        """Card-reader tap: first read = entry, second read = exit.

        Body {cardId, at?: "HH:MM", date?: "YYYY-MM-DD" (default today)}.
        Status follows the school start time (after start = late); a tap on
        a holiday is refused; a manually-set leave always outranks a tap.
        """
        import datetime as _dt

        from .holidays import class_late_threshold, class_times, holiday_on

        payload = request.data if isinstance(request.data, dict) else {}
        card = str(payload.get("cardId") or "").strip()
        if not card:
            return error("cardId is required.")
        student = Student.objects.filter(card_id=card).first()
        if not student:
            return error("No student has this card.", status=404)
        # Fresh cards stay in "processing" for the super-admin's cooldown:
        # taps inside the window are refused, never recorded.
        try:
            from core.models import SystemConfig as _SysCfg

            _cfg = _SysCfg.objects.filter(pk=1).first()
            cooldown = int(getattr(_cfg, "card_cooldown_minutes", 1) or 0)
        except (TypeError, ValueError):
            cooldown = 1
        if cooldown > 0 and student.card_assigned_at:
            from django.utils import timezone as _tz

            ready_at = student.card_assigned_at + _dt.timedelta(minutes=cooldown)
            now_aware = _tz.now()
            if now_aware < ready_at:
                return error(
                    f"Card for {student.name} was just assigned — still processing. "
                    f"Attendance can be taken after {ready_at.strftime('%H:%M')}.",
                    status=400,
                )
        raw_date = str(payload.get("date") or _dt.date.today().isoformat())[:10]
        try:
            day = _dt.date.fromisoformat(raw_date)
        except ValueError:
            return error("date must be YYYY-MM-DD.")
        label = holiday_on(day)
        if label:
            return error(f"{label} — no attendance today.", status=400)
        raw_at = str(payload.get("at") or "").strip()
        now_time = _parse_time(raw_at) or _dt.datetime.now().time().replace(second=0, microsecond=0)
        start, end = class_times(student.unit)
        late_mark = class_late_threshold(student.unit)
        late = bool(late_mark) and now_time.strftime("%H:%M") >= late_mark
        record, _ = student_day_record(student, day.isoformat(), unit=student.unit)
        entry_hhmm = record.entry_time.strftime("%H:%M") if record.entry_time else ""
        exit_hhmm = record.exit_time.strftime("%H:%M") if record.exit_time else ""
        base_student = {
            "id": str(student.pk),
            "name": student.name,
            "roll": student.roll,
            "classLabel": student.unit.label if student.unit else "",
        }
        if not record.entry_time:
            record.entry_time = now_time
            if record.status != StudentAttendance.Status.LEAVE:
                record.status = (
                    StudentAttendance.Status.LATE if late
                    else StudentAttendance.Status.PRESENT
                )
            record.save()
            tap_kind = "entry"
            message = f"Entry recorded for {student.name}."
            maybe_tap_sms("entry", student, now_time.strftime("%H:%M"), day.isoformat())
        elif end and now_time.strftime("%H:%M") < end:
            # Exit window not open yet (school ends at `end`): repeated
            # reads only confirm the morning entry, never close the day.
            return ok(
                {
                    "tap": "duplicate",
                    "status": record.status,
                    "entryTime": entry_hhmm,
                    "exitTime": exit_hhmm,
                    "student": base_student,
                    "record": StudentAttendanceFrontSerializer(record).data,
                },
                message=f"Entry already recorded for {student.name} ({entry_hhmm}).",
            )
        elif not record.exit_time:
            record.exit_time = now_time
            record.save()
            tap_kind = "exit"
            message = f"Exit recorded for {student.name}."
            maybe_tap_sms("exit", student, now_time.strftime("%H:%M"), day.isoformat())
        else:
            return ok(
                {
                    "tap": "duplicate",
                    "status": record.status,
                    "entryTime": entry_hhmm,
                    "exitTime": exit_hhmm,
                    "student": base_student,
                    "record": StudentAttendanceFrontSerializer(record).data,
                },
                message=f"Exit already recorded for {student.name} ({exit_hhmm}).",
            )
        return ok(
            {
                "tap": tap_kind,
                "status": record.status,
                "entryTime": record.entry_time.strftime("%H:%M") if record.entry_time else "",
                "exitTime": record.exit_time.strftime("%H:%M") if record.exit_time else "",
                "student": {
                    "id": str(student.pk),
                    "name": student.name,
                    "roll": student.roll,
                    "classLabel": student.unit.label if student.unit else "",
                },
                "record": StudentAttendanceFrontSerializer(record).data,
            },
            message=f"{'Entry' if tap_kind == 'entry' else 'Exit'} recorded for {student.name}.",
        )

    @action(detail=False, methods=["post"], url_path="close-day")
    def close_day(self, request):
        """Everyone without a record becomes absent (holiday on holidays).

        Body {date? (default today), unitId? (class), batchId?/sectionId? (section),
        departmentId?}. Existing rows (incl. manual leave) are never touched.
        Run after school end time, or schedule the close_attendance_day
        command nightly.
        """
        import datetime as _dt

        from .holidays import holiday_on

        payload = request.data if isinstance(request.data, dict) else {}
        payload = alias_params(payload)
        raw_date = str(payload.get("date") or _dt.date.today().isoformat())[:10]
        try:
            day = _dt.date.fromisoformat(raw_date)
        except ValueError:
            return error("date must be YYYY-MM-DD.")
        label = holiday_on(day)
        targets = Student.objects.filter(status="active")
        unit_id = str(payload.get("unitId") or "").strip()
        if unit_id:
            targets = targets.filter(unit__public_id=unit_id)
        section_id = str(payload.get("batchId") or "").strip()
        if section_id:
            targets = targets.filter(section__public_id=section_id)
        dept_id = str(payload.get("departmentId") or "").strip()
        if dept_id:
            targets = targets.filter(department__public_id=dept_id)
        absent = holiday = 0
        for student in targets.select_related("unit", "section"):
            if StudentAttendance.objects.filter(student=student, date=day.isoformat()).exists():
                continue
            if label:
                StudentAttendance.objects.create(
                    student=student, unit=student.unit, section=student.section,
                    date=day.isoformat(), status=StudentAttendance.Status.HOLIDAY,
                )
                holiday += 1
            else:
                StudentAttendance.objects.create(
                    student=student, unit=student.unit, section=student.section,
                    date=day.isoformat(), status=StudentAttendance.Status.ABSENT,
                )
                absent += 1
        if label:
            message = f"{label}: {holiday} marked holiday."
        else:
            message = f"Day closed: {absent} absent."
        return ok({"absent": absent, "holiday": holiday}, message=message)

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        if request.data.get("status"):
            instance.status = request.data["status"]
            if instance.status == StudentAttendance.Status.ABSENT:
                instance.entry_time = None
                instance.exit_time = None
            else:
                entry_time = _parse_time(request.data.get("entryTime"))
                if entry_time is not None:
                    instance.entry_time = entry_time
                exit_time = _parse_time(request.data.get("exitTime"))
                if exit_time is not None:
                    instance.exit_time = exit_time
            instance.save()
        return ok(
            StudentAttendanceFrontSerializer(instance).data, message="Attendance updated"
        )

    @action(detail=False, methods=["get"])
    def summary(self, request):
        records = self.queryset.all()
        params = alias_params(request.query_params)
        if params.get("unitId"):
            records = records.filter(unit__public_id=params["unitId"])
        if params.get("batchId"):
            records = records.filter(section__public_id=params["batchId"])
        if params.get("departmentId"):
            records = records.filter(student__department__public_id=params["departmentId"])
        if params.get("from"):
            records = records.filter(date__gte=params["from"])
        if params.get("to"):
            records = records.filter(date__lte=params["to"])

        # School contract: one row per date with a count per status.
        by_date = {}
        for row in records.order_by("-date"):
            key = row.date.isoformat() if hasattr(row.date, "isoformat") else str(row.date)
            agg = by_date.get(key)
            if agg is None:
                agg = {"date": key, "present": 0, "absent": 0, "late": 0, "leave": 0}
                by_date[key] = agg
            if row.status == StudentAttendance.Status.PRESENT:
                agg["present"] += 1
            elif row.status == StudentAttendance.Status.ABSENT:
                agg["absent"] += 1
            elif row.status == StudentAttendance.Status.LATE:
                agg["late"] += 1
            else:
                agg["leave"] += 1
        return ok(list(by_date.values())[:30], message="Attendance summary retrieved")

    @action(detail=False, methods=["get"], url_path="summary-by-student")
    def summary_by_student(self, request):
        """One row per student: present/late/absent/leave/days/percentage.

        Filters: unitId (class), sectionId (section), departmentId, studentId,
        from, to. Leave/holiday stay out of the percentage denominator —
        same rule as the class overview.
        """
        records = self.queryset.select_related("student", "unit", "section").all()
        params = alias_params(request.query_params)
        if params.get("unitId"):
            records = records.filter(unit__public_id=params["unitId"])
        if params.get("batchId"):
            records = records.filter(section__public_id=params["batchId"])
        if params.get("departmentId"):
            records = records.filter(student__department__public_id=params["departmentId"])
        if params.get("studentId"):
            records = records.filter(student_id__in=student_pks([params["studentId"]]))
        if params.get("from"):
            records = records.filter(date__gte=params["from"])
        if params.get("to"):
            records = records.filter(date__lte=params["to"])

        # Roster first: every active student in scope gets a row, even with
        # no records ("no record" on the frontend) — a missing sheet is
        # itself the thing somebody needs to see.
        roster = Student.objects.filter(status="active").select_related("unit")
        if params.get("unitId"):
            roster = roster.filter(unit__public_id=params["unitId"])
        if params.get("batchId"):
            roster = roster.filter(section__public_id=params["batchId"])
        if params.get("departmentId"):
            roster = roster.filter(department__public_id=params["departmentId"])
        if params.get("studentId"):
            roster = roster.filter(pk__in=student_pks([params["studentId"]]))

        agg = {}
        order = []
        for s in roster.order_by("name"):
            sid = str(s.pk)
            agg[sid] = {
                "studentId": sid,
                "studentName": s.name,
                "roll": s.roll,
                "classLabel": s.unit.label if s.unit else "",
                "present": 0,
                "late": 0,
                "absent": 0,
                "leave": 0,
                "total": 0,
                "percentage": 0,
                "hasRecord": False,
            }
            order.append(sid)
        for row in records.order_by("date"):
            sid = str(row.student_id)
            if sid not in agg:
                agg[sid] = {
                    "studentId": sid,
                    "studentName": row.student.name,
                    "roll": row.student.roll,
                    "classLabel": row.unit.label if row.unit else "",
                    "present": 0,
                    "late": 0,
                    "absent": 0,
                    "leave": 0,
                    "total": 0,
                    "percentage": 0,
                    "hasRecord": False,
                }
                order.append(sid)
            agg[sid]["hasRecord"] = True
            status = (row.status or "").lower()
            if status == "present":
                agg[sid]["present"] += 1
            elif status == "late":
                agg[sid]["late"] += 1
            elif status == "absent":
                agg[sid]["absent"] += 1
            else:
                agg[sid]["leave"] += 1
        rows = []
        for sid in order:
            r = agg[sid]
            days = r["present"] + r["late"] + r["absent"]
            r["total"] = days
            r["percentage"] = round(((r["present"] + r["late"]) / days) * 100) if days else 0
            rows.append(r)
        # Worst attendance first; students with no records sort last.
        rows.sort(
            key=lambda r: (0 if r["hasRecord"] else 1, r["percentage"], r["studentName"])
        )
        return ok(rows, message="Student attendance report retrieved")


def _group_by_student(records):
    grouped: dict = {}
    order = []
    for record in records:
        sid = str(record.student_id)
        if sid not in grouped:
            grouped[sid] = []
            order.append(sid)
        grouped[sid].append(record)
    return [(sid, grouped[sid]) for sid in order if grouped[sid]]


class StaffAttendanceFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    staffId = serializers.CharField(source="staff_id")
    staffType = serializers.CharField(source="staff_type")
    staffName = serializers.SerializerMethodField()
    date = serializers.DateField(format="%Y-%m-%d")
    status = serializers.ChoiceField(choices=StaffAttendance.Status.choices)
    entryTime = serializers.TimeField(source="entry_time", format="%H:%M", required=False, allow_null=True)
    exitTime = serializers.TimeField(source="exit_time", format="%H:%M", required=False, allow_null=True)
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.pk

    def get_staffName(self, obj):
        if obj.teacher:
            return obj.teacher.name
        if obj.employee:
            return obj.employee.name
        return obj.staff_id

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # School contract names the teacher id.
        data["teacherId"] = obj.teacher.public_id if obj.teacher else obj.staff_id
        return data

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)


def _serialize_staff(rows):
    return StaffAttendanceFrontSerializer(rows, many=True).data


class StaffAttendanceViewSet(EnvelopeMixin, GenericViewSet):
    queryset = StaffAttendance.objects.select_related("teacher", "employee").order_by(
        "date"
    )
    serializer_class = StaffAttendanceFrontSerializer

    def get_permissions(self):
        if self.action == "tap":
            return [IsStaffWriteOrReadOnly(), ModuleGatePermission()]
        if self.action in ("bulk", "destroy"):
            return [IsAdminWriteOrReadOnly(), ModuleGatePermission()]
        # Phase-12 audit: staff attendance is payroll-adjacent data — reads
        # are management only (superadmin/admin/accountant), not the whole
        # signed-in world.
        return [IsManagementRole(), ModuleGatePermission()]

    def list(self, request, *args, **kwargs):
        from staff.models import Teacher

        qs = self.queryset.all()
        if request.query_params.get("date"):
            qs = qs.filter(date=request.query_params["date"])
        if request.query_params.get("staffId"):
            qs = qs.filter(staff_id=request.query_params["staffId"])
        # Marking screen contract: every teacher for the
        # day, each carrying the saved status + times (default present).
        if request.query_params.get("date") and not request.query_params.get("staffId"):
            def _hhmm(t):
                return t.strftime("%H:%M") if t else ""

            by_id = {}
            for r in qs:
                if r.staff_type == "teacher":
                    by_id[r.staff_id] = r
                if r.teacher:
                    by_id[r.teacher.public_id] = r
            marks = []
            for teacher in Teacher.objects.order_by("name"):
                rec = by_id.get(teacher.public_id)
                marks.append(
                    {
                        "teacherId": teacher.public_id,
                        "status": rec.status if rec else "present",
                        "entryTime": _hhmm(rec.entry_time) if rec else "",
                        "exitTime": _hhmm(rec.exit_time) if rec else "",
                    }
                )
            return ok(marks, message="Staff attendance retrieved")
        return ok(_serialize_staff(qs), message="Staff attendance retrieved")

    @action(detail=False, methods=["get"])
    def monthly(self, request):
        month = request.query_params.get("month", "")
        qs = self.queryset.filter(date__startswith=month[:7]) if len(month) >= 7 else self.queryset.all()
        return ok(_serialize_staff(qs), message="Monthly staff attendance retrieved")

    @action(detail=False, methods=["get"])
    def months(self, request):
        """Every YYYY-MM with at least one staff attendance row, newest first.

        Drives the monthly-report month picker so it only offers months that
        actually have data instead of a free-typed input.
        """
        rows = (
            StaffAttendance.objects.annotate(month=TruncMonth("date"))
            .values_list("month", flat=True)
            .distinct()
            .order_by("-month")
        )
        return ok(
            [m.strftime("%Y-%m") for m in rows if m],
            message="Staff attendance months retrieved",
        )

    @action(detail=False, methods=["post"])
    def bulk(self, request):
        payload = request.data if isinstance(request.data, dict) else dict(request.data)
        date = payload.get("date")
        entries = payload.get("marks") or payload.get("records") or []
        normalized = []
        for entry in entries:
            if isinstance(entry, dict) and "teacherId" in entry and "staffId" not in entry:
                entry = {**entry, "staffId": entry["teacherId"], "staffType": "teacher"}
            normalized.append(entry)
        saved = []
        created_count = 0
        for entry in normalized:
            staff_id = entry.get("staffId", "")
            staff_type = entry.get("staffType", "teacher")
            teacher = None
            employee = None
            if staff_type == "teacher":
                teacher = Teacher_pick(staff_id)
            else:
                employee = Employee_pick(staff_id)
            status = entry.get("status", "present")
            defaults = {"status": status}
            if status == StaffAttendance.Status.ABSENT:
                defaults["entry_time"] = None
                defaults["exit_time"] = None
            else:
                entry_time = _parse_time(entry.get("entryTime"))
                if entry_time is not None:
                    defaults["entry_time"] = entry_time
                exit_time = _parse_time(entry.get("exitTime"))
                if exit_time is not None:
                    defaults["exit_time"] = exit_time
            defaults["teacher"] = teacher
            defaults["employee"] = employee
            record, was_created = StaffAttendance.objects.update_or_create(
                staff_id=staff_id,
                staff_type=staff_type,
                date=date,
                defaults=defaults,
            )
            created_count += 1 if was_created else 0
            saved.append(record)
        return ok(
            {"saved": len(saved), "records": _serialize_staff(saved)},
            message="Staff attendance saved",
            status=201 if created_count else 200,
        )

    def destroy(self, request, *args, **kwargs):
        """Remove one wrong staff row (the bulk save can only rewrite it).

        StaffAttendance carries no public id, so the row is addressed by the
        same triple its unique constraint uses: staff_type/staff_id/date.
        """
        import datetime as _dt

        staff_type = str(kwargs.get("staff_type") or StaffAttendance.StaffType.TEACHER)
        staff_id = str(kwargs.get("staff_id") or "")
        try:
            day = _dt.date.fromisoformat(str(kwargs.get("date") or ""))
        except ValueError:
            return error("date must be YYYY-MM-DD.")
        row = StaffAttendance.objects.filter(
            staff_type=staff_type, staff_id=staff_id, date=day
        ).first()
        if row is None:
            return error("No staff attendance row for that staff/date.", status=404)
        row.delete()
        return ok(None, message="Staff attendance deleted")

    @action(detail=False, methods=["post"], url_path="tap")
    def tap(self, request):
        """Card/finger-reader tap for teachers & staff (separate from students).

        The reader sends an ID either way, so fingers need no extra field.
        Body {cardId, at?: "HH:MM", date?: "YYYY-MM-DD" (default today)}.
        First read = entry, second read = exit.
        """
        import datetime as _dt

        from .holidays import holiday_on, staff_late_threshold, staff_school_end

        payload = request.data if isinstance(request.data, dict) else {}
        card = str(payload.get("cardId") or "").strip()
        if not card:
            return error("cardId is required.")
        from staff.models import Teacher

        teacher = Teacher.objects.filter(card_id=card).first()
        if not teacher:
            return error("No teacher or staff member has this card.", status=404)
        raw_date = str(payload.get("date") or _dt.date.today().isoformat())[:10]
        try:
            day = _dt.date.fromisoformat(raw_date)
        except ValueError:
            return error("date must be YYYY-MM-DD.")
        label = holiday_on(day)
        if label:
            return error(f"{label} — no attendance today.", status=400)
        raw_at = str(payload.get("at") or "").strip()
        now_time = _parse_time(raw_at) or _dt.datetime.now().time().replace(second=0, microsecond=0)
        end = staff_school_end(teacher)
        late_mark = staff_late_threshold(teacher)
        late = bool(late_mark) and now_time.strftime("%H:%M") >= late_mark
        record, _ = StaffAttendance.objects.get_or_create(
            staff_id=teacher.public_id,
            staff_type=StaffAttendance.StaffType.TEACHER,
            date=day.isoformat(),
            defaults={
                "status": StaffAttendance.Status.PRESENT,
                "teacher": teacher,
            },
        )
        if record.teacher_id != teacher.pk:
            record.teacher = teacher
            record.save(update_fields=["teacher"])
        entry_hhmm = record.entry_time.strftime("%H:%M") if record.entry_time else ""
        exit_hhmm = record.exit_time.strftime("%H:%M") if record.exit_time else ""
        base_teacher = {
            "id": teacher.public_id,
            "name": teacher.name,
            "designation": teacher.designation,
            "kind": teacher.kind,
        }
        if not record.entry_time:
            record.entry_time = now_time
            record.status = (
                StaffAttendance.Status.LATE if late
                else StaffAttendance.Status.PRESENT
            )
            record.save()
            tap_kind = "entry"
        elif end and now_time.strftime("%H:%M") < end:
            # Exit window not open yet: repeated reads only confirm entry.
            return ok(
                {
                    "tap": "duplicate",
                    "status": record.status,
                    "entryTime": entry_hhmm,
                    "exitTime": exit_hhmm,
                    "teacher": base_teacher,
                },
                message=f"Entry already recorded for {teacher.name} ({entry_hhmm}).",
            )
        elif not record.exit_time:
            record.exit_time = now_time
            record.save()
            tap_kind = "exit"
        else:
            return ok(
                {
                    "tap": "duplicate",
                    "status": record.status,
                    "entryTime": entry_hhmm,
                    "exitTime": exit_hhmm,
                    "teacher": base_teacher,
                },
                message=f"Exit already recorded for {teacher.name} ({exit_hhmm}).",
            )
        return ok(
            {
                "tap": tap_kind,
                "status": record.status,
                "entryTime": record.entry_time.strftime("%H:%M") if record.entry_time else "",
                "exitTime": record.exit_time.strftime("%H:%M") if record.exit_time else "",
                "teacher": base_teacher,
            },
            message=f"{'Entry' if tap_kind == 'entry' else 'Exit'} recorded for {teacher.name}.",
        )


def _parse_time(value):
    if not value:
        return None
    import datetime

    try:
        return datetime.time.fromisoformat(str(value))
    except ValueError:
        return None


def Teacher_pick(public_id):
    from staff.models import Teacher

    teacher = Teacher.objects.filter(public_id=public_id).first()
    return teacher or Teacher.objects.filter(name=public_id).first()


def Employee_pick(public_id):
    from staff.models import Employee

    employee = Employee.objects.filter(public_id=public_id).first()
    return employee or Employee.objects.filter(name=public_id).first()