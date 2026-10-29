"""Messages become role-dynamic: any number of people can publish one.

- SiteMessage.role drops the fixed chairperson/principal choices pair; it is
  now a free-form grouping key so new slots ("founder", "vice-principal", …)
  can be added without another migration.
- HomeContent.message_teaser_role widens to store any of those roles.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("website", "0021_sitenewsevent"),
    ]

    operations = [
        migrations.AlterField(
            model_name="sitemessage",
            name="role",
            field=models.CharField(db_index=True, max_length=64),
        ),
        migrations.AlterField(
            model_name="homecontent",
            name="message_teaser_role",
            field=models.CharField(blank=True, max_length=40),
        ),
    ]
