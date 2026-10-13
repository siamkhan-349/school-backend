"""Export the live database back into cms_frontend/src/lib/mockData JSON files.

The exact inverse of ``seed_from_mock``: every ``seed_*`` reader must be able
to replay what this writes, so a puller gets ``migrate + seed_from_mock``
and lands on the same data. Mock cross-reference ids are derived from the
database pks (``std_<pk>``, ``omr_<pk>``, ``omt_<pk>``) and shared across all
files through one map, mirroring how the seed resolves them back.

Read-only against the database: it only SELECTs and writes JSON files.
Overwriting the mock files is the destructive part, so ``--dry-run``
validates every id mapping (unit/batch/exam/template/student links must all
resolve exactly) without writing anything.
"""

import json
import os

from django.conf import settings
from django.core.management.base import BaseCommand

from academics.models import Batch, Routine, Subject, Unit
from accounts.models import User
from attendance.models import StaffAttendance, StudentAttendance
from core.models import (
    FilterOption,
    Module,
    PaymentMethod,
    Subscription,
    SystemConfig,
)
from events.models import Event
from exams.models import (
    Exam,
    ExamTemplate,
    ResultEntry,
)
from finance.models import Payment, SalaryRecord
from sms.models import SmsBalance as SmsBalanceSms, SmsMessage, SmsTemplate
from staff.models import Employee, Leave, Teacher
from students.models import Guardian, Student, StudentSubject

DAY_REV = {
    "Sat": "saturday",
    "Sun": "sunday",
    "Mon": "monday",
    "Tue": "tuesday",
    "Wed": "wednesday",
    "Thu": "thursday",
    "Fri": "friday",
}

# Demo password every exported login account uses (also what seed writes when
# a row names no password).
DEMO_PASSWORD = "112233"


def iso(value):
    return value.isoformat() if value else ""


def dt_iso(value):
    return value.isoformat() if value else ""


def dec(value):
    return float(value) if value is not None else 0


