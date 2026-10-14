import re

from django.conf import settings
from django.http import HttpResponse, Http404
from django.urls import get_resolver
from django.views import View

ALLOWED_METHODS = ("get", "post", "put", "patch", "delete")


def _collect(pattern_list, prefix, out):
    for pattern in pattern_list:
        if hasattr(pattern, "url_patterns"):
            _collect(pattern.url_patterns, prefix + str(pattern.pattern), out)
            continue

        path = (prefix + str(pattern.pattern)).lstrip("^").rstrip("$")
        callback = getattr(pattern, "callback", None)
        module = getattr(callback, "__module__", "") or ""
        name = pattern.name or ""

        methods = _methods(callback)
        out.append(
            {
                "path": path,
                "name": name,
                "module": module,
                "methods": methods,
            }
        )


def _methods(callback):
    actions = getattr(callback, "actions", None)
    if actions:
        return [m.upper() for m in actions if m in ALLOWED_METHODS]
    cls = getattr(callback, "cls", None) or getattr(callback, "view_class", None)
    if cls:
        return [
            m.upper()
            for m in ALLOWED_METHODS
            if hasattr(cls, m)
        ]
    return []


def _clean_path(path):
    path = path.replace("^", "").replace("$", "")
    path = re.sub(r"\.[a-z]+\$", "", path)
    path = re.sub(r"\(\?P<([^>]+)>[^)]*\)", r"<\1>", path)
    return "/" + path.rstrip("/") + "/"


def _visible(row):
    if row["path"].lstrip("^").startswith("admin"):
        return False
    if "format" in row["path"]:
        return False
    if row["module"].startswith("django") and not row["name"]:
        return False
    return True


DESCRIPTIONS = {
    "auth-login": 'POST {"username", "password"} → {access, refresh, user}',
    "auth-refresh": 'POST {refresh} → rotated {access, refresh, user}',
    "auth-logout": "POST {refresh} → blacklist refresh (needs Bearer access)",
    "auth-me": "GET → signed-in user profile",
        "student-list": "GET list (filters: q, classroom, section, status) / POST create (nested guardian + subjects)",
    "student-detail": "Student by id — GET / PUT / PATCH / DELETE",
    "student-student-attendance": "GET history (?from, ?to) / POST {date, status} mark",
    "student-student-attendance-summary": "GET counts by status in range",
    "student-student-fees": "GET fee breakdown by fee type",
    "student-student-payments": "GET history / POST create (management only)",
    "student-student-results": "GET published results (staff sees drafts)",
    "student-student-omr-marks": "GET OMR scores",
    "student-student-routine": "GET class routine (SAT→FRI order)",
    "student-student-overview": "GET one-call dashboard (profile + fees + recent)",
}

STYLE = """
body{font-family:system-ui,sans-serif;margin:36px auto;max-width:1080px;padding:0 20px;color:#1f2430}
h1{font-size:22px}h2{font-size:17px;margin-top:30px;border-bottom:1px solid #e2e8f0;padding-bottom:6px;color:#0f172a}
table{border-collapse:collapse;width:100%;font-size:13px}
th{background:#f8fafc;text-align:left;color:#475569}
td,th{border:1px solid #e2e8f0;padding:7px 10px;vertical-align:top}
code{background:#f1f5f9;padding:1px 5px;border-radius:4px;font-size:12px}
.verb{font-family:ui-monospace,Consolas,monospace;font-size:11px;font-weight:600;padding:2px 6px;border-radius:4px;margin-right:4px;white-space:nowrap}
.get{background:#ecfdf5;color:#047857}.post{background:#eff6ff;color:#1d4ed8}
.put{background:#fffbeb;color:#b45309}.patch{background:#fbf7ff;color:#6d28d9}
.delete{background:#fef2f2;color:#b91c1c}
.mono{font-family:ui-monospace,Consolas,monospace;font-size:12px}
.note{background:#fff7ed;border:1px solid #fed7aa;color:#7c2d12;padding:10px 14px;border-radius:8px;font-size:13px}
a{color:#1d4ed8;text-decoration:none}
"""

COLOURS = {"GET": "get", "POST": "post", "PUT": "put", "PATCH": "patch", "DELETE": "delete"}


def _render(rows):
    grouped = {}
    for row in rows:
        group = row["module"].split(".")[0] or "other"
        grouped.setdefault(group, []).append(row)

    header = (
        "<h1>CMS API Reference</h1>"
        '<p class="note">Dev-only route — returns 404 when <code>DEBUG</code> is off. '
        'Authenticate with header <code>Authorization: Bearer &lt;access&gt;</code>. '
        "Admin CRUD lives under <a href=\"/admin/\">/admin/</a> and is not listed.</p>"
    )
    body = []
    for group in sorted(grouped):
        size = len(grouped[group])
        body.append(f"<h2>{group} <small style='color:#94a3b8'>({size})</small></h2>")
        body.append("<table><tr><th style='width:150px'>Methods</th><th>Endpoint</th><th>Notes</th></tr>")
        for row in sorted(grouped[group], key=lambda r: r["path"]):
            display_path = _clean_path(row["path"])
            verbs = "".join(
                f'<span class="verb {COLOURS.get(m, "get")}">{m}</span>'
                for m in row["methods"]
            )
            desc = DESCRIPTIONS.get(row["name"], "")
            note = (
                f'<span class="mono" style="color:#64748b">{row["name"]}</span>'
                if row["name"]
                else ""
            )
            if desc:
                note = f"{note}<div style='margin-top:2px'>{desc}</div>"
            body.append(
                f'<tr><td>{verbs}</td>'
                f'<td class="mono">{display_path}</td>'
                f"<td>{note}</td></tr>"
            )
        body.append("</table>")

    return (
        f"<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>CMS API Reference</title><style>{STYLE}</style></head>"
        f"<body>{header}{''.join(body)}</body></html>"
    )


class ApiListView(View):
    def get(self, request):
        if not settings.DEBUG:
            raise Http404("API test page is disabled.")
        rows = []
        _collect(get_resolver().url_patterns, "", rows)
        rows = [r for r in rows if _visible(r)]
        return HttpResponse(_render(rows), content_type="text/html; charset=utf-8")
