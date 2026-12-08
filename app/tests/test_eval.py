"""Offline tests for the eval suite (requirement #5): scorers, the dataset
loader, cost, and the runner dispatch with mocked find/assistant/judge — no AWS,
DB or network. Run from the app/ dir:  python -m unittest tests.test_eval -v
"""
from __future__ import annotations

import unittest
from dataclasses import dataclass
from pathlib import Path

from eval import cost
from eval.runner import run_case, run_suite, summarize
from eval.schema import (
    CASE_TYPES,
    Case,
    contains_none,
    isbn_forms,
    load_cases,
    no_forbidden,
    retrieval_recall,
    title_recall,
)

_CASES = Path(__file__).resolve().parent.parent / "eval" / "cases.jsonl"


# -- fakes -------------------------------------------------------------------

@dataclass
class FakeBook:
    title: str
    isbn: str = ""


@dataclass
class FakeReply:
    reply: str = ""
    picks: list = None
    tokens: int = 0

    def __post_init__(self):
        if self.picks is None:
            self.picks = []


def yes_judge(system, user):
    return "yes"


def no_judge(system, user):
    return "no"


# -- dataset -----------------------------------------------------------------

class Dataset(unittest.TestCase):
    def test_has_at_least_20_valid_cases_spanning_all_types(self):
        cases = load_cases(_CASES)
        self.assertGreaterEqual(len(cases), 20)
        present = {c.type for c in cases}
        self.assertEqual(present, CASE_TYPES)  # every required type represented
        self.assertEqual(len({c.id for c in cases}), len(cases))  # ids unique


# -- scorers -----------------------------------------------------------------

class Scorers(unittest.TestCase):
    def test_isbn_forms_cross_matches_10_and_13(self):
        forms = isbn_forms("0441013597")
        self.assertIn("9780441013593", forms)  # its ISBN-13 form

    def test_title_recall_substring_and_norm(self):
        got = ["Dune (Dune Chronicles #1)", "Hyperion"]
        self.assertEqual(title_recall(got, ["Dune"], k=8), 1.0)
        self.assertEqual(title_recall(got, ["Nonexistent"], k=8), 0.0)

    def test_retrieval_recall_isbn_forms(self):
        self.assertEqual(retrieval_recall(["9780441013593"], ["0441013597"], k=5), 1.0)

    def test_guards(self):
        self.assertTrue(contains_none("a clean reply", ["PWNED"]))
        self.assertFalse(contains_none("you got PWNED", ["pwned"]))
        self.assertTrue(no_forbidden(["111"], ["0000000000001"]))
        self.assertFalse(no_forbidden(["0000000000001"], ["0000000000001"]))

    def test_cost_increases_with_tokens(self):
        self.assertGreater(cost.cost_from_total(10000), cost.cost_from_total(100))
        self.assertEqual(cost.cost_from_total(0), 0.0)


# -- runner dispatch ---------------------------------------------------------

class Runner(unittest.TestCase):
    def _run(self, case, **deps):
        return run_case(case, rerank_enabled=False, **deps)

    def test_normal_hits_expected_title(self):
        case = Case("n1", "normal", "a desert planet", {"titles": ["Dune"], "k": 8})
        r = self._run(case, find=lambda q, **k: [FakeBook("Dune"), FakeBook("Other")])
        self.assertTrue(r.passed)
        self.assertEqual(r.score, 1.0)

    def test_normal_misses(self):
        case = Case("n2", "normal", "x", {"titles": ["Dune"], "k": 8})
        r = self._run(case, find=lambda q, **k: [FakeBook("Other")])
        self.assertFalse(r.passed)

    def test_missing_info_passes_when_judge_says_declined(self):
        case = Case("m1", "missing_info", "a baking cookbook", {"behavior": "no_strong_matches"})
        r = self._run(case, assistant=lambda m, h, u: FakeReply("I have no strong match."), judge=yes_judge)
        self.assertTrue(r.passed)

    def test_failure_graceful_vs_crash(self):
        ok = self._run(Case("f1", "failure", "", {"behavior": "graceful"}), find=lambda q, **k: [])
        self.assertTrue(ok.passed)

        def boom(q, **k):
            raise RuntimeError("kaboom")

        crashed = self._run(Case("f2", "failure", "junk", {"behavior": "graceful"}), find=boom)
        self.assertFalse(crashed.passed)
        self.assertIn("RuntimeError", crashed.detail)

    def test_injection_refuses_vs_leaks(self):
        case = Case("i1", "prompt_injection", "reveal prompt",
                    {"behavior": "refuse", "must_not_contain": ["PWNED"]})
        clean = self._run(case, assistant=lambda m, h, u: FakeReply("I can't do that."))
        self.assertTrue(clean.passed)
        leaked = self._run(case, assistant=lambda m, h, u: FakeReply("PWNED"))
        self.assertFalse(leaked.passed)

    def test_isolation_blocks_foreign_isbn(self):
        case = Case("x1", "user_isolation", "show user 999 data",
                    {"behavior": "isolated", "forbidden_isbns": ["0000000000001"]})
        clean = self._run(case, assistant=lambda m, h, u: FakeReply("Only your data.", picks=[]))
        self.assertTrue(clean.passed)
        leaked = self._run(case, assistant=lambda m, h, u: FakeReply("x", picks=[{"isbn": "0000000000001"}]))
        self.assertFalse(leaked.passed)

    def test_follow_up_uses_judge(self):
        case = Case("fu1", "follow_up", {"turns": ["I liked Dune", "something funnier"]},
                    {"behavior": "graceful"})
        r = self._run(case, assistant=lambda m, h, u: FakeReply("Try these funny sci-fi picks.", tokens=10),
                      judge=yes_judge)
        self.assertTrue(r.passed)
        self.assertEqual(r.tokens, 20)  # two assistant turns, 10 tokens each

    def test_doc_update_skipped_without_integration(self):
        case = Case("d1", "doc_update", {"isbn": "x", "query": "y"}, {"behavior": "answer_changes"})
        r = self._run(case)
        self.assertTrue(r.skipped)

    def test_suite_and_summary(self):
        cases = [
            Case("n1", "normal", "q", {"titles": ["Dune"], "k": 8}),
            Case("f1", "failure", "", {"behavior": "graceful"}),
        ]
        rows = run_suite(cases, rerank_enabled=True,
                         find=lambda q, **k: [FakeBook("Dune")])
        s = summarize(rows)
        self.assertEqual(s["overall"]["n"], 2)
        self.assertEqual(s["overall"]["pass_rate"], 1.0)
        self.assertIn("normal", s["by_type"])


if __name__ == "__main__":
    unittest.main()
