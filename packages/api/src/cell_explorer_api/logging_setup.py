"""JSON-lines logging written off the request path.

Records go root logger -> QueueHandler -> QueueListener thread, which owns the
console and rotating-file handlers and formats each record as one JSON object.
structlog loggers feed the same pipeline: their event dict rides the record's
msg, and one ProcessorFormatter renders both kinds of record identically.
"""

import atexit
import copy
import json
import logging
import queue
import socket
import sys
from datetime import datetime, timezone
from logging.handlers import QueueHandler, QueueListener, TimedRotatingFileHandler
from typing import Literal

import structlog

from cell_explorer_api import request_context
from cell_explorer_api.config import Settings

CONSOLE_HANDLER_NAME = "cell-explorer-console"
QUEUE_HANDLER_NAME = "cell-explorer-queue"

_POD = socket.gethostname()
_STANDARD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__
) | {"message", "asctime", "taskName"}
# Attributes the formatter writes under its own (shorter) key names.
_CONTEXT_ATTRS = frozenset({"req", "user_id", "ds", "pod", "kind"})


class ContextFilter(logging.Filter):
    """Stamp pod, kind and the current request's identifiers on a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.pod = _POD
        if not hasattr(record, "kind"):
            record.kind = "app"
        ctx = request_context.current()
        if ctx is not None:
            record.req = ctx.request_id
            # An explicit user_id/ds on the record (an event naming a dataset
            # other than the request's) is kept over the request's value.
            if getattr(record, "user_id", None) is None:
                record.user_id = ctx.user_id
            if getattr(record, "ds", None) is None:
                record.ds = ctx.dataset
        return True


def merge_request_context(logger, method_name: str, event_dict: dict) -> dict:
    """structlog processor: add the current request's req/user_id/ds.

    A field the caller passed explicitly (an event naming another dataset)
    is kept over the request's value.
    """
    ctx = request_context.current()
    if ctx is not None:
        for key, value in (("req", ctx.request_id), ("user_id", ctx.user_id), ("ds", ctx.dataset)):
            event_dict.setdefault(key, value)
    return event_dict


def _foreign_fields(logger, method_name: str, event_dict: dict) -> dict:
    """Lift a stdlib record's stamped context, extras and traceback into the event dict."""
    record = event_dict["_record"]
    for key in ("kind", "req", "user_id", "ds"):
        if hasattr(record, key):
            event_dict[key] = getattr(record, key)
    for key, value in record.__dict__.items():
        if key not in _STANDARD_ATTRS and key not in _CONTEXT_ATTRS:
            event_dict[key] = value
    if record.exc_text:
        event_dict["exception"] = record.exc_text
    event_dict.pop("stack_info", None)  # never written, as before
    return event_dict


def _record_fields(logger, method_name: str, event_dict: dict) -> dict:
    """Take time, level and logger from the record; fill kind and missing context."""
    record = event_dict["_record"]
    event_dict["t"] = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
    event_dict["lvl"] = record.levelname
    event_dict["log"] = record.name
    event_dict.setdefault("kind", getattr(record, "kind", "app"))
    for key in ("req", "user_id", "ds"):
        if event_dict.get(key) is None and getattr(record, key, None) is not None:
            event_dict[key] = getattr(record, key)
    return event_dict


# Keys the ordered line writes itself, or structlog's own names it drops.
_OWN_KEYS = frozenset(
    {"t", "lvl", "kind", "log", "event", "pod", "req", "user_id", "ds", "exception", "level", "logger"}
)


def _ordered_line(logger, method_name: str, event_dict: dict) -> dict:
    """Build the line: t, lvl, kind, log, msg, pod, req?, user_id?, ds?, <extras>, exc?"""
    out = {
        "t": event_dict["t"],
        "lvl": event_dict["lvl"],
        "kind": event_dict["kind"],
        "log": event_dict["log"],
        "msg": event_dict.get("event"),
        "pod": _POD,
    }
    for key in ("req", "user_id", "ds"):
        if event_dict.get(key) is not None:
            out[key] = event_dict[key]
    for key, value in event_dict.items():
        if key not in _OWN_KEYS:
            out[key] = value
    if event_dict.get("exception"):
        out["exc"] = event_dict["exception"]
    return out


def _render_json(logger, method_name: str, event_dict: dict) -> str:
    return json.dumps(event_dict, default=str)


