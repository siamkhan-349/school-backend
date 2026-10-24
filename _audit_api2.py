import json, urllib.request, urllib.error, time

BASE = "http://127.0.0.1:8000"
token = open("C:/Users/ADMIN/AppData/Local/Temp/opencode/token.txt").read().strip()

def req(method, path, data=None):
    url = BASE + path
    body = json.dumps(data).encode() if data is not None else None
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
    r = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            raw = resp.read().decode()
            try: j = json.loads(raw)
            except: j = None
            return resp.status, j
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try: j = json.loads(raw)
        except: j = None
        return e.code, j
    except Exception as e:
        return -1, {"err": str(e)}

# GET endpoints (frontend-used)
gets = [
  "/school/modules",
  "/reports/overview",
  "/students",
  "/students?perPage=5",
  "/teachers",
  "/teacher-subjects",
  "/salary-types",
  "/meta/classes",
  "/meta/departments",
  "/meta/sections",
  "/meta/sessions",
  "/meta/subjects",
  "/results",
  "/teacher-exams",
  "/parent/results?studentId=1",
  "/routines",
  "/attendance?date=2026-10-13&classId=cls_1",
  "/attendance/summary",
  "/attendance/summary-by-student",
  "/staff-attendance?date=2026-10-13",
  "/staff-attendance/monthly?month=2026-10",
  "/staff-attendance/months",
  "/payments",
  "/payments/dues",
  "/payment-methods",
  "/fees/heads",
  "/fees/structure?classId=cls_1",
  "/fees/structure/overview",
  "/fees/catalog?classId=cls_1",
  "/fees/catalog/overview",
  "/fees/extra",
  "/fees/extra/preview?classId=cls_1",
  "/salary",
  "/salary/sheet-draft?month=10&year=2026",
  "/leaves",
  "/ledger",
  "/ledger/summary",
  "/ledger-heads",
  "/sms/balance",
  "/sms/templates",
  "/sms/messages",
  "/coaching/users",
  "/system/admin",
  "/events",
  "/system/config",
  "/coaching/modules",
  "/filter-options",
  "/meta/classes/reorder",
]

print(f"{'STATUS':>6}  PATH")
for p in gets:
    st, j = req("GET", p)
    flag = "" if st == 200 else "  <--"
    print(f"{st:>6}  {p}{flag}")

# POST endpoints that should not 404 (just check route exists, expect 400 maybe)
posts = [
  ("/meta/classes/reorder", {"ids": []}),
  ("/students/bulk-status", {"status": "active"}),
]
print("\nPOST checks:")
for p, d in posts:
    st, j = req("POST", p, d)
    print(f"{st:>6}  POST {p}  {str(j)[:80] if j else ''}")
