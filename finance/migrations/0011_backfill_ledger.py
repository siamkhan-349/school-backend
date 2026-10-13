from django.db import migrations


def backfill_ledger(apps, schema_editor):
    Payment = apps.get_model("finance", "Payment")
    SalaryRecord = apps.get_model("finance", "SalaryRecord")
    LedgerTransaction = apps.get_model("finance", "LedgerTransaction")

    for payment in Payment.objects.filter(paid__gt=0).select_related("student"):
        ref = payment.public_id or f"pay_{payment.pk}"
        if LedgerTransaction.objects.filter(ref_type="payment", ref_id=ref).exists():
            continue
        LedgerTransaction.objects.create(
            date=payment.payment_date,
            kind="income",
            head=payment.fee_type or "Tuition Fee",
            amount=payment.paid,
            ref_type="payment",
            ref_id=ref,
            note=f"Fee from {payment.student.name} ({payment.receipt_number})",
        )

    for salary in SalaryRecord.objects.filter(status="paid").select_related(
        "employee"
    ):
        ref = salary.public_id or f"sal_{salary.pk}"
        if LedgerTransaction.objects.filter(ref_type="salary", ref_id=ref).exists():
            continue
        name = salary.employee.name if salary.employee else "—"
        LedgerTransaction.objects.create(
            date=salary.payment_date,
            kind="expense",
            head="Salary",
            amount=salary.net_salary,
            ref_type="salary",
            ref_id=ref,
            note=f"Salary {salary.month}/{salary.year} — {name}",
        )


class Migration(migrations.Migration):

    dependencies = [
        ('finance', '0010_ledger'),
    ]

    operations = [
        migrations.RunPython(backfill_ledger, migrations.RunPython.noop),
    ]
