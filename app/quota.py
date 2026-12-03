"""Daily token quotas for the assistant endpoint.

Two caps, both per UTC day and measured in model tokens (input + output):
  * per-user — tokens one reader may spend.
  * global   — tokens all readers may spend together.
The limits come from ``config.QuotaConfig`` (env: ``QUOTA_PER_USER_DAILY_TOKENS``,
``QUOTA_GLOBAL_DAILY_TOKENS``) and are passed in by the caller.

State lives in ``request_quota(user_id, date, counter)``, one row per user, where
``date`` is the UTC date the counter applies to and ``counter`` is the tokens
spent that day. A turn's token cost is only known *after* it runs, so enforcement
is split in two:

  * :func:`check_quota`  — before the run, read-only: refuse the turn when the
    reader (or everyone together) has already reached today's cap. A row dated
    before today counts as zero, so a new UTC day starts fresh.
  * :func:`record_usage` — after the run: add the turn's real tokens to the
    counter, rolling a new or stale row over to today first.

Because the cost is metered afterwards, a reader can exceed the cap by at most
one turn's worth on their last allowed turn — acceptable for post-paid metering.
"""
from __future__ import annotations

from datetime import datetime, timezone


class QuotaExceeded(Exception):
    """A daily token quota is already reached. `scope` is "user" or "global"."""

    def __init__(self, scope: str, message: str) -> None:
        self.scope = scope
        super().__init__(message)


def _utc_today():
    """Today's date in UTC, taken from the system clock."""
    return datetime.now(timezone.utc).date()


def check_quota(
    conn, user_id: int, *, per_user_limit: int, global_limit: int
) -> None:
    """Refuse the turn when a daily token cap is already reached (read-only).

    Runs *before* the agent call and writes nothing — the turn's cost is recorded
    afterwards by :func:`record_usage`. Raises :class:`QuotaExceeded` when the
    reader's tokens today, or everyone's together, have reached the cap.
    """
    today = _utc_today()

    row = conn.execute(
        "SELECT date, counter FROM request_quota WHERE user_id = %s",
        (user_id,),
    ).fetchone()

    # A row dated before today (or no row) has spent nothing today yet.
    used_today = row["counter"] if row is not None and row["date"] == today else 0
    if used_today >= per_user_limit:
        raise QuotaExceeded(
            "user",
            f"Daily token limit reached ({per_user_limit:,} tokens per day). "
            "Try again tomorrow (UTC).",
        )

    # Global: today's total across all users (rows dated earlier are excluded).
    global_today = conn.execute(
        "SELECT COALESCE(SUM(counter), 0) AS n FROM request_quota WHERE date = %s",
        (today,),
    ).fetchone()["n"]
    if global_today >= global_limit:
        raise QuotaExceeded(
            "global",
            "The service has reached its daily token capacity. "
            "Please try again tomorrow (UTC).",
        )


def record_usage(conn, user_id: int, tokens: int) -> None:
    """Add a completed turn's token cost to the user's daily counter.

    Runs *after* the agent call, inside the caller's transaction (a
    ``with pool.connection()`` block that commits on exit). A single upsert rolls
    a new or stale row over to today and otherwise accumulates, so concurrent
    turns from the same user add up correctly without a separate lock.
    """
    if tokens <= 0:
        return
    today = _utc_today()

    conn.execute(
        """
        INSERT INTO request_quota (user_id, date, counter)
        VALUES (%s, %s, %s)
        ON CONFLICT (user_id) DO UPDATE SET
            counter = CASE
                WHEN request_quota.date = EXCLUDED.date
                THEN request_quota.counter + EXCLUDED.counter
                ELSE EXCLUDED.counter
            END,
            date = EXCLUDED.date
        """,
        (user_id, today, tokens),
    )
