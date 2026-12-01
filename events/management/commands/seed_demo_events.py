"""Demo notices & events for the manual screenshots.

The admin Notice & Events board, the teacher/parent Events pages and the
dashboards all read published rows, so an empty table makes every one of those
screens look broken in the manual. This seeds a small, realistic set.

Idempotent — rows are matched by title, so re-running never duplicates:

    python manage.py seed_demo_events
"""

from datetime import date

from django.core.management.base import BaseCommand

# title, type, audience, event_date, publish_date, location, description
EVENTS = [
    (
        "Half-Yearly Result Published",
        "exam",
        "all",
        date(2026, 11, 22),
        date(2026, 11, 22),
        "",
        "The Half-Yearly Examination 2026 results are published. "
        "Guardians can view subject-wise marks from the parent portal.",
    ),
    (
        "Parent-Teacher Meeting — Class 10",
        "meeting",
        "parents",
        date(2026, 11, 28),
        date(2026, 11, 20),
        "Class 10 — Room 15",
        "Discuss the half-yearly result and the preparation plan for the "
        "annual examination. Please arrive with your child's report card.",
    ),
    (
        "Staff Meeting — Exam Duties",
        "meeting",
        "teachers",
        date(2026, 11, 24),
        date(2026, 11, 21),
        "Teachers' Room",
        "Distribution of invigilation duty, question moderation and the "
        "marks-submission deadline for the annual examination.",
    ),
    (
        "Annual Sports Day 2026",
        "event",
        "all",
        date(2026, 12, 10),
        date(2026, 11, 18),
        "School Playground",
        "House-wise athletics, relay and cultural programme. Students should "
        "report by 8:00 AM in house colour.",
    ),
    (
        "Winter Vacation Notice",
        "notice",
        "all",
        date(2026, 12, 20),
        date(2026, 11, 19),
        "",
        "The school will remain closed for the winter vacation from "
        "20 December 2026 to 2 January 2027. Classes resume on 3 January.",
    ),
]


class Command(BaseCommand):
    help = "Seed published demo notices/events for the manual screenshots."

    def handle(self, *args, **options):
        from events.models import Event

        created = 0
        for title, kind, audience, event_date, publish_date, location, description in EVENTS:
            _, was_created = Event.objects.update_or_create(
                title=title,
                defaults={
                    "type": kind,
                    "audience": audience,
                    "event_date": event_date,
                    "publish_date": publish_date,
                    "location": location,
                    "description": description,
                    "status": Event.Status.PUBLISHED,
                },
            )
            created += 1 if was_created else 0
        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded demo notices — {created} new, {len(EVENTS)} total."
            )
        )
