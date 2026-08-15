from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from hashlib import sha256
from uuid import uuid4

import structlog
from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from pretty_listener_backend.errors import AppError
from pretty_listener_backend.logging import get_logger

CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        incoming = request.headers.get("X-Correlation-ID", "")
        correlation_id = incoming if CORRELATION_ID_PATTERN.fullmatch(incoming) else str(uuid4())
        request.state.correlation_id = correlation_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            correlation_id=correlation_id,
            method=request.method,
            path=request.url.path,
        )
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            get_logger().exception("http_request_failed")
            raise
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        response.headers["X-Correlation-ID"] = correlation_id
        get_logger().info(
            "http_request_completed",
            status_code=response.status_code,
            duration_ms=duration_ms,
        )
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        redis = getattr(request.app.state, "redis", None)
        if redis is None or request.url.path.startswith(("/health/", "/version")):
            return await call_next(request)
        identity, limit = await self._identity_and_limit(request)
        window = int(time.time() // 60)
        key = f"pretty-listener:rate:{identity}:{window}"
        try:
            async with redis.pipeline(transaction=True) as pipeline:
                pipeline.incr(key)
                pipeline.expire(key, 120)
                count, _ = await pipeline.execute()
        except Exception as exc:
            get_logger().warning("rate_limit_backend_unavailable", error_class=type(exc).__name__)
            return await call_next(request)
        if int(count) > limit:
            return JSONResponse(
                status_code=429,
                content={
                    "code": "RATE_LIMIT_EXCEEDED",
                    "message": "Too many requests",
                    "details": {"retry_after_seconds": 60},
                },
                headers={"Retry-After": "60"},
            )
        return await call_next(request)

    @staticmethod
    async def _identity_and_limit(request: Request) -> tuple[str, int]:
        settings = request.app.state.settings
        try:
            identity = await request.app.state.authenticator.authenticate_identity_headers(
                request.headers
            )
        except AppError as exc:
            # Anonymous traffic is deliberately keyed by the direct peer. We do
            # not trust client-supplied Forwarded/X-Forwarded-For headers, and we
            # do not let an attacker mint arbitrary bearer strings to evade the
            # anonymous bucket.
            request.state.authentication_error = exc
            peer = request.client.host if request.client else "unknown"
            return f"anonymous-peer:{peer}", settings.rate_limit_anonymous_requests_per_minute
        request.state.authenticated_identity = identity
        subject_digest = sha256(identity.subject.encode("utf-8")).hexdigest()[:32]
        return f"subject:{subject_digest}", settings.rate_limit_requests_per_minute
