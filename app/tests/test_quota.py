"""Offline tests for quota — no Postgres.

A fake connection returns scripted rows by SQL substring, so these check the
two-phase token quota without a database: the read-only pre-check
(:func:`check_quota`) and the post-run accumulator (:func:`record_usage`). Run
from the app folder:

    python -m unittest tests.test_quota -v
"""
from __future__ import annotations

import unittest
from datetime import timedelta

import quota
from quota import QuotaExceeded, check_quota, record_usage


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    """Returns the first scripted result whose key is a substring of the SQL."""

    def __init__(self, script):
        self.script = script
        self.executed = []

    def execute(self, sql, params=()):
        self.executed.append((sql, params))
        for key, rows in self.script.items():
            if key in sql:
                return _Result(rows)
        return _Result([])


TODAY = quota._utc_today()
YESTERDAY = TODAY - timedelta(days=1)
LIMITS = {"per_user_limit": 1_000_000, "global_limit": 1_000_000_000}


class CheckQuotaTest(unittest.TestCase):
    def test_under_limit_passes(self):
        conn = _Conn({
            "WHERE user_id": [{"date": TODAY, "counter": 500}],
            "SUM(counter)": [{"n": 500}],
        })
        check_quota(conn, 1, **LIMITS)  # no raise

    def test_per_user_at_limit_raises_user(self):
        conn = _Conn({
            "WHERE user_id": [{"date": TODAY, "counter": 1_000_000}],
            "SUM(counter)": [{"n": 1_000_000}],
        })
        with self.assertRaises(QuotaExceeded) as cm:
            check_quota(conn, 1, **LIMITS)
        self.assertEqual(cm.exception.scope, "user")

    def test_stale_row_counts_as_zero(self):
        # Yesterday's maxed-out counter must not block today.
        conn = _Conn({
            "WHERE user_id": [{"date": YESTERDAY, "counter": 1_000_000}],
            "SUM(counter)": [{"n": 0}],
        })
        check_quota(conn, 1, **LIMITS)  # no raise

    def test_no_row_passes(self):
        conn = _Conn({"SUM(counter)": [{"n": 0}]})
        check_quota(conn, 1, **LIMITS)  # no raise

    def test_global_at_limit_raises_global(self):
        conn = _Conn({
            "WHERE user_id": [{"date": TODAY, "counter": 10}],
            "SUM(counter)": [{"n": 1_000_000_000}],
        })
        with self.assertRaises(QuotaExceeded) as cm:
            check_quota(conn, 1, **LIMITS)
        self.assertEqual(cm.exception.scope, "global")

    def test_pre_check_writes_nothing(self):
        conn = _Conn({
            "WHERE user_id": [{"date": TODAY, "counter": 10}],
            "SUM(counter)": [{"n": 10}],
        })
        check_quota(conn, 1, **LIMITS)
        self.assertTrue(
            all(sql.strip().upper().startswith("SELECT") for sql, _ in conn.executed)
        )


class RecordUsageTest(unittest.TestCase):
    def test_zero_or_negative_is_noop(self):
        conn = _Conn({})
        record_usage(conn, 1, 0)
        record_usage(conn, 1, -5)
        self.assertEqual(conn.executed, [])

    def test_upserts_tokens_for_today(self):
        conn = _Conn({})
        record_usage(conn, 7, 1234)
        self.assertEqual(len(conn.executed), 1)
        sql, params = conn.executed[0]
        self.assertIn("INSERT INTO request_quota", sql)
        self.assertIn("ON CONFLICT", sql)
        self.assertEqual(params, (7, TODAY, 1234))


if __name__ == "__main__":
    unittest.main()
