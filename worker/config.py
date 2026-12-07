"""Configuration for the ingestion worker.

Values come from environment variables (the app's `.env` is already loaded when
any app module is imported — see app/config.py — so the same file supplies the
NYT key, AWS creds and KB id). Defaults make a daily sync with a one-day
look-back overlap, a 1h hard cap and a 70-minute reclaim threshold (DESIGN.md ingestion
§5–6).
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from . import _app_path  # noqa: F401  (adds app/ to sys.path; also loads app .env)
from config import KBConfig  # app/config.py


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class IngestConfig:
    """Runtime settings for a sync run."""

    # Sources
    nyt_api_key: str | None = None
    nyt_list: str = "hardcover-fiction"      # NYT list name (/lists/{date}/{list}.json)
    s3_bucket: str | None = None             # KB bucket (docs + uploads live here)
    kb_prefix: str = "book-data/"            # rendered KB docs: book-data/<isbn10>.txt
    upload_prefix: str = "book-data-source/" # incoming PDFs/docs the worker consumes

    # Bedrock KB / ingestion
    knowledge_base_id: str | None = None
    data_source_id: str | None = None        # None -> discover via list_data_sources
    region: str | None = None

    # Scheduling / watermark
    cadence_seconds: int = 86_400            # daily
    overlap_seconds: int = 86_400            # look-back epsilon on both sources
    batch_size: int = 50                     # max items processed per run

    # Single-job lock / ingestion wait
    lock_timeout_min: int = 60               # hard cap on a run (§5)
    reclaim_min: int = 70                    # stale-InProgress reclaim threshold (> cap)
    ingestion_poll_seconds: int = 15         # GetIngestionJob poll interval

    @classmethod
    def from_env(cls) -> "IngestConfig":
        kb = KBConfig.from_env()
        return cls(
            nyt_api_key=os.getenv("NYT_BOOKS_API_KEY") or None,
            nyt_list=os.getenv("NYT_LIST", "hardcover-fiction"),
            s3_bucket=os.getenv("KB_S3_BUCKET") or None,
            kb_prefix=os.getenv("KB_PREFIX", "book-data/"),
            upload_prefix=os.getenv("UPLOAD_PREFIX", "book-data-source/"),
            knowledge_base_id=kb.knowledge_base_id,
            data_source_id=os.getenv("BEDROCK_DATA_SOURCE_ID") or None,
            region=kb.region,
            cadence_seconds=_int("INGEST_CADENCE_SECONDS", 86_400),
            overlap_seconds=_int("INGEST_OVERLAP_SECONDS", 86_400),
            batch_size=_int("INGEST_BATCH_SIZE", 50),
            lock_timeout_min=_int("INGEST_LOCK_TIMEOUT_MIN", 60),
            reclaim_min=_int("INGEST_RECLAIM_MIN", 70),
            ingestion_poll_seconds=_int("INGEST_INGESTION_POLL_SECONDS", 15),
        )
