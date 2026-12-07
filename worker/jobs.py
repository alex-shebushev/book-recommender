"""jobs — the single-run lock, backed by the `jobs` table (DESIGN.md ingestion §5).

At most one 'InProgress' row may exist (enforced by the partial unique index
`jobs_one_inprogress`, created in migration 0006). Acquire = reclaim stale rows,
then INSERT an 'InProgress' row; if another run holds the lock the INSERT fails
on the index and we return None. The index — not application logic — is the race
guard. History accumulates: every run leaves a Completed/Failed/TimedOut row.
"""
from __future__ import annotations

import logging

from psycopg import errors as pg_errors

from . import _app_path  # noqa: F401
from db import pool  # app/db.py

logger = logging.getLogger(__name__)


def reclaim(reclaim_min: int) -> int:
    """Mark stale 'InProgress' rows as 'TimedOut'. Returns how many were swept.

    The threshold is set above the 1h run cap (~70 min) so a job finishing at the
    limit is never stolen; no live job can exceed the cap (§5).
    """
    with pool.connection() as conn:
        cur = conn.execute(
            "UPDATE jobs SET status = 'TimedOut', end_time = now() "
            "WHERE status = 'InProgress' AND start_time < now() - make_interval(mins => %s)",
            (reclaim_min,),
        )
        swept = cur.rowcount
    if swept:
        logger.warning("jobs: reclaimed %d stale in-progress job(s).", swept)
    return swept


def acquire(name: str, *, reclaim_min: int = 70) -> str | None:
    """Try to take the lock. Returns a new job_id, or None if one is already held."""
    reclaim(reclaim_min)
    try:
        with pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO jobs (name, status, start_time) "
                "VALUES (%s, 'InProgress', now()) RETURNING job_id",
                (name,),
            ).fetchone()
        return str(row["job_id"])
    except pg_errors.UniqueViolation:
        logger.info("jobs: another run already holds the lock — backing off.")
        return None


def owns(job_id: str) -> bool:
    """True if `job_id` is still the live 'InProgress' row (fencing check)."""
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM jobs WHERE job_id = %s AND status = 'InProgress'",
            (job_id,),
        ).fetchone()
    return row is not None


def release(job_id: str, status: str) -> None:
    """Close out the run: set final status ('Completed' | 'Failed') and end_time."""
    with pool.connection() as conn:
        conn.execute(
            "UPDATE jobs SET status = %s, end_time = now() WHERE job_id = %s",
            (status, job_id),
        )
    logger.info("jobs: released %s as %s.", job_id, status)
