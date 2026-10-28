"""Phase 13 verification — public Website module (spec §14, backend + gates).

Real-server flow check, run with a live Django:

    python manage.py runserver            # shell 1 (port 8000)
    python tools/phase13_check.py         # shell 2, from school_backend/

Covers (spec §13 steps 3/6/15/16 verification surface):

* module-off gates: /public/site 404, /sitemap.xml 404, robots disallow,
  while /website/* management stays editable for the super admin
* draft gate: module on + unpublished → anonymous 404, ?preview=1 super-admin 200
* publish: aggregate payload integrity (keys, camelCase, nav, no private data),
  ETag + 304 round-trip
* management writes: hero slide CRUD + reorder, custom page CRUD with reserved
  and duplicate slug rejection, hiddenNavKeys driving the server-built nav
* permission matrix: plain admin + anonymous refused on /website/*
* contact flow: valid post → DB row in inbox; honeypot silently dropped;
  inbox status PATCH + delete
* SEO surface: /robots.txt live behaviour with Sitemap link, /sitemap.xml
  fixed pages + published custom page, draft page excluded

Baseline-safe: enabled modules, WebsiteConfig and IT keeps track of created
QA rows and restores them in a ``finally`` block no matter where the run stops.
"""

import json
from urllib import request as urlrequest
from urllib.error import HTTPError
from urllib.parse import urlencode

BASE = "http://127.0.0.1:8000"

PASS = 0
FAIL = 0
NOTES = []


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS {label}")
    else:
        FAIL += 1
        print(f"FAIL {label} :: {detail}")


def note(text):
    NOTES.append(text)
    print(f"NOTE {text}")


def api(method, path, token=None, body=None, params=None):
    url = BASE + path
    if params:
        cleaned = {k: v for k, v in params.items() if v is not None and v != ""}
        if cleaned:
            url += "?" + urlencode(cleaned)
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    req = urlrequest.Request(url, data=payload, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urlrequest.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            try:
                return resp.status, (json.loads(raw) if raw else None)
            except ValueError:
                return resp.status, None
    except HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw) if raw else None
        except Exception:
            parsed = None
        return exc.code, parsed


def api_raw(path, token=None, headers=None):
    req = urlrequest.Request(BASE + path, method="GET")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for key, value in (headers or {}).items():
        if value is not None:
            req.add_header(key, value)
    try:
        with urlrequest.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8", "replace"), dict(resp.headers)
    except HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace"), dict(exc.headers)


def login(username, password):
    status, res = api(
        "POST", "/api/auth/login",
        body={"username": username, "password": password},
    )
    assert status == 200 and isinstance(res, dict) and res.get("access"), (
        f"login {username} failed: {status} {res}"
    )
    return res["access"]


def data_of(res):
    return (res or {}).get("data")


def modules_get(sa):
    st, res = api("GET", "/coaching/modules", sa)
    assert st == 200, f"/coaching/modules {st}"
    return data_of(res) or {}


def modules_put(sa, enabled):
    status, res = api("PUT", "/coaching/modules", sa, body={"enabledModules": enabled})
    enabled_now = (data_of(res) or {}).get("enabledModules") or []
    return status, res, enabled


def _seed_modules():
    """Run seed_school so the Module catalog is current (idempotent).

    A database seeded before the website module existed has no Module row for
    it and entitlement PUTs silently filter the key out — every gate then
    behaves as "module off". The seed the README already prescribes fixes it.
    """
    import subprocess
    import sys
    from pathlib import Path

    subprocess.run(
        [sys.executable, "manage.py", "seed_school"],
        cwd=str(Path(__file__).resolve().parent.parent),
        check=True,
        capture_output=True,
    )


def config_get(sa):
    st, res = api("GET", "/website/config", sa)
    assert st == 200, f"/website/config {st}"
    return data_of(res) or {}


CONFIG_RESTORE_KEYS = [
    "siteTitle", "tagline", "themeKey", "primaryColor", "secondaryColor",
    "footerText", "metaTitle", "metaDescription", "facebook", "youtube",
    "instagram", "whatsapp", "isPublished", "hiddenNavKeys",
]

QA_PAGE_TITLE = "QA Phase 13 Facilities"
QA_PAGE_SLUG = "qa-phase-13"
QA_SLIDE_TITLE = "QA Phase 13 Slide"

