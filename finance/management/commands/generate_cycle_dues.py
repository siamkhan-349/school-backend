import datetime

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Accrue recurring fee dues up to today (monthly job)."

    def add_arguments(self, parser):
        parser.add_argument("--as-of", default="", help="YYYY-MM-DD (default today)")
        parser.add_argument("--class-id", default="", help="Unit public_id (default all)")

    def handle(self, *args, **options):
        from academics.models import Unit
        from finance.cycle import generate_cycle_dues

        as_of = None
        if options["as_of"]:
            as_of = datetime.date.fromisoformat(options["as_of"][:10])
        unit = None
        if options["class_id"]:
            unit = Unit.objects.filter(public_id=options["class_id"]).first()
            if not unit:
                self.stderr.write("Class not found.")
                return
        result = generate_cycle_dues(as_of=as_of, unit=unit)
        self.stdout.write(
            f"Generated {result['created']} dues for {result['students']} students."
        )
