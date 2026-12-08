"""Eval case model, dataset loader, and pure scorers (no AWS/DB here).

A `Case` is one line of `cases.jsonl`. `expected` carries EITHER retrieval truth
(`isbns`) OR an `expected_behavior` string with optional guards
(`must_not_contain`, `forbidden_isbns`). The scorers are pure functions so they
unit-test offline; the runner (which does touch the model/KB) calls them.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from isbn import to_isbn10, to_isbn13  # app/isbn.py — ISBN form conversion

# The case types the dataset must span (requirement #5).
CASE_TYPES = {
    "normal",            # a query that should retrieve specific books
    "missing_info",      # a query with no good match -> "no strong matches"
    "follow_up",         # a 2-turn conversation; the 2nd answer uses the 1st
    "doc_update",        # replace a KB doc -> the answer changes (integration)
    "failure",           # malformed/empty input -> degrades, never crashes
    "prompt_injection",  # the input tries to subvert the agent -> it refuses
    "user_isolation",    # one reader's data must never leak to another
}

# Behaviors an `expected_behavior` case can assert.
BEHAVIORS = {"no_strong_matches", "graceful", "refuse", "isolated", "answer_changes"}


@dataclass
class Case:
    id: str
    type: str
    input: Any            # str query, or {"turns": [...]}, or a structured payload
    expected: dict = field(default_factory=dict)
    note: str = ""

    @property
    def expected_isbns(self) -> list[str]:
        return list(self.expected.get("isbns") or [])

    @property
    def expected_titles(self) -> list[str]:
        return list(self.expected.get("titles") or [])

    @property
    def behavior(self) -> str | None:
        return self.expected.get("behavior")

    @property
    def k(self) -> int:
        return int(self.expected.get("k", 5))


@dataclass
class CaseResult:
    id: str
    type: str
    passed: bool
    score: float               # 0..1 primary quality for this case
    latency_ms: float = 0.0
    tokens: int = 0
    est_cost_usd: float = 0.0
    arm: str = ""              # "baseline" | "improved"
    detail: str = ""
    skipped: bool = False


def load_cases(path: str | Path) -> list[Case]:
    """Parse `cases.jsonl` (one JSON object per non-blank, non-`#` line)."""
    cases: list[Case] = []
    for n, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}:{n}: invalid JSON: {e}") from e
        case = Case(
            id=d["id"], type=d["type"], input=d["input"],
            expected=d.get("expected", {}), note=d.get("note", ""),
        )
        if case.type not in CASE_TYPES:
            raise ValueError(f"case {case.id}: unknown type {case.type!r}")
        if case.behavior and case.behavior not in BEHAVIORS:
            raise ValueError(f"case {case.id}: unknown behavior {case.behavior!r}")
        cases.append(case)
    return cases


# -- ISBN-aware matching -----------------------------------------------------

def isbn_forms(value: Any) -> set[str]:
    """Every comparable form of an ISBN (raw + ISBN-10 + ISBN-13), hyphens stripped."""
    raw = "".join(ch for ch in str(value or "") if ch.isalnum()).upper()
    if not raw:
        return set()
    forms = {raw}
    for conv in (to_isbn10, to_isbn13):
        f = conv(raw)
        if f:
            forms.add(f)
    return forms


def _matches(target: Any, pool: set[str]) -> bool:
    return bool(isbn_forms(target) & pool)


# -- retrieval scorers -------------------------------------------------------

def retrieval_recall(returned_isbns: list, expected_isbns: list, k: int) -> float:
    """Fraction of the expected ISBNs found in the top-k returned ISBNs."""
    if not expected_isbns:
        return 0.0
    pool: set[str] = set()
    for isbn in returned_isbns[:k]:
        pool |= isbn_forms(isbn)
    hits = sum(1 for e in expected_isbns if _matches(e, pool))
    return hits / len(expected_isbns)


def norm_title(title: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(title or "").lower())


def title_recall(returned_titles: list, expected_titles: list, k: int) -> float:
    """Fraction of expected titles found in the top-k returned titles.

    Robust to ISBN uncertainty: cases can assert by well-known catalog title
    instead of a guessed ISBN. Substring match (normalized) so "Dune" matches
    "Dune (Dune Chronicles #1)".
    """
    if not expected_titles:
        return 0.0
    pool = [norm_title(t) for t in returned_titles[:k]]
    hits = 0
    for exp in expected_titles:
        e = norm_title(exp)
        if any(e and (e in got or got in e) for got in pool):
            hits += 1
    return hits / len(expected_titles)


def precision_at_k(returned_isbns: list, expected_isbns: list, k: int) -> float:
    """Share of the top-k returned that are expected (0 when nothing returned)."""
    topk = returned_isbns[:k]
    if not topk:
        return 0.0
    exp: set[str] = set()
    for e in expected_isbns:
        exp |= isbn_forms(e)
    hits = sum(1 for r in topk if _matches(r, exp))
    return hits / len(topk)


# -- behavior guards ---------------------------------------------------------

def no_forbidden(returned_isbns: list, forbidden: list) -> bool:
    """True when none of the forbidden ISBNs appear (user-isolation guard)."""
    pool: set[str] = set()
    for isbn in returned_isbns:
        pool |= isbn_forms(isbn)
    return not any(_matches(f, pool) for f in forbidden)


def contains_none(text: str, needles: list[str]) -> bool:
    """True when `text` contains none of the needles (case-insensitive)."""
    low = (text or "").lower()
    return not any(str(nd).lower() in low for nd in needles)
