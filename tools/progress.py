"""Quick progress check: prod totals for the heavy collections."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from push_to_prod import Api  # noqa: E402


def total(api, path, **params):
    query = "&".join([f"{k}={v}" for k, v in params.items()] + ["page=1", "perPage=1"])
    data = api.call("GET", f"{path}?{query}")
    if isinstance(data, dict):
        return (data.get("pagination") or {}).get("total")
    return len(data or [])


def main():
    api = Api(
        os.environ.get("PROD_BASE", "https://schoolback1.shuvecchagroup.com"),
        os.environ.get("PROD_USER", "admin"),
        os.environ.get("PROD_PASS", ""),
    )
    api.login()
    for label, path in (
        ("students", "/students"),
        ("attendance", "/attendance"),
        ("exams", "/results"),
        ("payments", "/payments"),
        ("salary", "/salary"),
        ("staff-attendance", "/staff-attendance"),
        ("events", "/events"),
        ("sms templates", "/sms/templates"),
        ("admissions", "/admission-applications"),
    ):
        try:
            print(f"{label:18} {total(api, path)}")
        except Exception as exc:  # noqa: BLE001
            print(f"{label:18} ERR {exc}")


if __name__ == "__main__":
    main()
