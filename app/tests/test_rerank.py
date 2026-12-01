"""Offline tests for the rerank stage — no AWS.

A fake bedrock-agent-runtime client stands in for the Bedrock rerank model, so
these check reordering, the disabled/empty passthrough, the fail-safe fallback,
top_n truncation, and that candidate objects (and their references) survive. A
wiring test confirms get_reviews_and_guides applies the stage when enabled.

    python -m unittest tests.test_rerank -v
"""
from __future__ import annotations

import unittest
from dataclasses import dataclass

from botocore.exceptions import ClientError

from config import RerankConfig
from tools.rerank import rerank

ON = RerankConfig(enabled=True, model_id="amazon.rerank-v1:0", region="us-east-1", overfetch=5)
OFF = RerankConfig(enabled=False)


@dataclass
class Doc:
    id: str
    text: str


class FakeMeta:
    region_name = "us-east-1"


class FakeRerank:
    """Returns the given index order (best first); records each call."""

    def __init__(self, order, *, raise_exc=None):
        self._order = order
        self._raise = raise_exc
        self.calls: list[dict] = []
        self.meta = FakeMeta()

    def rerank(self, **kwargs):
        self.calls.append(kwargs)
        if self._raise:
            raise self._raise
        n = kwargs["rerankingConfiguration"]["bedrockRerankingConfiguration"]["numberOfResults"]
        return {
            "results": [
                {"index": i, "relevanceScore": 1.0 - j * 0.1}
                for j, i in enumerate(self._order[:n])
            ]
        }


def docs(*ids):
    return [Doc(i, f"text {i}") for i in ids]


class RerankTests(unittest.TestCase):
    def test_reorders_by_model(self):
        items = docs("a", "b", "c")
        client = FakeRerank(order=[2, 0, 1])
        out = rerank("q", items, lambda d: d.text, top_n=3, config=ON, client=client)
        self.assertEqual([d.id for d in out], ["c", "a", "b"])
        self.assertEqual(len(client.calls), 1)

    def test_disabled_is_passthrough_without_calling_model(self):
        items = docs("a", "b", "c")
        client = FakeRerank(order=[2, 1, 0])
        out = rerank("q", items, lambda d: d.text, top_n=2, config=OFF, client=client)
        self.assertEqual([d.id for d in out], ["a", "b"])
        self.assertEqual(client.calls, [])

    def test_failure_falls_back_to_retrieval_order(self):
        items = docs("a", "b", "c")
        err = ClientError({"Error": {"Code": "X", "Message": "boom"}}, "Rerank")
        client = FakeRerank(order=[2, 0, 1], raise_exc=err)
        out = rerank("q", items, lambda d: d.text, top_n=3, config=ON, client=client)
        self.assertEqual([d.id for d in out], ["a", "b", "c"])

    def test_top_n_truncates_after_rerank(self):
        items = docs("a", "b", "c", "d")
        client = FakeRerank(order=[3, 2, 1, 0])
        out = rerank("q", items, lambda d: d.text, top_n=2, config=ON, client=client)
        self.assertEqual([d.id for d in out], ["d", "c"])

    def test_single_item_not_reranked(self):
        items = docs("a")
        client = FakeRerank(order=[0])
        out = rerank("q", items, lambda d: d.text, top_n=5, config=ON, client=client)
        self.assertEqual([d.id for d in out], ["a"])
        self.assertEqual(client.calls, [])

    def test_empty_input(self):
        out = rerank("q", [], lambda d: d.text, top_n=5, config=ON, client=FakeRerank([]))
        self.assertEqual(out, [])

    def test_references_are_preserved(self):
        items = docs("a", "b")
        client = FakeRerank(order=[1, 0])
        out = rerank("q", items, lambda d: d.text, top_n=2, config=ON, client=client)
        self.assertIs(out[0], items[1])  # same object -> any source_id survives
        self.assertIs(out[1], items[0])

    def test_out_of_range_indices_are_dropped(self):
        items = docs("a", "b")
        client = FakeRerank(order=[5, 1])  # 5 is bogus -> dropped, 1 kept
        out = rerank("q", items, lambda d: d.text, top_n=2, config=ON, client=client)
        self.assertEqual([d.id for d in out], ["b"])


class RerankWiringTests(unittest.TestCase):
    def test_get_reviews_applies_rerank_when_enabled(self):
        from tools.get_reviews_and_guides import get_reviews_and_guides

        retrieval = {
            "retrievalResults": [
                {"content": {"text": "passage A"}, "score": 0.9,
                 "metadata": {"isbn": "0553283685", "title": "T", "_chunk_id": "A"},
                 "location": {"type": "S3", "s3Location": {"uri": "s3://kb/x.txt"}}},
                {"content": {"text": "passage B"}, "score": 0.8,
                 "metadata": {"isbn": "0553283685", "title": "T", "_chunk_id": "B"},
                 "location": {"type": "S3", "s3Location": {"uri": "s3://kb/x.txt"}}},
            ]
        }

        class Client:
            meta = FakeMeta()

            def retrieve(self, **kw):
                return retrieval

            def rerank(self, **kw):
                # Flip the retrieval order: passage B first.
                return {"results": [{"index": 1, "relevanceScore": 0.9},
                                    {"index": 0, "relevanceScore": 0.1}]}

        out = get_reviews_and_guides(
            "9780553283686", question="q", top_k=2, knowledge_base_id="kb",
            rerank_config=ON, client=Client(),
        )
        self.assertEqual([d.source_id for d in out], ["B", "A"])

    def test_get_reviews_keeps_order_when_disabled(self):
        from tools.get_reviews_and_guides import get_reviews_and_guides

        retrieval = {
            "retrievalResults": [
                {"content": {"text": "passage A"}, "score": 0.9,
                 "metadata": {"isbn": "0553283685", "title": "T", "_chunk_id": "A"},
                 "location": {"type": "S3", "s3Location": {"uri": "s3://kb/x.txt"}}},
                {"content": {"text": "passage B"}, "score": 0.8,
                 "metadata": {"isbn": "0553283685", "title": "T", "_chunk_id": "B"},
                 "location": {"type": "S3", "s3Location": {"uri": "s3://kb/x.txt"}}},
            ]
        }

        class Client:
            def retrieve(self, **kw):
                return retrieval
            # No rerank method: disabled path must never call it.

        out = get_reviews_and_guides(
            "9780553283686", question="q", top_k=2, knowledge_base_id="kb",
            rerank_config=OFF, client=Client(),
        )
        self.assertEqual([d.source_id for d in out], ["A", "B"])


if __name__ == "__main__":
    unittest.main()
