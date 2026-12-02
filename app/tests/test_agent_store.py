"""Offline tests for agent_store — no Postgres.

The connection pool is `open=False` at import, so importing agent_store never
connects. These replace `agent_store.pool` with a fake that returns scripted
rows, to check the history reconstruction (ordering, mapping) and the
user-scoped clear. Run from the app folder:

    python -m unittest tests.test_agent_store -v
"""
from __future__ import annotations

import unittest

import agent_store


class _Result:
    def __init__(self, rows: list[dict]):
        self._rows = rows
        self.rowcount = len(rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _Conn:
    """Returns the first scripted result whose key is a substring of the SQL."""

    def __init__(self, script: dict[str, list[dict]]):
        self.script = script
        self.executed: list[tuple[str, tuple]] = []

    def execute(self, sql: str, params: tuple = ()):  # noqa: D401
        self.executed.append((sql, params))
        for key, rows in self.script.items():
            if key in sql:
                return _Result(rows)
        return _Result([])


class _Pool:
    def __init__(self, conn: _Conn):
        self._conn = conn

    def connection(self):
        conn = self._conn
        class _CM:
            def __enter__(self):
                return conn
            def __exit__(self, *a):
                return False
        return _CM()


def _patch(script: dict[str, list[dict]]) -> _Conn:
    conn = _Conn(script)
    agent_store.pool = _Pool(conn)  # type: ignore[assignment]
    return conn


class HistoryTurnTest(unittest.TestCase):
    def test_maps_output_json_to_turn_fields(self):
        row = {
            "user_input": "something like Dune",
            "created_at": None,
            "output": {
                "reply": "Here you go",
                "recommendations": [{"book_id": 1, "isbn": "x", "title": "T"}],
                "unverified": ["999"],
                "tool_trace": [{"tool": "find_similar"}],
                "notes": ["a note"],
            },
        }
        turn = agent_store._history_turn(row)
        self.assertEqual(turn["user_input"], "something like Dune")
        self.assertEqual(turn["reply"], "Here you go")
        self.assertEqual(turn["recommendations"][0]["title"], "T")
        self.assertEqual(turn["unverified"], ["999"])
        self.assertEqual(turn["notes"], ["a note"])

    def test_missing_output_fields_default_empty(self):
        turn = agent_store._history_turn({"user_input": "hi", "output": None})
        self.assertEqual(turn["reply"], "")
        self.assertEqual(turn["recommendations"], [])
        self.assertEqual(turn["tool_trace"], [])


class LatestSessionTest(unittest.TestCase):
    def test_returns_session_and_turns_oldest_first(self):
        # agent_turns are fetched newest-first; the store reverses to chronological.
        _patch({
            "FROM agent_sessions": [{"session_id": 7}],
            "FROM agent_turns": [
                {"user_input": "newest", "created_at": None, "output": {"reply": "b"}},
                {"user_input": "oldest", "created_at": None, "output": {"reply": "a"}},
            ],
        })
        sid, turns = agent_store.latest_session_with_turns(1)
        self.assertEqual(sid, 7)
        self.assertEqual([t["user_input"] for t in turns], ["oldest", "newest"])

    def test_no_history_returns_none_empty(self):
        _patch({"FROM agent_sessions": []})
        sid, turns = agent_store.latest_session_with_turns(1)
        self.assertIsNone(sid)
        self.assertEqual(turns, [])

    def test_scoped_by_user_id(self):
        conn = _patch({"FROM agent_sessions": [{"session_id": 3}], "FROM agent_turns": []})
        agent_store.latest_session_with_turns(42)
        session_sql, params = conn.executed[0]
        self.assertIn("WHERE user_id = %s", session_sql)
        self.assertEqual(params, (42,))


class ClearMemoryTest(unittest.TestCase):
    def test_deletes_by_user_and_returns_count(self):
        conn = _patch({"DELETE FROM agent_sessions": [{}, {}, {}]})
        removed = agent_store.clear_user_memory(5)
        self.assertEqual(removed, 3)
        sql, params = conn.executed[0]
        self.assertIn("DELETE FROM agent_sessions WHERE user_id = %s", sql)
        self.assertEqual(params, (5,))


if __name__ == "__main__":
    unittest.main()
