"""Drop the result header table.

The previous migration removed the model from the project's state, but because
its database half was written by hand the table itself was left behind. An empty
table with no model pointing at it is exactly the kind of leftover that gets
found months later and assumed to be live, so it goes here.
"""

from django.db import migrations

TABLE = "exams_resultheader"


def drop_table(apps, schema_editor):
    db = schema_editor.connection
    quote = db.ops.quote_name
    # Introspection instead of information_schema: the latter does not exist
    # on SQLite, and the MySQL branch below it would fail on PostgreSQL's
    # catalog layout. Table list works the same on every backend.
    if TABLE in db.introspection.table_names():
        with db.cursor() as cursor:
            cursor.execute(f"DROP TABLE {quote(TABLE)}")


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("exams", "0015_swap_entry_fk_and_drop_result_header"),
    ]

    operations = [
        migrations.RunPython(drop_table, noop),
    ]
