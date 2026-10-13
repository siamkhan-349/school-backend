from django.db import migrations, models


DEFAULT_HEADS = [
    ("Tuition Fee", "income"),
    ("Admission Fee", "income"),
    ("Exam Fee", "income"),
    ("Donation", "income"),
    ("Rent Received", "income"),
    ("Canteen", "income"),
    ("Other Income", "income"),
    ("Salary", "expense"),
    ("House Rent", "expense"),
    ("Electricity", "expense"),
    ("Stationery", "expense"),
    ("Maintenance", "expense"),
    ("Transport", "expense"),
    ("Events", "expense"),
    ("Other Expense", "expense"),
]


def seed_heads(apps, schema_editor):
    LedgerHead = apps.get_model("finance", "LedgerHead")
    for name, kind in DEFAULT_HEADS:
        LedgerHead.objects.get_or_create(name=name, defaults={"kind": kind})


class Migration(migrations.Migration):

    dependencies = [
        ('finance', '0009_copy_structure_to_feeitems'),
    ]

    operations = [
        migrations.CreateModel(
            name='LedgerHead',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('name', models.CharField(db_index=True, max_length=128, unique=True)),
                ('kind', models.CharField(choices=[('income', 'Income'), ('expense', 'Expense')], db_index=True, max_length=20)),
                ('is_active', models.BooleanField(db_index=True, default=True)),
            ],
            options={
                'ordering': ('kind', 'name'),
            },
        ),
        migrations.CreateModel(
            name='LedgerTransaction',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('public_id', models.CharField(blank=True, db_index=True, max_length=64, null=True, unique=True)),
                ('date', models.DateField(db_index=True)),
                ('kind', models.CharField(choices=[('income', 'Income'), ('expense', 'Expense')], db_index=True, max_length=20)),
                ('head', models.CharField(db_index=True, max_length=128)),
                ('amount', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('ref_type', models.CharField(db_index=True, default='manual', max_length=20)),
                ('ref_id', models.CharField(blank=True, db_index=True, default='', max_length=64)),
                ('note', models.TextField(blank=True)),
            ],
            options={
                'ordering': ('-date', '-id'),
            },
        ),
        migrations.AddIndex(
            model_name='ledgertransaction',
            index=models.Index(fields=['kind', 'date'], name='idx_txn_kind_date'),
        ),
        migrations.RunPython(seed_heads, migrations.RunPython.noop),
    ]
