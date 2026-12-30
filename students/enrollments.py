"""Per-session student enrollment history.

The student row is the live record (fees, attendance and the edit screen keep
using ``Student.unit``). An enrollment row answers the historical question:
which class/section/roll did this student have in a particular academic
session? Every write path that moves a student keeps this table in step.
"""

from datetime import date
from uuid import uuid4

from django.db import models, transaction
from django.db.models import Case, F, Q, Value, When
from django.utils import timezone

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
def sync_enrollment_status_bulk(student_ids, status):
    """Mirror one bulk status change onto every active enrollment in one UPDATE.

    Same mapping and end-date rule as ``sync_enrollment_status``: LEFT/COMPLETED
    close the row (keeping an existing end_date, else today); every other
    status keeps it active and clears end_date.
    """
    ids = [int(sid) for sid in student_ids if sid is not None]
    if not ids:
        return 0
    if status == Student.Status.LEFT:
        target = StudentEnrollment.Status.LEFT
    elif status == Student.Status.COMPLETED:
        target = StudentEnrollment.Status.COMPLETED
    else:
        target = StudentEnrollment.Status.ACTIVE
    qs = StudentEnrollment.objects.filter(
        student_id__in=ids, status=StudentEnrollment.Status.ACTIVE
    )
    now = timezone.now()
    if target == StudentEnrollment.Status.ACTIVE:
        return qs.update(status=target, end_date=None, updated_at=now)
    return qs.update(
        status=target,
        end_date=Case(
            When(end_date__isnull=False, then=F("end_date")),
            default=Value(local_today()),
            output_field=models.DateField(),
        ),
        updated_at=now,
    )


def sync_import_enrollments(entries):
    """Batch ``sync_current_enrollment`` for the spreadsheet import.

    ``entries`` is an ordered list of ``(student, session_or_none)`` pairs —
    one per imported row — with the student rows already saved (so every
    ``student.pk`` exists). Existing enrollment rows for the cohort load in
    one query, then new/changed rows write with ``bulk_create``/``bulk_update``.
    Returns one enrollment (or ``None``) per entry.
    """
    if not entries:
        return []
    student_ids = {student.pk for student, _session in entries if student.pk}
    existing_rows = list(
        StudentEnrollment.objects.filter(student_id__in=student_ids).select_related(
            "session"
        )
    )
    by_key = {}
    active_by_student = {}
    for row in existing_rows:
        by_key[(row.student_id, row.session_id)] = row
        if row.status == StudentEnrollment.Status.ACTIVE:
            active_by_student.setdefault(row.student_id, []).append(row)

    def _active_rank(row):
        # Matches .order_by("-session__start_date", "-pk").first(): DESC puts
        # NULL start_date first on PostgreSQL, then the highest pk wins.
        start = row.session.start_date
        return (1 if start is None else 0, start or date.min, row.pk or 0)

    def _pick_active(student_id):
        rows = active_by_student.get(student_id) or []
        if not rows:
            return None
        return max(rows, key=_active_rank)

    default_session = None
    default_loaded = False
    new_rows = []
    created_obj_ids = set()
    touched = {}
    results = []
    today = local_today()
    now = timezone.now()
    for student, session in entries:
        if session is None:
            active = _pick_active(student.pk)
            if active is not None:
                session = active.session
            else:
                if not default_loaded:
                    default_session = enrollment_session()
                    default_loaded = True
                session = default_session
        if session is None or not student.unit_id:
            results.append(None)
            continue
        enrollment = by_key.get((student.pk, session.pk))
        if enrollment is None:
            enrollment = StudentEnrollment(
                public_id=f"{StudentEnrollment.object_prefix}_{uuid4().hex[:10]}",
                student_id=student.pk,
                session=session,
                start_date=student.admission_date or session.start_date,
                status=_status_for_student(student),
                **_scope(student),
            )
            by_key[(student.pk, session.pk)] = enrollment
            new_rows.append(enrollment)
            created_obj_ids.add(id(enrollment))
        else:
            for field, value in _scope(student).items():
                setattr(enrollment, field, value)
            enrollment.status = _status_for_student(student)
            if not enrollment.start_date:
                enrollment.start_date = (
                    student.admission_date or session.start_date
                )
            enrollment.end_date = (
                None
                if enrollment.status == StudentEnrollment.Status.ACTIVE
                else (enrollment.end_date or today)
            )
            if id(enrollment) not in created_obj_ids:
                touched[id(enrollment)] = enrollment
                enrollment.updated_at = now
        # Mirror _close_other_active(student, keep_pk=enrollment.pk) in memory.
        for row in list(active_by_student.get(student.pk) or []):
            if row is enrollment or (
                row.pk is not None and row.pk == enrollment.pk
            ):
                continue
            row.status = StudentEnrollment.Status.COMPLETED
            row.end_date = today
            if id(row) not in created_obj_ids:
                touched[id(row)] = row
        if enrollment.status == StudentEnrollment.Status.ACTIVE:
            active_by_student[student.pk] = [enrollment]
        else:
            active_by_student[student.pk] = []
        results.append(enrollment)
    if new_rows:
        StudentEnrollment.objects.bulk_create(new_rows, batch_size=500)
    if touched:
        StudentEnrollment.objects.bulk_update(
            list(touched.values()),
            [
                "unit",
                "section",
                "department",
                "roll",
                "status",
                "start_date",
                "end_date",
                "updated_at",
            ],
            batch_size=500,
        )
    return results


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
