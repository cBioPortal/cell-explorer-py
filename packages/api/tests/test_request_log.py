"""One access record per request, request IDs, and context isolation."""

import asyncio
import json
import logging
import random
import re

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from cell_explorer_api import request_context
from cell_explorer_api.config import Settings
from cell_explorer_api.logging_setup import configure_logging, stop_listener
from cell_explorer_api.main import create_app
from cell_explorer_api.request_log import RequestLogMiddleware, new_request_id


def _settings(tmp_path):
    from sqlalchemy import create_engine
    from sqlmodel import SQLModel

    import cell_explorer_api.db.models  # noqa: F401  (registers the tables)
    import cell_explorer_api.db.oauth_models  # noqa: F401
    import cell_explorer_api.db.user_models  # noqa: F401

    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    SQLModel.metadata.create_all(engine)
    engine.dispose()
    return Settings(app_data_dir=tmp_path, database_url=f"sqlite+aiosqlite:///{tmp_path}/t.db")


def _lines(settings):
    stop_listener()
    text = (settings.log_dir / settings.log_filename).read_text()
    return [json.loads(line) for line in text.splitlines() if line]


def _access(settings):
    return [x for x in _lines(settings) if x["kind"] == "access"]


@pytest.fixture()
def settings(tmp_path):
    return _settings(tmp_path)


@pytest.fixture()
def real(settings):
    return TestClient(create_app(settings))


@pytest.fixture()
def small(settings):
    """A small app wrapped in the middleware, with the routes the tests need."""
    configure_logging(settings)
    app = FastAPI()
    log = logging.getLogger("cell_explorer_api.test")

    @app.get("/ok")
    async def ok():
        return {"ok": True}

    @app.get("/boom")
    async def boom():
        raise RuntimeError("kaboom")

    @app.get("/slow")
    async def slow():
        await asyncio.sleep(random.random() * 0.05)
        log.info("inside", extra={"seen": request_context.current().request_id})
        return {"ok": True}

    @app.get("/stream")
    async def stream():
        async def gen():
            for _ in range(3):
                await asyncio.sleep(0.05)
                yield b"x"

        return StreamingResponse(gen())

    return RequestLogMiddleware(app)


def test_new_request_id_shape():
    assert re.fullmatch(r"r-[0-9a-f]{12}", new_request_id())


def test_generates_and_returns_request_id(real, settings):
    r = real.get("/api/datasets")
    rid = r.headers["X-Request-ID"]
    assert re.fullmatch(r"r-[0-9a-f]{12}", rid)
    assert _access(settings)[-1]["req"] == rid


def test_reuses_valid_incoming_id_and_rejects_bad(real):
    assert real.get("/api/datasets", headers={"X-Request-ID": "abc-123"}).headers["X-Request-ID"] == "abc-123"
    r = real.get("/api/datasets", headers={"X-Request-ID": "bad id"})
    assert re.fullmatch(r"r-[0-9a-f]{12}", r.headers["X-Request-ID"])
    r = real.get("/api/datasets", headers={"X-Request-ID": "x" * 65})
    assert re.fullmatch(r"r-[0-9a-f]{12}", r.headers["X-Request-ID"])


def test_access_record_fields(real, settings):
    real.get("/api/datasets")
    (rec,) = _access(settings)
    assert rec["method"] == "GET"
    assert rec["route"] == "/api/datasets"
    assert rec["status"] == 200
    assert isinstance(rec["ms"], int)
    assert rec["lvl"] == "INFO"
    assert rec["log"] == "cell_explorer_api.access"


def test_route_template_not_raw_path(real, settings):
    real.get("/api/datasets/some-slug")
    real.get("/api/definitely-not-a-route")
    tmpl, unmatched = _access(settings)
    assert tmpl["route"] == "/api/datasets/{slug}"
    assert unmatched["route"] == "unmatched"
    assert unmatched["status"] == 404 and unmatched["lvl"] == "WARNING"


def test_health_skipped(real, settings):
    assert real.get("/api/health").status_code == 200
    assert _access(settings) == []


