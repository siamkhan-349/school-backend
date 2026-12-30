"""School bare-route API consumed by the Vue frontend (live-only).

Wired at the site root (no ``/api`` prefix) and wrapped with the
``{success, message, data}`` envelope. Auth stays at ``/api/auth``.

School words on the wire (classId/sectionId/sessionId), coaching words in the
models (unit/section) — the translation lives in ``core.school`` + the views.
No OMR / scanning / template routes: the school build does not scan.
"""

from django.urls import include, path

from accounts.frontend_views import (
    ChangePasswordView,
    CoachingUserView,
    ForgotPasswordOTPConfirmView,
    ForgotPasswordOTPRequestView,
    SchoolAdminView,
)
from academics.frontend_views import (
    MetaClassesView,
    MetaDepartmentsView,
    MetaSectionsView,
    MetaSessionsView,
    MetaSubjectsView,
    RoutineViewSet,
)
from attendance.frontend_views import (
    StaffAttendanceViewSet,
    StudentAttendanceViewSet,
)
from core.frontend_views import (
    FilterOptionsView,
    ReportsOverviewView,
    SchoolModulesView,
    SubscriptionModulesView,
    SystemConfigView,
)
from events.frontend_views import EventImageView, EventViewSet
from exams.school_views import ParentResultsView, SchoolResultViewSet
from exams.teacher_views import TeacherExamViewSet
from finance.frontend_views import (
    ExtraFeeApplyView,
    ExtraFeeDetailView,
    ExtraFeePreviewView,
    ExtraFeeRevertView,
    ExtraFeeView,
    FeeCatalogOverviewView,
    FeeCatalogView,
    FeeHeadView,
    FeeStructureOverviewView,
    FeeStructureView,
    GenerateDuesView,
    LedgerHeadViewSet,
    LedgerViewSet,
    PaymentMethodView,
    PaymentViewSet,
    SalaryViewSet,
    StudentAdvanceDuesView,
    StudentBillView,
)
from finance.late_fee_views import StudentLateDaysView
from finance.waiver_views import BulkMonthWaiveView, StudentFeeWaiveView
from sms.frontend_views import (
    SmsBalanceView,
    SmsBulkView,
    SmsMessageView,
    SmsTemplateViewSet,
)
from staff.frontend_views import (
    EmployeeViewSet,
    LeaveViewSet,
    SalaryTypeViewSet,
    StaffViewSet,
    TeacherSubjectViewSet,
    TeacherViewSet,
)
from students.frontend_views import StudentViewSet

student_actions = {"get": "list", "post": "create"}
student_detail = {"get": "retrieve", "put": "update", "patch": "update", "delete": "destroy"}
leave_detail = {"get": "retrieve", "put": "update", "patch": "update"}
result_detail = {"get": "retrieve", "put": "update", "patch": "update", "delete": "destroy"}
payment_detail = {"get": "retrieve", "put": "update", "patch": "update", "delete": "destroy"}
salary_detail = {"get": "retrieve", "put": "update", "patch": "update", "delete": "destroy"}
teacher_detail = {"get": "retrieve", "put": "update", "patch": "update", "delete": "destroy"}
template_detail = {"get": "retrieve", "put": "update", "patch": "update", "delete": "destroy"}
event_detail = {"get": "retrieve", "put": "update", "patch": "update", "delete": "destroy"}

