"""Tests for the LangSmith observability helpers.

These don't touch LangSmith — they check the run-config labelling and the
env-driven enable flag.

    python -m unittest tests.test_observability -v
"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from observability import graph_run_config, langsmith_enabled


class GraphRunConfigTests(unittest.TestCase):
    def test_has_run_name_and_tags(self):
        cfg = graph_run_config("parse_bookshelf", catalog_size=10)
        self.assertEqual(cfg["run_name"], "parse_bookshelf")
        self.assertIn("book-recommender", cfg["tags"])
        self.assertIn("parse_bookshelf", cfg["tags"])
        self.assertEqual(cfg["metadata"], {"catalog_size": 10})

    def test_drops_none_metadata(self):
        cfg = graph_run_config("x", a=1, b=None)
        self.assertEqual(cfg["metadata"], {"a": 1})


class LangsmithEnabledTests(unittest.TestCase):
    def test_truthy_values_enable(self):
        for val in ("true", "1", "YES", "on", " True "):
            with mock.patch.dict(os.environ, {"LANGSMITH_TRACING": val}):
                self.assertTrue(langsmith_enabled(), val)

    def test_falsy_values_disable(self):
        for val in ("", "false", "0", "no"):
            with mock.patch.dict(os.environ, {"LANGSMITH_TRACING": val}):
                self.assertFalse(langsmith_enabled(), val)

    def test_unset_is_disabled(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LANGSMITH_TRACING", None)
            self.assertFalse(langsmith_enabled())


if __name__ == "__main__":
    unittest.main()
