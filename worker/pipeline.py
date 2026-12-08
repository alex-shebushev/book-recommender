"""pipeline — one sync run, orchestrating the 7 steps inside the single-job lock.

    acquire lock -> read watermark -> collect (NYT + S3) -> per item: extract ->
    validate -> enrich/resolve ISBN -> write/upsert (Postgres + KB doc) ->
    one Bedrock ingestion job (wait for COMPLETE) -> advance watermark -> release.

Each step can skip the current book (logged with a reason; no quarantine store).
A book already in the catalog is updated in place (upsert by ISBN-10), not
skipped, so re-ingesting a changed document refreshes the row and re-embeds the
KB doc. The watermark advances only after a fully successful run, so a failure
re-scans next time; upsert-by-ISBN makes the overlap harmless. See DESIGN.md ingestion §2.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from . import _app_path  # noqa: F401
from observability import log_event, new_trace_id  # app/observability.py

from . import bedrock, enrich, jobs, kb_render, settings, store
from .config import IngestConfig
from .extract import extract
from .models import RawItem, RunCounts, SkipReason
from .sources import nyt, s3_source

logger = logging.getLogger(__name__)

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
JOB_NAME = "ingest"


def run_sync(config: IngestConfig | None = None, *, now: datetime | None = None) -> RunCounts:
    """Run one sync. Returns the audit counts (also logged)."""
    config = config or IngestConfig.from_env()
    now = now or datetime.now(timezone.utc)
    new_trace_id()
    counts = RunCounts()

    job_id = jobs.acquire(JOB_NAME, reclaim_min=config.reclaim_min)
    if job_id is None:
        log_event("ingest_run_skipped", reason="lock_held")
        return counts

    status = "Failed"
    try:
        window_start = _window_start(now, config.overlap_seconds)
        log_event("ingest_run_start", window_start=window_start.isoformat(), now=now.isoformat())

        items = _collect(config, window_start, now)
        counts.collected = len(items)

        wrote_any = False
        for item in items[: config.batch_size]:
            if _process_one(item, config, counts):
                wrote_any = True

        if wrote_any:
            if not jobs.owns(job_id):
                raise RuntimeError("Lost the job lock before ingestion — aborting.")
            bedrock.start_and_wait(config)

        settings.advance_last_sync(now)   # success: move the watermark
        status = "Completed"
        return counts
    except Exception as exc:
        log_event("ingest_run_error", error=type(exc).__name__, detail=str(exc))
        logger.exception("ingest: run failed")
        return counts
    finally:
        jobs.release(job_id, status)
        log_event("ingest_run_done", status=status, **counts.as_dict())


def _collect(config: IngestConfig, window_start: datetime, now: datetime) -> list[RawItem]:
    """Pull raw items from both sources; one source failing never sinks the run."""
    items: list[RawItem] = []
    for name, pull in (
        ("nyt", lambda: nyt.fetch(config, window_start, now)),
        ("upload", lambda: s3_source.list_new(config, window_start)),
    ):
        try:
            got = pull()
            items.extend(got)
            log_event("ingest_source", source=name, items=len(got))
        except Exception as exc:
            log_event("ingest_source_error", source=name, error=type(exc).__name__, detail=str(exc))
            logger.warning("ingest: source %s failed: %s", name, exc)
    return items


def _process_one(item: RawItem, config: IngestConfig, counts: RunCounts) -> bool:
    """Run one item through extract -> enrich -> write/upsert. Returns True if a
    book was written or updated. Skips (with a logged reason) on the extract/ISBN
    gates; never raises.

    A book whose ISBN-10 is already in the catalog is UPDATED, not skipped: the KB
    document is rewritten in S3 and the row refreshed, so replacing a document
    changes the catalog and (after this run's ingestion job) the embeddings. The
    watermark + single ingestion job keep repeated identical ingestion harmless.
    """
    try:
        record = extract(item)
        if record is None:
            return _skip(counts, SkipReason.INVALID, item)

        resolved = enrich.enrich(record)
        if resolved is None or not resolved.isbn10:
            return _skip(counts, SkipReason.NO_ISBN, item)

        kb_render.write(config, resolved)          # write or overwrite the KB doc in S3
        inserted = store.upsert(resolved)          # insert a new row, or update the existing one
        if inserted:
            counts.written += 1
            log_event("ingest_written", origin=item.origin, isbn=resolved.isbn10, title=resolved.title)
        else:
            counts.updated += 1
            log_event("ingest_updated", origin=item.origin, isbn=resolved.isbn10, title=resolved.title)
        return True
    except Exception as exc:
        counts.skip(SkipReason.ERROR)
        log_event("ingest_item_error", origin=item.origin, error=type(exc).__name__, detail=str(exc))
        logger.warning("ingest: item %s errored: %s", item.origin, exc)
        return False


def _skip(counts: RunCounts, reason: SkipReason, item: RawItem, **extra) -> bool:
    counts.skip(reason)
    log_event("ingest_skipped", reason=reason.value, origin=item.origin, **extra)
    return False


def _window_start(now: datetime, overlap_seconds: int) -> datetime:
    last = settings.get_last_sync() or _EPOCH
    return max(_EPOCH, last - timedelta(seconds=overlap_seconds))
