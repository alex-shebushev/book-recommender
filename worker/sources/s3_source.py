"""S3 upload-folder source — the manual/doc feed.

Lists objects under `book-data-source/` and emits a `RawItem` for each one whose
`LastModified` is newer than the sync window start. PDFs and Word docs are
normalized to plain text (pypdf / python-docx) so the same extract graph can
process them as it does an NYT blurb; a `.txt`/`.md` upload is read directly.

The upload endpoint only drops files here; the worker consumes them on its
schedule. Processed files are left in place — the `LastModified` watermark
prevents reprocessing (DESIGN.md ingestion §2/§3/§6). The S3 client is injectable so
this runs offline in tests.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import boto3

from ..config import IngestConfig
from ..models import RawItem

logger = logging.getLogger(__name__)

# Extensions we can normalize to text.
_TEXT_EXT = (".txt", ".md")
_PDF_EXT = ".pdf"
_DOCX_EXT = ".docx"


def list_new(
    config: IngestConfig,
    window_start: datetime,
    *,
    s3_client: Any | None = None,
) -> list[RawItem]:
    """Return RawItems for upload objects modified at/after `window_start`."""
    if not config.s3_bucket:
        logger.info("s3_source: KB_S3_BUCKET not set — skipping the upload source.")
        return []

    s3 = s3_client or boto3.client("s3", region_name=config.region)
    items: list[RawItem] = []
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=config.s3_bucket, Prefix=config.upload_prefix):
        for obj in page.get("Contents") or []:
            key = obj.get("Key") or ""
            if key.endswith("/"):
                continue  # folder placeholder
            modified = _as_utc(obj.get("LastModified"))
            if modified is not None and modified < window_start:
                continue
            text = _read_text(s3, config.s3_bucket, key)
            if not text:
                logger.info("s3_source: %s produced no readable text — skipping.", key)
                continue
            items.append(
                RawItem(source="upload", text=text, origin=key, published=modified)
            )
    return items


def _read_text(s3: Any, bucket: str, key: str) -> str | None:
    """Download `key` and normalize to text by extension. None on any failure."""
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:  # botocore errors are varied; treat all as unreadable
        logger.warning("s3_source: get_object failed for %s: %s", key, exc)
        return None

    lower = key.lower()
    try:
        if lower.endswith(_PDF_EXT):
            return _pdf_to_text(body)
        if lower.endswith(_DOCX_EXT):
            return _docx_to_text(body)
        if lower.endswith(_TEXT_EXT):
            return body.decode("utf-8", "replace").strip() or None
    except Exception as exc:  # pragma: no cover - parser/runtime dependent
        logger.warning("s3_source: could not parse %s: %s", key, exc)
        return None
    logger.info("s3_source: unsupported file type for %s — skipping.", key)
    return None


def _pdf_to_text(data: bytes) -> str | None:
    import io

    from pypdf import PdfReader  # lazy: only uploads need it

    reader = PdfReader(io.BytesIO(data))
    parts = [page.extract_text() or "" for page in reader.pages]
    text = "\n".join(parts).strip()
    return text or None


def _docx_to_text(data: bytes) -> str | None:
    import io

    from docx import Document  # lazy: python-docx

    doc = Document(io.BytesIO(data))
    text = "\n".join(p.text for p in doc.paragraphs).strip()
    return text or None


def _as_utc(value: Any) -> datetime | None:
    """S3 LastModified is a tz-aware datetime; normalize to UTC. None-safe."""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
