"""API-key auth, per-IP rate limit, ETag/immutable caching and brotli/gzip compression."""
from __future__ import annotations

import gzip
import hashlib
import hmac
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

try:
    import brotli
except ImportError:          # optional; falls back to gzip
    brotli = None

COOKIE = "md_key"
OPEN_PATHS = ("/api/health", "/api/login", "/api/config")


def key_ok(expected: str, supplied: str | None) -> bool:
    return bool(expected) and bool(supplied) and hmac.compare_digest(expected.encode(), supplied.encode())


def supplied_key(req) -> str | None:
    return req.headers.get("x-api-key") or req.cookies.get(COOKIE) or req.query_params.get("key")


class Bucket:
    __slots__ = ("tokens", "ts")

    def __init__(self, n):
        self.tokens, self.ts = n, time.monotonic()


class ApiMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, api_key: str = "", rate: float = 30.0, admin_key: str = ""):
        super().__init__(app)
        self.api_key, self.rate, self.admin_key = api_key, rate, admin_key
        self.buckets: dict[str, Bucket] = {}

    def _allow(self, ip: str) -> bool:
        b = self.buckets.get(ip)
        now = time.monotonic()
        if b is None:
            b = self.buckets[ip] = Bucket(self.rate * 2)
            if len(self.buckets) > 10000:
                self.buckets.clear()
        b.tokens = min(self.rate * 2, b.tokens + (now - b.ts) * self.rate)
        b.ts = now
        if b.tokens < 1:
            return False
        b.tokens -= 1
        return True

    async def dispatch(self, req: Request, call_next):
        path = req.url.path
        is_api = path.startswith("/api/") or path == "/metrics"
        if not is_api:
            return await call_next(req)
        key = supplied_key(req)
        if self.api_key and not path.startswith(OPEN_PATHS) and not (key_ok(self.api_key, key) or key_ok(self.admin_key, key)):
            return JSONResponse({"detail": "API key required"}, status_code=401)
        # changes (POST/PUT/DELETE) need the admin password; viewing stays open
        if self.admin_key and req.method not in ("GET", "HEAD", "OPTIONS") and not path.startswith(OPEN_PATHS) \
                and not key_ok(self.admin_key, key):
            return JSONResponse({"detail": "Admin password required to change settings"}, status_code=401)
        if not self._allow(req.client.host if req.client else "?"):
            return JSONResponse({"detail": "rate limit exceeded"}, status_code=429, headers={"Retry-After": "1"})
        resp = await call_next(req)
        if req.method != "GET" or resp.status_code != 200 or "ndjson" in resp.headers.get("content-type", ""):
            return resp
        body = b"".join([chunk async for chunk in resp.body_iterator])
        headers = {k: v for k, v in resp.headers.items() if k.lower() not in ("content-length", "content-encoding")}
        etag = '"' + hashlib.blake2b(body, digest_size=12).hexdigest() + '"'
        headers["ETag"] = etag
        if headers.pop("x-immutable", None):
            headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            headers.setdefault("Cache-Control", "no-cache")
        if req.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": headers["Cache-Control"]})
        accept = req.headers.get("accept-encoding", "")
        if len(body) > 1024:
            if brotli is not None and "br" in accept:
                body, headers["Content-Encoding"] = brotli.compress(body, quality=4), "br"
            elif "gzip" in accept:
                body, headers["Content-Encoding"] = gzip.compress(body, 5), "gzip"
            headers["Vary"] = "Accept-Encoding"
        return Response(body, status_code=200, headers=headers, media_type=resp.media_type)
