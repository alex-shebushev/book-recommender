"""Tests for the observability helpers.

Covers the LangSmith run-config labelling, the trace/user context, and the
model-call logging — including that it records type + tokens but never the
prompt.

    python -m unittest tests.test_observability -v
"""
from __future__ import annotations

import json
import os
import types
import unittest
import uuid
from unittest import mock

from observability import (
    bind_request,
    call_model,
    clear_context,
    get_trace_id,
    get_user_id,
    graph_run_config,
    langsmith_enabled,
    new_trace_id,
)


class _Messages:
    def __init__(self, resp, seen: dict):
        self._resp = resp
        self._seen = seen

    def create(self, **kwargs):
        self._seen.update(kwargs)  # record what the client received
        return self._resp


class FakeClient:
    def __init__(self, resp, seen: dict):
        self.messages = _Messages(resp, seen)


class ObsTestCase(unittest.TestCase):
    def setUp(self):
        clear_context()  # contextvars are process-global; isolate each test


class GraphRunConfigTests(ObsTestCase):
    def test_has_run_name_and_tags(self):
        cfg = graph_run_config("parse_bookshelf", catalog_size=10)
        self.assertEqual(cfg["run_name"], "parse_bookshelf")
        self.assertIn("book-recommender", cfg["tags"])
        self.assertIn("parse_bookshelf", cfg["tags"])
        self.assertEqual(cfg["metadata"], {"catalog_size": 10})

    def test_drops_none_metadata(self):
        cfg = graph_run_config("x", a=1, b=None)
        self.assertEqual(cfg["metadata"], {"a": 1})

    def test_includes_trace_id_when_set(self):
        bind_request(trace_id="trace-123")
        cfg = graph_run_config("parse_bookshelf", catalog_size=10)
        self.assertEqual(cfg["metadata"]["trace_id"], "trace-123")


class LangsmithEnabledTests(ObsTestCase):
    def test_truthy_values_enable(self):
        for val in ("true", "1", "YES", "on", " True "):
            with mock.patch.dict(os.environ, {"LANGSMITH_TRACING": val}):
                self.assertTrue(langsmith_enabled(), val)

    def test_falsy_values_disable(self):
        for val in ("", "false", "0", "no"):
            with mock.patch.dict(os.environ, {"LANGSMITH_TRACING": val}):
                self.assertFalse(langsmith_enabled(), val)


class TraceContextTests(ObsTestCase):
    def test_new_trace_id_is_a_uuid_and_is_stored(self):
        tid = new_trace_id()
        uuid.UUID(tid)  # raises if not a valid UUID
        self.assertEqual(get_trace_id(), tid)

    def test_bind_request_generates_id_and_sets_user(self):
        tid = bind_request(trace_id=None, user_id=7)
        self.assertEqual(get_trace_id(), tid)
        self.assertEqual(get_user_id(), 7)

    def test_bind_request_honours_given_trace(self):
        tid = bind_request(trace_id="abc")
        self.assertEqual(tid, "abc")
        self.assertEqual(get_trace_id(), "abc")


class CallModelTests(ObsTestCase):
    def _resp(self):
        return types.SimpleNamespace(
            usage=types.SimpleNamespace(input_tokens=123, output_tokens=45),
            stop_reason="end_turn",
            content=[],
        )

    def test_logs_type_and_tokens_but_not_prompt(self):
        bind_request(trace_id="t-1", user_id=9)
        seen: dict = {}
        resp = self._resp()
        client = FakeClient(resp, seen)
        with self.assertLogs("bookrec.obs", level="INFO") as cm:
            out = call_model(
                client, "assistant_turn",
                model="claude-x",
                system="SECRET SYSTEM PROMPT",
                messages=[{"role": "user", "content": "SECRET USER MESSAGE"}],
            )
        self.assertIs(out, resp)
        # The prompt was passed through to the client untouched...
        self.assertEqual(seen["system"], "SECRET SYSTEM PROMPT")

        logs = [json.loads(r.getMessage()) for r in cm.records]
        model_logs = [m for m in logs if m.get("event") == "model_call"]
        self.assertEqual(len(model_logs), 1)
        log = model_logs[0]
        self.assertEqual(log["request_type"], "assistant_turn")
        self.assertEqual(log["model"], "claude-x")
        self.assertEqual(log["input_tokens"], 123)
        self.assertEqual(log["output_tokens"], 45)
        self.assertEqual(log["stop_reason"], "end_turn")
        self.assertEqual(log["trace_id"], "t-1")
        self.assertEqual(log["user_id"], 9)
        self.assertIn("latency_ms", log)
        # ...but never logged.
        blob = json.dumps(log)
        self.assertNotIn("SECRET SYSTEM PROMPT", blob)
        self.assertNotIn("SECRET USER MESSAGE", blob)
        self.assertNotIn("system", log)
        self.assertNotIn("messages", log)

    def test_logs_and_reraises_on_error(self):
        class Boom:
            class messages:
                @staticmethod
                def create(**kwargs):
                    raise RuntimeError("api down")

        with self.assertLogs("bookrec.obs", level="INFO") as cm:
            with self.assertRaises(RuntimeError):
                call_model(Boom(), "assistant_turn", model="m", messages=[])
        logs = [json.loads(r.getMessage()) for r in cm.records]
        log = next(m for m in logs if m.get("event") == "model_call")
        self.assertEqual(log["error"], "RuntimeError")
        self.assertEqual(log["request_type"], "assistant_turn")
        self.assertNotIn("input_tokens", log)


if __name__ == "__main__":
    unittest.main()
