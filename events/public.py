"""Deprecated public projection of the school-management Notice & Events rows.

The public website board is now fed exclusively by ``website.SiteNewsEvent``
(Website → News & Events); these helpers are no longer imported by the site —
kept only until the management module needs its own public export.
"""

from django.db.models import Q

from core.api import as_date_iso
from core.photos import photo_url
from core.schooltime import local_today, local_zone

from .models import Event

# Audiences that may appear on the public site.
PUBLIC_AUDIENCES = (Event.Audience.ALL, Event.Audience.PARENTS)


def public_event_queryset():
    """Published, non-internal rows in a stable display order."""
    today = local_today()
    return (
        Event.objects.filter(
            status=Event.Status.PUBLISHED,
            audience__in=PUBLIC_AUDIENCES,
        )
        .filter(Q(publish_date__isnull=True) | Q(publish_date__lte=today))
        .order_by("-event_date", "-id")
    )


def public_event_data(event):
    """camelCase shape shared by ``/public/events`` and ``/public/site``."""
    published_on = event.publish_date or event.created_at.astimezone(local_zone()).date()
    return {
        "id": event.pk,
        "kind": event.type,
        "kindLabel": event.get_type_display(),
        "title": event.title,
        "body": event.description,
        "publishedOn": as_date_iso(published_on),
        "eventDate": as_date_iso(event.event_date),
        "location": event.location,
        "imageUrl": photo_url(event.image),
        "audience": event.audience,
        # The management row has no external URL. The public page anchors to
        # the full card so the compact home preview can link to it.
        "url": f"/notices#notice-{event.pk}",
        "isUpcoming": event.event_date >= local_today(),
    }
