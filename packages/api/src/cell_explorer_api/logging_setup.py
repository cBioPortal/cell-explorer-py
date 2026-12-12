"""JSON-lines logging written off the request path.

Records go root logger -> QueueHandler -> QueueListener thread, which owns the
console and rotating-file handlers and formats each record as one JSON object.
"""

import atexit
import copy
import json
import logging
import queue
import socket
from datetime import datetime, timezone
from logging.handlers import QueueHandler, QueueListener, TimedRotatingFileHandler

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


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict = {
            "t": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "lvl": record.levelname,
            "kind": getattr(record, "kind", "app"),
            "log": record.name,
            "msg": record.getMessage(),
            "pod": getattr(record, "pod", _POD),
        }
        for key in ("req", "user_id", "ds"):
            if getattr(record, key, None) is not None:
                out[key] = getattr(record, key)
        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRS or key in out or key in _CONTEXT_ATTRS:
                continue
            out[key] = value
        exc = record.exc_text
        if not exc and record.exc_info:
            exc = self.formatException(record.exc_info)
        if exc:
            out["exc"] = exc
        return json.dumps(out, default=str)


class _ContextQueueHandler(QueueHandler):
    """QueueHandler that keeps the traceback for the listener's formatter."""

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        record = copy.copy(record)
        record.message = record.getMessage()
        record.msg = record.message
        record.args = None
        if record.exc_info:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
            record.exc_info = None
        return record


_queue: queue.Queue = queue.Queue()
_listener: QueueListener | None = None
_file_path: str | None = None


def _build_listener(settings: Settings) -> QueueListener:
    formatter = JsonFormatter()
    console = logging.StreamHandler()
    console.set_name(CONSOLE_HANDLER_NAME)
    console.setFormatter(formatter)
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
    global _listener, _file_path
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    path = str(settings.log_dir / settings.log_filename)

    if _listener is None or path != _file_path:
        stop_listener()
        for h in (_listener.handlers if _listener else ()):
            h.close()
        _listener = _build_listener(settings)
        _file_path = path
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

    for noisy in ("httpx", "httpcore"):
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
