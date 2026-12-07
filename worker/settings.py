"""settings — the `settings` key/value table, incl. the single `last_sync`
watermark (DESIGN.md ingestion §6).

One shared `last_sync` (a worker-clock timestamp, UTC ISO-8601) drives both
sources; the pipeline reads it, both sources scan `[last_sync - overlap, now]`,
and it advances only after a fully successful run. It is clamped to `<= now` so a
future-dated source timestamp can never poison it.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from . import _app_path  # noqa: F401
from db import pool  # app/db.py

logger = logging.getLogger(__name__)

LAST_SYNC = "last_sync"


def get(name: str) -> str | None:
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE setting_name = %s", (name,)
        ).fetchone()
    return row["value"] if row else None


def set(name: str, value: str) -> None:  # noqa: A003 - small, explicit API
    with pool.connection() as conn:
        conn.execute(
            "INSERT INTO settings (setting_name, value, modified_date) "
            "VALUES (%s, %s, now()) "
            "ON CONFLICT (setting_name) DO UPDATE "
            "SET value = EXCLUDED.value, modified_date = now()",
            (name, value),
        )


def get_last_sync() -> datetime | None:
    """The stored watermark as a tz-aware UTC datetime, or None on first run."""
    raw = get(LAST_SYNC)
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        logger.warning("settings: last_sync value %r is not ISO-8601 — treating as unset.", raw)
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def advance_last_sync(now: datetime) -> None:
    """Advance the watermark to `now`, clamped to the present (never the future)."""
    clamped = min(now, datetime.now(timezone.utc))
    set(LAST_SYNC, clamped.isoformat())
    logger.info("settings: advanced last_sync to %s.", clamped.isoformat())
