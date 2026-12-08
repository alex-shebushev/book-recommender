"""Data types that flow through the ingestion pipeline.

`RawItem` is what a source produces (messy text plus any structured hints). The
extract graph turns it into a validated `CanonicalRecord` — the single source of
truth that is rendered into both a Postgres row and a KB document. `SkipReason`
and `RunCounts` drive the per-run audit log (no quarantine store; DESIGN.md ingestion
§2/§7).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field, field_validator


class SkipReason(str, Enum):
    INVALID = "invalid"          # extraction produced nothing usable / failed validation
    NO_ISBN = "no_isbn"          # couldn't resolve an ISBN (and no ISBN-10 form exists)
    ERROR = "error"              # unexpected per-item error (logged, run continues)
    # NOTE: an existing ISBN is no longer skipped — it is upserted (see pipeline).


@dataclass
class RawItem:
    """One unit of work from a source, before extraction.

    `text` is the messy blurb/review/normalized-document text the LLM extracts
    from. The `*_hint` fields carry whatever the source already knows (NYT gives
    title/author/ISBNs directly; an upload usually gives only `text`). `origin`
    identifies where it came from (NYT list+date, or an S3 key) for logging.
    """

    source: str                              # "nyt" | "upload"
    text: str
    origin: str
    title_hint: str | None = None
    author_hints: list[str] = field(default_factory=list)
    isbn13_hint: str | None = None
    isbn10_hint: str | None = None
    published: datetime | None = None        # source timestamp (watermark input)


class CanonicalRecord(BaseModel):
    """The one validated record. Both the DB row and the KB document render from it."""

    title: str
    authors: list[str] = Field(default_factory=list)
    description: str | None = None
    isbn13: str | None = None
    isbn10: str | None = None                # the KB key / books.isbn; set during enrich
    genres: list[str] = Field(default_factory=list)
    published_year: int | None = None
    language: str | None = None
    pages: int | None = None
    source: str = "nyt"

    @field_validator("title")
    @classmethod
    def _title_nonempty(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("title is required")
        return v


@dataclass
class RunCounts:
    """Audit tally for one run; logged at the end (ingested / skipped-by-reason)."""

    collected: int = 0
    written: int = 0      # new rows inserted
    updated: int = 0      # existing ISBNs refreshed (re-ingested documents)
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: SkipReason) -> None:
        self.skipped[reason.value] = self.skipped.get(reason.value, 0) + 1

    def as_dict(self) -> dict:
        return {
            "collected": self.collected,
            "written": self.written,
            "updated": self.updated,
            "skipped": dict(self.skipped),
        }
