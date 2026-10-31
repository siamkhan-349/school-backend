from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('website', '0024_heroslide_hero_enrichment'),
    ]

    operations = [
        migrations.AddField(
            model_name='committeemember',
            name='tree_level',
            field=models.PositiveSmallIntegerField(default=1),
        ),
    ]
