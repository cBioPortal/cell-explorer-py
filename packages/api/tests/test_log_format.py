"""Golden lines: the exact JSON shape (keys, order, values) the log readers parse."""

import json
import logging
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
import structlog

from cell_explorer_api import request_context
from cell_explorer_api.config import Settings
from cell_explorer_api.logging_setup import configure_logging, stop_listener


def _settings(tmp_path):
    return Settings(app_data_dir=tmp_path, database_url="sqlite+aiosqlite://")


def _lines(settings):
    stop_listener()
    text = (settings.log_dir / settings.log_filename).read_text()
    return [json.loads(line) for line in text.splitlines() if line]


STD_CASES = {
    "in_request": (
        {"lvl": "INFO", "kind": "app", "log": "cell_explorer_api.test", "msg": "inside",
         "req": "r-abc", "user_id": "u1", "ds": "crc"},
        ["t", "lvl", "kind", "log", "msg", "pod", "req", "user_id", "ds"],
    ),
    "outside": (
        {"lvl": "INFO", "kind": "app", "log": "cell_explorer_api.test", "msg": "outside"},
        ["t", "lvl", "kind", "log", "msg", "pod"],
    ),
    "extras": (
        {"lvl": "INFO", "kind": "access", "log": "x", "msg": "chat.turn", "tools": ["a"], "ms": 120},
        ["t", "lvl", "kind", "log", "msg", "pod", "tools", "ms"],
    ),
    "uvicorn_args": (
        {"lvl": "INFO", "kind": "app", "log": "uvicorn.error", "msg": "Started server process [42]",
         "color_message": "Started server process [%d]"},
        ["t", "lvl", "kind", "log", "msg", "pod", "color_message"],
    ),
}
EXC_KEYS = ["t", "lvl", "kind", "log", "msg", "pod", "exc"]


def _in_request(emit):
    token = request_context.start("r-abc")
    request_context.current().user_id = "u1"
    request_context.current().dataset = "crc"
    try:
        emit()
    finally:
        request_context.end(token)


def _std_emit(case: str) -> None:
    log = logging.getLogger("cell_explorer_api.test")
    if case == "in_request":
        _in_request(lambda: log.info("inside"))
    elif case == "outside":
        log.info("outside")
    elif case == "extras":
        logging.getLogger("x").info("chat.turn", extra={"kind": "access", "tools": ["a"], "ms": 120})
    elif case == "uvicorn_args":
        logging.getLogger("uvicorn.error").info(
            "Started server process [%d]", 42, extra={"color_message": "Started server process [%d]"}
        )


def _assert_golden(line: dict, expected: dict, keys: list[str]) -> None:
    assert list(line) == keys
    assert line["t"].endswith("+00:00") and line["pod"]
    assert {k: v for k, v in line.items() if k not in ("t", "pod")} == expected


@pytest.mark.parametrize("case", list(STD_CASES))
def test_stdlib_golden(tmp_path, case):
    settings = _settings(tmp_path)
    configure_logging(settings)
    _std_emit(case)
    _assert_golden(_lines(settings)[-1], *STD_CASES[case])


def _raise_and_log(log) -> str:
    """Log a caught ValueError; return the stdlib rendering of its traceback."""
    try:
        raise ValueError("bad")
    except ValueError:
        log.exception("boom")
        return logging.Formatter().formatException(sys.exc_info())


def _assert_exception_line(line: dict, expected_exc: str) -> None:
    assert list(line) == EXC_KEYS
    assert (line["lvl"], line["kind"], line["log"], line["msg"]) == ("ERROR", "app", "x", "boom")
    assert "Traceback" in line["exc"] and "ValueError: bad" in line["exc"]
    assert line["exc"] == expected_exc


