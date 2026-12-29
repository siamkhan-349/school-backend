"""Per-session student enrollment history.

The student row is the live record (fees, attendance and the edit screen keep
using ``Student.unit``). An enrollment row answers the historical question:
which class/section/roll did this student have in a particular academic
session? Every write path that moves a student keeps this table in step.
"""

from datetime import date

from django.db import transaction
from django.db.models import Q

from academics.models import (
    AcademicSession,
    current_academic_session,
    latest_academic_session,
)

from core.schooltime import local_today

from .models import Student, StudentEnrollment


def enrollment_session():
    """The session a new admission belongs to.

    The calendar is the first source of truth: a school that has not flipped
    ``is_current`` yet still admits into the year that is actually running.
    ``is_current`` and the latest dated row are the fallbacks, so older
    installs without date ranges keep working instead of losing history.
    """
    today = local_today()
    running = (
        AcademicSession.objects.filter(start_date__lte=today)
        .filter(Q(end_date__gte=today) | Q(end_date__isnull=True))
        .order_by("-is_current", "-start_date", "label")
        .first()
    )
    return running or current_academic_session() or latest_academic_session()


def _status_for_student(student):
    if student.status == Student.Status.LEFT:
        return StudentEnrollment.Status.LEFT
    if student.status == Student.Status.COMPLETED:
        return StudentEnrollment.Status.COMPLETED
    return StudentEnrollment.Status.ACTIVE


def _scope(student):
    return {
        "unit_id": student.unit_id,
        "section_id": student.section_id,
        "department_id": student.department_id,
        "roll": student.roll,
    }


def _close_other_active(student, keep_pk=None, end_date=None):
    qs = StudentEnrollment.objects.filter(
        student=student, status=StudentEnrollment.Status.ACTIVE
    )
    if keep_pk is not None:
        qs = qs.exclude(pk=keep_pk)
    qs.update(
        status=StudentEnrollment.Status.COMPLETED,
        end_date=end_date or local_today(),
    )


@transaction.atomic
def sync_current_enrollment(student, session=None, is_new=False):
    """Create/update this student's enrollment for their session.

    Called after admission, import, edit and any other write that can change
    the live class/section/roll. When no session is named, the student's
    active enrollment wins so an edit cannot silently move them into a new
    year; a brand-new student falls back to the current session. Other active
    sessions are closed, because a student is only on one current roster.

    ``is_new`` skips the active/existing-row lookups for a just-inserted
    student (no prior enrollments can exist), saving two SELECTs per admit.
    """
    if is_new:
        if session is None:
            session = enrollment_session()
        if session is None or not student.unit_id:
            return None
        return StudentEnrollment.objects.create(
            student=student,
            session=session,
            start_date=student.admission_date or session.start_date,
            status=_status_for_student(student),
            **_scope(student),
        )
    if session is None:
        # An edit or re-import must not silently move a student into whatever
        # year happens to be current: until a promotion says otherwise, the
        # session they are already enrolled in is the truth. A brand-new
        # student has no active row and falls back to the current session.
        active = (
            StudentEnrollment.objects.filter(
                student=student, status=StudentEnrollment.Status.ACTIVE
            )
            .select_related("session")
            .order_by("-session__start_date", "-pk")
            .first()
        )
        session = active.session if active is not None else enrollment_session()
    if session is None or not student.unit_id:
        return None

    enrollment = StudentEnrollment.objects.filter(
        student=student, session=session
    ).first()
    status = _status_for_student(student)
    if enrollment is None:
        enrollment = StudentEnrollment.objects.create(
            student=student,
            session=session,
            start_date=student.admission_date or session.start_date,
            status=status,
            **_scope(student),
        )
    else:
        for field, value in _scope(student).items():
            setattr(enrollment, field, value)
        enrollment.status = status
        if not enrollment.start_date:
            enrollment.start_date = student.admission_date or session.start_date
        enrollment.end_date = None if status == StudentEnrollment.Status.ACTIVE else (
            enrollment.end_date or local_today()
        )
        enrollment.save(
            update_fields=[
                "unit",
                "section",
                "department",
                "roll",
                "status",
                "start_date",
                "end_date",
                "updated_at",
            ]
        )

    _close_other_active(student, keep_pk=enrollment.pk)
    return enrollment


@transaction.atomic
def sync_enrollment_status(student):
    """Mirror a bulk status change onto the student's active enrollment.

    A completed/dropout student still keeps the row (that is the history), but
    the row is marked done instead of remaining the current roster entry.
    """
    rows = list(
        StudentEnrollment.objects.filter(
            student=student, status=StudentEnrollment.Status.ACTIVE
        )
    )
    if not rows:
        return
    status = _status_for_student(student)
    for enrollment in rows:
        enrollment.status = status
        if status == StudentEnrollment.Status.ACTIVE:
            enrollment.end_date = None
        else:
            enrollment.end_date = enrollment.end_date or local_today()
        enrollment.save(update_fields=["status", "end_date", "updated_at"])


@transaction.atomic
def record_promotion_enrollment(student, target_session, promotion_date):
    """Close the old session's row and open the target session's row.

    Promotion is usually an annual move to a newly-current session, but a
    mid-year class correction can target the same session. In that case the
    existing row is updated in place so the one-row-per-session invariant
    holds.
    """
    if not isinstance(promotion_date, date):
        try:
            promotion_date = date.fromisoformat(str(promotion_date)[:10])
        except (TypeError, ValueError):
            promotion_date = local_today()

    active = (
        StudentEnrollment.objects.filter(
            student=student, status=StudentEnrollment.Status.ACTIVE
        )
        .select_related("session")
        .order_by("-session__start_date", "-pk")
        .first()
    )

    if target_session is None:
        if active is not None:
            for field, value in _scope(student).items():
                setattr(active, field, value)
            active.save(
                update_fields=[
                    "unit",
                    "section",
                    "department",
                    "roll",
                    "updated_at",
                ]
            )
        return active

    if active is not None and active.session_id == target_session.id:
        for field, value in _scope(student).items():
            setattr(active, field, value)
        active.status = _status_for_student(student)
        active.end_date = (
            None
            if active.status == StudentEnrollment.Status.ACTIVE
            else active.end_date or promotion_date
        )
        active.save(
            update_fields=[
                "unit",
                "section",
                "department",
                "roll",
                "status",
                "end_date",
                "updated_at",
            ]
        )
        return active

    if active is not None:
        active.status = StudentEnrollment.Status.COMPLETED
        active.end_date = promotion_date
        active.save(update_fields=["status", "end_date", "updated_at"])

    enrollment = StudentEnrollment.objects.filter(
        student=student, session=target_session
    ).first()
    status = _status_for_student(student)
    if enrollment is None:
        enrollment = StudentEnrollment.objects.create(
            student=student,
            session=target_session,
            start_date=promotion_date,
            status=status,
            **_scope(student),
        )
    else:
        for field, value in _scope(student).items():
            setattr(enrollment, field, value)
        enrollment.status = status
        enrollment.start_date = enrollment.start_date or promotion_date
        enrollment.end_date = (
            None
            if status == StudentEnrollment.Status.ACTIVE
            else enrollment.end_date or promotion_date
        )
        enrollment.save(
            update_fields=[
                "unit",
                "section",
                "department",
                "roll",
                "status",
                "start_date",
                "end_date",
                "updated_at",
            ]
        )
    return enrollment