class Command(BaseCommand):
    help = "Export live DB rows into mockData JSON files for seed_from_mock."

    def add_arguments(self, parser):
        parser.add_argument(
            "--path",
            dest="path",
            default=None,
            help="Path to the mockData directory.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            dest="dry_run",
            default=False,
            help="Validate all id mappings without writing any file.",
        )

    def get_path(self, options):
        if options.get("path"):
            return options["path"]
        return str(
            settings.BASE_DIR.parent
            / "cms_frontend"
            / "src"
            / "lib"
            / "mockData"
        )

    def write(self, data_dir, name, payload, dry_run):
        if dry_run:
            self.stdout.write(f"  [dry-run] {name}: {len(payload) if isinstance(payload, list) else 'object'}")
            return
        with open(os.path.join(data_dir, name), "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        self.stdout.write(f"  wrote {name}")

    def handle(self, *args, **options):
        data_dir = self.get_path(options)
        dry_run = options["dry_run"]
        if not os.path.isdir(data_dir):
            self.stderr.write(f"mockData directory not found: {data_dir}")
            return

        # ---- shared mock-id maps (must match seed resolution) ----
        students = list(Student.objects.select_related("unit", "batch").order_by("pk"))
        student_mock = {s.pk: f"std_{s.pk}" for s in students}
        exams = list(Exam.objects.select_related("unit", "batch").order_by("pk"))
        exam_mock = {e.pk: f"omr_{e.pk}" for e in exams}
        templates = list(ExamTemplate.objects.order_by("pk"))
        template_mock = {t.pk: f"omt_{t.pk}" for t in templates}

        units = {u.public_id: u for u in Unit.objects.all()}

        # Bare batch values: seed rebuilds public ids as fo_bat_<value>_<unit>,
        # so the value must reproduce the real public id exactly.
        batch_values = {}
        for b in Batch.objects.select_related("unit").all():
            pid = b.public_id
            suffix = f"_{b.unit.public_id}"
            assert pid.endswith(suffix), f"batch public id breaks convention: {pid}"
            middle = pid[: -len(suffix)]
            assert middle.startswith("fo_bat_"), f"batch public id breaks convention: {pid}"
            value = middle[len("fo_bat_"):]
            assert value, f"empty batch value for {pid}"
            assert f"fo_bat_{value}_{b.unit.public_id}" == pid
            batch_values[b.pk] = value

        def batch_value(batch):
            return batch_values[batch.pk] if batch else ""

        # ---- system_config / modules / subscriptions / payment methods ----
        cfg = SystemConfig.objects.first()
        sms_tpl = SmsTemplate.objects.filter(public_id=cfg.result_sms_template_id).first() if cfg and cfg.result_sms_template_id else None
        self.write(data_dir, "system_config.json", {
            "platformName": cfg.platform_name if cfg else "Coaching Management",
            "supportEmail": cfg.support_email if cfg else "",
            "defaultSeatLimit": cfg.default_seat_limit if cfg else 0,
            "inviteOnly": bool(cfg.invite_only) if cfg else False,
            "maintenanceMode": bool(cfg.maintenance_mode) if cfg else False,
            "resultSmsMode": cfg.result_sms_mode if cfg else "after_publish",
            "resultSmsTemplateId": cfg.result_sms_template_id if cfg else "",
            "resultSmsTemplateName": sms_tpl.name if sms_tpl else "",
        }, dry_run)

        self.write(data_dir, "modules.json", [{
            "key": m.key, "name": m.name, "description": m.description or "",
            "category": m.category, "basePrice": dec(m.base_price),
            "discountPercent": dec(m.discount_percent),
            "isMandatory": bool(m.is_mandatory), "dependencies": m.dependencies or [],
            "status": m.status,
        } for m in Module.objects.order_by("pk")], dry_run)

        self.write(data_dir, "subscriptions.json", {"subscriptions": [{
            "status": s.status, "enabledModules": s.enabled_modules or [],
        } for s in Subscription.objects.order_by("pk")]}, dry_run)

        self.write(data_dir, "payment_methods.json", {"methods": [{
            "label": m.label, "type": m.type,
            "accountHolder": m.account_holder or "",
            "accountNumber": m.account_number or "",
            "instructions": m.instructions or "",
            "enabled": bool(m.enabled), "sortOrder": m.sort_order,
        } for m in PaymentMethod.objects.order_by("sort_order", "pk")]}, dry_run)

        # ---- filter options (incl. synthesized batch rows for Batch labels) ----
        filter_rows = [{
            "id": f.public_id, "category": f.category, "label": f.label,
            "value": f.value, "isActive": bool(f.is_active),
        } for f in FilterOption.objects.exclude(category="batch").order_by("pk")]
        for b in Batch.objects.select_related("unit").order_by("pk"):
            filter_rows.append({
                "id": f"fo_bat_{batch_values[b.pk]}",
                "category": "batch",
                "label": b.label,
                "value": batch_values[b.pk],
                "isActive": bool(b.is_active),
            })
        self.write(data_dir, "filter_options.json", filter_rows, dry_run)

        # ---- subjects ----
        self.write(data_dir, "subject.json", [{
            "id": s.public_id, "category": s.category, "label": s.label,
            "unitName": s.unit.label if s.unit else (s.unit_name or ""),
            "amount": dec(s.amount), "status": s.status,
            "isActive": bool(s.is_active),
        } for s in Subject.objects.select_related("unit").order_by("pk")], dry_run)

        # ---- teachers / employees ----
        self.write(data_dir, "teachers.json", [{
            "id": t.public_id, "name": t.name, "phone": t.phone or "",
            "designation": t.designation or "",
            "joiningDate": iso(t.joining_date),
            "salaryType": t.salary_type, "basicSalary": dec(t.basic_salary),
            "status": t.status,
        } for t in Teacher.objects.order_by("pk")], dry_run)

        self.write(data_dir, "employees.json", [{
            "id": e.public_id, "name": e.name, "phone": e.phone or "",
            "address": e.address or "", "role": e.role,
            "joiningDate": iso(e.joining_date),
            "salaryType": e.salary_type, "basicSalary": dec(e.basic_salary),
            "type": e.type,
            "teacherId": e.teacher.public_id if e.teacher else "",
            "status": e.status,
        } for e in Employee.objects.select_related("teacher").order_by("pk")], dry_run)

        # ---- students (+ guardians + subjects + fee) ----
        guardians = {}
        for g in Guardian.objects.select_related("student").all():
            guardians.setdefault(g.student_id, g)
        subjects_by_student = {}
        for ss in StudentSubject.objects.select_related("subject", "student").all():
            subjects_by_student.setdefault(ss.student_id, []).append(ss)
        admission_by_unit = {}
        for s in Subject.objects.filter(status=Subject.FeeType.ADMISSION).all():
            admission_by_unit.setdefault(s.unit_id, s)

        student_rows = []
        for s in students:
            assert s.unit_id and s.unit.public_id in units, f"student {s.pk} has unknown unit"
            g = guardians.get(s.pk)
            labels = []
            total = 0
            for ss in subjects_by_student.get(s.pk, []):
                fee = admission_by_unit.get(s.unit_id)
                if fee is not None and ss.subject_id == fee.pk:
                    total = dec(ss.amount)
                else:
                    labels.append(ss.subject.label)
            student_rows.append({
                "id": student_mock[s.pk],
                "name": s.name, "gender": s.gender or "",
                "dateOfBirth": iso(s.date_of_birth), "phone": s.phone or "",
                "address": s.address or "", "roll": s.roll,
                "unitId": s.unit.public_id, "batchId": batch_value(s.batch),
                "instituteName": s.institute_name or "",
                "createdAt": iso(s.admission_date),
                "status": s.status,
                "guardianName": g.name if g else "",
                "guardianPhone": g.phone if g else "",
                "guardianPhone2": g.phone2 if g else "",
                "subjects": labels,
                "totalAmount": total,
            })
        self.write(data_dir, "students.json", student_rows, dry_run)

        # ---- leaves ----
        self.write(data_dir, "leaves.json", [{
            "id": lv.public_id, "teacherId": lv.teacher.public_id,
            "type": lv.type, "startDate": iso(lv.start_date),
            "endDate": iso(lv.end_date), "days": lv.days,
            "reason": lv.reason or "", "status": lv.status,
            "salaryDeductible": bool(lv.salary_deductible),
            "note": lv.note or "", "resolvedAt": dt_iso(lv.resolved_at),
        } for lv in Leave.objects.select_related("teacher").order_by("pk")], dry_run)

        # ---- routines ----
        routine_rows = []
        for r in Routine.objects.select_related("unit", "batch", "subject", "teacher").order_by("pk"):
            assert r.unit.public_id in units, f"routine {r.pk} has unknown unit"
            routine_rows.append({
                "id": r.public_id,
                "unitId": r.unit.public_id, "batchId": batch_value(r.batch),
                "title": r.title or "",
                "subject": r.subject.label,
                "extraSubjects": r.extra_subjects or [],
                "teacherId": r.teacher.public_id if r.teacher else "",
                "extraTeachers": r.extra_teachers or [],
                "room": r.room or "",
                "day": DAY_REV.get(r.day, "saturday"),
                "startTime": r.start_time.strftime("%H:%M"),
                "endTime": r.end_time.strftime("%H:%M") if r.end_time else "",
                "status": r.status, "routineType": r.routine_type,
            })
        self.write(data_dir, "routines.json", routine_rows, dry_run)

        # ---- attendance ----
        self.write(data_dir, "attendance.json", [{
            "studentId": student_mock[a.student_id],
            "unitId": a.unit.public_id, "batchId": batch_value(a.batch),
            "date": iso(a.date), "status": a.status,
        } for a in StudentAttendance.objects.select_related("unit", "batch").order_by("pk").iterator(chunk_size=5000)], dry_run)

        self.write(data_dir, "staffAttendance.json", [{
            "staffId": a.staff_id, "staffType": a.staff_type,
            "date": iso(a.date), "status": a.status,
            "entryTime": a.entry_time.strftime("%H:%M") if a.entry_time else "",
        } for a in StaffAttendance.objects.order_by("pk")], dry_run)

        # ---- exams / templates / results ----
        self.write(data_dir, "exam.json", {"omrExams": [{
            "id": exam_mock[e.pk], "examName": e.exam_name,
            "examDate": iso(e.exam_date), "status": e.status,
            "totalSets": e.total_sets, "answerKeys": e.answer_keys or {},
        } for e in exams]}, dry_run)

        tpl_rows = []
        for t in templates:
            tpl_rows.append({
                "id": template_mock[t.pk], "name": t.name,
                "omrSet": t.omr_set, "mode": t.mode,
                "subjects": [{
                    "subject": ts.subject,
                    "totalQuestions": ts.total_questions,
                    "perMcqMarks": dec(ts.per_mcq_marks),
                    "passMarks": dec(ts.pass_marks),
                    "negativeMark": dec(ts.negative_mark),
                    "passMode": ts.pass_mode,
                    "writtenFullMarks": dec(ts.written_full_marks),
                    "writtenPassMarks": dec(ts.written_pass_marks),
                } for ts in t.subjects.order_by("pk")],
            })
        self.write(data_dir, "omr_templates.json", tpl_rows, dry_run)

        entries_by_exam = {}
        for en in ResultEntry.objects.select_related("result", "student").order_by("pk"):
            entries_by_exam.setdefault(en.result_id, []).append(en)
        result_rows = []
        for e in exams:
            result_rows.append({
                "unitId": e.unit.public_id if e.unit else "",
                "batchId": batch_value(e.batch),
                "examName": e.exam_name, "examDate": iso(e.exam_date),
                "status": e.status, "publishedAt": dt_iso(e.published_at),
                "paperConfig": {"template": template_mock[e.template_id] if e.template_id else None},
                "totalSets": e.total_sets,
                "entries": [{
                    "studentId": student_mock[en.student_id],
                    "studentName": en.student_name or "",
                    "mcqMarks": dec(en.mcq_marks),
                    "writtenMarks": dec(en.written_marks),
                    "marksObtained": dec(en.marks_obtained),
                    "remarks": en.remarks or "",
                    "subjectMarks": en.subject_marks or {},
                } for en in entries_by_exam.get(e.pk, []) if en.student_id in student_mock],
            })
        self.write(data_dir, "results.json", {"results": result_rows}, dry_run)

        # ---- finance ----
        self.write(data_dir, "payments.json", [{
            "id": p.public_id, "studentId": student_mock[p.student_id],
            "feeType": p.fee_type, "amount": dec(p.amount),
            "discount": dec(p.discount), "paid": dec(p.paid),
            "due": dec(p.due), "status": p.status,
            "paymentMethod": p.payment_method.type if p.payment_method else "",
            "paymentDate": iso(p.payment_date),
            "collectorName": p.collector_name or "",
            "receiptNumber": p.receipt_number or "",
            "notes": p.notes or "", "paymentMonths": p.payment_months or [],
        } for p in Payment.objects.select_related("payment_method").order_by("pk")], dry_run)

        self.write(data_dir, "salary.json", [{
            "id": s.public_id,
            "employeeId": s.employee.public_id if s.employee else "",
            "teacherId": s.teacher.public_id if s.teacher else "",
            "month": f"{s.year}-{s.month:02d}", "year": s.year,
            "basic": dec(s.basic), "allowance": dec(s.allowance),
            "deduction": dec(s.deduction), "bonus": dec(s.bonus),
            "grossSalary": dec(s.gross_salary),
            "netSalary": dec(s.net_salary), "status": s.status,
            "attendanceDays": s.attendance_days,
            "presentDays": s.present_days, "absentDays": s.absent_days,
            "lateDays": s.late_days, "paymentDate": iso(s.payment_date),
            "notes": s.notes or "",
        } for s in SalaryRecord.objects.select_related("employee", "teacher").order_by("pk")], dry_run)

        # ---- events / sms ----
        self.write(data_dir, "events.json", [{
            "title": e.title, "description": e.description or "",
            "eventDate": iso(e.event_date),
            "publishDate": iso(e.publish_date), "type": e.type,
            "location": e.location or "", "audience": e.audience,
            "status": e.status,
        } for e in Event.objects.order_by("pk")], dry_run)

        bal = SmsBalanceSms.objects.first()
        self.write(data_dir, "sms_balance.json", {
            "total": bal.total if bal else 0, "used": bal.used if bal else 0,
        }, dry_run)

        self.write(data_dir, "sms_templates.json", [{
            "id": t.public_id, "name": t.name, "type": t.type,
            "body": t.body or "", "variables": t.variables or [],
        } for t in SmsTemplate.objects.order_by("pk")], dry_run)

        tpl_by_public = {t.public_id: t for t in SmsTemplate.objects.all()}
        self.write(data_dir, "sms_messages.json", [{
            "templateId": m.template.public_id if m.template else "",
            "examId": exam_mock[m.exam_id] if m.exam_id else "",
            "templateName": m.template_name or "",
            "templateType": m.template_type or "",
            "recipientType": m.recipient_type or "",
            "recipientId": student_mock.get(int(m.recipient_id)) if str(m.recipient_id or "").isdigit() and int(m.recipient_id) in student_mock else (m.recipient_id or ""),
            "recipientName": m.recipient_name or "",
            "phone": m.phone or "", "message": m.message or "",
            "status": m.status, "sentAt": dt_iso(m.sent_at),
        } for m in SmsMessage.objects.select_related("template").order_by("pk")], dry_run)

        # ---- users (demo password for every exported login) ----
        admins, coaching = [], []
        for u in User.objects.filter(is_superuser=False).order_by("pk"):
            if u.role == User.Role.ADMIN:
                admins.append({
                    "email": u.username, "name": u.name,
                    "password": DEMO_PASSWORD, "status": u.status,
                })
                continue
            if u.role not in (User.Role.TEACHER, User.Role.PARENT, User.Role.ACCOUNTANT):
                continue
            row = {
                "username": u.username, "password": DEMO_PASSWORD,
                "name": u.name, "phone": u.phone or "",
                "role": u.role, "status": u.status,
            }
            if u.role == User.Role.PARENT:
                children = []
                for ref in u.children_refs or []:
                    rid = ref.get("id") if isinstance(ref, dict) else str(ref)
                    if str(rid or "").isdigit() and int(rid) in student_mock:
                        children.append({"id": student_mock[int(rid)]})
                    elif rid:
                        children.append({"id": str(rid)})
                row["children"] = children
            if u.role == User.Role.TEACHER:
                profile = getattr(u, "teacher_profile", None)
                row["profileId"] = profile.public_id if profile else ""
            coaching.append(row)
        self.write(data_dir, "coach_admins.json", admins, dry_run)
        self.write(data_dir, "coaching_users.json", coaching, dry_run)

        self.stdout.write(self.style.SUCCESS(
            "Export prepared: students=%d routines=%d users=%d admins=%d%s"
            % (len(student_rows), len(routine_rows), len(coaching), len(admins),
               " (dry-run, nothing written)" if dry_run else "")
        ))
