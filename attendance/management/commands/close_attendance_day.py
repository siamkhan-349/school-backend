from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = (
        "Close attendance days: missing students become absent (holiday on "
        "holidays). With --auto the super-admin's Auto day close switch is "
        "honoured — nothing closes while it is off."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--auto",
            action="store_true",
            help=(
                "Follow the Auto day close setting: close every open day back "
                "to yesterday (and today once school end + grace has passed). "
                "Ignored days are skipped; safest for a cron entry."
            ),
        )
        parser.add_argument(
            "--staff",
            action="store_true",
            help="Close the STAFF/Payroll roster instead of the student one.",
        )
        parser.add_argument(
            "--date",
            default="",
            help="YYYY-MM-DD in the SCHOOL timezone (default today). Ignored with --auto.",
        )
        parser.add_argument(
            "--class-id", default="", help="Unit public_id (default all)"
        )

    def handle(self, *args, **options):
        import datetime as _dt

        from academics.models import Unit
        from attendance.autoclose import (
            close_day,
            close_pending_days,
            config,
        )
        from attendance.holidays import local_today

        if options["auto"]:
            cfg = config()
            student_on = bool(cfg and getattr(cfg, "auto_close_enabled", False))
            staff_on = bool(
                cfg and getattr(cfg, "staff_auto_close_enabled", False)
            )
            if not student_on and not staff_on:
                self.stdout.write(
                    "Auto day close is off for students and staff — nothing to do."
                )
                return
            if student_on:
                changed = close_pending_days()
                if not changed:
                    self.stdout.write("Students: no open days.")
                for day, result in changed.items():
                    self.stdout.write(
                        f"Students {day}: {result['absent']} absent, {result['holiday']} holiday."
                    )
            if staff_on:
                from attendance.staffclose import close_pending_staff_days

                staff_changed = close_pending_staff_days()
                if not staff_changed:
                    self.stdout.write("Staff: no open days.")
                for day, result in staff_changed.items():
                    self.stdout.write(
                        f"Staff {day}: {result['absent']} absent, {result['holiday']} holiday."
                    )
            return

        raw = (options["date"] or local_today().isoformat())[:10]
        day = _dt.date.fromisoformat(raw)
        if options["staff"]:
            from attendance.staffclose import close_staff_day

            result = close_staff_day(day, force=True)
            self.stdout.write(
                f"Staff {day}: {result['absent']} absent, {result['holiday']} holiday."
            )
            return
        units = None
        if options["class_id"]:
            unit = Unit.objects.filter(public_id=options["class_id"]).first()
            if not unit:
                self.stderr.write("Class not found.")
                return
            units = [unit]
        # A manual run is a deliberate act: it does not wait for the end of
        # the day, exactly like the "Close day" button.
        result = close_day(day, units=units, force=True)
        self.stdout.write(
            f"{day}: {result['absent']} absent, {result['holiday']} holiday."
        )
