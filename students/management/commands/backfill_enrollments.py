"""Create missing enrollment rows for students that pre-date enrollment history.

Run after deploying the feature (or after setting a new current session):
    python manage.py backfill_enrollments
    python manage.py backfill_enrollments --session 2026
"""

from django.core.management.base import BaseCommand

from academics.models import AcademicSession, current_academic_session, latest_academic_session
from students.enrollments import sync_current_enrollment
from students.models import Student


class Command(BaseCommand):
    help = "Backfill StudentEnrollment rows from the students' current class."

    def add_arguments(self, parser):
        parser.add_argument(
            "--session",
            default="",
            help="Session public id or label (default: current, then latest).",
        )

    def handle(self, *args, **options):
        raw = str(options.get("session") or "").strip()
        session = None
        if raw:
            session = (
                AcademicSession.objects.filter(public_id=raw).first()
                or AcademicSession.objects.filter(label=raw).first()
            )
            if session is None:
                self.stderr.write(f"Session not found: {raw}")
                return
        else:
            session = current_academic_session() or latest_academic_session()

        if session is None:
            self.stderr.write("No academic session exists. Create one first.")
            return

        created = 0
        updated = 0
        for student in Student.objects.select_related(
            "unit", "section", "department"
        ).iterator():
            before = student.enrollments.filter(session=session).first()
            sync_current_enrollment(student, session=session)
            if before is None:
                created += 1
            else:
                updated += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"{session.label}: {created} enrollment(s) created, "
                f"{updated} existing row(s) refreshed."
            )
        )
