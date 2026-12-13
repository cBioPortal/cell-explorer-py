"""Request IDs and one access record per HTTP request.

Plain ASGI middleware (not BaseHTTPMiddleware) so streaming responses and the
request context stay intact. The record is written once, when the response
ends, or in the finally block if it never completes.
"""

import asyncio
import logging
import re
import secrets
import time

import structlog

from cell_explorer_api import request_context

log = structlog.get_logger("cell_explorer_api.access")
_app_log = structlog.get_logger("cell_explorer_api.request")

_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_HEADER = b"x-request-id"
_SKIP_PATHS = frozenset({"/api/health", "/health"})


def new_request_id() -> str:
    return "r-" + secrets.token_hex(6)


def _incoming_id(scope) -> str | None:
    for name, value in scope.get("headers", ()):
        if name == _HEADER:
            candidate = value.decode("latin-1")
            return candidate if _VALID_ID.fullmatch(candidate) else None
    return None


class RequestLogMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _incoming_id(scope) or new_request_id()
        token = request_context.start(request_id)
        ctx = request_context.current()
        skip = scope["path"] in _SKIP_PATHS or any(
            name == b"user-agent" and value.startswith(b"kube-probe/") for name, value in scope.get("headers", ())
        )
        started = time.perf_counter()
        status: int | None = None
        completed = False
        failed: BaseException | None = None

        async def send_wrapper(message):
            nonlocal status, completed
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = [(k, v) for k, v in message.get("headers", ()) if k.lower() != _HEADER]
                headers.append((_HEADER, request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                completed = True
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except BaseException as exc:
            failed = exc
            if not isinstance(exc, (asyncio.CancelledError, OSError)):
                _app_log.exception("request.unhandled_exception")
            raise
        finally:
            try:
                if not skip:
                    self._log(scope, ctx, status, started, completed, failed)
            finally:
                request_context.end(token)

    @staticmethod
    def _log(scope, ctx, status, started, completed, failed) -> None:
        if status is None:
            status = 500 if failed is not None and not isinstance(failed, (asyncio.CancelledError, OSError)) else 499
        route = getattr(scope.get("route"), "path", None) or "unmatched"
        ctx.route = route
        fields = {
            "kind": "access",
            "method": scope["method"],
            "route": route,
            "status": status,
            "ms": int(round((time.perf_counter() - started) * 1000)),
        }
        if status in (401, 403) and ctx.denial_reason:
            fields["reason"] = ctx.denial_reason
        if ctx.trace_id:
            fields["trace"] = ctx.trace_id
        if not completed:
            fields["aborted"] = True
        level = logging.ERROR if status >= 500 else logging.WARNING if status >= 400 else logging.INFO
        log.log(level, f"{scope['method']} {route} {status}", **fields)
