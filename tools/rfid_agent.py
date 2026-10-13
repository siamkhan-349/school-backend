"""RFID attendance agent: takes taps with ONLY the backend running.

The USB card reader types like a keyboard + Enter. This script keeps a
small console window, reads every burst and POSTs it to /attendance/tap —
no browser/frontend needed. PC + backend stay on, reader stays plugged in.

Run (Windows, Python 3.10+ — standard library only, nothing to install):
    python tools\\rfid_agent.py --username boss --base http://127.0.0.1:8000

It asks for the password once, logs in (JWT), then loops forever:
    [TAP] 07:55  CARD-0001  ->  entry  Rakibul Islam (present)
    [TAP] 14:05  CARD-0001  ->  exit   Rakibul Islam
    [SKIP] NOPE  ->  No student has this card.
Keep THIS window focused so keystrokes land here. A beep confirms entry,
two beeps confirm exit. Ctrl+C stops.
"""

import argparse
import datetime
import getpass
import json
import sys
import urllib.error
import urllib.request

TOKEN_FILE = "tools\\.rfid_tokens.json"


def api(base, method, path, body=None, token=""):
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=json.dumps(body or {}).encode() if body is not None else None,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            return res.status, json.loads(res.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {"message": "HTTP error"}


def login(base, username, password):
    status, data = api(base, "POST", "/api/auth/login", {"username": username, "password": password})
    if status != 200 or "access" not in data:
        raise SystemExit(f"Login failed ({status}): {data}")
    return data["access"], data.get("refresh", "")


def refresh(base, refresh_token):
    status, data = api(base, "POST", "/api/auth/refresh/", {"refresh": refresh_token})
    if status == 200 and "access" in data:
        return data["access"], data.get("refresh", refresh_token)
    return "", ""


def tap(base, token, card_id):
    return api(base, "POST", "/attendance/tap", {"cardId": card_id}, token)


def beep(times=1):
    try:
        import winsound

        for _ in range(times):
            winsound.Beep(880, 150)
    except Exception:
        pass


def read_burst():
    """Read one Enter-terminated burst from this console (msvcrt, Windows)."""
    import msvcrt

    buf = []
    while True:
        ch = msvcrt.getwch()
        if ch in ("\r", "\n"):
            print()
            return "".join(buf).strip()
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch == "\x08":
            if buf:
                buf.pop()
                sys.stdout.write("\b \b")
            continue
        buf.append(ch)
        sys.stdout.write("*" if False else ch)
        sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser(description="RFID attendance agent (backend only).")
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--username", default="", help="admin username (login once)")
    ap.add_argument("--password", default="", help="admin password (else prompted)")
    args = ap.parse_args()

    username = args.username or input("Username: ").strip()
    password = args.password or getpass.getpass("Password: ")
    access, refresh_token = login(args.base, username, password)
    print(f"Logged in as {username}. Waiting for cards (Enter-terminated)...")

    while True:
        try:
            card = read_burst()
        except KeyboardInterrupt:
            print("\nStopped.")
            return
        if not card:
            continue
        if len(card) < 3:
            print(f"[SKIP] too short: {card}")
            continue
        status, data = tap(args.base, access, card)
        if status == 401 and refresh_token:
            access, refresh_token = refresh(args.base, refresh_token)
            if access:
                status, data = tap(args.base, access, card)
        now = datetime.datetime.now().strftime("%H:%M")
        if status == 200:
            d = data.get("data", {})
            kind = d.get("tap", "?")
            name = (d.get("student") or {}).get("name", "?")
            extra = d.get("entryTime", "") if kind == "entry" else d.get("exitTime", "")
            print(f"[TAP] {now}  {card}  ->  {kind}  {name} {extra} ({d.get('status', '')})")
            beep(1 if kind == "entry" else 2)
        else:
            msg = data.get("message", data)
            print(f"[SKIP] {card}  ->  {msg}")


if __name__ == "__main__":
    main()
