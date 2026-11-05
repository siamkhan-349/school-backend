"""Copy the Managing Committee into the Board of Trustees (one-off helper).

Run: python manage.py seed_trustees_from_committee [--dry-run] [--force] [--include-duplicates]

Why: the Board of Trustees page was added after the committee was filled in, so
the board starts empty. This copies every active committee row (position, name,
designation, contacts, order, tree level, photo reference) and fills the two
fields the committee table does not have — ``career`` and ``message`` — from
``website.trustee_seed_data`` (draft text written for this project).

Idempotent and non-destructive:
  * one board row per active committee person — the committee table has two
    rows for each of two people (their seats), and this keeps one row each so
    a biography is never shown twice under the same name. Use
    ``--include-duplicates`` to copy every seat instead;
  * re-runs never duplicate (matched by name); new rows always get the
    committee's position/order/band, and existing rows are only rewritten
    with ``--force``;
  * the draft text only fills fields that are still blank — anything the
    school edits later is never overwritten by a re-run;
  * photos are NOT re-uploaded: the committee's image path is shared, and the
    trustee delete flow already checks whether a file is still in use.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from website.models import CommitteeMember, Trustee
from website.trustee_seed_data import TRUSTEE_DRAFTS


class Command(BaseCommand):
    help = "Copy Managing Committee members into the Board of Trustees with draft biographies."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Show what would change, write nothing.")
        parser.add_argument(
            "--force",
            action="store_true",
            help="Re-apply the committee fields to existing trustees.",
        )
        parser.add_argument(
            "--include-duplicates",
            action="store_true",
            help="Copy every committee seat, even when the person already has a board row.",
        )

    def handle(self, *args, **options):
        dry = options["dry_run"]
        force = options["force"]

        members = list(CommitteeMember.objects.filter(is_active=True).order_by("sort_order", "id"))
        if not members:
            self.stdout.write(self.style.WARNING("No active committee members — nothing to copy."))
            return

        created = updated = skipped = 0
        seen: set[str] = set()

        with transaction.atomic():
            for member in members:
                name = (member.name or "").strip()
                position = (member.position or "").strip()
                if not name or not position:
                    continue

                key = name.lower()
                if key in seen and not options["include_duplicates"]:
                    skipped += 1
                    self.stdout.write(
                        f"  skip  {position} - {name} (already on the board: one row per person)"
                    )
                    continue
                seen.add(key)

                draft = TRUSTEE_DRAFTS.get(name, {})
                trustee = Trustee.objects.filter(name=name).order_by("pk").first()
                is_new = trustee is None

                if is_new:
                    trustee = Trustee(name=name, position=position)
                if is_new or force:
                    trustee.position = position
                    trustee.designation = member.designation
                    trustee.phone = member.phone
                    trustee.email = member.email
                    trustee.note = member.note
                    trustee.sort_order = member.sort_order
                    trustee.tree_level = member.tree_level
                    trustee.is_active = True

                # Photos: share the committee's stored file (never copy bytes).
                if not trustee.photo and member.photo:
                    trustee.photo = member.photo

                # Draft text only lands in fields that are still blank.
                if not (trustee.career or "").strip() and draft.get("career"):
                    trustee.career = draft["career"].strip()
                if not (trustee.message or "").strip() and draft.get("message"):
                    trustee.message = draft["message"].strip()

                if not dry:
                    trustee.save()  # slug derives from the name on save

                if is_new:
                    created += 1
                    self.stdout.write(f"  add   {position} - {name}  (/{trustee.slug})")
                else:
                    updated += 1
                    self.stdout.write(f"  keep  {position} - {name}  (/{trustee.slug})")

        verb = "Would write" if dry else "Wrote"
        self.stdout.write(
            self.style.SUCCESS(
                f"{verb}: {created} new, {updated} existing kept/filled, {skipped} duplicate seat(s) skipped."
            )
        )
