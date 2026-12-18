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


def note_user(user_id: str | None) -> None:
    """Record who is calling; a no-op outside a request or without an ID."""
    ctx = _ctx.get()
    if ctx is not None and user_id:
        ctx.user_id = user_id


_MAX_DATASET_LEN = 200


def note_dataset(slug: str) -> None:
    """Record the dataset the request is about; capped, as it can come straight from the URL."""
    ctx = _ctx.get()
    if ctx is not None:
        ctx.dataset = slug[:_MAX_DATASET_LEN]


def note_denial(reason: str) -> None:
    """Record why the request was refused; the first, most specific reason wins."""
    ctx = _ctx.get()
    if ctx is not None and not ctx.denial_reason:
        ctx.denial_reason = reason
