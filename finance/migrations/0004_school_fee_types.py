from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('finance', '0003_payment_payment_months'),
    ]

    operations = [
        migrations.AlterField(
            model_name='payment',
            name='fee_type',
            field=models.CharField(choices=[('admission', 'Admission'), ('monthly', 'Monthly'), ('tuition', 'Tuition'), ('exam', 'Exam'), ('transport', 'Transport'), ('lab', 'Lab'), ('re-registration', 'Re-Registration'), ('other', 'Other')], default='monthly', max_length=32),
        ),
    ]
