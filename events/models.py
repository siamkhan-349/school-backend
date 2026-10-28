from django.db import models

from core.models import TimeStampedModel


class Event(TimeStampedModel):

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        ARCHIVED = "archived", "Archived"

    class Type(models.TextChoices):
        NEWS = "news", "News"
        EVENT = "event", "Event"
        EXAM = "exam", "Exam"
        MEETING = "meeting", "Meeting"
        NOTICE = "notice", "Notice"

    class Audience(models.TextChoices):
        TEACHERS = "teachers", "Teachers"
        PARENTS = "parents", "Parents"
        ALL = "all", "All"

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    event_date = models.DateField(db_index=True)
    publish_date = models.DateField(null=True, blank=True)
    type = models.CharField(
        max_length=20, choices=Type.choices, default=Type.NOTICE, db_index=True
    )
    location = models.CharField(max_length=128, blank=True)
    image = models.CharField(max_length=255, blank=True)
    audience = models.CharField(
        max_length=20, choices=Audience.choices, default=Audience.ALL
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True
    )

    class Meta:
        ordering = ("event_date",)
        indexes = [
            models.Index(fields=("status", "publish_date"), name="idx_event_status_pub"),
        ]

    def __str__(self):
        return self.title