"""Admin logs endpoints: recent records, source reporting, and the SSE stream."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from cell_explorer_api.config import Settings
from cell_explorer_api.logging_setup import stop_listener
from cell_explorer_api.main import create_app
from cell_explorer_api.routes import admin_logs
from cell_explorer_api.services import log_sources
from cell_explorer_api.services.log_sources import FileLogSource, LogFilters

KEY = {"Authorization": "Bearer admin-key"}
FILENAME = "cell-explorer.log"


@pytest.fixture(autouse=True)
def _fresh_cache():
    log_sources.clear_resolve_cache()
    admin_logs._active_streams = 0
    yield
    log_sources.clear_resolve_cache()


def _rec(i: int, **fields) -> str:
    rec = {"t": f"2026-12-12T10:00:{i:02d}+00:00", "lvl": "INFO", "kind": "app", "log": "x", "msg": f"m{i}"}
    rec.update(fields)
    return json.dumps(rec)


def _make_app(tmp_path, **kw):
    return create_app(Settings(
        database_url="sqlite+aiosqlite://", admin_api_key="admin-key",
        app_data_dir=tmp_path, log_source=kw.pop("log_source", "file"), **kw,
    ))


@pytest.fixture
def app(tmp_path):
    return _make_app(tmp_path)


@pytest.fixture
async def client(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


def _write(tmp_path, lines):
    (tmp_path / "logs").mkdir(exist_ok=True)
    (tmp_path / "logs" / FILENAME).write_text("".join(line + "\n" for line in lines))


async def test_requires_admin(client):
    assert (await client.get("/api/admin/logs")).status_code == 403
    assert (await client.get("/api/admin/logs/stream")).status_code == 403


async def test_recent_with_filters_and_limit_cap(client, tmp_path):
    _write(tmp_path, [_rec(1), _rec(2, lvl="ERROR"), _rec(3, status=404)])
    body = (await client.get("/api/admin/logs?kind=app", headers=KEY)).json()
    assert [r["msg"] for r in body["records"]] == ["m3", "m2", "m1"]
    body = (await client.get("/api/admin/logs?kind=app&level=error", headers=KEY)).json()
    assert [r["msg"] for r in body["records"]] == ["m2"]
    body = (await client.get("/api/admin/logs?kind=app&status_class=4xx&limit=1", headers=KEY)).json()
    assert [r["msg"] for r in body["records"]] == ["m3"]
    body = (await client.get("/api/admin/logs?kind=app&limit=1", headers=KEY)).json()
    assert len(body["records"]) == 1 and body["next_cursor"]
    nxt = (await client.get(f"/api/admin/logs?kind=app&limit=5&before={body['next_cursor']}", headers=KEY)).json()
    assert [r["msg"] for r in nxt["records"]] == ["m2", "m1"]
    assert (await client.get("/api/admin/logs?limit=2000", headers=KEY)).status_code == 200
    assert (await client.get("/api/admin/logs?limit=5000", headers=KEY)).status_code == 422
    assert (await client.get("/api/admin/logs?level=LOUD", headers=KEY)).status_code == 422
    assert (await client.get("/api/admin/logs?before=garbage", headers=KEY)).status_code == 400


async def test_source_and_note_reported(client, tmp_path, monkeypatch):
    _write(tmp_path, [_rec(1)])
    body = (await client.get("/api/admin/logs", headers=KEY)).json()
    assert body["source"] == "file" and body["source_note"] is None
    assert body["oldest"].startswith("2026-12-12T10:00:01")

    async def fake(settings):
        return FileLogSource(tmp_path / "logs", FILENAME), "fell back"

    monkeypatch.setattr(admin_logs, "resolve_source", fake)
    body = (await client.get("/api/admin/logs", headers=KEY)).json()
    assert body["source_note"] == "fell back"


async def test_response_includes_searched_to(client, tmp_path):
    _write(tmp_path, [_rec(1), _rec(2)])
    body = (await client.get("/api/admin/logs", headers=KEY)).json()
    assert "searched_to" in body
    assert body["searched_to"].startswith("2026-12-12T10:00:01")


async def test_kubernetes_unavailable_is_503(client, monkeypatch):
    class Boom:
        name = "kubernetes"
        oldest = None

        async def recent(self, limit, before, f):
            raise log_sources.KubernetesUnavailable("RBAC denied")

    async def fake(settings):
        return Boom(), None

    monkeypatch.setattr(admin_logs, "resolve_source", fake)
    r = await client.get("/api/admin/logs", headers=KEY)
    assert r.status_code == 503 and "RBAC denied" in r.json()["detail"]


async def test_off_says_unavailable(tmp_path):
    app = _make_app(tmp_path, log_source="off")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        for path in ("/api/admin/logs", "/api/admin/logs/stream"):
            r = await c.get(path, headers=KEY)
            assert r.status_code == 404
            assert r.json()["detail"] == "Logs are not available on this deployment"


class _Req:
    async def is_disconnected(self):
        return False


async def test_stream_sends_records_and_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setattr(admin_logs, "HEARTBEAT_SECONDS", 0.2)
    _write(tmp_path, [_rec(1)])
    source = FileLogSource(tmp_path / "logs", FILENAME, poll_interval=0.05)
    gen = admin_logs._event_stream(_Req(), source, LogFilters(level="WARNING"))
    try:
        assert await asyncio.wait_for(gen.__anext__(), 3) == ": ping\n\n"
        with open(tmp_path / "logs" / FILENAME, "a") as fh:
            fh.write(_rec(2) + "\n" + _rec(3, lvl="ERROR") + "\n")
        while True:
            chunk = await asyncio.wait_for(gen.__anext__(), 3)
            if chunk.startswith("data: "):
                break
        assert chunk.endswith("\n\n")
        assert json.loads(chunk[6:])["msg"] == "m3"
    finally:
        await gen.aclose()


async def test_stream_passes_source_markers_through():
    class Src:
        async def follow(self, f):
            yield {"kind": "source", "msg": "pod gone"}

    gen = admin_logs._event_stream(_Req(), Src(), LogFilters(kind="request"))
    chunk = await asyncio.wait_for(gen.__anext__(), 3)
    assert json.loads(chunk[6:])["msg"] == "pod gone"
    await gen.aclose()


async def test_stream_stops_on_disconnect(tmp_path, monkeypatch):
    monkeypatch.setattr(admin_logs, "POLL_SECONDS", 0.05)

    class Gone:
        async def is_disconnected(self):
            return True

    source = FileLogSource(tmp_path / "logs", FILENAME, poll_interval=0.05)
    gen = admin_logs._event_stream(Gone(), source, LogFilters())
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(gen.__anext__(), 3)


async def test_stream_cap_429(client, tmp_path, monkeypatch):
    _write(tmp_path, [_rec(1)])
    monkeypatch.setattr(admin_logs, "MAX_STREAMS", 2)
    tasks = [asyncio.create_task(client.get("/api/admin/logs/stream", headers=KEY)) for _ in range(2)]
    try:
        for _ in range(100):
            if admin_logs._active_streams == 2:
                break
            await asyncio.sleep(0.05)
        assert admin_logs._active_streams == 2
        r = await client.get("/api/admin/logs/stream", headers=KEY)
        assert r.status_code == 429
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    for _ in range(100):
        if admin_logs._active_streams == 0:
            break
        await asyncio.sleep(0.05)
    assert admin_logs._active_streams == 0


async def test_slot_released_when_response_never_iterated(app):
    req = SimpleNamespace(app=app, is_disconnected=None)
    resp = await admin_logs.stream_logs(req)
    assert admin_logs._active_streams == 1
    await resp.background()
    assert admin_logs._active_streams == 0
    await resp.background()  # idempotent
    assert admin_logs._active_streams == 0


async def test_slot_released_once_when_stream_runs_and_ends(tmp_path, app):
    req = SimpleNamespace(app=app)

    async def gone():
        return True

    req.is_disconnected = gone
    resp = await admin_logs.stream_logs(req)
    chunks = [c async for c in resp.body_iterator]
    assert chunks == []
    await resp.background()
    assert admin_logs._active_streams == 0


async def test_stream_writes_exactly_one_access_record(app, tmp_path, monkeypatch):
    monkeypatch.setattr(admin_logs, "HEARTBEAT_SECONDS", 0.1)
    monkeypatch.setattr(admin_logs, "POLL_SECONDS", 0.05)
    _write(tmp_path, [_rec(1)])
    disconnect = asyncio.Event()
    sent: list[dict] = []
    first = True

    async def receive():
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(msg):
        sent.append(msg)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": "/api/admin/logs/stream", "raw_path": b"/api/admin/logs/stream",
        "query_string": b"", "root_path": "", "server": ("t", 80), "client": ("1.1.1.1", 1),
        "headers": [(b"host", b"t"), (b"authorization", b"Bearer admin-key")],
        "app": app,
    }
    task = asyncio.create_task(app(scope, receive, send))
    await asyncio.sleep(0.6)
    pings = [m for m in sent if m["type"] == "http.response.body" and m.get("body") == b": ping\n\n"]
    assert len(pings) >= 2
    disconnect.set()
    await asyncio.wait_for(task, 5)
    stop_listener()  # drain the log queue before reading the file
    log = (tmp_path / "logs" / FILENAME).read_text().splitlines()
    access = [json.loads(line) for line in log if '"kind": "access"' in line]
    assert [a["route"] for a in access].count("/api/admin/logs/stream") == 1
    assert admin_logs._active_streams == 0
