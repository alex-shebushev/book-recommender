"""NYT Books API source — the scheduled feed.

Pulls the current bestseller list (`/lists/current/{list}.json`) and emits one
`RawItem` per book whose list `published_date` falls in the sync window. Each
NYT entry already carries title, author and both ISBNs, plus a short editorial
blurb (the review text) — so these items arrive with structured hints and only
the blurb needs cleaning downstream.

The API key is required and passed as the `api-key` query parameter (NYT's only
auth mechanism). Everything is injectable (`fetcher`) so this runs offline in
tests. See DESIGN_update.md §1.
"""
from __future__ import annotations

import http.client
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

from ..config import IngestConfig
from ..models import RawItem

logger = logging.getLogger(__name__)

NYT_BASE = "https://api.nytimes.com/svc/books/v3"
USER_AGENT = "BookRecommender/0.1 (AI course project)"
DEFAULT_TIMEOUT = 15.0

# A fetcher takes a URL and returns parsed JSON (or raises). Injectable for tests.
Fetcher = Callable[[str], Any]


class NYTSourceError(RuntimeError):
    """Raised when the NYT list could not be fetched."""


def fetch(
    config: IngestConfig,
    window_start: datetime,
    now: datetime,
    *,
    fetcher: Fetcher | None = None,
) -> list[RawItem]:
    """Return RawItems for the current NYT list if it was published in the window.

    Args:
        config: ingestion config (needs `nyt_api_key` and `nyt_list`).
        window_start: lower bound (inclusive) on the list's `published_date`.
        now: upper bound; a future-dated list beyond `now` is ignored.
        fetcher: injectable JSON fetcher; defaults to a urllib fetcher.
    """
    if not config.nyt_api_key:
        logger.info("nyt: NYT_BOOKS_API_KEY not set — skipping the NYT source.")
        return []

    fetch_json = fetcher or _make_urllib_fetcher(config.nyt_api_key)
    url = f"{NYT_BASE}/lists/current/{urllib.parse.quote(config.nyt_list)}.json"
    data = fetch_json(url)

    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, dict):
        return []

    published = _parse_date(results.get("published_date"))
    if published is not None and not (window_start <= published <= now):
        logger.info(
            "nyt: current list published %s is outside the window — nothing new.",
            results.get("published_date"),
        )
        return []

    items: list[RawItem] = []
    for book in results.get("books") or []:
        if not isinstance(book, dict):
            continue
        title = _clean(book.get("title"))
        if not title:
            continue
        author = _clean(book.get("author"))
        isbn13 = _clean(book.get("primary_isbn13"))
        isbn10 = _clean(book.get("primary_isbn10"))
        blurb = _clean(book.get("description")) or ""
        items.append(
            RawItem(
                source="nyt",
                text=blurb,
                origin=f"nyt:{config.nyt_list}:{results.get('published_date')}:{isbn13 or isbn10 or title}",
                title_hint=title,
                author_hints=[author] if author else [],
                isbn13_hint=isbn13,
                isbn10_hint=isbn10,
                published=published,
            )
        )
    return items


# -- HTTP --------------------------------------------------------------------

def _make_urllib_fetcher(api_key: str) -> Fetcher:
    def fetch_json(url: str) -> Any:
        sep = "&" if "?" in url else "?"
        full = f"{url}{sep}api-key={urllib.parse.quote(api_key)}"
        request = urllib.request.Request(full, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=DEFAULT_TIMEOUT) as response:
                raw = response.read()
        except urllib.error.HTTPError as e:
            raise NYTSourceError(f"HTTP {e.code} from NYT Books API") from e
        except (OSError, http.client.HTTPException) as e:
            raise NYTSourceError(f"Network error calling NYT Books API: {e}") from e
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise NYTSourceError("Invalid JSON from NYT Books API") from e

    return fetch_json


# -- helpers -----------------------------------------------------------------

def _parse_date(value: Any) -> datetime | None:
    """NYT `published_date` is 'YYYY-MM-DD'. Returned tz-aware (UTC midnight)."""
    text = _clean(value)
    if not text:
        return None
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
