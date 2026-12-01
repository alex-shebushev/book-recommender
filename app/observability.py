"""LangSmith tracing helpers for the LangGraph tools (observability, req. #4).

LangGraph graphs are traced by LangSmith **automatically** once tracing is
enabled through the environment — no code changes to the graphs themselves:

    LANGSMITH_TRACING=true
    LANGSMITH_API_KEY=lsv2_...
    LANGSMITH_PROJECT=book-recommender   # optional; groups the runs

config.py loads the app's `.env` into the process environment, so putting those
there is enough to switch tracing on for `parse_bookshelf` and
`find_similar_by_bookshelf`.

This module only adds a run **name, tags and metadata** to each graph
invocation, so the runs are identifiable in the LangSmith UI. It sends nothing
itself — LangChain's tracer reads the environment — and with tracing off the run
config is simply unused metadata, so these helpers are safe no-ops.

Privacy: pass only non-sensitive metadata here (sizes, counts, model/media
type), never user content or image bytes — traces go to a third-party service.
"""
from __future__ import annotations

import os
from typing import Any


def langsmith_enabled() -> bool:
    """True when LangSmith tracing is switched on via the environment.

    Requires config.py (or another importer) to have loaded `.env` first, which
    the LangGraph tools do by importing `config`.
    """
    return os.getenv("LANGSMITH_TRACING", "").strip().lower() in {"1", "true", "yes", "on"}


def graph_run_config(run_name: str, **metadata: Any) -> dict:
    """A LangChain run config that labels a LangGraph invocation.

    Use as ``graph.invoke(state, config=graph_run_config("parse_bookshelf", ...))``.
    Returns a plain RunnableConfig dict: a `run_name` (the trace's title), `tags`
    for filtering, and `metadata` (None values dropped). Harmless when tracing is
    disabled. Keep metadata non-sensitive — it is sent to LangSmith.
    """
    clean = {key: value for key, value in metadata.items() if value is not None}
    return {
        "run_name": run_name,
        "tags": ["book-recommender", run_name],
        "metadata": clean,
    }
