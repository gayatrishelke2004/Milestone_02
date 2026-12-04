"""API gateway: single entry point. Responsibilities:
  * routing  /api/<group>/<path>  ->  <group-service>
  * token validation by calling auth-service /validate
  * rate limiting (per user when authenticated, otherwise per client IP)
  * correlation ID creation and propagation
  * blocking /internal/* routes from the outside world
"""
import os
import time
from collections import defaultdict, deque

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from common import correlation_id_var, health_payload, install, log_event

app = FastAPI(title="Bank API Gateway")
install(app)

ROUTES = {
    "auth": os.getenv("AUTH_SERVICE_URL", "http://auth-service:8000"),
    "customers": os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000"),
    "accounts": os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000"),
    "transactions": os.getenv("TRANSACTION_SERVICE_URL", "http://transaction-service:8000"),
    "notifications": os.getenv("NOTIFICATION_SERVICE_URL", "http://notification-service:8000"),
    "documents": os.getenv("DOCUMENT_SERVICE_URL", "http://document-service:8000"),
    "ai": os.getenv("AI_ASSISTANT_SERVICE_URL", "http://ai-assistant-service:8000"),
}
PUBLIC = {("auth", "register"), ("auth", "login")}
RATE_LIMIT = int(os.getenv("GATEWAY_RATE_LIMIT_PER_MINUTE", "120"))
UPSTREAM_TIMEOUT = float(os.getenv("GATEWAY_UPSTREAM_TIMEOUT_SECONDS", "300"))
_hits: dict[str, deque] = defaultdict(deque)


@app.get("/health")
def health():
    return health_payload()


@app.get("/health/all")
def health_all():
    """Aggregated health of every downstream service (handy for the demo)."""
    result = {}
    with httpx.Client(timeout=3) as c:
        for name, url in ROUTES.items():
            try:
                r = c.get(f"{url}/health")
                result[name] = r.json().get("status", "unknown") if r.status_code == 200 else f"http {r.status_code}"
            except Exception:
                result[name] = "down"
    return {"gateway": "ok", "services": result}


def _rate_limit(key: str):
    now = time.time()
    q = _hits[key]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= RATE_LIMIT:
        raise HTTPException(429, "Gateway rate limit exceeded, retry in a minute")
    q.append(now)


async def _validate(auth_header: str) -> dict:
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.post(f"{ROUTES['auth']}/validate",
                             headers={"Authorization": auth_header, "X-Correlation-ID": correlation_id_var.get()})
    except httpx.RequestError:
        raise HTTPException(503, "Auth service unavailable")
    if r.status_code != 200:
        msg = r.json().get("error", {}).get("message", "Invalid token") if r.headers.get("content-type", "").startswith("application/json") else "Invalid token"
        raise HTTPException(401, msg)
    return r.json()


@app.api_route("/api/{group}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy_root(group: str, request: Request):
    return await proxy(group, "", request)


@app.api_route("/api/{group}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(group: str, path: str, request: Request):
    if group not in ROUTES:
        raise HTTPException(404, f"Unknown route group '{group}'")
    if path.startswith("internal") or "/internal" in path:
        raise HTTPException(404, "Not found")

    user_key = request.client.host if request.client else "anon"
    if (group, path.strip("/")) not in PUBLIC:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise HTTPException(401, "Missing bearer token")
        claims = await _validate(auth)
        user_key = f"user:{claims['user_id']}"
    _rate_limit(user_key)

    # auth-service paths are flat (/login), other services own their resource prefix (/accounts/..)
    upstream_path = path if group == "auth" else f"{group}/{path}".rstrip("/")
    url = f"{ROUTES[group]}/{upstream_path}"
    headers = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length", "x-internal-key")}
    headers["X-Correlation-ID"] = correlation_id_var.get()
    body = await request.body()
    try:
        async with httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT) as c:
            r = await c.request(request.method, url, headers=headers, content=body, params=request.query_params)
    except httpx.TimeoutException:
        raise HTTPException(504, f"Upstream '{group}' timed out")
    except httpx.RequestError:
        raise HTTPException(503, f"Upstream '{group}' unavailable")
    log_event("proxied", group=group, upstream=url, status=r.status_code)
    passthrough = {k: v for k, v in r.headers.items() if k.lower() in ("content-type", "content-disposition")}
    return Response(content=r.content, status_code=r.status_code, headers=passthrough)