def test_denial_reason_trace_and_user_fields(small, settings):
    # Later tasks fill these on the context; the record must carry them.
    async def run():
        async def app(scope, receive, send):
            ctx = request_context.current()
            ctx.user_id, ctx.dataset, ctx.denial_reason, ctx.trace_id = "u1", "crc", "no_access", "t-1"
            await send({"type": "http.response.start", "status": 403, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        transport = httpx.ASGITransport(app=RequestLogMiddleware(app))
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            await c.get("/x")

    asyncio.run(run())
    (rec,) = _access(settings)
    assert (rec["user_id"], rec["ds"], rec["reason"], rec["trace"]) == ("u1", "crc", "no_access", "t-1")
    assert rec["lvl"] == "WARNING"


def test_500_logs_traceback_with_same_id(small, settings):
    client = TestClient(small, raise_server_exceptions=False)
    r = client.get("/boom")
    assert r.status_code == 500
    rid = r.headers["X-Request-ID"]
    lines = [x for x in _lines(settings) if x.get("req") == rid]
    err = next(x for x in lines if x["kind"] == "app")
    assert err["lvl"] == "ERROR" and "kaboom" in err["exc"]
    acc = next(x for x in lines if x["kind"] == "access")
    assert acc["status"] == 500 and acc["lvl"] == "ERROR"


def test_streaming_logged_once_at_end(small, settings):
    client = TestClient(small)
    assert client.get("/stream").content == b"xxx"
    (rec,) = _access(settings)
    assert rec["ms"] >= 100


def test_client_disconnect_still_logged(small, settings):
    async def run():
        sent = []
        events = iter([{"type": "http.request", "body": b"", "more_body": False}])
        got_chunk = asyncio.Event()

        async def receive():
            try:
                return next(events)
            except StopIteration:
                await got_chunk.wait()
                return {"type": "http.disconnect"}

        async def send(msg):
            sent.append(msg)
            if msg["type"] == "http.response.body" and msg.get("body"):
                got_chunk.set()

        scope = {
            "type": "http", "method": "GET", "path": "/stream", "raw_path": b"/stream",
            "query_string": b"", "headers": [], "http_version": "1.1", "scheme": "http",
            "server": ("t", 80), "client": ("c", 1), "root_path": "",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
        }
        await small(scope, receive, send)

    asyncio.run(run())
    (rec,) = _access(settings)
    assert rec["aborted"] is True


def test_concurrent_requests_do_not_mix(small, settings):
    async def run():
        transport = httpx.ASGITransport(app=small)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            return await asyncio.gather(*[c.get("/slow") for _ in range(20)])

    responses = asyncio.run(run())
    ids = {r.headers["X-Request-ID"] for r in responses}
    assert len(ids) == 20
    lines = _lines(settings)
    for line in lines:
        if line.get("seen"):
            assert line["req"] == line["seen"]
    assert len([x for x in lines if x.get("seen")]) == 20
    assert {x["req"] for x in lines if x["kind"] == "access"} == ids


def test_uvicorn_loggers_routed_through_root(settings):
    uv = logging.getLogger("uvicorn")
    uv.addHandler(logging.StreamHandler())
    logging.getLogger("uvicorn.error").propagate = False
    configure_logging(settings)
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        assert lg.handlers == [] and lg.propagate is True
    logging.getLogger("uvicorn.error").info("server up")
    assert any(x["log"] == "uvicorn.error" and x["msg"] == "server up" for x in _lines(settings))


def test_real_app_unhandled_500_has_id_and_complete_record(settings):
    app = create_app(settings)

    @app.get("/api/boom")
    async def boom():
        raise RuntimeError("kaboom")

    client = TestClient(app, raise_server_exceptions=False)
    r = client.get("/api/boom")
    assert r.status_code == 500
    rid = r.headers["X-Request-ID"]
    lines = [x for x in _lines(settings) if x.get("req") == rid]
    acc = next(x for x in lines if x["kind"] == "access")
    assert acc["status"] == 500 and acc["lvl"] == "ERROR"
    assert "aborted" not in acc
    err = next(x for x in lines if x["kind"] == "app" and x["lvl"] == "ERROR")
    assert "kaboom" in err["exc"]