urlpatterns = [
    # Students
    path("students", StudentViewSet.as_view(student_actions), name="students-list"),
    path("students/bulk", StudentViewSet.as_view({"post": "bulk"}), name="students-bulk"),
    path("students/files", StudentViewSet.as_view({"post": "files"}), name="students-files"),
    path(
        "students/bulk-status",
        StudentViewSet.as_view({"post": "bulk_status"}),
        name="students-bulk-status",
    ),
    path(
        "students/bulk-promote",
        StudentViewSet.as_view({"post": "bulk_promote"}),
        name="students-bulk-promote",
    ),
    path("students/<int:pk>", StudentViewSet.as_view(student_detail), name="students-detail"),
    path(
        "students/<int:pk>/payments",
        StudentViewSet.as_view({"get": "payments"}),
        name="students-payments",
    ),
    path(
        "students/<int:pk>/enrollments",
        StudentViewSet.as_view({"get": "enrollments"}),
        name="students-enrollments",
    ),
    path(
        "students/<int:pk>/photo",
        StudentViewSet.as_view({"post": "photo", "delete": "photo"}),
        name="students-photo",
    ),
    path(
        "students/<int:pk>/document",
        StudentViewSet.as_view({"post": "document", "delete": "document"}),
        name="students-document",
    ),
    # Teachers / staff / employees / leaves
    path("teachers", TeacherViewSet.as_view({"get": "list", "post": "create"}), name="teachers-list"),
    path("teachers/me", TeacherViewSet.as_view({"get": "me"}), name="teachers-me"),
    path("teachers/files", TeacherViewSet.as_view({"post": "files"}), name="teachers-files"),
    path("teachers/<str:public_id>", TeacherViewSet.as_view(teacher_detail), name="teachers-detail"),
    path(
        "teachers/<str:public_id>/photo",
        TeacherViewSet.as_view({"post": "photo", "delete": "photo"}),
        name="teachers-photo",
    ),
    path(
        "teachers/<str:public_id>/document",
        TeacherViewSet.as_view({"post": "document", "delete": "document"}),
        name="teachers-document",
    ),
    path("teacher-subjects", TeacherSubjectViewSet.as_view({"get": "list", "post": "create"}), name="teacher-subjects-list"),
    path("teacher-subjects/<str:public_id>", TeacherSubjectViewSet.as_view({"delete": "destroy"}), name="teacher-subjects-detail"),
    path("salary-types", SalaryTypeViewSet.as_view({"get": "list", "post": "create"}), name="salary-types-list"),
    path("salary-types/<str:public_id>", SalaryTypeViewSet.as_view({"get": "retrieve", "delete": "destroy"}), name="salary-types-detail"),
    path("staff", StaffViewSet.as_view({"get": "list", "post": "create"}), name="staff-list"),
    path("staff/<str:public_id>", StaffViewSet.as_view(teacher_detail), name="staff-detail"),
    path("employees", EmployeeViewSet.as_view({"get": "list"}), name="employees-list"),
    path("employees/<str:public_id>", EmployeeViewSet.as_view({"delete": "destroy"}), name="employees-detail"),
    path("leaves", LeaveViewSet.as_view({"get": "list", "post": "create"}), name="leaves-list"),
    path("leaves/<str:public_id>", LeaveViewSet.as_view(leave_detail), name="leaves-detail"),
    # Attendance
    path("attendance", StudentAttendanceViewSet.as_view({"get": "list", "post": "bulk"}), name="attendance-list"),
    path("attendance/bulk", StudentAttendanceViewSet.as_view({"post": "bulk"}), name="attendance-bulk"),
    path("attendance/tap", StudentAttendanceViewSet.as_view({"post": "tap"}), name="attendance-tap"),
    path("attendance/close-day", StudentAttendanceViewSet.as_view({"post": "close_day"}), name="attendance-close-day"),
    path("attendance/summary", StudentAttendanceViewSet.as_view({"get": "summary"}), name="attendance-summary"),
    path("attendance/summary-by-student", StudentAttendanceViewSet.as_view({"get": "summary_by_student"}), name="attendance-summary-by-student"),
    path("attendance/<str:public_id>", StudentAttendanceViewSet.as_view({"get": "retrieve", "put": "update", "patch": "update", "delete": "destroy"}), name="attendance-detail"),
    path("staff-attendance", StaffAttendanceViewSet.as_view({"get": "list"}), name="staff-attendance-list"),
    path("staff-attendance/monthly", StaffAttendanceViewSet.as_view({"get": "monthly"}), name="staff-attendance-monthly"),
    path("staff-attendance/months", StaffAttendanceViewSet.as_view({"get": "months"}), name="staff-attendance-months"),
    path("staff-attendance/bulk", StaffAttendanceViewSet.as_view({"post": "bulk"}), name="staff-attendance-bulk"),
    path("staff-attendance/tap", StaffAttendanceViewSet.as_view({"post": "tap"}), name="staff-attendance-tap"),
    path("staff-attendance/close-day", StaffAttendanceViewSet.as_view({"post": "close_day"}), name="staff-attendance-close-day"),
    path(
        "staff-attendance/<str:staff_type>/<str:staff_id>/<str:date>",
        StaffAttendanceViewSet.as_view({"delete": "destroy"}),
        name="staff-attendance-detail",
    ),
    # Academics / meta
    path("routines", RoutineViewSet.as_view({"get": "list", "post": "create"}), name="routines-list"),
    path("routines/<str:public_id>", RoutineViewSet.as_view({"get": "retrieve", "put": "update", "delete": "destroy"}), name="routines-detail"),
    path("meta/classes", MetaClassesView.as_view(), name="meta-classes"),
    path("meta/classes/<str:public_id>", MetaClassesView.as_view(), name="meta-classes-detail"),
    path("meta/departments", MetaDepartmentsView.as_view(), name="meta-departments"),
    path("meta/departments/<str:public_id>", MetaDepartmentsView.as_view(), name="meta-departments-detail"),
    path("meta/sections", MetaSectionsView.as_view(), name="meta-sections"),
    path("meta/sections/<str:public_id>", MetaSectionsView.as_view(), name="meta-sections-detail"),
    path("meta/sessions", MetaSessionsView.as_view(), name="meta-sessions"),
    path("meta/sessions/<str:public_id>", MetaSessionsView.as_view(), name="meta-sessions-detail"),
    path("meta/subjects", MetaSubjectsView.as_view(), name="meta-subjects"),
    path("meta/subjects/<str:public_id>", MetaSubjectsView.as_view(), name="meta-subjects-detail"),
    # Exams / results (school shape, no OMR)
    path("results", SchoolResultViewSet.as_view({"get": "list", "post": "create"}), name="results-list"),
    path("results/<int:pk>", SchoolResultViewSet.as_view(result_detail), name="results-detail"),
    path(
        "results/<int:pk>/entries",
        SchoolResultViewSet.as_view({"get": "entries", "post": "entries"}),
        name="results-entries",
    ),
    path(
        "results/<int:pk>/results",
        SchoolResultViewSet.as_view({"get": "results"}),
        name="results-computed",
    ),
    path(
        "results/<int:pk>/subjects/<int:subject_id>",
        SchoolResultViewSet.as_view(
            {"put": "patch_subject", "patch": "patch_subject", "delete": "patch_subject"}
        ),
        name="results-subject",
    ),
    # Teacher panel: own subject config + marks entry (teacher-entry mode only)
    path("teacher-exams", TeacherExamViewSet.as_view({"get": "list"}), name="teacher-exams-list"),
    path(
        "teacher-exams/summary",
        TeacherExamViewSet.as_view({"get": "summary"}),
        name="teacher-exams-summary",
    ),
    path("teacher-exams/<int:pk>", TeacherExamViewSet.as_view({"get": "retrieve"}), name="teacher-exams-detail"),
    path(
        "teacher-exams/<int:pk>/subjects/<int:subject_id>",
        TeacherExamViewSet.as_view({"put": "patch_subject", "patch": "patch_subject"}),
        name="teacher-exams-subject",
    ),
    path(
        "teacher-exams/<int:pk>/marks",
        TeacherExamViewSet.as_view({"post": "save_marks"}),
        name="teacher-exams-marks",
    ),
    # Finance (dues + deductions ride before the detail catch-alls)
    path("payments", PaymentViewSet.as_view({"get": "list", "post": "create"}), name="payments-list"),
    path("payments/bulk", PaymentViewSet.as_view({"post": "bulk"}), name="payments-bulk"),
    path("payments/dues", PaymentViewSet.as_view({"get": "dues"}), name="payments-dues"),
    path("payments/<str:public_id>", PaymentViewSet.as_view(payment_detail), name="payments-detail"),
    path("payment-methods", PaymentMethodView.as_view(), name="payment-methods"),
    path("fees/catalog", FeeCatalogView.as_view(), name="fees-catalog"),
    path("fees/catalog/overview", FeeCatalogOverviewView.as_view(), name="fees-catalog-overview"),
    path("fees/catalog/generate-dues", GenerateDuesView.as_view(), name="fees-generate-dues"),
    path("fees/student-bill", StudentBillView.as_view(), name="fees-student-bill"),
    path("fees/advance-dues", StudentAdvanceDuesView.as_view(), name="fees-advance-dues"),
    path("fees/waive", StudentFeeWaiveView.as_view(), name="fees-waive"),
    path("fees/bulk-waive", BulkMonthWaiveView.as_view(), name="fees-bulk-waive"),
    path("fees/late-days", StudentLateDaysView.as_view(), name="fees-late-days"),
    path("fees/extra", ExtraFeeView.as_view(), name="fees-extra"),
    path("fees/extra/preview", ExtraFeePreviewView.as_view(), name="fees-extra-preview"),
    path("fees/extra/<str:public_id>", ExtraFeeDetailView.as_view(), name="fees-extra-detail"),
    path("fees/extra/<str:public_id>/apply", ExtraFeeApplyView.as_view(), name="fees-extra-apply"),
    path("fees/extra/<str:public_id>/revert", ExtraFeeRevertView.as_view(), name="fees-extra-revert"),
    path("fees/structure", FeeStructureView.as_view(), name="fees-structure"),
    path("fees/structure/overview", FeeStructureOverviewView.as_view(), name="fees-structure-overview"),
    path("fees/heads", FeeHeadView.as_view(), name="fees-heads"),
    path("fees/heads/<str:public_id>", FeeHeadView.as_view(), name="fees-heads-detail"),
    path("salary", SalaryViewSet.as_view({"get": "list"}), name="salary-list"),
    path("salary/sheet-draft", SalaryViewSet.as_view({"get": "sheet_draft"}), name="salary-sheet-draft"),
    path("salary/generate-month", SalaryViewSet.as_view({"post": "generate_month"}), name="salary-generate-month"),
    path("salary/<str:public_id>", SalaryViewSet.as_view(salary_detail), name="salary-detail"),
    path("salary/<str:public_id>/pay", SalaryViewSet.as_view({"post": "pay"}), name="salary-pay"),
    # School fund ledger (money INTO school / OUT of school)
    path("ledger", LedgerViewSet.as_view({"get": "list", "post": "create"}), name="ledger-list"),
    path("ledger/summary", LedgerViewSet.as_view({"get": "summary"}), name="ledger-summary"),
    path("ledger/<str:public_id>", LedgerViewSet.as_view({"delete": "destroy"}), name="ledger-detail"),
    path("ledger-heads", LedgerHeadViewSet.as_view({"get": "list", "post": "create"}), name="ledger-heads-list"),
    path("ledger-heads/<int:pk>", LedgerHeadViewSet.as_view({"delete": "destroy"}), name="ledger-heads-detail"),
    # SMS
    path("sms/balance", SmsBalanceView.as_view(), name="sms-balance"),
    path("sms/templates", SmsTemplateViewSet.as_view({"get": "list", "post": "create"}), name="sms-templates-list"),
    path("sms/templates/<str:public_id>", SmsTemplateViewSet.as_view(template_detail), name="sms-templates-detail"),
    path("sms/messages", SmsMessageView.as_view(), name="sms-messages"),
    path("sms/bulk", SmsBulkView.as_view(), name="sms-bulk"),
    # Events
    path("events", EventViewSet.as_view({"get": "list", "post": "create"}), name="events-list"),
    path("events/<int:pk>", EventViewSet.as_view(event_detail), name="events-detail"),
    path("events/image", EventImageView.as_view(), name="events-image"),
    # Core platform
    path("filter-options", FilterOptionsView.as_view(), name="filter-options"),
    path("filter-options/<str:public_id>", FilterOptionsView.as_view(), name="filter-options-detail"),
    path("system/config", SystemConfigView.as_view(), name="system-config"),
    path("system/admin", SchoolAdminView.as_view(), name="system-admin"),
    path("school/modules", SchoolModulesView.as_view(), name="school-modules"),
    path("coaching/modules", SubscriptionModulesView.as_view(), name="coaching-modules"),
    path("coaching/users", CoachingUserView.as_view(), name="coaching-users"),
    path("coaching/users/<str:public_id>", CoachingUserView.as_view(), name="coaching-users-detail"),
    # Accounts
    path("auth/change-password", ChangePasswordView.as_view(), name="auth-change-password"),
    # Forgot-password OTP: request the code, then confirm it with a new
    # password. Phone-only parent/teacher logins get their first password here.
    path("auth/forgot-password", ForgotPasswordOTPRequestView.as_view(), name="auth-forgot-password"),
    path("auth/reset-password", ForgotPasswordOTPConfirmView.as_view(), name="auth-reset-password"),
    # Parent panel (the portal composes from /students + /students/<id>/payments
    # + /parent/results; the UI-unused trio went with H17 F4)
    path("parent/results", ParentResultsView.as_view({"get": "list"}), name="parent-results"),
    # Reports
    path("reports/overview", ReportsOverviewView.as_view(), name="reports-overview"),
    # Public website (module-backed; must sit before configs could matter —
    # none of these prefixes conflict with the routes above)
    path("", include("website.urls")),
    # Online admissions (own module, public form + office review).
    path("", include("admissions.urls")),
]
