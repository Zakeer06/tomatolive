"""Request middleware including rate limiting and request IDs."""

import time
import uuid
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings
from app.core.exceptions import error_payload
from app.database import get_redis_client


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach correlation ID and optional Redis-backed rate limiting."""

    SENSITIVE_PREFIXES = (
        "/api/auth/login",
        "/api/auth/register",
        "/api/support/ask",
    )

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = request_id

        if settings.RATE_LIMIT_ENABLED and any(
            request.url.path.startswith(prefix) for prefix in self.SENSITIVE_PREFIXES
        ):
            client_ip = request.client.host if request.client else "unknown"
            key = f"ratelimit:{client_ip}:{request.url.path}"
            try:
                redis_client = get_redis_client()
                current = redis_client.incr(key)
                if current == 1:
                    redis_client.expire(key, settings.RATE_LIMIT_WINDOW_SECONDS)
                if current > settings.RATE_LIMIT_REQUESTS:
                    return JSONResponse(
                        status_code=429,
                        content=error_payload(
                            "TOO_MANY_REQUESTS",
                            "Rate limit exceeded. Please try again later.",
                        ),
                    )
            except Exception:
                pass

        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.2f}"
        return response
