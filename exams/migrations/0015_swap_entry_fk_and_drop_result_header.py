"""Swap the entry's foreign key from the header to the exam, then drop the header.

The database half is written by hand because the two columns have to be swapped
in an order Django's field operations cannot express: the unique constraint on
(result, student) has to be lifted before the column it names can be dropped, and
the replacement column has to be renamed into place before the constraint goes
back. Letting the schema editor sequence that produced a table with a constraint
pointing at a column that no longer existed.

The state half is declarative, so the model and the migration history still
describe the same field.
"""

from django.db import migrations, models
import django.db.models.deletion

TABLE = "exams_resultentry"
EXAM_TABLE = "exams_omrexam"
CONSTRAINT = "unique_result_entry"
FK_NAME = "exams_resultentry_result_id_fk_exams_omrexam_id"


def _columns(cursor, quote):
    cursor.execute(f"SHOW COLUMNS FROM {quote(TABLE)}")
    return {row[0] for row in cursor.fetchall()}


def _index_names(cursor, quote):
    cursor.execute(f"SHOW INDEX FROM {quote(TABLE)}")
    return {row[2] for row in cursor.fetchall()}


def _foreign_keys(cursor, quote, column):
    """The FK constraints sitting on `column`, by constraint name.

    Needed by name rather than by column, because MariaDB refuses to rename or
    retype a column that a foreign key still depends on: it falls back to
    ALGORITHM=COPY, which the server does not support for that case.
    """
    cursor.execute(
        "SELECT DISTINCT rc.CONSTRAINT_NAME "
        "FROM information_schema.REFERENTIAL_CONSTRAINTS rc "
        "JOIN information_schema.KEY_COLUMN_USAGE kcu "
        "  ON kcu.CONSTRAINT_NAME = rc.CONSTRAINT_NAME "
        " AND kcu.CONSTRAINT_SCHEMA = rc.CONSTRAINT_SCHEMA "
        "WHERE rc.CONSTRAINT_SCHEMA = DATABASE() "
        "  AND rc.TABLE_NAME = %s "
        "  AND kcu.COLUMN_NAME = %s",
        [TABLE, column],
    )
    return [row[0] for row in cursor.fetchall()]


def _drop_fks(cursor, quote, vendor, column):
    for name in _foreign_keys(cursor, quote, column):
        if vendor == "mysql":
            cursor.execute(f"ALTER TABLE {quote(TABLE)} DROP FOREIGN KEY {quote(name)}")
        else:
            cursor.execute(f"ALTER TABLE {quote(TABLE)} DROP CONSTRAINT {quote(name)}")


def _exam_pk_type(cursor):
    """The declared type of the exam's primary key.

    The old result_id was sized for the header's key, which is a different
    column with a different type, so the swap has to retype it. Reading the type
    rather than assuming one keeps this working whatever DEFAULT_AUTO_FIELD the
    project is on.
    """
    cursor.execute(
        "SELECT COLUMN_TYPE FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = 'id'",
        [EXAM_TABLE],
    )
    row = cursor.fetchone()
    if not row:
        raise RuntimeError(f"{EXAM_TABLE} has no id column to point at")
    return row[0]


