"""Reconcile the receipts on production against the local Payment table.

    python tools/reconcile_payments.py            # report only
    python tools/reconcile_payments.py --apply    # delete extras, push missing

Receipts are matched on student + day + head + money, because production
regenerates receipt numbers and its ids differ from ours.
"""

import os
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
for path in (BACKEND, HERE):
    if path not in sys.path:
        sys.path.insert(0, path)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from finance.models import Payment  # noqa: E402
from push_to_prod import Api, ApiError, flt, get_payments, iso  # noqa: E402


def key_of(student_id, row):
    return (
        str(student_id),
        str(row.get("paymentDate") or "")[:10],
        (row.get("feeType") or "").strip(),
        round(flt(row.get("amount")), 2),
        round(flt(row.get("paid")), 2),
        round(flt(row.get("discount")), 2),
    )


def local_key(student_id, row):
    return (
        str(student_id),
        iso(row.payment_date),
        (row.fee_type or "").strip(),
        round(flt(row.amount), 2),
        round(flt(row.paid), 2),
        round(flt(row.discount), 2),
    )


def payload(student_id, row):
    body = {
        "studentId": student_id,
        "feeType": row.fee_type,
        "amount": flt(row.amount),
        "discount": flt(row.discount),
        "paid": flt(row.paid),
        "paymentDate": iso(row.payment_date),
        "paymentMethod": row.payment_method.type if row.payment_method else "cash",
        "paymentMonths": row.payment_months or [],
        "collectorName": row.collector_name or "Admin",
        "notes": row.notes or "",
    }
    return body


def main():
    apply = "--apply" in sys.argv

    api = Api(
        os.environ.get("PROD_BASE", "https://schoolback1.shuvecchagroup.com"),
        os.environ.get("PROD_USER", "admin"),
        os.environ.get("PROD_PASS", ""),
    )
    api.login()

    import json

    with open(os.path.join(HERE, "_prod_map.json"), encoding="utf-8") as handle:
        students = json.load(handle)["students"]

    remote = get_payments(api)
    print(f"prod receipts: {len(remote)}")

    remote_by_key = defaultdict(list)
    for row in remote:
        remote_by_key[key_of(row.get("studentId"), row)].append(row)

    local_by_key = defaultdict(list)
    for row in Payment.objects.select_related("payment_method").order_by("payment_date", "pk"):
        student_id = students.get(str(row.student_id))
        if not student_id:
            print(f"  ! student {row.student_id} not mapped ({row.receipt_number})")
            continue
        local_by_key[local_key(student_id, row)].append((student_id, row))

    extras = []
    for key, rows in remote_by_key.items():
        want = len(local_by_key.get(key, []))
        if len(rows) > want:
            # newest first: the ones a retry created sit at the end
            ordered = sorted(rows, key=lambda r: str(r.get("createdAt") or ""))
            extras.extend(ordered[want:])
    missing = []
    for key, rows in local_by_key.items():
        have = len(remote_by_key.get(key, []))
        if len(rows) > have:
            missing.extend(rows[have:])

    print(f"duplicates to remove: {len(extras)}")
    for row in extras:
        print(
            "   extra",
            row.get("id"),
            key_of(row.get("studentId"), row),
            row.get("receiptNo") or row.get("receiptNumber"),
            row.get("createdAt"),
        )
    print(f"missing to push: {len(missing)}")
    for student_id, row in missing:
        print("   missing", student_id, local_key(student_id, row), row.receipt_number)

    if not apply:
        return

    removed = 0
    for row in extras:
        try:
            api.call("DELETE", "/payments/" + row["id"])
            removed += 1
        except ApiError as exc:
            print(f"  ! delete {row['id']}: {exc}")
    pushed = 0
    for student_id, row in missing:
        try:
            api.call("POST", "/payments", payload(student_id, row))
            pushed += 1
        except ApiError as exc:
            print(f"  ! push {row.receipt_number}: {exc}")
    print(f"removed {removed}, pushed {pushed}")


if __name__ == "__main__":
    main()
