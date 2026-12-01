"""One-off probe: dump local DB shapes needed for the prod API push."""
import json
import os
import sys
from datetime import date, datetime, time
from decimal import Decimal

import django

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.apps import apps  # noqa: E402


def j(v):
    if isinstance(v, (datetime, date, time)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def dump(obj, fields):
    return {f: j(getattr(obj, f, None)) for f in fields}


def sample(model, fields, n=2):
    qs = model.objects.all()
    return {
        "count": qs.count(),
        "rows": [dump(o, fields) for o in qs[:n]],
    }


out = {}

User = apps.get_model("accounts", "User")
out["users"] = {
    "count": User.objects.count(),
    "rows": [
        {
            "id": u.pk,
            "username": u.username,
            "name": u.name,
            "role": u.role,
            "phone": u.phone,
            "status": u.status,
            "is_active": u.is_active,
            "has_teacher": hasattr(u, "teacher_profile") and u.teacher_profile is not None,
            "has_employee": hasattr(u, "employee_profile") and u.employee_profile is not None,
        }
        for u in User.objects.order_by("pk")
    ],
}

Acad = apps.get_model("academics", "AcademicSession")
out["sessions"] = sample(Acad, ["id", "public_id", "label", "start_date", "end_date", "is_current"], 5)

Unit = apps.get_model("academics", "Unit")
out["classes"] = sample(Unit, ["id", "public_id", "label", "sort_order", "has_departments", "start_time", "end_time", "late_minutes"], 20)

Section = apps.get_model("academics", "Section")
out["sections"] = sample(Section, ["id", "public_id", "label", "unit_id", "is_active"], 35)

Dept = apps.get_model("academics", "Department")
out["departments"] = sample(Dept, ["id", "public_id", "label", "unit_id"], 10)

Subject = apps.get_model("academics", "Subject")
out["subjects"] = sample(Subject, ["id", "public_id", "label", "category", "unit_id", "department_id", "status", "is_active", "amount"], 5)

Teacher = apps.get_model("staff", "Teacher")
out["teachers"] = {
    "count": Teacher.objects.count(),
    "rows": [
        {
            "id": t.pk,
            "public_id": t.public_id,
            "name": t.name,
            "phone": t.phone,
            "designation": t.designation,
            "kind": t.kind,
            "card_id": t.card_id,
            "joining_date": j(t.joining_date),
            "salary_type": t.salary_type,
            "basic_salary": float(t.basic_salary),
            "extra_allowance": float(t.extra_allowance),
            "overtime_rate": float(t.overtime_rate),
            "pf_percent": float(t.pf_percent),
            "loan_deduction": float(t.loan_deduction),
            "working_days": t.working_days,
            "per_day_salary": float(t.per_day_salary),
            "status": t.status,
            "pay_type": t.pay_type.name if t.pay_type else None,
            "user": t.user.username if t.user else None,
            "base_time": j(t.base_time),
            "end_time": j(t.end_time),
            "photo": t.photo,
        }
        for t in Teacher.objects.order_by("pk")[:4]
    ],
}

SalaryType = apps.get_model("staff", "SalaryType")
out["salary_types"] = sample(SalaryType, ["id", "public_id", "name", "description", "is_active"], 5)

Emp = apps.get_model("staff", "Employee")
out["employees"] = {
    "count": Emp.objects.count(),
    "rows": [
        {
            "id": e.pk,
            "public_id": e.public_id,
            "name": e.name,
            "phone": e.phone,
            "address": e.address,
            "role": e.role,
            "joining_date": j(e.joining_date),
            "salary_type": e.salary_type,
            "basic_salary": float(e.basic_salary),
            "type": e.type,
            "teacher": e.teacher.public_id if e.teacher else None,
            "user": e.user.username if e.user else None,
            "status": e.status,
        }
        for e in Emp.objects.order_by("pk")[:4]
    ],
}

TS = apps.get_model("staff", "TeacherSubject")
out["teacher_subjects"] = {
    "count": TS.objects.count(),
    "rows": [
        {"teacher": t.teacher.public_id, "teacher_name": t.teacher.name, "subject": t.subject.label, "subject_id": t.subject_id, "unit": t.subject.unit.label if t.subject.unit else None}
        for t in TS.objects.select_related("teacher", "subject", "subject__unit")[:4]
    ],
}

Stu = apps.get_model("students", "Student")
s = Stu.objects.select_related("unit", "section", "department", "guardian").first()
out["students"] = {
    "count": Stu.objects.count(),
    "statuses": list(Stu.objects.values_list("status", flat=True).distinct()),
    "sample": {
        "id": s.pk,
        "name": s.name,
        "card_id": s.card_id,
        "gender": s.gender,
        "date_of_birth": j(s.date_of_birth),
        "blood_group": s.blood_group,
        "address": s.address,
        "roll": s.roll,
        "unit": s.unit.label,
        "section": s.section.label if s.section else None,
        "department": s.department.label if s.department else None,
        "institute_name": s.institute_name,
        "admission_date": j(s.admission_date),
        "total_amount": float(s.total_amount),
        "paid_amount": float(s.paid_amount),
        "due_amount": float(s.due_amount),
        "status": s.status,
        "photo": s.photo,
        "guardian": dump(s.guardian, ["name", "phone", "phone2"]) if hasattr(s, "guardian") else None,
        "subjects": [
            {"label": ss.subject.label, "amount": float(ss.amount)}
            for ss in s.studentsubjects.select_related("subject")
        ],
        "fee_breakdown": [
            {"fee_type": f.fee_type, "fee_name": f.fee_name, "amount": float(f.amount), "due_for": j(f.due_for), "source": f.source, "fee_item": f.fee_item.public_id if f.fee_item else None}
            for f in s.fee_breakdown.all()[:5]
        ],
        "enrollments": [
            {"session": e.session.label, "session_public_id": e.session.public_id, "unit": e.unit.label, "status": e.status, "roll": e.roll, "start_date": j(e.start_date)}
            for e in s.enrollments.select_related("session", "unit")
        ],
    },
}

Pay = apps.get_model("finance", "Payment")
out["payments"] = {
    "count": Pay.objects.count(),
    "rows": [
        {
            "id": p.pk,
            "public_id": p.public_id,
            "student": p.student.name,
            "student_id": p.student_id,
            "fee_type": p.fee_type,
            "amount": float(p.amount),
            "discount": float(p.discount),
            "paid": float(p.paid),
            "due": float(p.due),
            "status": p.status,
            "payment_method": p.payment_method.label if p.payment_method else None,
            "payment_date": j(p.payment_date),
            "collector_name": p.collector_name,
            "receipt_number": p.receipt_number,
            "notes": p.notes,
            "payment_months": p.payment_months,
            "breakdown": p.breakdown,
        }
        for p in Pay.objects.select_related("student", "payment_method").order_by("pk")[:2]
    ],
}

FH = apps.get_model("finance", "FeeHead")
out["fee_heads"] = sample(FH, ["id", "key", "label", "is_active"], 10)

FS = apps.get_model("finance", "FeeStructure")
out["fee_structures"] = {
    "count": FS.objects.count(),
    "rows": [
        {"unit": f.unit.label, "department": f.department.label if f.department else None, "fee_type": f.fee_type, "amount": float(f.amount)}
        for f in FS.objects.select_related("unit", "department")[:4]
    ],
}

FI = apps.get_model("finance", "FeeItem")
out["fee_items"] = {
    "count": FI.objects.count(),
    "rows": [
        {"public_id": f.public_id, "unit": f.unit.label, "department": f.department.label if f.department else None, "section": f.section.label if f.section else None, "name": f.name, "amount": float(f.amount), "cycle_days": f.cycle_days, "is_active": f.is_active}
        for f in FI.objects.select_related("unit", "department", "section")[:4]
    ],
}

LH = apps.get_model("finance", "LedgerHead")
out["ledger_heads"] = sample(LH, ["id", "name", "kind", "is_active"], 20)

LT = apps.get_model("finance", "LedgerTransaction")
out["ledger"] = {
    "count": LT.objects.count(),
    "ref_types": list(LT.objects.values_list("ref_type", flat=True).distinct()),
    "rows": [
        {"public_id": t.public_id, "date": j(t.date), "kind": t.kind, "head": t.head, "amount": float(t.amount), "ref_type": t.ref_type, "ref_id": t.ref_id, "note": t.note}
        for t in LT.objects.order_by("pk")[:3]
    ],
}

SR = apps.get_model("finance", "SalaryRecord")
out["salary_records"] = {
    "count": SR.objects.count(),
    "rows": [
        {
            "public_id": r.public_id,
            "employee": r.employee.name,
            "employee_pid": r.employee.public_id,
            "teacher": r.teacher.public_id if r.teacher else None,
            "month": r.month,
            "year": r.year,
            "basic": float(r.basic),
            "allowance": float(r.allowance),
            "deduction": float(r.deduction),
            "bonus": float(r.bonus),
            "status": r.status,
            "attendance_days": r.attendance_days,
            "present_days": r.present_days,
            "absent_days": r.absent_days,
            "late_days": r.late_days,
            "payment_date": j(r.payment_date),
            "notes": r.notes,
        }
        for r in SR.objects.select_related("employee", "teacher")[:3]
    ],
}

Exam = apps.get_model("exams", "Exam")
out["exams"] = {
    "count": Exam.objects.count(),
    "fields": [f.name for f in Exam._meta.fields],
    "rows": [
        {f.name: j(getattr(e, f.name)) for f in Exam._meta.fields}
        for e in Exam.objects.all()[:3]
    ],
}

ES = apps.get_model("exams", "ExamSubject")
out["exam_subjects"] = {
    "count": ES.objects.count(),
    "fields": [f.name for f in ES._meta.fields],
    "rows": [
        {f.name: j(getattr(e, f.name)) for f in ES._meta.fields}
        for e in ES.objects.all()[:3]
    ],
}

RE = apps.get_model("exams", "ResultEntry")
out["result_entries"] = {
    "count": RE.objects.count(),
    "fields": [f.name for f in RE._meta.fields],
    "rows": [
        {f.name: j(getattr(e, f.name)) for f in RE._meta.fields}
        for e in RE.objects.all()[:3]
    ],
}

SA = apps.get_model("attendance", "StudentAttendance")
out["student_attendance"] = {
    "count": SA.objects.count(),
    "fields": [f.name for f in SA._meta.fields],
    "rows": [
        {f.name: j(getattr(a, f.name)) for f in SA._meta.fields}
        for a in SA.objects.all()[:3]
    ],
}

TA = apps.get_model("attendance", "StaffAttendance")
out["staff_attendance"] = {
    "count": TA.objects.count(),
    "fields": [f.name for f in TA._meta.fields],
    "rows": [
        {f.name: j(getattr(a, f.name)) for f in TA._meta.fields}
        for a in TA.objects.all()[:3]
    ],
}

Ev = apps.get_model("events", "Event")
out["events"] = {
    "count": Ev.objects.count(),
    "fields": [f.name for f in Ev._meta.fields],
    "rows": [
        {f.name: j(getattr(e, f.name)) for f in Ev._meta.fields}
        for e in Ev.objects.all()[:2]
    ],
}

for app_label, model_name in [
    ("sms", "SmsTemplate"),
    ("sms", "SmsMessage"),
    ("core", "SystemConfig"),
    ("core", "PaymentMethod"),
    ("core", "Module"),
    ("core", "Subscription"),
    ("admissions", "AdmissionApplication"),
    ("website", "WebsiteConfig"),
]:
    try:
        M = apps.get_model(app_label, model_name)
    except LookupError:
        continue
    key = f"{app_label}_{model_name}"
    out[key] = {
        "count": M.objects.count(),
        "fields": [f.name for f in M._meta.fields],
        "rows": [
            {f.name: j(getattr(o, f.name)) for f in M._meta.fields}
            for o in M.objects.all()[:2]
        ],
    }

# website content models: list counts + fields
website_counts = {}
for m in apps.get_app_config("website").get_models():
    website_counts[m.__name__] = {
        "count": m.objects.count(),
        "fields": [f.name for f in m._meta.fields],
    }
out["website_models"] = website_counts

path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_probe_out.json")
with open(path, "w", encoding="utf-8") as fh:
    json.dump(out, fh, indent=1, ensure_ascii=False, default=str)
print("WROTE", path)
print("keys:", len(out))
