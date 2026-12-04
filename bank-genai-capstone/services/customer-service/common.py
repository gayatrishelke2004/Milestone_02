"""Shared plumbing copied into every service (each service keeps its own copy so
codebases stay independent). Provides:
  * structured JSON logging that always carries the correlation ID
  * correlation-ID middleware (X-Correlation-ID in / out)
  * structured JSON error responses
  * JWT principal helpers and internal service-to-service key check
  * an HTTP helper that forwards the correlation ID with a timeout
"""
import contextvars
import hmac
import json
import logging
import os
import sys
import time
import uuid

import httpx
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

SERVICE_NAME = os.getenv("SERVICE_NAME", "service")
JWT_SECRET = os.getenv("JWT_SECRET", "")
INTERNAL_API_KEY = os.getenv("INTERNAL_API_KEY", "")
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT_SECONDS", "5"))

correlation_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="-")


class _JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)),
            "level": record.levelname,
            "service": SERVICE_NAME,
            "correlation_id": correlation_id_var.get(),
            "msg": record.getMessage(),
        }
        extra = getattr(record, "extra_fields", None)
        if extra:
            entry.update(extra)
        return json.dumps(entry, default=str)


def get_logger() -> logging.Logger:
    logger = logging.getLogger(SERVICE_NAME)
    if not logger.handlers:
        h = logging.StreamHandler(sys.stdout)
        h.setFormatter(_JsonFormatter())
        logger.addHandler(h)
        logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))
        logger.propagate = False
    return logger


log = get_logger()


def log_event(msg: str, **fields):
    log.info(msg, extra={"extra_fields": fields})


def error_body(code: str, message, status: int, details=None):
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "status": status,
                           "details": details, "correlation_id": correlation_id_var.get()}},
    )


_STATUS_CODES = {400: "BAD_REQUEST", 401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND",
                 405: "METHOD_NOT_ALLOWED", 409: "CONFLICT", 413: "PAYLOAD_TOO_LARGE",
                 422: "VALIDATION_ERROR", 429: "RATE_LIMITED", 502: "BAD_GATEWAY",
                 503: "SERVICE_UNAVAILABLE", 504: "GATEWAY_TIMEOUT"}


def install(app: FastAPI):
    """Attach correlation-ID middleware and structured error handlers."""

    @app.middleware("http")
    async def correlation_middleware(request: Request, call_next):
        cid = request.headers.get("x-correlation-id") or str(uuid.uuid4())
        token = correlation_id_var.set(cid)
        start = time.time()
        try:
            response = await call_next(request)
        except Exception as exc:  # unexpected crash -> structured 500
            log.exception("unhandled error")
            response = error_body("INTERNAL_ERROR", "Unexpected server error", 500, str(exc.__class__.__name__))
        response.headers["X-Correlation-ID"] = cid
        if request.url.path != "/health":
            log_event("request", method=request.method, path=request.url.path,
                      status=response.status_code, ms=int((time.time() - start) * 1000))
        correlation_id_var.reset(token)
        return response

    @app.exception_handler(HTTPException)
    async def http_error(_, exc: HTTPException):
        code = _STATUS_CODES.get(exc.status_code, "HTTP_ERROR")
        if isinstance(exc.detail, dict):
            return error_body(exc.detail.get("code", code), exc.detail.get("message"), exc.status_code, exc.detail.get("details"))
        return error_body(code, exc.detail, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_, exc: RequestValidationError):
        details = [{"field": ".".join(str(p) for p in e.get("loc", [])), "issue": e.get("msg")} for e in exc.errors()]
        return error_body("VALIDATION_ERROR", "Request body or parameters are invalid", 422, details)


_bearer = HTTPBearer(auto_error=False)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "Token has expired")
    except jwt.PyJWTError:
        raise HTTPException(401, "Invalid token")


def principal(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> dict:
    if not creds:
        raise HTTPException(401, "Missing bearer token")
    p = decode_token(creds.credentials)
    p["user_id"] = int(p["sub"])
    p["_token"] = creds.credentials
    return p


def admin(p: dict = Depends(principal)) -> dict:
    if p.get("role") != "ADMIN":
        raise HTTPException(403, "ADMIN role required")
    return p


def internal_only(request: Request):
    key = request.headers.get("x-internal-key", "")
    if not INTERNAL_API_KEY or not hmac.compare_digest(key, INTERNAL_API_KEY):
        raise HTTPException(403, "Internal endpoint")


def outbound_headers(extra: dict | None = None) -> dict:
    h = {"X-Correlation-ID": correlation_id_var.get(), "X-Internal-Key": INTERNAL_API_KEY}
    if extra:
        h.update(extra)
    return h


def call_service(method: str, url: str, *, timeout: float | None = None, **kwargs) -> httpx.Response:
    """Synchronous REST call with timeout; maps network failures to 503/504."""
    headers = outbound_headers(kwargs.pop("headers", None))
    try:
        with httpx.Client(timeout=timeout or HTTP_TIMEOUT) as c:
            return c.request(method, url, headers=headers, **kwargs)
    except httpx.TimeoutException:
        raise HTTPException(504, f"Timeout calling {url.split('/')[2]}")
    except httpx.RequestError:
        raise HTTPException(503, f"Dependency unavailable: {url.split('/')[2]}")


def raise_for_upstream(resp: httpx.Response):
    """Re-raise an upstream structured error with the same status and message."""
    if resp.status_code < 400:
        return
    try:
        err = resp.json().get("error", {})
        msg = err.get("message") or resp.text
    except Exception:
        msg = resp.text
    raise HTTPException(resp.status_code, msg)


def health_payload(**extra):
    return {"status": "ok", "service": SERVICE_NAME, **extra}