def swap_column(apps, schema_editor):
    """Rename exam_id into result_id and restore the unique constraint.

    Written to be safe to re-run: MySQL commits DDL as it goes, so a failure
    half way through leaves the table partly swapped, and this has to be able to
    finish the job rather than fail again on the step that already succeeded.
    """
    db = schema_editor.connection
    if db.vendor != "mysql":
        swap_column_generic(apps, schema_editor)
        return
    vendor = db.vendor
    quote = db.ops.quote_name

    with db.cursor() as cursor:
        columns = _columns(cursor, quote)
        indexes = _index_names(cursor, quote)

        # The foreign key has to go first. On a fresh database MySQL satisfies
        # it with the unique index, because that index leads on result_id, so
        # dropping the index while the key still exists is refused.
        for column in ("result_id", "exam_id"):
            if column in columns:
                _drop_fks(cursor, quote, vendor, column)

        if CONSTRAINT in indexes:
            if vendor == "mysql":
                cursor.execute(
                    f"ALTER TABLE {quote(TABLE)} DROP INDEX {quote(CONSTRAINT)}"
                )
            else:
                cursor.execute(
                    f"ALTER TABLE {quote(TABLE)} DROP CONSTRAINT {quote(CONSTRAINT)}"
                )

        pk_type = _exam_pk_type(cursor)

        # Work out where the entries are pointing before anything is dropped, so
        # the link can be put back even if a previous run lost the column.
        if "exam_id" in columns:
            source = "exam_id"
        elif "result_id" in columns:
            source = "result_id"
        else:
            source = None

        if source:
            cursor.execute(
                f"SELECT COUNT(*) FROM {quote(TABLE)} "
                f"WHERE {quote(source)} IS NULL"
            )
            orphans = cursor.fetchone()[0]
            if orphans:
                raise RuntimeError(
                    f"{orphans} result entries have no exam to point at; "
                    "the header merge did not repoint them"
                )

        if source == "exam_id":
            # The old column is still sitting there under the name the rename is
            # trying to take, so it has to go before the rename, or the new
            # column lands on top of it.
            if "result_id" in _columns(cursor, quote):
                cursor.execute(f"ALTER TABLE {quote(TABLE)} DROP COLUMN result_id")
            cursor.execute(
                f"ALTER TABLE {quote(TABLE)} "
                f"CHANGE exam_id result_id {pk_type} NOT NULL"
            )
        elif "result_id" in _columns(cursor, quote):
            # Already renamed by an earlier run, but possibly still carrying the
            # header's column width, which the foreign key would reject.
            _drop_fks(cursor, quote, vendor, "result_id")
            cursor.execute(
                f"ALTER TABLE {quote(TABLE)} "
                f"MODIFY result_id {pk_type} NOT NULL"
            )
        else:
            # Neither column is left. The entries can only belong to the exam
            # that absorbed their header, and there has to be exactly one for
            # that to be a fact rather than a guess.
            cursor.execute(f"SELECT id FROM {quote(EXAM_TABLE)} ORDER BY id")
            exam_ids = [row[0] for row in cursor.fetchall()]
            if len(exam_ids) != 1:
                raise RuntimeError(
                    "the entry's exam column is missing and there are "
                    f"{len(exam_ids)} exams to choose from, so the roster "
                    "cannot be reattached automatically"
                )
            cursor.execute(
                f"ALTER TABLE {quote(TABLE)} "
                f"ADD COLUMN result_id {pk_type} NULL"
            )
            cursor.execute(
                f"UPDATE {quote(TABLE)} SET result_id = %s", [exam_ids[0]]
            )
            cursor.execute(
                f"ALTER TABLE {quote(TABLE)} "
                f"MODIFY result_id {pk_type} NOT NULL"
            )

        # Put the foreign key back, then the uniqueness: one student one entry,
        # pointed at the exam that absorbed the header.
        if not _foreign_keys(cursor, quote, "result_id"):
            if vendor == "mysql":
                cursor.execute(
                    f"ALTER TABLE {quote(TABLE)} "
                    f"ADD CONSTRAINT {quote(FK_NAME)} "
                    f"FOREIGN KEY (result_id) REFERENCES {quote(EXAM_TABLE)} (id)"
                )
            else:
                cursor.execute(
                    f"ALTER TABLE {quote(TABLE)} "
                    f"ADD CONSTRAINT {quote(FK_NAME)} "
                    f"FOREIGN KEY (result_id) REFERENCES {quote(EXAM_TABLE)} (id)"
                )

        if CONSTRAINT not in _index_names(cursor, quote):
            if vendor == "mysql":
                cursor.execute(
                    f"ALTER TABLE {quote(TABLE)} "
                    f"ADD UNIQUE INDEX {quote(CONSTRAINT)} (result_id, student_id)"
                )
            else:
                cursor.execute(
                    f"ALTER TABLE {quote(TABLE)} "
                    f"ADD CONSTRAINT {quote(CONSTRAINT)} UNIQUE (result_id, student_id)"
                )


def noop(apps, schema_editor):
    pass


def swap_column_generic(apps, schema_editor):
    """PostgreSQL/SQLite path: same end schema via the schema editor.

    The MySQL path above replays a live data migration with hand-written DDL.
    School installs are fresh databases (no header-era rows exist), and the
    MySQL-only statements (SHOW COLUMNS, CHANGE/MODIFY) are syntax errors
    everywhere else — so here the swap is expressed as field operations and
    the editor writes the vendor's own DDL (SQLite remakes the table, which
    also preserves any rows). If legacy rows ever do reach this path, it
    refuses loudly instead of dropping their exam link silently.
    """
    db = schema_editor.connection
    with db.cursor() as cursor:
        columns = {
            field.name
            for field in db.introspection.get_table_description(cursor, TABLE)
        }
        if "exam_id" in columns:
            cursor.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE exam_id IS NOT NULL")
            legacy = cursor.fetchone()[0]
            if legacy:
                raise RuntimeError(
                    f"{legacy} result entries still point at the old exam column; "
                    "run this migration on MySQL to replay the data swap."
                )
    ResultEntry = apps.get_model("exams", "ResultEntry")
    OmrExam = apps.get_model("exams", "OmrExam")
    schema_editor.remove_field(ResultEntry, ResultEntry._meta.get_field("exam"))
    old_result = ResultEntry._meta.get_field("result")
    new_result = models.ForeignKey(
        OmrExam, on_delete=django.db.models.deletion.CASCADE, related_name="entries"
    )
    new_result.set_attributes_from_name("result")
    schema_editor.alter_field(ResultEntry, old_result, new_result, strict=True)


class Migration(migrations.Migration):
    dependencies = [
        ("exams", "0014_merge_result_header_into_omr_exam"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(swap_column, noop)],
            state_operations=[
                migrations.RemoveField(
                    model_name="resultentry",
                    name="exam",
                ),
                migrations.AlterField(
                    model_name="resultentry",
                    name="result",
                    field=models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="entries",
                        to="exams.omrexam",
                    ),
                ),
                migrations.AddIndex(
                    model_name="omrexam",
                    index=models.Index(
                        fields=["class_room", "batch", "exam_date"],
                        name="idx_omr_exam_class_batch_date",
                    ),
                ),
                migrations.DeleteModel(name="ResultHeader"),
            ],
        ),
    ]
