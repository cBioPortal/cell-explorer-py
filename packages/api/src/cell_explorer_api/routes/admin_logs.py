"""Admin endpoints for reading the API's own logs: recent records and a live stream."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from datetime import datetime
from time import monotonic
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, ValidationError

from cell_explorer_api.auth.admin import require_admin
from cell_explorer_api.services.log_sources import (
    KubernetesUnavailable,
    LogFilters,
    LogSource,
    resolve_source,
)

router = APIRouter(prefix="/admin/logs", tags=["admin"], dependencies=[Depends(require_admin)])

HEARTBEAT_SECONDS = 15.0
POLL_SECONDS = 1.0  # how often a quiet stream checks for a disconnected client
MAX_STREAMS = 5
_active_streams = 0

_UNAVAILABLE = "Logs are not available on this deployment"


class LogsResponse(BaseModel):
    records: list[dict[str, Any]]
    source: str | None
    source_note: str | None
    next_cursor: str | None
    oldest: datetime | None
    searched_to: datetime | None


def _filters(
    level: str | None,
    kind: str | None,
    user_id: str | None,
    ds: str | None,
    route: str | None,
    status_class: Literal["4xx", "5xx"] | None,
    q: str | None,
) -> LogFilters:
    try:
        return LogFilters(
            level=level, kind=kind, user_id=user_id, ds=ds, route=route,
            status_class=status_class, q=q,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=json.loads(exc.json(include_url=False))) from exc


async def _source(request: Request) -> tuple[LogSource, str | None]:
    source, note = await resolve_source(request.app.state.settings)
    if source is None:
        raise HTTPException(status_code=404, detail=_UNAVAILABLE)
    return source, note


@router.get("", response_model=LogsResponse)
async def recent_logs(
    request: Request,
    limit: int = Query(500, ge=1, le=2000),
    before: str | None = None,
    level: str | None = None,
    kind: str | None = None,
    user_id: str | None = None,
    ds: str | None = None,
    route: str | None = None,
    status_class: Literal["4xx", "5xx"] | None = None,
    q: str | None = None,
) -> LogsResponse:
    """Recent log records, newest first; pass ``next_cursor`` as ``before`` for older ones."""
    f = _filters(level, kind, user_id, ds, route, status_class, q)
    source, note = await _source(request)
    try:
        page = await source.recent(limit, before, f)
    except KubernetesUnavailable as exc:
        raise HTTPException(status_code=503, detail=exc.reason) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid cursor") from exc
    oldest = await asyncio.to_thread(lambda: source.oldest)
    return LogsResponse(
        records=page.records, source=source.name, source_note=note,
        next_cursor=page.next_cursor, oldest=oldest, searched_to=page.searched_to,
    )


def _data(rec: dict) -> str:
    return f"data: {json.dumps(rec, default=str)}\n\n"


async def _event_stream(request: Request, source: LogSource, f: LogFilters) -> AsyncIterator[str]:
    """SSE chunks: a ``data:`` event per record and a ``: ping`` comment when quiet.

    Ends when the client disconnects.
    """
    follow = source.follow(f)
    pending: asyncio.Future | None = None
    last_sent = monotonic()
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(follow.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=POLL_SECONDS)
            if done:
                task, pending = pending, None
                try:
                    rec = task.result()
                except StopAsyncIteration:
                    return
                yield _data(rec)
                last_sent = monotonic()
            else:
                if await request.is_disconnected():
                    return
                if monotonic() - last_sent >= HEARTBEAT_SECONDS:
                    yield ": ping\n\n"
                    last_sent = monotonic()
    except KubernetesUnavailable as exc:
        yield _data({"kind": "source", "lvl": "ERROR", "msg": exc.reason})
    finally:
        if pending is not None:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        aclose = getattr(follow, "aclose", None)
        if aclose is not None:
            await aclose()


class _Slot:
    """One stream slot; ``release`` is safe to call more than once."""

    def __init__(self) -> None:
        global _active_streams
        _active_streams += 1
        self._held = True

    def release(self) -> None:
        global _active_streams
        if self._held:
            self._held = False
            _active_streams -= 1


async def _held_stream(
    request: Request, source: LogSource, f: LogFilters, slot: _Slot
) -> AsyncIterator[str]:
    try:
        async with contextlib.aclosing(_event_stream(request, source, f)) as events:
            async for chunk in events:
                yield chunk
    finally:
        slot.release()


@router.get("/stream")
async def stream_logs(
    request: Request,
    level: str | None = None,
    kind: str | None = None,
    user_id: str | None = None,
    ds: str | None = None,
    route: str | None = None,
    status_class: Literal["4xx", "5xx"] | None = None,
    q: str | None = None,
) -> StreamingResponse:
    """Server-sent events: matching log records as they are written (at most 5 streams per process)."""
    global _active_streams
    f = _filters(level, kind, user_id, ds, route, status_class, q)
    source, _ = await _source(request)
    if _active_streams >= MAX_STREAMS:
        raise HTTPException(status_code=429, detail="Too many open log streams")
    slot = _Slot()
    return StreamingResponse(
        _held_stream(request, source, f, slot),
        # Also runs if the generator never started (client gone before the first chunk).
        background=BackgroundTask(slot.release),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