def _text_fields(logger, method_name: str, event_dict: dict) -> dict:
    """Console fields: local HH:MM:SS, level, logger; kind and req lead the message."""
    record = event_dict["_record"]
    event_dict["timestamp"] = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
    event_dict["level"] = record.levelname.lower()
    event_dict["logger"] = record.name
    kind = event_dict.pop("kind", None) or getattr(record, "kind", "app")
    req = event_dict.pop("req", None) or getattr(record, "req", None)
    lead = " ".join(str(x) for x in (kind, req) if x)
    event_dict["event"] = f"{lead} {event_dict.get('event')}"
    event_dict.pop("pod", None)
    for key in ("user_id", "ds"):
        if event_dict.get(key) is None:
            event_dict.pop(key, None)
    return event_dict


def build_formatter(kind: Literal["json", "text"]) -> logging.Formatter:
    """A formatter for the listener's handlers; stdlib and structlog records alike."""
    if kind == "text":
        return structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[_foreign_fields],
            processors=[
                _text_fields,
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.dev.ConsoleRenderer(colors=sys.stderr.isatty()),
            ],
        )
    if kind != "json":
        raise ValueError(f"unknown log format: {kind}")
    return structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[_foreign_fields],
        processors=[
            _record_fields,
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            _ordered_line,
            _render_json,
        ],
    )


class _ContextQueueHandler(QueueHandler):
    """QueueHandler that keeps the traceback for the listener's formatter."""

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        record = copy.copy(record)
        if isinstance(record.msg, dict):
            # structlog: the event dict already holds the rendered traceback.
            record.msg = dict(record.msg)
            record.exc_info = None
            return record
        record.message = record.getMessage()
        record.msg = record.message
        record.args = None
        if record.exc_info:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
            record.exc_info = None
        return record


structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        merge_request_context,
        structlog.processors.format_exc_info,
        structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
    ],
    logger_factory=structlog.stdlib.LoggerFactory(),
    wrapper_class=structlog.stdlib.BoundLogger,
    cache_logger_on_first_use=False,
)


_queue: queue.Queue = queue.Queue()
_listener: QueueListener | None = None
_file_path: str | None = None
_console_format: str | None = None


def _build_listener(settings: Settings) -> QueueListener:
    formatter = build_formatter("json")
    console = logging.StreamHandler()
    console.set_name(CONSOLE_HANDLER_NAME)
    console.setFormatter(build_formatter(settings.log_console_format))
    file_handler = TimedRotatingFileHandler(
        filename=settings.log_dir / settings.log_filename,
        when=settings.log_rotation_when,
        backupCount=settings.log_backup_count,
    )
    file_handler.setFormatter(formatter)
    return QueueListener(_queue, console, file_handler, respect_handler_level=False)


def configure_logging(settings: Settings) -> None:
    """Route logs as JSON lines to stderr and a rotating file under the data dir.

    Safe to call repeatedly (tests create many apps): one queue handler on the
    root logger, one console handler; the file handler follows the latest path.
    """
    global _listener, _file_path, _console_format
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    path = str(settings.log_dir / settings.log_filename)

    if _listener is None or path != _file_path or settings.log_console_format != _console_format:
        stop_listener()
        for h in (_listener.handlers if _listener else ()):
            h.close()
        _listener = _build_listener(settings)
        _file_path = path
        _console_format = settings.log_console_format
    start_listener()

    root = logging.getLogger()
    root.setLevel(settings.log_level.upper())
    if not any(h.name == QUEUE_HANDLER_NAME for h in root.handlers):
        handler = _ContextQueueHandler(_queue)
        handler.set_name(QUEUE_HANDLER_NAME)
        handler.addFilter(ContextFilter())
        root.addHandler(handler)

    # uvicorn's own lines go through the root queue so they are JSON too.
    # (uvicorn.access is silenced by --no-access-log; we write access records.)
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True

    for noisy in ("httpx", "httpcore", "httpx2", "httpcore2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def start_listener() -> None:
    """Start the writer thread; no-op if already running."""
    if _listener is not None and getattr(_listener, "_thread", None) is None:
        _listener.start()


def stop_listener() -> None:
    """Drain the queue to the handlers and stop the writer thread."""
    if _listener is not None and getattr(_listener, "_thread", None) is not None:
        _listener.stop()
        for h in _listener.handlers:
            try:
                h.flush()
            except ValueError:  # stream already closed (interpreter exit)
                pass


def _drain_at_exit() -> None:
    """Write lines enqueued after the lifespan stopped the writer (uvicorn's
    shutdown messages), then stop it again."""
    if _listener is None:
        return
    if getattr(_listener, "_thread", None) is None:
        if _queue.empty():
            return
        _listener.start()
    stop_listener()


atexit.register(_drain_at_exit)
