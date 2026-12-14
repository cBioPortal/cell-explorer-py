"""Read captured log records as event dicts, whether stdlib or structlog."""

import logging

from cell_explorer_api.logging_setup import _STANDARD_ATTRS

_STRUCTLOG_KEYS = {"_logger", "_name"}


def log_events(caplog) -> list[dict]:
    """One dict per captured record: "event" (the message) plus every field.

    A structlog record carries its event dict as msg; a stdlib record's
    fields are its extra attributes.
    """
    events = []
    for record in caplog.records:
        if isinstance(record.msg, dict):
            events.append(dict(record.msg))
            continue
        fields = {
            k: v for k, v in record.__dict__.items()
            if k not in _STANDARD_ATTRS and k not in _STRUCTLOG_KEYS
        }
        events.append({"event": record.getMessage(), "level": record.levelname.lower(), **fields})
    return events
