"""kb_render — render a CanonicalRecord into a KB document and write it to S3.

Produces the SAME shape `db/build_catalog_from_kb.py` reads back, so `find_similar`
keeps resolving hits to the catalog:

  * `book-data/<isbn10>.txt`           — a header whose `Genres: … .` line the
                                          catalog builder strips, then the blurb.
  * `book-data/<isbn10>.txt.metadata.json` — `{"metadataAttributes": {isbn, isbn13,
                                          title, author, year, language, genres,
                                          page_count}}` (flat keys, as the builder
                                          reads them).

NOTE: Bedrock's own metadata sidecars can use a typed `{"value":{"type":…}}` form.
This matches the flat shape the existing builder uses; confirm against a real
sidecar in the bucket before trusting ingestion metadata (see worker/README.md).
"""
from __future__ import annotations

import json
import logging
from typing import Any

import boto3

from .config import IngestConfig
from .models import CanonicalRecord

logger = logging.getLogger(__name__)


def render_txt(record: CanonicalRecord) -> str:
    """The KB document body: title/author header, a Genres line, then the blurb."""
    genres = ", ".join(record.genres) if record.genres else "General"
    author = ", ".join(record.authors) if record.authors else "Unknown"
    lines = [
        record.title,
        f"by {author}",
        "",
        f"Genres: {genres}.",
        record.description or "",
    ]
    return "\n".join(lines).strip() + "\n"


def render_sidecar(record: CanonicalRecord) -> dict:
    """The `.metadata.json` contents (flat keys inside `metadataAttributes`)."""
    return {
        "metadataAttributes": {
            "isbn": record.isbn10,
            "isbn13": record.isbn13,
            "title": record.title,
            "author": ", ".join(record.authors) if record.authors else None,
            "year": record.published_year,
            "language": record.language,
            "genres": record.genres,
            "page_count": record.pages,
        }
    }


def write(config: IngestConfig, record: CanonicalRecord, *, s3_client: Any | None = None) -> str:
    """Write the `.txt` + `.metadata.json` for `record` to S3. Returns the txt key.

    Requires `record.isbn10` (the KB key). Raises ValueError if it's missing or
    the bucket isn't configured.
    """
    if not config.s3_bucket:
        raise ValueError("KB_S3_BUCKET is not configured.")
    if not record.isbn10:
        raise ValueError("record has no isbn10 — cannot render a KB document.")

    key = f"{config.kb_prefix}{record.isbn10}.txt"
    s3 = s3_client or boto3.client("s3", region_name=config.region)
    s3.put_object(
        Bucket=config.s3_bucket, Key=key,
        Body=render_txt(record).encode("utf-8"), ContentType="text/plain; charset=utf-8",
    )
    s3.put_object(
        Bucket=config.s3_bucket, Key=f"{key}.metadata.json",
        Body=json.dumps(render_sidecar(record), ensure_ascii=False).encode("utf-8"),
        ContentType="application/json",
    )
    logger.info("kb_render: wrote s3://%s/%s (+ sidecar)", config.s3_bucket, key)
    return key
