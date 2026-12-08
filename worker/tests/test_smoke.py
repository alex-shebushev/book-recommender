"""Minimal offline smoke tests for the ingestion worker (no AWS / NYT / DB).

Run from the Book Recommender/ dir:
    python -m unittest worker.tests.test_smoke -v

The user opted out of a full suite; these just guard the pure, dependency-free
pieces: NYT parsing, the extract graph (with an injected LLM), and the KB-doc
render contract.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest import mock

from worker import pipeline
from worker.config import IngestConfig
from worker.extract import extract
from worker.kb_render import render_sidecar, render_txt
from worker.models import CanonicalRecord, RawItem, RunCounts
from worker.sources import nyt


class NYTParsing(unittest.TestCase):
    def test_current_list_in_window_yields_items(self):
        payload = {
            "results": {
                "published_date": "2024-06-01",
                "books": [
                    {
                        "title": "The Example",
                        "author": "A. Writer",
                        "primary_isbn13": "9780441013593",
                        "primary_isbn10": "0441013597",
                        "description": "A tidy little blurb.",
                    }
                ],
            }
        }
        cfg = IngestConfig(nyt_api_key="k", nyt_list="hardcover-fiction")
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        now = datetime(2024, 12, 31, tzinfo=timezone.utc)
        items = nyt.fetch(cfg, start, now, fetcher=lambda url: payload)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.source, "nyt")
        self.assertEqual(item.title_hint, "The Example")
        self.assertEqual(item.isbn13_hint, "9780441013593")
        self.assertEqual(item.text, "A tidy little blurb.")

    def test_list_outside_window_is_skipped(self):
        payload = {"results": {"published_date": "2020-01-05", "books": [{"title": "Old"}]}}
        cfg = IngestConfig(nyt_api_key="k")
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        now = datetime(2024, 12, 31, tzinfo=timezone.utc)
        self.assertEqual(nyt.fetch(cfg, start, now, fetcher=lambda url: payload), [])


class ExtractGraph(unittest.TestCase):
    def test_hints_win_and_model_fills_description(self):
        item = RawItem(
            source="nyt",
            text="A raw publisher blurb about a cat.",
            origin="nyt:test",
            title_hint="Cat Story",
            author_hints=["P. Author"],
            isbn13_hint="9780441013593",
        )
        fake = lambda it: {"description": "A clean summary.", "genres": ["Fiction"]}
        record = extract(item, extractor=fake)
        self.assertIsInstance(record, CanonicalRecord)
        self.assertEqual(record.title, "Cat Story")
        self.assertEqual(record.authors, ["P. Author"])
        self.assertEqual(record.description, "A clean summary.")
        self.assertEqual(record.genres, ["Fiction"])
        self.assertEqual(record.isbn13, "9780441013593")

    def test_empty_text_and_no_title_is_dropped(self):
        item = RawItem(source="upload", text="", origin="s3:empty.pdf")
        self.assertIsNone(extract(item, extractor=lambda it: {}))


class KBRender(unittest.TestCase):
    def _record(self) -> CanonicalRecord:
        return CanonicalRecord(
            title="The Example",
            authors=["A. Writer"],
            description="A tidy little blurb.",
            isbn13="9780441013593",
            isbn10="0441013597",
            genres=["Fiction", "Adventure"],
            published_year=2024,
            language="en",
            pages=321,
        )

    def test_txt_has_genres_header_and_title(self):
        txt = render_txt(self._record())
        self.assertIn("The Example", txt)
        self.assertIn("Genres: Fiction, Adventure.", txt)
        self.assertIn("A tidy little blurb.", txt)

    def test_sidecar_keys_match_builder_contract(self):
        meta = render_sidecar(self._record())["metadataAttributes"]
        self.assertEqual(meta["isbn"], "0441013597")   # ISBN-10 is the KB key
        self.assertEqual(meta["isbn13"], "9780441013593")
        self.assertEqual(meta["title"], "The Example")
        self.assertEqual(meta["author"], "A. Writer")
        self.assertEqual(meta["year"], 2024)
        self.assertEqual(meta["page_count"], 321)
        self.assertEqual(meta["genres"], ["Fiction", "Adventure"])


class ProcessOne(unittest.TestCase):
    """The upsert gate: an existing ISBN is UPDATED (KB doc rewritten), not skipped."""

    def _item(self) -> RawItem:
        return RawItem(source="upload", text="blurb", origin="s3:x.pdf")

    def _resolved(self) -> CanonicalRecord:
        return CanonicalRecord(title="T", isbn10="0441013597")

    def _run(self, inserted: bool):
        """Drive _process_one with extract/enrich/store/kb_render mocked.
        Returns (ok, counts, kb_mock, store_mock)."""
        resolved = self._resolved()
        counts = RunCounts()
        with mock.patch.object(pipeline, "extract", return_value=resolved), \
             mock.patch.object(pipeline.enrich, "enrich", return_value=resolved), \
             mock.patch.object(pipeline, "kb_render") as kb, \
             mock.patch.object(pipeline, "store") as store:
            store.upsert.return_value = inserted
            ok = pipeline._process_one(self._item(), IngestConfig(), counts)
        return ok, counts, kb, store

    def test_new_isbn_inserts_and_writes_kb(self):
        ok, counts, kb, store = self._run(inserted=True)
        self.assertTrue(ok)
        kb.write.assert_called_once()
        store.upsert.assert_called_once()
        self.assertEqual((counts.written, counts.updated), (1, 0))

    def test_existing_isbn_updates_and_rewrites_kb(self):
        ok, counts, kb, store = self._run(inserted=False)
        self.assertTrue(ok)
        kb.write.assert_called_once()      # overwritten, NOT skipped
        store.upsert.assert_called_once()
        self.assertEqual((counts.written, counts.updated), (0, 1))
        self.assertEqual(counts.skipped, {})  # no "duplicate" skip anymore


if __name__ == "__main__":
    unittest.main()
