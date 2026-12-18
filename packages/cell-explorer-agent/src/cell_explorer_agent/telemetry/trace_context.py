"""TurnTrace — async context manager that owns the per-turn Langfuse trace.

Wraps the Langfuse v3 SDK so the rest of the agent only sees this protocol.
All redaction decisions are made once, at construction, from `redact_content`
(which defaults to `not is_public`) and applied to every subsequent add_* call.
`is_public` itself only drives the visibility tag, so the tag describes the
dataset even when an instance is configured to receive private content.

The root observation is opened via start_as_current_observation so that
every child observation we create inside __aenter__/__aexit__ auto-attaches
as a child of the root (and thus shares the trace).

Failure mode: any exception inside the context manager is logged and
swallowed — chat must never fail because of telemetry.
"""

from __future__ import annotations

import logging
from typing import Any

from cell_explorer_agent.telemetry.redaction import (
    redact_assistant_output,
    redact_tool_args,
    redact_tool_result,
    redact_user_input,
    redact_view_state,
)

logger = logging.getLogger(__name__)


class TurnTrace:
    """One Langfuse trace per chat turn (v3 API).

    Usage:
        async with TurnTrace(client=..., user_id=..., ...) as trace:
            trace.add_generation(...)
            trace.add_tool_span(...)
            trace.set_output(final_text)
    """

    def __init__(
        self,
        *,
        client: Any | None,
        user_id: str | None,
        thread_id: str,
        dataset_slug: str,
        is_public: bool,
        model: str,
        environment: str,
        user_input: str,
        view_state: dict[str, Any] | None,
        request_id: str | None = None,
        redact_content: bool | None = None,
    ) -> None:
        self._client = client
        self._user_id = user_id or "anonymous"
        self._thread_id = thread_id
        self._dataset_slug = dataset_slug
        self._is_public = is_public
        # None means "redact unless public" — the safe default for a caller
        # that doesn't apply the LANGFUSE_REDACT_PRIVATE toggle itself.
        if redact_content is None:
            redact_content = not is_public
        # Passed as the redaction functions' `public=` flag: True ships content.
        self._send_content = not redact_content
        self._model = model
        self._environment = environment
        self._user_input = user_input
        self._view_state = view_state
        self._request_id = request_id
        # v3 internals
        self._root_cm: Any | None = None
        self._root_obs: Any | None = None
        # Captured inside __aenter__ once the root span is active. Used by
        # callers (route layer) to persist a message → trace association so
        # later feedback can be forwarded to Langfuse Scores.
        self.trace_id: str | None = None
        # Per-turn counter so a turn with multiple LLM rounds shows
        # llm-call-1, llm-call-2, ... in the Langfuse trace tree
        # instead of three identical 'llm-call' rows.
        self._gen_count: int = 0

    async def __aenter__(self) -> "TurnTrace":
        if self._client is None:
            return self
        try:
            visibility = "public" if self._is_public else "private"
            # Note: no explicit env: tag — the Langfuse SDK handles environment
            # natively (LANGFUSE_TRACING_ENVIRONMENT / ENVIRONMENT) and exposes
            # it as a first-class filter in the UI rather than a tag.
            tags = [
                f"dataset:{self._dataset_slug}",
                f"model:{self._model}",
                f"visibility:{visibility}",
            ]
            # Root observation as current — children created via
            # start_observation while we're in the with block will
            # auto-attach as descendants.
            self._root_cm = self._client.start_as_current_observation(
                name="chat-turn",
                as_type="span",
                input=redact_user_input(self._user_input, public=self._send_content),
                metadata={
                    "view_state": redact_view_state(self._view_state, public=self._send_content),
                    "dataset_slug": self._dataset_slug,
                    **({"request_id": self._request_id} if self._request_id else {}),
                },
            )
            self._root_obs = self._root_cm.__enter__()
            # Capture trace id from the now-active span context. None if the
            # SDK can't resolve one (e.g. fake clients without OTel context).
            try:
                self.trace_id = self._client.get_current_trace_id()
            except Exception:
                self.trace_id = None
            # Set trace-level fields (user/session/tags) once the root span
            # is active — these belong on the implicit trace, not the span.
            self._client.update_current_trace(
                user_id=self._user_id,
                session_id=self._thread_id,
                tags=tags,
                input=redact_user_input(self._user_input, public=self._send_content),
            )
        except Exception:
            logger.exception("TurnTrace: failed to open trace")
            self._root_cm = None
            self._root_obs = None
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        # Always release the root context, then propagate the caller's exc.
        if self._root_cm is not None:
            try:
                self._root_cm.__exit__(exc_type, exc, tb)
            except Exception:
                logger.exception("TurnTrace: failed to close trace")
        # Returning None (= falsy) — don't suppress caller exceptions.
        return None

    def add_generation(
        self,
        *,
        input_messages: list[dict[str, Any]],
        output_text: str,
        usage: dict[str, int],
    ) -> None:
        if self._root_obs is None:
            return
        try:
            self._gen_count += 1
            gen_input: Any = (
                input_messages
                if self._send_content
                else redact_user_input("", public=False)
            )
            gen = self._client.start_observation(
                name=f"llm-call-{self._gen_count}",
                as_type="generation",
                input=gen_input,
                model=self._model,
            )
            gen.update(
                output=redact_assistant_output(output_text, public=self._send_content),
                usage_details=dict(usage) if isinstance(usage, dict) else None,
            )
            gen.end()
        except Exception:
            logger.exception("TurnTrace: failed to add generation")

    def add_tool_span(
        self,
        *,
        name: str,
        args: dict[str, Any],
        result: Any,
        duration_ms: int,
        status: str,
    ) -> None:
        if self._root_obs is None:
            return
        try:
            level = "ERROR" if status == "error" else "DEFAULT"
            status_message: str | None = None
            if status == "error" and isinstance(result, dict) and "error" in result:
                status_message = str(result["error"])
            sp = self._client.start_observation(
                name=f"tool:{name}",
                as_type="span",
                input=redact_tool_args(name, args, public=self._send_content),
            )
            sp.update(
                output=redact_tool_result(result, public=self._send_content),
                metadata={"duration_ms": duration_ms, "status": status},
                level=level,
                status_message=status_message,
            )
            sp.end()
        except Exception:
            logger.exception("TurnTrace: failed to add tool span")

    def set_output(self, text: str) -> None:
        if self._root_obs is None:
            return
        try:
            redacted = redact_assistant_output(text, public=self._send_content)
            # Root span's output (visible on the span row).
            self._root_obs.update(output=redacted)
            # And the trace-level output (visible on the trace card in the UI).
            self._client.update_current_trace(output=redacted)
        except Exception:
            logger.exception("TurnTrace: failed to set output")
