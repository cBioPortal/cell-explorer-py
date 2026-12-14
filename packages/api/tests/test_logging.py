"""App logs reach both the rotating file and the console, as JSON lines."""

import json
import logging

from cell_explorer_api import logging_setup, request_context
from cell_explorer_api.config import Settings
from cell_explorer_api.logging_setup import CONSOLE_HANDLER_NAME, configure_logging, stop_listener
from cell_explorer_api.main import create_app


def _settings(tmp_path):
    return Settings(app_data_dir=tmp_path, database_url="sqlite+aiosqlite://")


def _lines(settings):
    stop_listener()
    text = (settings.log_dir / settings.log_filename).read_text()
    return [json.loads(line) for line in text.splitlines() if line]


def _console_handlers() -> list[logging.Handler]:
    return [h for h in logging_setup._listener.handlers if h.name == CONSOLE_HANDLER_NAME]


def test_console_handler_added_once(tmp_path):
    create_app(Settings(app_data_dir=tmp_path / "a", database_url="sqlite+aiosqlite://"))
    create_app(Settings(app_data_dir=tmp_path / "b", database_url="sqlite+aiosqlite://"))

    handlers = _console_handlers()
    assert len(handlers) == 1, "a console handler per app would print every line repeatedly"
    assert type(handlers[0]) is logging.StreamHandler
    queue_handlers = [h for h in logging.getLogger().handlers if h.name == logging_setup.QUEUE_HANDLER_NAME]
    assert len(queue_handlers) == 1


def test_app_logs_still_written_to_file(tmp_path):
    settings = _settings(tmp_path)
    create_app(settings)

    logging.getLogger("cell_explorer_api.test").warning("hello from the test")
    stop_listener()

    assert "hello from the test" in (settings.log_dir / settings.log_filename).read_text()


def test_file_lines_are_json(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    logging.getLogger("cell_explorer_api.test").info("hello")

    last = _lines(settings)[-1]
    assert last["lvl"] == "INFO"
    assert last["msg"] == "hello"
    assert last["kind"] == "app"
    assert last["log"] == "cell_explorer_api.test"
    assert last["pod"]
    assert last["t"].endswith("+00:00")


def test_context_fields_added(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    log = logging.getLogger("cell_explorer_api.test")

    token = request_context.start("r-abc")
    request_context.current().user_id = "u1"
    request_context.current().dataset = "crc"
    log.info("inside")
    request_context.end(token)
    log.info("outside")

    inside, outside = _lines(settings)[-2:]
    assert (inside["req"], inside["user_id"], inside["ds"]) == ("r-abc", "u1", "crc")
    assert not {"req", "user_id", "ds"} & outside.keys()


def test_extra_fields_become_keys(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    logging.getLogger("x").info(
        "chat.turn", extra={"kind": "access", "tools": ["a"], "ms": 120, "obj": object()}
    )

    line = _lines(settings)[-1]
    assert line["kind"] == "access"
    assert line["tools"] == ["a"] and line["ms"] == 120
    assert isinstance(line["obj"], str)


def test_exception_is_one_field(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    try:
        raise ValueError("bad")
    except ValueError:
        logging.getLogger("x").exception("boom")

    last = _lines(settings)[-1]
    assert last["msg"] == "boom"
    assert "Traceback" in last["exc"] and "ValueError: bad" in last["exc"]


def test_queue_flushes_on_stop(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    log = logging.getLogger("flood")
    for i in range(200):
        log.info("n%d", i)

    msgs = [line["msg"] for line in _lines(settings) if line["log"] == "flood"]
    assert msgs == [f"n{i}" for i in range(200)]


def test_httpx_quiet(tmp_path):
    configure_logging(_settings(tmp_path))
    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() == logging.WARNING
    # The second-generation clients (used by MCP and TestClient) log under their own names.
    assert logging.getLogger("httpx2").getEffectiveLevel() == logging.WARNING
    assert logging.getLogger("httpcore2.http11").getEffectiveLevel() == logging.WARNING


def test_explicit_ds_kept_inside_a_request(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    token = request_context.start("rid")
    try:
        logging.getLogger("cell_explorer_api.test").info("evt", extra={"ds": "other"})
    finally:
        request_context.end(token)

    last = _lines(settings)[-1]
    assert last["ds"] == "other"
    assert last["req"] == "rid"


SECRETS = {
    "admin": "sentinel-admin-key-123",
    "client": "sentinel-client-secret-456",
    "lf_public": "sentinel-lf-public-789",
    "lf_secret": "sentinel-lf-secret-012",
}


def test_startup_summary(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", SECRETS["lf_public"])
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", SECRETS["lf_secret"])
    settings = Settings(
        app_data_dir=tmp_path,
        database_url="sqlite+aiosqlite://",
        admin_api_key=SECRETS["admin"],
        oidc_client_secret=SECRETS["client"],
        oidc_issuer="https://idp.example.org/realms/x",
        auth_provider="oidc",
    )
    with TestClient(create_app(settings)):
        pass

    stop_listener()
    text = (settings.log_dir / settings.log_filename).read_text()
    for secret in SECRETS.values():
        assert secret not in text
    lines = [json.loads(line) for line in text.splitlines() if line]
    startup = [line for line in lines if line["msg"] == "startup"]
    assert len(startup) == 1
    line = startup[0]
    assert line["lvl"] == "INFO"
    assert line["version"]
    assert line["auth_enabled"] is False
    assert line["auth_provider"] == "oidc"
    assert line["issuer_host"] == "idp.example.org"
    assert line["db_dialect"] == "sqlite"
    assert isinstance(line["chat_enabled"], bool)
    assert line["mcp_public_url_set"] is False
    assert line["log_source"] == "file"
    assert "log_source_note" not in line


def test_startup_reports_log_source_off(tmp_path):
    from fastapi.testclient import TestClient

    settings = Settings(app_data_dir=tmp_path, database_url="sqlite+aiosqlite://", log_source="off")
    with TestClient(create_app(settings)):
        pass

    startup = [line for line in _lines(settings) if line["msg"] == "startup"]
    assert startup[0]["log_source"] == "off"


def test_startup_line_survives_log_source_failure(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    async def _broken(settings):
        raise RuntimeError("boom")

    monkeypatch.setattr("cell_explorer_api.services.log_sources.resolve_source", _broken)
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)):
        pass

    startup = [line for line in _lines(settings) if line["msg"] == "startup"]
    assert len(startup) == 1
    assert startup[0]["log_source"] == "unknown"
    assert startup[0]["log_source_note"] == "log source not resolved: RuntimeError"


def test_startup_line_survives_missing_package_metadata(tmp_path, monkeypatch):
    from importlib.metadata import PackageNotFoundError

    from fastapi.testclient import TestClient

    def _missing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr("importlib.metadata.version", _missing)
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)):
        pass

    startup = [line for line in _lines(settings) if line["msg"] == "startup"]
    assert len(startup) == 1
    assert startup[0]["version"] == "unknown"


def test_exit_hook_drains_lines_logged_after_stop(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    stop_listener()  # the lifespan's stop
    logging.getLogger("late").info("Application shutdown complete.")
    logging_setup._drain_at_exit()
    text = (settings.log_dir / settings.log_filename).read_text()
    assert "Application shutdown complete." in text
