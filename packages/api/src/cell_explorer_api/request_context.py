"""Request-scoped context shared by logging and request handling.

The var holds one mutable RequestCtx per request; code fills fields on it
rather than calling set() again, since a set() inside a thread-pool copy of
the context would not propagate back to the request.
"""

from contextvars import ContextVar, Token
from dataclasses import dataclass


@dataclass
class RequestCtx:
    request_id: str
    user_id: str | None = None
    dataset: str | None = None
    route: str | None = None
    denial_reason: str | None = None
    trace_id: str | None = None


_ctx: ContextVar[RequestCtx | None] = ContextVar("request_ctx", default=None)


def current() -> RequestCtx | None:
    return _ctx.get()


def start(request_id: str) -> Token:
    return _ctx.set(RequestCtx(request_id=request_id))


def end(token: Token) -> None:
    _ctx.reset(token)
