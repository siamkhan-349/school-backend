from django.db import migrations, models


class Migration(migrations.Migration):
    """The public notice/event board moves back under website ownership.

    The board rows the public site renders now come from ``SiteNewsEvent``
    (the Website → News & Events tab); the school-management ``events.Event``
    rows stay internal (panels + SMS) and no longer reach ``/public/site``.
    """

    dependencies = [
        ("website", "0020_delete_notice"),
    ]

    operations = [
        migrations.CreateModel(
            name="SiteNewsEvent",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("title", models.CharField(max_length=255)),
                ("description", models.TextField(blank=True)),
                ("event_date", models.DateField(db_index=True)),
                (
                    "type",
                    models.CharField(
                        choices=[
                            ("notice", "Notice"),
                            ("news", "News"),
                            ("event", "Event"),
                            ("exam", "Exam"),
                            ("meeting", "Meeting"),
                        ],
                        db_index=True,
                        default="notice",
                        max_length=10,
                    ),
                ),
                ("location", models.CharField(blank=True, max_length=128)),
                ("image", models.CharField(blank=True, max_length=255)),
                ("is_published", models.BooleanField(db_index=True, default=False)),
            ],
            options={
                "verbose_name": "Site News / Event",
                "verbose_name_plural": "Site News & Events",
                "ordering": ("-event_date", "-id"),
            },
        ),
    ]
