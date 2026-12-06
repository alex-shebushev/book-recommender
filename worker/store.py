"""store — dedup by ISBN and insert new books into the Postgres catalog.

Reuses the app's connection pool (`app/db.py`). The catalog keys on ISBN-10
(`books.isbn`), so dedup and insert use `record.isbn10`. v1 is skip-only: an
existing ISBN is never updated (the caller checks `exists` first); the insert
still uses `ON CONFLICT (isbn) DO NOTHING` as a concurrency safety net.
"""
from __future__ import annotations

import logging

from . import _app_path  # noqa: F401
from db import pool  # app/db.py — the shared psycopg pool

from .models import CanonicalRecord

logger = logging.getLogger(__name__)

_INSERT = """
INSERT INTO books
    (isbn, isbn13, title, authors, description, pages, published_year,
     language, genres, cover_url, source)
VALUES
    (%(isbn)s, %(isbn13)s, %(title)s, %(authors)s, %(description)s, %(pages)s,
     %(published_year)s, %(language)s, %(genres)s, %(cover_url)s, %(source)s)
ON CONFLICT (isbn) DO NOTHING
"""


def exists(isbn10: str) -> bool:
    """True if a book with this ISBN-10 is already in the catalog."""
    with pool.connection() as conn:
        row = conn.execute("SELECT 1 FROM books WHERE isbn = %s", (isbn10,)).fetchone()
    return row is not None


def insert(record: CanonicalRecord) -> bool:
    """Insert `record` as a new catalog row. Returns True if a row was written
    (False if a concurrent insert already created it). Requires `isbn10`."""
    if not record.isbn10:
        raise ValueError("record has no isbn10 — cannot insert.")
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
        cur = conn.execute(_INSERT, params)
        written = cur.rowcount > 0
    if written:
        logger.info("store: inserted %s (%s)", record.title, record.isbn10)
    return written