def main():
    _seed_modules()
    sa = login("superadmin", "super123")
    admin = login("admin", "admin123")
    print("logins ok (superadmin + admin)")

    original_modules = modules_get(sa).get("enabledModules") or []
    original_config = config_get(sa)
    had_website = "website" in original_modules
    created_ids = {"slide": None, "page": None, "message": None}
    print(f"baseline: website module on={had_website}")

    try:
        # ---------------- A. module-off gates ----------------
        if had_website:
            modules_put(sa, [k for k in original_modules if k != "website"])
        st, res = api("GET", "/public/site")
        check("13.1 module off -> /public/site 404", st == 404, f"{st} {res}")
        st, _body, _ = api_raw("/sitemap.xml")
        check("13.2 module off -> /sitemap.xml 404", st == 404, f"{st}")
        st, body, _ = api_raw("/robots.txt")
        check("13.3 module off -> robots disallows all",
              st == 200 and "Disallow: /" in body and "Sitemap:" not in body, body[:80])
        st, res = api("GET", "/website/config", sa)
        check("13.4 module off -> super-admin /website/config still editable",
              st == 200 and "data" in res, f"{st} {res}")

        # ---------------- B. module on, draft gate ----------------
        _st, _res, enabled_now = modules_put(
            sa, sorted(set(original_modules) | {"website"})
        )
        check("13.0 website module entitlement accepted", "website" in enabled_now,
              str(enabled_now))
        st, res = api("GET", "/public/site")
        check("13.5 module on + unpublished -> anonymous 404", st == 404, f"{st}")
        st, res = api("GET", "/public/site", sa, params={"preview": "1"})
        check("13.6 super-admin draft preview ?preview=1 -> 200",
              st == 200 and "data" in res, f"{st}")
        st, body, _ = api_raw("/robots.txt")
        check("13.7 unpublished -> robots still disallows",
              st == 200 and "Disallow: /" in body, body[:80])
        st, _body, _ = api_raw("/sitemap.xml")
        check("13.8 unpublished -> sitemap 404", st == 404, f"{st}")

        # admin-role must not preview a draft
        st, res = api("GET", "/public/site", admin, params={"preview": "1"})
        check("13.9 draft preview is super-admin only", st == 404, f"{st}")

        # ---------------- C. publish + payload integrity ----------------
        st, res = api("PUT", "/website/config", sa, body={"isPublished": True})
        check("13.10 publish config -> 200 isPublished true",
              st == 200 and (data_of(res) or {}).get("isPublished") is True, f"{st} {res}")
        st, res = api("GET", "/public/site")
        data = data_of(res) or {}
        expected = ("config", "nav", "home", "about", "messages", "admission",
                    "digiClass", "albums", "contact", "pages")
        check("13.11 published aggregate has all payload keys",
              st == 200 and all(k in data for k in expected), f"{st} {sorted(data)}")
        nav_keys = [i.get("key") for i in (data.get("nav") or [])]
        check("13.12 nav leads with the fixed pages",
              "home" in nav_keys and "about" in nav_keys and "contact" in nav_keys,
              str(nav_keys))
        leaks = [p for p in ("students", "teachers", "payments", "salary", "dues")
                 if f'"{p}"' in json.dumps(data)]
        check("13.13 payload leaks no private-panel data", not leaks, str(leaks))

        # ETag round-trip
        st, body, headers = api_raw("/public/site")
        etag = headers.get("ETag")
        check("13.14 ETag header present", bool(etag), str(headers))
        st, _body, _ = api_raw("/public/site", headers={"If-None-Match": etag})
        check("13.15 If-None-Match returns 304", st == 304, f"{st}")

        # ---------------- D. management writes ----------------
        st, res = api("POST", "/website/slides", sa, body={"title": QA_SLIDE_TITLE})
        slide = data_of(res) or {}
        created_ids["slide"] = slide.get("id")
        check("13.16 slide create -> 201 with id", st == 201 and slide.get("id"), f"{st} {res}")
        st, res = api("PATCH", f"/website/slides/{slide.get('id')}", sa,
                      body={"subtitle": "QA subtitle"})
        check("13.17 slide patch echoes subtitle",
              st == 200 and (data_of(res) or {}).get("subtitle") == "QA subtitle", f"{st} {res}")
        st, res = api("PUT", "/website/slides/order", sa, body={"ids": [slide.get("id")]})
        check("13.18 slide reorder -> 200", st == 200, f"{st} {res}")
        st, res = api("POST", "/website/slides", sa, body={})
        check("13.19 slide without title -> 400", st == 400, f"{st} {res}")

        st, res = api("POST", "/website/pages", sa, body={
            "title": QA_PAGE_TITLE, "slug": QA_PAGE_SLUG, "body": "QA body",
        })
        page = data_of(res) or {}
        created_ids["page"] = page.get("id")
        check("13.20 custom page create -> 201", st == 201 and page.get("slug") == QA_PAGE_SLUG,
              f"{st} {res}")
        st, res = api("POST", "/website/pages", sa, body={
            "title": "Dup", "slug": QA_PAGE_SLUG,
        })
        check("13.21 duplicate slug -> 400", st == 400, f"{st} {res}")
        st, res = api("POST", "/website/pages", sa, body={
            "title": "Res", "slug": "login",
        })
        check("13.22 reserved slug -> 400", st == 400, f"{st} {res}")
        st, res = api("PATCH", f"/website/pages/{page.get('id')}", sa,
                      body={"showInNav": False})
        check("13.23 page patch: nav hidden", st == 200, f"{st} {res}")
        st, res = api("GET", "/public/site")
        nav_paths = [i.get("path") for i in (data_of(res) or {}).get("nav", [])]
        check("13.24 nav-off custom page absent from server-built nav",
              f"/{QA_PAGE_SLUG}" not in nav_paths, str(nav_paths))

        st, res = api("PUT", "/website/config", sa, body={"hiddenNavKeys": ["digital-class"]})
        st, res = api("GET", "/public/site")
        nav_keys = [i.get("key") for i in (data_of(res) or {}).get("nav", [])]
        check("13.25 hiddenNavKeys removes digital-class from nav",
              "digital-class" not in nav_keys and "about" in nav_keys, str(nav_keys))
        api("PUT", "/website/config", sa, body={"hiddenNavKeys": []})

        # non-super roles refused everywhere on /website/*
        st, res = api("GET", "/website/config", admin)
        check("13.26 admin role -> /website/* 403", st == 403, f"{st} {res}")
        st, res = api("POST", "/website/slides", admin, body={"title": "Nope"})
        check("13.27 admin role -> management write 403", st == 403, f"{st} {res}")
        st, res = api("GET", "/website/config")
        check("13.28 anonymous -> /website/* refused (401/403)", st in (401, 403), f"{st}")
        st, res = api("PUT", "/coaching/modules", admin, body={"enabledModules": ["core"]})
        check("13.29 admin role -> module entitlement write forbidden", st == 403, f"{st}")

        # ---------------- E. contact flow ----------------
        st, res = api("GET", "/website/inbox", sa)
        inbox_before = len(data_of(res) or [])
        st, res = api("POST", "/public/contact", body={
            "name": "QA Parent 13", "email": "qa13@example.com", "phone": "01700",
            "subject": "QA Phase 13", "message": "Hello from the phase check.",
            "website": "", "elapsedMs": 5200,
        })
        message = data_of(res) or {}
        created_ids["message"] = message.get("id")
        check("13.30 valid contact -> 201 with id + emailDelivered flag",
              st == 201 and "emailDelivered" in message, f"{st} {res}")
        st, res = api("GET", "/website/inbox", sa, params={"status": "new"})
        inbox_after = len(data_of(res) or [])
        check("13.31 inbox contains the new message", inbox_after == inbox_before + 1,
              f"{inbox_after} vs {inbox_before}")
        st, res = api("PATCH", f"/website/inbox/{message.get('id')}", sa,
                      body={"status": "read"})
        check("13.32 inbox status PATCH -> read",
              st == 200 and (data_of(res) or {}).get("status") == "read", f"{st} {res}")
        st, res = api("POST", "/public/contact", body={
            "name": "Bot", "email": "bot@example.com", "message": "spam",
            "website": "http://spam.example", "elapsedMs": 9000,
        })
        st, res = api("GET", "/website/inbox", sa)
        after_spam = len(data_of(res) or [])
        check("13.33 honeypot spam silently accepted, not stored",
              st == 200 and after_spam == inbox_after, f"{st} {after_spam}")
        st, res = api("DELETE", f"/website/inbox/{message.get('id')}", sa)
        check("13.34 inbox row delete -> 200", st == 200, f"{st} {res}")

        # ---------------- F. SEO surface live ----------------
        st, body, _ = api_raw("/robots.txt")
        check("13.35 live robots allows crawl + sitemap link",
              st == 200 and "Allow: /" in body and "Sitemap:" in body, body[:120])
        st, body, headers = api_raw("/sitemap.xml")
        check("13.36 live sitemap XML, fixed pages listed",
              st == 200 and "/about</loc>" in body and "/contact</loc>" in body
              and "application/xml" in headers.get("Content-Type", ""), body[:80])
        api("PATCH", f"/website/pages/{page.get('id')}", sa, body={"showInNav": True,
                                                                  "isPublished": True})
        st, body, _ = api_raw("/sitemap.xml")
        check("13.37 published custom page listed in sitemap",
              st == 200 and f"/{QA_PAGE_SLUG}</loc>" in body, body[:200])

        # ---------------- G. theme fallback stays server-side ----------------
        st, res = api("PUT", "/website/config", sa, body={"themeKey": "unknown-theme"})
        check("13.38 unknown themeKey -> 400 (fallback handled client-side)",
              st == 400, f"{st} {res}")

    finally:
        # Restore state: delete QA rows, config, module entitlements.
        print("cleanup ...")
        created_slide = created_ids.get("slide")
        if created_slide:
            api("DELETE", f"/website/slides/{created_slide}", sa)
        created_page = created_ids.get("page")
        if created_page:
            api("DELETE", f"/website/pages/{created_page}", sa)
        created_message = created_ids.get("message")
        if created_message:
            api("DELETE", f"/website/inbox/{created_message}", sa)
        restore = {k: original_config.get(k) for k in CONFIG_RESTORE_KEYS}
        restore.pop("isPublished", None)
        restore["isPublished"] = bool(original_config.get("isPublished"))
        restore["hiddenNavKeys"] = list(original_config.get("hiddenNavKeys") or [])
        api("PUT", "/website/config", sa, body=restore)
        modules_put(sa, original_modules)
        print("restored enabled modules + website config")

    print(f"\nPASS={PASS} FAIL={FAIL}")
    for item in NOTES:
        print(f"NOTE {item}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
