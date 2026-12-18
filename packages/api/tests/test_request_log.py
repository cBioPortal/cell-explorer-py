"""One access record per request, request IDs, and context isolation."""

import asyncio
import json
import logging
import random
import re
import uuid

import httpx
import pytest
from fastapi import FastAPI, Request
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


# --- context filling: user, dataset, refusal reason ---------------------------------

ADMIN_KEY = "admin-key"
ISSUER = "https://auth.example.com/realms/test-realm"


@pytest.fixture()
def authed(tmp_path, monkeypatch):
    """A real app with auth on, private datasets and a stored (optionally disabled) account."""
    from sqlalchemy import create_engine
    from sqlmodel import Session, SQLModel

    import cell_explorer_api.db.models as m
    import cell_explorer_api.db.oauth_models  # noqa: F401
    import cell_explorer_api.db.user_models as um
    from cell_explorer_api.auth.models import User

    url = f"{tmp_path}/a.db"
    engine = create_engine(f"sqlite:///{url}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db:
        src = m.Datasource(name="CDN", type=m.DatasourceType.HTTP_TOKEN, base_url="https://cdn.example.com")
        db.add(src)
        db.flush()
        for slug, roles in (("priv", ["r2", "r1"]), ("adminonly", [])):
            ds = m.Dataset(datasource_id=src.id, name=slug, slug=slug, path=f"{slug}.zarr",
                           is_public=False, required_roles=roles)
            db.add(ds)
            db.flush()
            db.add(m.DatasetStore(dataset_id=ds.id, datasource_id=src.id, path=ds.path, version=1, is_active=True))
        db.add(um.UserAccount(issuer=ISSUER, provider_sub="gone", name="G", email="g@example.org",
                              disabled_at=m.utcnow()))
        db.commit()
    engine.dispose()

    current = {"user": User(sub="u1", email="u@example.org", name="U", roles=[])}
    monkeypatch.setattr("cell_explorer_api.auth.oidc.OidcClient.decode_token", lambda self, t: current["user"])
    settings = Settings(
        app_data_dir=tmp_path, database_url=f"sqlite+aiosqlite:///{url}", admin_api_key=ADMIN_KEY,
        keycloak_url="https://auth.example.com", keycloak_realm="test-realm",
        keycloak_client_id="c", keycloak_client_secret="s", public_url="https://ce.test",
        user_cache_ttl_seconds=0,
    )
    client = TestClient(create_app(settings), cookies={"cce_access": "tok"})
    return client, settings, current


def test_user_id_signed_in_admin_key_anonymous(authed):
    client, settings, _ = authed
    client.get("/api/datasets")
    anon = TestClient(client.app)
    anon.get("/api/datasets")
    anon.get("/api/admin/users", headers={"Authorization": f"Bearer {ADMIN_KEY}"})
    signed, anon_rec, admin = _access(settings)
    assert re.fullmatch(r"[0-9a-f-]{36}", signed["user_id"])
    assert "user_id" not in anon_rec and "ds" not in anon_rec
    assert admin["user_id"] == "ADMIN_API_KEY"


def test_dataset_and_denial_reason(authed):
    client, settings, current = authed
    r = client.get("/api/datasets/priv")
    assert r.status_code == 403
    client.get("/api/datasets/adminonly")
    TestClient(client.app).get("/api/datasets/priv")
    from cell_explorer_api.auth.models import User

    current["user"] = User(sub="gone", email="g@example.org", name="G", roles=[])
    client.get("/api/datasets/priv")
    client.get("/api/auth/me")
    role, admin, anon, disabled_ds, disabled = _access(settings)
    assert (role["status"], role["ds"], role["reason"]) == (403, "priv", "private: needs one of [r1, r2]")
    assert admin["reason"] == "private: needs one of [admin]"
    assert (anon["status"], anon["reason"]) == (401, "not signed in")
    assert (disabled_ds["status"], disabled_ds["reason"]) == (401, "account disabled")
    assert (disabled["status"], disabled["reason"]) == (403, "account disabled")


def test_store_preview_denial_reason(authed):
    client, settings, _ = authed
    r = client.get(f"/api/datasets/priv?store={uuid.uuid4()}")
    assert r.status_code == 403
    (rec,) = _access(settings)
    assert (rec["status"], rec["reason"]) == (403, "store preview requires admin")


def test_unknown_dataset_records_requested_name(authed):
    """A 404 still says which dataset was asked for, so typos and probing show up."""
    client, settings, _ = authed
    assert client.get("/api/datasets/no-such").status_code == 404
    assert client.post("/api/datasets/no-such-either/access").status_code == 404
    assert client.get("/api/datasets/" + "x" * 300).status_code == 404
    get, post, long = _access(settings)
    assert (get["status"], get["ds"]) == (404, "no-such")
    assert (post["status"], post["ds"]) == (404, "no-such-either")
    assert long["ds"] == "x" * 200


def test_reason_not_in_response_body(authed):
    client, _, _ = authed
    r = client.get("/api/datasets/priv")
    assert r.json() == {"detail": "Insufficient permissions", "slug": "priv", "name": "priv"}
    assert "needs one of" not in r.text


def test_langfuse_trace_metadata_has_request_id(settings):
    """The turn's trace carries the request id, and the access record's trace is the stored trace id."""
    from unittest.mock import MagicMock

    from cell_explorer_agent import ChatAgent
    from cell_explorer_agent.config import AgentConfig
    from cell_explorer_agent.events import Done, TokenUsage
    from cell_explorer_agent.telemetry.fake import FakeLangfuseClient
    from cell_explorer_agent.telemetry.trace_context import TurnTrace

    fake = FakeLangfuseClient()
    app = create_app(settings)

    class _Agent:
        async def run(self, *, messages, view_state, telemetry_context):
            async with TurnTrace(
                client=fake, user_id="u", thread_id="t", dataset_slug="d", is_public=True,
                model="m", environment="test", user_input="hi", view_state=None,
                request_id=telemetry_context["request_id"],
            ) as trace:
                yield Done(usage=TokenUsage(), trace_id=trace.trace_id)

    from cell_explorer_api.routes import chat as chat_routes

    @app.get("/api/_turn")
    async def turn(request: Request):
        ctx = request_context.current()
        stream = chat_routes._ndjson_event_stream(
            _Agent(), [], None, engine=MagicMock(), thread_id=__import__("uuid").uuid4(), thread_title="t",
            telemetry_context={"request_id": ctx.request_id},
        )
        return StreamingResponse(stream, media_type="application/x-ndjson")

    r = TestClient(app).get("/api/_turn")
    rid = r.headers["X-Request-ID"]
    assert fake.root_observation.metadata["request_id"] == rid
    (rec,) = _access(settings)
    assert rec["trace"] == fake.fake_trace_id


def test_auth_route_reasons_and_token_exchange_user(authed):
    from unittest import mock

    from cell_explorer_api.auth.models import User

    client, settings, current = authed
    anon = TestClient(client.app)
    anon.post("/api/auth/refresh")
    client.app.state.oidc.refresh_token = mock.AsyncMock(side_effect=RuntimeError("no"))
    anon.cookies.set("cce_refresh", "r")
    anon.post("/api/auth/refresh")
    anon.post("/api/auth/token-exchange", json={})  # 400, no reason
    ok = anon.post("/api/auth/token-exchange", json={"accessToken": "t"})
    current["user"] = User(sub="gone", email="g@example.org", name="G", roles=[])
    bad = anon.post("/api/auth/token-exchange", json={"accessToken": "t"})
    no_cookie, failed, _, exchanged, disabled = _access(settings)
    assert ok.status_code == 200
    assert (no_cookie["status"], no_cookie["reason"]) == (401, "not signed in")
    assert (failed["status"], failed["reason"]) == (401, "not signed in")
    assert re.fullmatch(r"[0-9a-f-]{36}", exchanged["user_id"])
    assert (bad.status_code, disabled["reason"]) == (403, "account disabled")


def test_health_and_probe_requests_not_logged(real, settings):
    real.get("/health")
    real.get("/api/datasets", headers={"User-Agent": "kube-probe/1.30"})
    real.get("/api/datasets")
    recs = _access(settings)
    assert len(recs) == 1
    assert recs[0]["route"] != "/health"


def test_request_id_with_trailing_newline_rejected(real):
    from cell_explorer_api.request_log import _incoming_id

    assert _incoming_id({"headers": [(b"x-request-id", b"abc\n")]}) is None
    assert _incoming_id({"headers": [(b"x-request-id", b"abc")]}) == "abc"
