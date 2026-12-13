"""Verify the chat route passes telemetry_context into the agent.

We exercise the inner _ndjson_event_stream coroutine directly with a stub
agent that captures kwargs — running the full FastAPI route through
TestClient would require auth + DB + dataset fixtures that are not the
point of this test.
"""

import uuid
from unittest.mock import MagicMock

import pytest
from log_events import log_events


@pytest.mark.asyncio
async def test_ndjson_event_stream_forwards_telemetry_context(monkeypatch):
    captured: dict = {}

    class _CapturingAgent:
        async def run(self, **kwargs):
            captured.update(kwargs)
            from cell_explorer_agent.events import Done, TokenUsage
            yield Done(usage=TokenUsage())

    from cell_explorer_api.routes.chat import _ndjson_event_stream

    thread_id = uuid.uuid4()
    chunks = []
    async for chunk in _ndjson_event_stream(
        _CapturingAgent(),
        [],  # messages
        None,  # view_state
        engine=MagicMock(),
        thread_id=thread_id,
        thread_title="t",
        telemetry_context={
            "user_id": "user-1",
            "thread_id": str(thread_id),
            "dataset_slug": "pbmc3k",
            "is_public": True,
            "environment": "test",
        },
    ):
        chunks.append(chunk)
    assert captured["telemetry_context"]["user_id"] == "user-1"
    assert captured["telemetry_context"]["dataset_slug"] == "pbmc3k"
    assert captured["telemetry_context"]["is_public"] is True


def _turn_lines(caplog):
    return [e for e in log_events(caplog) if e["event"] == "chat.turn"]


async def _run_stream(agent):
    from cell_explorer_api.routes.chat import _ndjson_event_stream

    async for _ in _ndjson_event_stream(
        agent, [], None, engine=MagicMock(), thread_id=uuid.uuid4(), thread_title="t",
    ):
        pass


@pytest.mark.asyncio
async def test_chat_turn_summary(caplog):
    import logging

    from cell_explorer_agent.events import Done, TokenUsage, ToolProgress

    class _Agent:
        async def run(self, **kwargs):
            yield ToolProgress(tool="search_genes", status="started", args={"q": "SECRET-ARG"})
            yield ToolProgress(tool="search_genes", status="ok")
            yield ToolProgress(tool="top_genes", status="started")
            yield ToolProgress(tool="top_genes", status="ok")
            yield Done(
                usage=TokenUsage(input_tokens=11, output_tokens=7),
                trace_id="trace-1",
                tool_limit_hit=True,
            )

    with caplog.at_level(logging.INFO):
        await _run_stream(_Agent())

    (rec,) = _turn_lines(caplog)
    assert rec["level"] == "info"
    assert rec["tools"] == ["search_genes", "top_genes"]
    assert rec["tool_calls"] == 2
    assert rec["tool_limit_hit"] is True
    assert rec["input_tokens"] == 11
    assert rec["output_tokens"] == 7
    assert rec["trace"] == "trace-1"
    assert rec["outcome"] == "ok"
    assert isinstance(rec["ms"], int)
    assert "SECRET-ARG" not in str(rec)


@pytest.mark.asyncio
async def test_chat_turn_summary_error_outcome(caplog):
    import logging

    class _Agent:
        async def run(self, **kwargs):
            raise RuntimeError("boom")
            yield  # pragma: no cover

    with caplog.at_level(logging.INFO):
        await _run_stream(_Agent())

    (rec,) = _turn_lines(caplog)
    assert rec["outcome"] == "error"
    assert rec["tool_calls"] == 0
    assert rec["tool_limit_hit"] is False
