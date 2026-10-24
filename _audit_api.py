import json, urllib.request, urllib.error

BASE = "http://127.0.0.1:8000"

def req(method, path, data=None, token=None):
    url = BASE + path
    body = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if data is not None:
        body = json.dumps(data).encode()
    r = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            raw = resp.read().decode()
            try: j = json.loads(raw)
            except: j = None
            return resp.status, j, raw[:200]
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try: j = json.loads(raw)
        except: j = None
        return e.code, j, raw[:200]
    except Exception as e:
        return -1, None, str(e)[:200]

# login
status, j, raw = req("POST", "/api/auth/login", {"username": "superadmin", "password": "super123"})
print("LOGIN", status)
print(raw)
token = j["access"] if j and "access" in j else None
print("token ok:", bool(token))

# save token
open("C:/Users/ADMIN/AppData/Local/Temp/opencode/token.txt","w").write(token or "")
