"""Offline tests for find_similar — no AWS.

The Bedrock client is replaced with a fake that returns canned retrieval
results, so these check chunk grouping, dedup, and the multi-chunk aggregation
ranking (best chunk score + a capped, floored corroboration bonus). Run from the
app folder:

    python -m unittest tests.test_find_similar -v
"""
from __future__ import annotations

import unittest

from tools.find_similar import (
    SUPPORT_BONUS,
    SUPPORT_CAP,
    find_similar,
)

A = "9780000000011"
B = "9780000000028"
C = "9780000000035"


def chunk(isbn: str, title: str, score: float, text: str = "passage") -> dict:
    return {
        "score": score,
        "metadata": {"isbn": isbn, "title": title},
        "content": {"text": text},
        "location": {"type": "S3", "s3Location": {"uri": f"s3://kb/{isbn}.txt"}},
    }


class FakeClient:
    """Minimal stand-in for a boto3 'bedrock-agent-runtime' client."""

    def __init__(self, results: list[dict]):
        self._results = results
        self.calls: list[dict] = []

    def retrieve(self, **kwargs) -> dict:
        self.calls.append(kwargs)
        return {"retrievalResults": self._results}


def run(results: list[dict], **kw):
    client = FakeClient(results)
    books = find_similar("query", knowledge_base_id="kb", client=client, **kw)
    return books, client


class MultiChunkAggregation(unittest.TestCase):
    def test_corroboration_outranks_single_spike(self):
        # A: one strong chunk. B: three consistent chunks that each corroborate.
        books, _ = run([
            chunk(A, "A", 0.82),
            chunk(B, "B", 0.78),
            chunk(B, "B", 0.76),
            chunk(B, "B", 0.74),
        ])
        self.assertEqual([b.isbn for b in books], [B, A])
        # B: 0.78 + 0.03*2 corroborating = 0.84; A stays 0.82.
        self.assertAlmostEqual(books[0].score, 0.78 + SUPPORT_BONUS * 2)
        self.assertAlmostEqual(books[1].score, 0.82)

    def test_single_chunk_score_unchanged(self):
        books, _ = run([chunk(A, "A", 0.6)])
        self.assertEqual(len(books), 1)
        self.assertAlmostEqual(books[0].score, 0.6)

    def test_weak_chunks_do_not_inflate(self):
        # Best 0.5; the others fall below the SUPPORT_FRACTION floor (0.4), so
        # they don't count — guards against long books with many weak chunks.
        books, _ = run([
            chunk(C, "C", 0.5),
            chunk(C, "C", 0.2),
            chunk(C, "C", 0.1),
        ])
        self.assertEqual(len(books), 1)
        self.assertAlmostEqual(books[0].score, 0.5)

    def test_bonus_is_capped(self):
        # Five corroborating chunks, but the bonus counts at most SUPPORT_CAP.
        books, _ = run([chunk(A, "A", 0.5)] * 6)
        self.assertAlmostEqual(books[0].score, 0.5 + SUPPORT_BONUS * SUPPORT_CAP)

    def test_score_clamped_to_one(self):
        books, _ = run([chunk(A, "A", 0.99)] * 4)
        self.assertLessEqual(books[0].score, 1.0)
        self.assertAlmostEqual(books[0].score, 1.0)

    def test_representative_keeps_best_chunk_snippet(self):
        books, _ = run([
            chunk(A, "A", 0.7, text="weaker passage"),
            chunk(A, "A", 0.8, text="best passage"),
        ])
        self.assertEqual(len(books), 1)
        self.assertEqual(books[0].snippet, "best passage")
        self.assertAlmostEqual(books[0].score, 0.8 + SUPPORT_BONUS * 1)

    def test_top_k_respected(self):
        books, _ = run(
            [chunk(A, "A", 0.9), chunk(B, "B", 0.8), chunk(C, "C", 0.7)],
            top_k=2,
        )
        self.assertEqual([b.isbn for b in books], [A, B])

    def test_min_score_filters_before_grouping(self):
        # The 0.2 chunk is dropped by min_score, so it never corroborates.
        books, _ = run(
            [chunk(A, "A", 0.6), chunk(A, "A", 0.2)],
            min_score=0.4,
        )
        self.assertAlmostEqual(books[0].score, 0.6)


if __name__ == "__main__":
    unittest.main()
