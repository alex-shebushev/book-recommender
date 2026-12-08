"""store — insert or update books in the Postgres catalog (upsert by ISBN-10).

Reuses the app's connection pool (`app/db.py`). The catalog keys on ISBN-10
(`books.isbn`). An ISBN that is already present is **updated in place**, not
skipped: a re-ingested document refreshes the catalog row, while the caller
rewrites the KB document in S3 and the run's single Bedrock ingestion job
re-embeds it. Repeated ingestion of identical content is harmless — the row is
overwritten with the same values and Bedrock skips the unchanged S3 object.
See DESIGN.md ingestion §6.
"""
from __future__ import annotations

import logging

from . import _app_path  # noqa: F401
from db import pool  # app/db.py — the shared psycopg pool

from .models import CanonicalRecord

logger = logging.getLogger(__name__)

# Upsert on the ISBN-10 key. `(xmax = 0)` is true only for a freshly INSERTed
# row (an UPDATEd row carries a non-zero xmax), so it tells insert from update.
_UPSERT = """
INSERT INTO books
    (isbn, isbn13, title, authors, description, pages, published_year,
     language, genres, cover_url, source)
VALUES
    (%(isbn)s, %(isbn13)s, %(title)s, %(authors)s, %(description)s, %(pages)s,
     %(published_year)s, %(language)s, %(genres)s, %(cover_url)s, %(source)s)
ON CONFLICT (isbn) DO UPDATE SET
    isbn13         = EXCLUDED.isbn13,
    title          = EXCLUDED.title,
    authors        = EXCLUDED.authors,
    description    = EXCLUDED.description,
    pages          = EXCLUDED.pages,
    published_year = EXCLUDED.published_year,
    language       = EXCLUDED.language,
    genres         = EXCLUDED.genres,
    cover_url      = EXCLUDED.cover_url,
    source         = EXCLUDED.source,
    updated_at     = now()
RETURNING (xmax = 0) AS inserted
"""


def upsert(record: CanonicalRecord) -> bool:
    """Insert `record`, or update the existing row with the same ISBN-10.

    Returns True when a new row was inserted, False when an existing row was
    updated. Requires `isbn10`.
    """
    if not record.isbn10:
        raise ValueError("record has no isbn10 — cannot upsert.")
    params = {
        "isbn": record.isbn10,
        "isbn13": record.isbn13,
        "title": record.title,
        "authors": record.authors or [],
        "description": record.description,
        "pages": record.pages,
        "published_year": record.published_year,
        "language": record.language,
        "genres": record.genres or [],
        "cover_url": f"https://covers.openlibrary.org/b/isbn/{record.isbn10}-L.jpg",
        "source": record.source,
    }
    with pool.connection() as conn:
        row = conn.execute(_UPSERT, params).fetchone()
    inserted = bool(row["inserted"]) if row else False
    logger.info(
        "store: %s %s (%s)", "inserted" if inserted else "updated", record.title, record.isbn10
    )
    return inserted
