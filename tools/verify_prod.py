"""Print what the production API currently holds, next to the local counts.

    python tools/verify_prod.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

if HERE not in sys.path:
    sys.path.insert(0, HERE)

from push_to_prod import Api, get_all, get_payments  # noqa: E402


def local_counts():
    from academics.models import AcademicSession, Department, Section, Subject, Unit
    from admissions.models import AdmissionApplication
    from attendance.models import StaffAttendance, StudentAttendance
    from events.models import Event
    from exams.models import Exam, ResultEntry
    from finance.models import FeeHead, FeeItem, LedgerTransaction, Payment, SalaryRecord
    from sms.models import SmsTemplate
    from staff.models import Employee, Teacher, TeacherSubject
    from students.models import Student

    return {
        "sessions": AcademicSession.objects.count(),
        "classes": Unit.objects.count(),
        "sections": Section.objects.count(),
        "departments": Department.objects.count(),
        "subjects": Subject.objects.count(),
        "fee heads": FeeHead.objects.count(),
        "fee items": FeeItem.objects.count(),
        "teachers": Teacher.objects.count(),
        "employees": Employee.objects.count(),
        "teacher subjects": TeacherSubject.objects.count(),
        "students": Student.objects.count(),
        "student attendance": StudentAttendance.objects.count(),
        "staff attendance": StaffAttendance.objects.count(),
        "exams": Exam.objects.count(),
        "result entries": ResultEntry.objects.count(),
        "payments": Payment.objects.count(),
        "ledger rows": LedgerTransaction.objects.count(),
        "salary sheets": SalaryRecord.objects.count(),
        "events": Event.objects.count(),
        "sms templates": SmsTemplate.objects.count(),
        "admissions": AdmissionApplication.objects.count(),
    }


def main():
    api = Api(
        os.environ.get("PROD_BASE", "https://schoolback1.shuvecchagroup.com"),
        os.environ.get("PROD_USER", "admin"),
        os.environ.get("PROD_PASS", ""),
    )
    api.login()

    prod = {
        "sessions": len(api.call("GET", "/meta/sessions")),
        "classes": len(api.call("GET", "/meta/classes")),
        "sections": len(api.call("GET", "/meta/sections")),
        "departments": len(api.call("GET", "/meta/departments")),
        "subjects": len(api.call("GET", "/meta/subjects")),
        "fee heads": len(api.call("GET", "/fees/heads")),
        "fee items": sum(
            len(api.call("GET", f"/fees/catalog?classId={row['id']}&all=1"))
            for row in api.call("GET", "/meta/classes")
        ),
        "teachers": len(get_all(api, "/teachers")),
        "employees": len(get_all(api, "/employees")),
        "teacher subjects": len(api.call("GET", "/teacher-subjects")),
        "students": len(get_all(api, "/students")),
        "student attendance": len(get_all(api, "/attendance")),
        "staff attendance": len(get_all(api, "/staff-attendance")),
        "exams": len(get_all(api, "/results")),
        "result entries": None,
        "payments": len(get_payments(api)),
        "ledger rows": None,
        "salary sheets": len(get_all(api, "/salary")),
        "events": len(api.call("GET", "/events")),
        "sms templates": len(api.call("GET", "/sms/templates")),
        "admissions": len(get_all(api, "/admission-applications")),
    }

    # result entries: one call per exam
    total = 0
    for exam in get_all(api, "/results"):
        data = api.call("GET", f"/results/{exam['id']}/entries")
        if isinstance(data, list):
            for row in data:
                total += sum(1 for mark in (row.get("subjects") or []) if mark.get("entered"))
    prod["result entries"] = total

    local = local_counts()
    print(f"{'entity':22} {'local':>7} {'prod':>7}  ok")
    for key, value in local.items():
        remote = prod.get(key)
        flag = "" if remote is None else ("OK" if remote == value else "DIFF")
        print(f"{key:22} {value:>7} {('-' if remote is None else remote):>7}  {flag}")


if __name__ == "__main__":
    main()
