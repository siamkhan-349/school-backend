"""Charge only what was agreed: subject prices out, the paid course fee in.

`sync_student_subjects` used to stamp a subject's catalogue price onto every
student who took it, and `recalculate_fees` summed those rows into the balance.
So a student admitted to KA Unit on the 20,000 Course carried 22,400, and 179
of 180 students were carrying 367,550 of charges nobody had agreed to.

Two things were missing rather than merely wrong:

  * The subjects. A subject says what a student studies; it is not money.

  * The course fee. 168 students had paid exactly the 20,000 their unit charges
    -- four payments of 5,000, one of them an admission fee -- and no row
    saying so, which is why they sat at -18,600 rather than at nothing.

Subjects therefore go to nothing, the fee is written for whoever paid it, and
every balance is recomputed from what is on the record afterwards.
"""

from django.db import migrations
from django.db.models import Sum

ADMISSION_FEE = 2
OTHER_FEE = 3


def charge_only_what_was_agreed(apps, schema_editor):
    Student = apps.get_model("students", "Student")
    StudentSubject = apps.get_model("students", "StudentSubject")
    Subject = apps.get_model("academics", "Subject")
    Payment = apps.get_model("finance", "Payment")

    # 1. A subject is not a charge.
    plain = list(
        Subject.objects.filter(status__in=(1,)).values_list("id", flat=True)
    )
    if plain:
        StudentSubject.objects.filter(subject_id__in=plain).exclude(amount=0).update(
            amount=0
        )

    # 2. The admission fee that was paid and never written down.
    fee_by_unit = {
        subject.unit_id: subject
        for subject in Subject.objects.filter(
            status=ADMISSION_FEE, unit_id__isnull=False
        )
    }
    unit_of_student = dict(Student.objects.values_list("id", "unit_id"))
    already_charged = set(
        StudentSubject.objects.filter(subject__status__in=(ADMISSION_FEE, OTHER_FEE))
        .values_list("student_id", flat=True)
    )
    paid_by_student = dict(
        Payment.objects.filter(status="paid")
        .values_list("student_id")
        .annotate(total=Sum("paid"))
    )

    written = []
    for student_id, paid_total in paid_by_student.items():
        if student_id in already_charged:
            continue
        fee = fee_by_unit.get(unit_of_student.get(student_id))
        if fee is None:
            continue
        # Written only when what came in is what the fee costs, so a stray or
        # partial payment cannot be read as an admission nobody charged for.
        if paid_total != (fee.amount or 0):
            continue
        written.append(
            StudentSubject(
                student_id=student_id, subject=fee, amount=fee.amount or 0
            )
        )
    if written:
        StudentSubject.objects.bulk_create(written)

    # 3. Every balance, from the record as it now stands. `recalculate_fees` is
    #    a method on the real model and historical models have no methods.
    totals = dict(
        StudentSubject.objects.values_list("student_id").annotate(total=Sum("amount"))
    )
    students = list(Student.objects.all())
    for student in students:
        total = totals.get(student.pk, 0)
        paid = paid_by_student.get(student.pk, 0)
        student.total_amount = total
        student.paid_amount = paid
        student.due_amount = total - paid
    Student.objects.bulk_update(
        students, ["total_amount", "paid_amount", "due_amount"], batch_size=500
    )


class Migration(migrations.Migration):

    dependencies = [
        ("students", "0005_remove_student_public_id"),
        ("academics", "0007_alter_batch_id_alter_routine_id_alter_subject_id_and_more"),
        ("finance", "0003_payment_payment_months"),
    ]

    operations = [
        migrations.RunPython(
            charge_only_what_was_agreed, migrations.RunPython.noop
        ),
    ]
