"""Observability (requirement #4): trace context, model-call logging, CloudWatch.

Three jobs:

1. **Trace context.** A `trace_id` (UUID) per request, generated at the API edge
   (honouring an incoming `X-Request-Id`) and held in a context variable so every
   log line downstream can carry it — plus the `user_id` when one is known.

2. **Model-call logging.** `call_model(client, request_type, **create_kwargs)`
   wraps `client.messages.create`, times it, and logs the **request type, model,
   token counts, latency and stop reason** — and the `trace_id`/`user_id` from the
   context. It deliberately **never logs the prompt** (system/messages): only the
   call's shape and cost are recorded.

3. **Shipping.** Logs are structured JSON on a dedicated logger. They go to stdout
   (which the CloudWatch agent / awslogs driver ships on EC2/ECS) and, when
   `OBS_CLOUDWATCH_LOG_GROUP` is set and `watchtower` is installed, straight to
   CloudWatch Logs as well.

Also holds the LangSmith run-config helper for the LangGraph tools.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
import time
import uuid
from typing import Any

# -- trace / user context ----------------------------------------------------

_trace_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("trace_id", default=None)
_user_id: contextvars.ContextVar[Any | None] = contextvars.ContextVar("user_id", default=None)


def new_trace_id() -> str:
    """Generate a fresh UUID4 trace id and store it in the context."""
    tid = str(uuid.uuid4())
    _trace_id.set(tid)
    return tid


def set_trace_id(trace_id: str) -> None:
    _trace_id.set(trace_id)


def get_trace_id() -> str | None:
    return _trace_id.get()


def set_user_id(user_id: Any) -> None:
    _user_id.set(user_id)


def get_user_id() -> Any | None:
    return _user_id.get()


def clear_context() -> None:
    """Reset the trace/user context (e.g. between background jobs, or in tests)."""
    _trace_id.set(None)
    _user_id.set(None)


def bind_request(trace_id: str | None = None, user_id: Any | None = None) -> str:
    """Bind the current request's trace id (new UUID if none) and optional user id
    into the context. Returns the trace id. Call once at the request edge."""
    tid = trace_id or str(uuid.uuid4())
    _trace_id.set(tid)
    if user_id is not None:
        _user_id.set(user_id)
    return tid


# -- structured logging (stdout JSON + optional CloudWatch) -------------------

_logger = logging.getLogger("bookrec.obs")
_configured = False


def _configure() -> None:
    global _configured
    if _configured:
        return
    _logger.setLevel(logging.INFO)
    _logger.propagate = False  # own handlers only; don't double-log via root

    stdout = logging.StreamHandler(sys.stdout)
    stdout.setFormatter(logging.Formatter("%(message)s"))  # message is already JSON
    _logger.addHandler(stdout)

    group = os.getenv("OBS_CLOUDWATCH_LOG_GROUP")
    if group:
        try:
            import watchtower  # optional dependency

            cw = watchtower.CloudWatchLogHandler(
                log_group_name=group,
                stream_name=os.getenv("OBS_CLOUDWATCH_STREAM", "app"),
            )
            cw.setFormatter(logging.Formatter("%(message)s"))
            _logger.addHandler(cw)
        except Exception as exc:  # pragma: no cover - env/credentials dependent
            _logger.warning(
                json.dumps({"event": "cloudwatch_handler_failed", "error": str(exc)})
            )
    _configured = True


def log_event(event: str, **fields: Any) -> None:
    """Emit one structured JSON log line with the current trace/user context.

    None-valued fields are dropped. Never pass prompt text or other sensitive
    content here — logs may ship to CloudWatch.
    """
    _configure()
    record: dict[str, Any] = {
        "ts": time.time(),
        "event": event,
        "trace_id": get_trace_id(),
        "user_id": get_user_id(),
    }
    record.update({k: v for k, v in fields.items() if v is not None})
    _logger.info(json.dumps(record, ensure_ascii=False, default=str))


def call_model(client: Any, request_type: str, **create_kwargs: Any):
    """Call `client.messages.create(**create_kwargs)`, logging the call.

    Logs the request **type**, model, token usage, latency and stop reason — and
    the trace/user context — but never the prompt (`system`/`messages` are passed
    through to the API and never logged). Re-raises on error after logging it.
    """
    start = time.perf_counter()
    try:
        response = client.messages.create(**create_kwargs)
    except Exception as exc:
        log_event(
            "model_call",
            request_type=request_type,
            model=create_kwargs.get("model"),
            latency_ms=round((time.perf_counter() - start) * 1000, 1),
            error=type(exc).__name__,
        )
        raise

    usage = getattr(response, "usage", None)
    log_event(
        "model_call",
        request_type=request_type,
        model=create_kwargs.get("model"),
        input_tokens=getattr(usage, "input_tokens", None),
        output_tokens=getattr(usage, "output_tokens", None),
        stop_reason=getattr(response, "stop_reason", None),
        latency_ms=round((time.perf_counter() - start) * 1000, 1),
    )
    return response


# -- LangSmith (LangGraph tools) ---------------------------------------------

def langsmith_enabled() -> bool:
    """True when LangSmith tracing is switched on via the environment."""
    return os.getenv("LANGSMITH_TRACING", "").strip().lower() in {"1", "true", "yes", "on"}


def graph_run_config(run_name: str, **metadata: Any) -> dict:
    """A LangChain run config that labels a LangGraph invocation.

    Use as ``graph.invoke(state, config=graph_run_config("parse_bookshelf", ...))``.
    The current `trace_id` is attached as metadata so the LangSmith run correlates
    with the app's logs. Harmless when tracing is disabled. Keep metadata
    non-sensitive — it is sent to LangSmith.
    """
    clean = {key: value for key, value in metadata.items() if value is not None}
    tid = get_trace_id()
    if tid:
        clean.setdefault("trace_id", tid)
    return {
        "run_name": run_name,
        "tags": ["book-recommender", run_name],
        "metadata": clean,
    }
