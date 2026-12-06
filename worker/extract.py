"""extract — turn a RawItem into a validated CanonicalRecord (AI-workflow pillar).

A short LangGraph, mirroring tools/parse_bookshelf: `extract` (Claude reads the
messy blurb/document text into structured JSON) -> `validate` (merge the source's
structured hints with the model output and validate as a pydantic
CanonicalRecord). For NYT items the title/author/ISBNs come from the hints and
the model mainly cleans the description and infers genres; for uploads the model
does the full extraction.

The LLM step is injectable (`extractor`) so tests run with no Anthropic/AWS. The
graph is invoked with a LangSmith run config so it traces when tracing is on.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable, TypedDict

import anthropic

from . import _app_path  # noqa: F401
from config import AgentConfig          # app/config.py
from observability import call_model, graph_run_config  # app/observability.py

from .models import CanonicalRecord, RawItem

logger = logging.getLogger(__name__)

# RawItem -> model output dict (title/authors/description/genres/language/year/pages).
Extractor = Callable[[RawItem], dict]

EXTRACT_SYSTEM = (
    "You extract structured book metadata from a short piece of text (a "
    "publisher blurb, a review, or an uploaded description). Return ONLY JSON:\n"
    '{"title":"...","authors":["..."],"description":"...","genres":["..."],'
    '"language":"en","published_year":2020,"pages":320}\n'
    "- description: a clean 1-3 sentence summary of the book, no marketing labels "
    "(\"From the Publisher\" etc.) and no author bio.\n"
    "- genres: a few broad genres (e.g. Fiction, Mystery, Science Fiction).\n"
    "- Use null for anything you cannot determine. Do not invent an ISBN."
)


def extract(
    item: RawItem,
    *,
    extractor: Extractor | None = None,
    config: AgentConfig | None = None,
) -> CanonicalRecord | None:
    """Return a validated CanonicalRecord for `item`, or None if it can't be built."""
    graph = _build_graph(extractor or _default_extractor(config or AgentConfig.from_env()))
    out = graph.invoke(
        {"item": item},
        config=graph_run_config("ingest_extract", source=item.source, origin=item.origin),
    )
    return out.get("record")


# -- graph -------------------------------------------------------------------

class _State(TypedDict, total=False):
    item: RawItem
    extracted: dict
    record: CanonicalRecord | None


def _build_graph(extractor: Extractor):
    from langgraph.graph import END, START, StateGraph

    def extract_node(state: dict) -> dict:
        item: RawItem = state["item"]
        try:
            data = extractor(item) if item.text.strip() else {}
        except anthropic.APIError as e:
            logger.warning("ingest_extract: model failed for %s: %s", item.origin, e)
            data = {}
        return {"extracted": data if isinstance(data, dict) else {}}

    def validate_node(state: dict) -> dict:
        item: RawItem = state["item"]
        data = state.get("extracted") or {}
        # Hints (from the source) win for identity fields; the model fills the rest.
        title = _clean(item.title_hint) or _clean(data.get("title"))
        authors = item.author_hints or _str_list(data.get("authors"))
        merged = {
            "title": title,
            "authors": authors,
            "description": _clean(data.get("description")) or (item.text.strip() or None),
            "isbn13": _clean(item.isbn13_hint),
            "isbn10": _clean(item.isbn10_hint),
            "genres": _str_list(data.get("genres")),
            "published_year": _as_int(data.get("published_year")),
            "language": _clean(data.get("language")),
            "pages": _as_int(data.get("pages")),
            "source": item.source,
        }
        try:
            record = CanonicalRecord(**merged)
        except Exception as e:  # pydantic ValidationError (missing/empty title, etc.)
            logger.info("ingest_extract: invalid record for %s: %s", item.origin, e)
            return {"record": None}
        return {"record": record}

    g = StateGraph(_State)
    g.add_node("extract", extract_node)
    g.add_node("validate", validate_node)
    g.add_edge(START, "extract")
    g.add_edge("extract", "validate")
    g.add_edge("validate", END)
    return g.compile()


# -- default LLM extractor ---------------------------------------------------

def _default_extractor(cfg: AgentConfig) -> Extractor:
    client: anthropic.Anthropic | None = None

    def call(item: RawItem) -> dict:
        nonlocal client
        client = client or anthropic.Anthropic()
        hint = ""
        if item.title_hint:
            hint = f"Known title: {item.title_hint}\nKnown author(s): {', '.join(item.author_hints) or '?'}\n\n"
        resp = call_model(
            client,
            "ingest_extract",
            model=cfg.model,
            max_tokens=1024,
            system=EXTRACT_SYSTEM,
            messages=[{"role": "user", "content": f"{hint}{item.text}"}],
        )
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        return _loads(text)

    return call


# -- helpers -----------------------------------------------------------------

def _loads(text: str) -> dict:
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("```", 2)[1]
        if t.lstrip().lower().startswith("json"):
            t = t.lstrip()[4:]
    t = t.strip()
    try:
        data = json.loads(t)
    except json.JSONDecodeError:
        start, end = t.find("{"), t.rfind("}")
        if start == -1 or end <= start:
            return {}
        try:
            data = json.loads(t[start : end + 1])
        except json.JSONDecodeError:
            return {}
    return data if isinstance(data, dict) else {}


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [c for v in value if (c := _clean(v))]


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