def test_stdlib_golden_exception(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    expected_exc = _raise_and_log(logging.getLogger("x"))
    _assert_exception_line(_lines(settings)[-1], expected_exc)


# --- structlog loggers produce the same lines ---------------------------------

def _struct_emit(case: str) -> None:
    log = structlog.get_logger("cell_explorer_api.test")
    if case == "in_request":
        _in_request(lambda: log.info("inside"))
    elif case == "outside":
        log.info("outside")
    elif case == "extras":
        structlog.get_logger("x").info("chat.turn", kind="access", tools=["a"], ms=120)


@pytest.mark.parametrize("case", ["in_request", "outside", "extras"])
def test_structlog_matches_golden(tmp_path, case):
    settings = _settings(tmp_path)
    configure_logging(settings)
    _struct_emit(case)
    _assert_golden(_lines(settings)[-1], *STD_CASES[case])


def test_structlog_matches_golden_exception(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    expected_exc = _raise_and_log(structlog.get_logger("x"))
    _assert_exception_line(_lines(settings)[-1], expected_exc)


def test_structlog_explicit_ds_wins_inside_request(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    token = request_context.start("rid")
    try:
        structlog.get_logger("cell_explorer_api.test").info("evt", ds="other")
    finally:
        request_context.end(token)

    last = _lines(settings)[-1]
    assert last["ds"] == "other"
    assert last["req"] == "rid"


def test_structlog_non_json_values_become_strings(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    log = structlog.get_logger("nonjson")
    log.info("evt", obj=object(), path=Path("/x"), when=datetime(2026, 1, 1))
    log.info("after")

    evt, after = [line for line in _lines(settings) if line["log"] == "nonjson"]
    assert isinstance(evt["obj"], str)
    assert evt["path"] == "/x"
    assert evt["when"] == str(datetime(2026, 1, 1))
    assert after["msg"] == "after"


def test_repeated_configure_no_duplicate_lines(tmp_path):
    settings = _settings(tmp_path)
    configure_logging(settings)
    configure_logging(settings)
    structlog.get_logger("dup").info("once")

    assert len([line for line in _lines(settings) if line["log"] == "dup"]) == 1


def test_structlog_logger_before_configure_does_not_raise():
    code = (
        "import structlog, cell_explorer_api.logging_setup; "
        "structlog.get_logger('early').warning('early.event', a=1)"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "early.event" in proc.stdout + proc.stderr


def _console_run(tmp_path, fmt, emit):
    import io

    from cell_explorer_api import logging_setup

    kwargs = {} if fmt is None else {"log_console_format": fmt}
    settings = Settings(app_data_dir=tmp_path, database_url="sqlite+aiosqlite://", **kwargs)
    configure_logging(settings)
    stream = io.StringIO()
    for h in logging_setup._listener.handlers:
        if h.name == logging_setup.CONSOLE_HANDLER_NAME:
            h.setStream(stream)
    emit()
    stop_listener()
    return settings, stream.getvalue()


def test_text_console_is_readable(tmp_path):
    settings, out = _console_run(
        tmp_path, "text",
        lambda: _in_request(lambda: structlog.get_logger("t").info("hello", ms=5)),
    )
    assert "r-abc" in out and "hello" in out and "ms=5" in out
    assert not out.startswith("{")
    assert "\x1b[" not in out
    last = _lines(settings)[-1]
    assert last["msg"] == "hello" and last["ms"] == 5 and last["req"] == "r-abc"


def test_text_console_prints_traceback(tmp_path):
    def emit():
        try:
            raise ValueError("bad")
        except ValueError:
            structlog.get_logger("t").exception("boom")

    _, out = _console_run(tmp_path, "text", emit)
    assert "Traceback" in out and "ValueError: bad" in out
    assert len(out.splitlines()) > 1


def test_json_console_is_default(tmp_path):
    _, out = _console_run(tmp_path, None, lambda: structlog.get_logger("t").info("hello"))
    assert json.loads(out.splitlines()[0])["msg"] == "hello"


def test_text_console_renders_stdlib_lines(tmp_path):
    _, out = _console_run(
        tmp_path, "text",
        lambda: logging.getLogger("uvicorn.error").info("Started server process [%d]", 7),
    )
    assert "Started server process [7]" in out
    assert not out.startswith("{")


def test_log_events_helper(caplog):
    from log_events import log_events

    with caplog.at_level(logging.INFO):
        structlog.get_logger("a").info("e1", x=1)
        logging.getLogger("b").info("e2", extra={"y": 2})
    events = log_events(caplog)
    assert any(e["event"] == "e1" and e["x"] == 1 for e in events)
    assert any(e["event"] == "e2" and e["y"] == 2 for e in events)
