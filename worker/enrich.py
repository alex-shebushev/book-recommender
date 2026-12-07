"""enrich — resolve/confirm the ISBN and fill metadata gaps via Open Library.

Open Library is the canonicalizer (DESIGN.md ingestion §2 step 3):

  * If the record already has an ISBN (NYT entries do), confirm it and derive the
    ISBN-10 key the catalog/KB use.
  * If it has none (a plain upload), resolve by **exact title + author**: exactly
    one matching Open Library *work* -> adopt that work's canonical ISBN-13; zero
    or more than one -> give up (the caller skips the book).

A book with no ISBN-10 form (a 979-prefixed ISBN) can't key the current `books`
table, so it's treated as unresolved. Metadata gaps (pages, year, language,
genres, description) are filled from `get_book_details` — the app's existing
Open Library client. Both Open Library calls are injectable for offline tests.
"""
from __future__ import annotations

import http.client
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from . import _app_path  # noqa: F401
from isbn import to_isbn10, to_isbn13   # app/isbn.py
from models import Book                                 # app/models.py
from tools.get_book_details import get_book_details, GetBookDetailsError  # app tool

from .models import CanonicalRecord

logger = logging.getLogger(__name__)

# (title, authors) -> candidate works, each {"title","authors","isbns":[...]}.
Searcher = Callable[[str, list[str]], list[dict]]
# isbn -> Book (Open Library), or None. Defaults to the app's get_book_details.
DetailsFn = Callable[[str], Book | None]

OPENLIBRARY_BASE = "https://openlibrary.org"
USER_AGENT = "BookRecommender/0.1 (AI course project)"
DEFAULT_TIMEOUT = 10.0


def enrich(
    record: CanonicalRecord,
    *,
    details: DetailsFn | None = None,
    searcher: Searcher | None = None,
) -> CanonicalRecord | None:
    """Return `record` with a resolved ISBN-10 key and filled metadata, or None
    when no single ISBN could be resolved."""
    isbn13 = _resolve_isbn13(record, searcher)
    if not isbn13:
        return None
    isbn10 = to_isbn10(isbn13)
    if not isbn10:
        # 979-prefixed ISBNs have no ISBN-10; the catalog keys on ISBN-10 (§7 risk).
        logger.info("enrich: %r has no ISBN-10 form — cannot key the catalog.", isbn13)
        return None

    updates: dict[str, Any] = {"isbn13": isbn13, "isbn10": isbn10}
    book = _lookup(details, isbn13)
    if book is not None:
        updates.update(_fill_gaps(record, book))
    return record.model_copy(update=updates)


# -- ISBN resolution ---------------------------------------------------------

def _resolve_isbn13(record: CanonicalRecord, searcher: Searcher | None) -> str | None:
    existing = to_isbn13(record.isbn13) or to_isbn13(record.isbn10)
    if existing:
        return existing
    if not record.title:
        return None
    candidates = (searcher or _default_searcher())(record.title, record.authors)
    matches = _exact_matches(record, candidates)
    if len(matches) != 1:
        logger.info(
            "enrich: title+author resolved to %d works for %r — skipping.",
            len(matches), record.title,
        )
        return None
    return _pick_isbn13(matches[0].get("isbns") or [])


def _exact_matches(record: CanonicalRecord, candidates: list[dict]) -> list[dict]:
    """Candidates whose title matches exactly and (if the record names authors)
    share at least one author — all compared normalized."""
    want_title = _norm(record.title)
    want_authors = {_norm(a) for a in record.authors if a}
    out: list[dict] = []
    for cand in candidates or []:
        if _norm(cand.get("title")) != want_title:
            continue
        if want_authors:
            have = {_norm(a) for a in (cand.get("authors") or [])}
            if not (want_authors & have):
                continue
        out.append(cand)
    return out


def _pick_isbn13(isbns: list[str]) -> str | None:
    """Prefer an ISBN that has an ISBN-10 form (978…); fall back to any valid one."""
    best: str | None = None
    for raw in isbns:
        thirteen = to_isbn13(raw)
        if not thirteen:
            continue
        if to_isbn10(thirteen):
            return thirteen       # has an ISBN-10 key — ideal
        best = best or thirteen
    return best


# -- metadata fill -----------------------------------------------------------

def _lookup(details: DetailsFn | None, isbn13: str) -> Book | None:
    fn = details or get_book_details
    try:
        return fn(isbn13)
    except GetBookDetailsError as e:
        logger.info("enrich: Open Library lookup failed for %s: %s", isbn13, e)
        return None


def _fill_gaps(record: CanonicalRecord, book: Book) -> dict[str, Any]:
    """Only fill fields the record is missing; never overwrite what's already set."""
    updates: dict[str, Any] = {}
    if not record.authors and book.authors:
        updates["authors"] = list(book.authors)
    if not record.description and book.description:
        updates["description"] = book.description
    if record.pages is None and book.pages is not None:
        updates["pages"] = book.pages
    if record.published_year is None and book.publish_year is not None:
        updates["published_year"] = book.publish_year
    if not record.genres:
        genres = book.genres or book.subjects
        if genres:
            updates["genres"] = list(genres)[:8]
    return updates


# -- default Open Library search --------------------------------------------

def _default_searcher() -> Searcher:
    def search(title: str, authors: list[str]) -> list[dict]:
        params = {"title": title, "fields": "key,title,author_name,isbn", "limit": "5"}
        if authors:
            params["author"] = authors[0]
        url = f"{OPENLIBRARY_BASE}/search.json?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=DEFAULT_TIMEOUT) as response:
                data = json.loads(response.read())
        except (urllib.error.HTTPError, OSError, http.client.HTTPException, json.JSONDecodeError) as e:
            logger.info("enrich: Open Library search failed for %r: %s", title, e)
            return []
        out: list[dict] = []
        for doc in (data.get("docs") or []) if isinstance(data, dict) else []:
            if not isinstance(doc, dict):
                continue
            out.append({
                "title": doc.get("title"),
                "authors": doc.get("author_name") or [],
                "isbns": doc.get("isbn") or [],
            })
        return out

    return search


def _norm(value: Any) -> str:
    """Comparable title/name: lowercase, drop (…)/[…] notes and any subtitle."""
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", str(value or "").casefold()).split(":")[0]
    return " ".join(re.findall(r"\w+", text))
