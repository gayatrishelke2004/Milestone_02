"""Tiny stdlib HTTP client shared by the helper scripts."""
import json
import mimetypes
import os
import time
import urllib.error
import urllib.request
import uuid

def _load_dotenv():
    """Read ADMIN_EMAIL / ADMIN_PASSWORD etc. from the repo's .env when not already set."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

GW = os.getenv("GATEWAY_URL", "http://localhost:8080").rstrip("/")


def request(method, path, body=None, token=None, raw=None, content_type="application/json", timeout=300):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    for attempt in range(5):
        req = urllib.request.Request(GW + path, data=data, method=method)
        req.add_header("Content-Type", content_type)
        req.add_header("X-Correlation-ID", f"script-{uuid.uuid4().hex[:12]}")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 4:
                time.sleep(15)
                continue
            body = e.read()
            try:
                return e.code, json.loads(body)
            except ValueError:
                return e.code, body.decode(errors="replace")


def login(email, password):
    s, r = request("POST", "/api/auth/login", {"email": email, "password": password})
    if s != 200:
        raise SystemExit(f"Login failed for {email}: {s} {r}")
    return r["access_token"]


def admin_token():
    return login(os.getenv("ADMIN_EMAIL", "admin@bank.local"), os.getenv("ADMIN_PASSWORD", "ChangeMe-Admin-123"))


def upload(path, token, ingest=True):
    boundary = uuid.uuid4().hex
    name = os.path.basename(path)
    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    with open(path, "rb") as f:
        content = f.read()
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
    return request("POST", f"/api/documents?ingest={'true' if ingest else 'false'}", raw=body, token=token,
                   content_type=f"multipart/form-data; boundary={boundary}")
