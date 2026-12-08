"""Run the evaluation suite (requirement #5) from the command line.

Runs every case in eval/cases.jsonl against the real stack, twice — reranking
OFF (baseline) and ON (improved) — then prints per-type metrics, the baseline→
improved deltas, and any regressions. Needs ANTHROPIC_API_KEY, BEDROCK_KB_ID, AWS
credentials and the catalog DB (docker compose), like scripts/eval_bookshelf_query.py.

    cd app
    python scripts/eval.py                      # both arms, summary to stdout
    python scripts/eval.py --arms baseline      # one arm only
    python scripts/eval.py --out eval_results.json
    python scripts/eval.py --integration        # also run doc_update cases
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.runner import _judge_fn, run_suite, summarize  # noqa: E402
from eval.schema import load_cases  # noqa: E402

_CASES = Path(__file__).resolve().parent.parent / "eval" / "cases.jsonl"
_ARMS = {"baseline": False, "improved": True}


def _print_summary(arm: str, s: dict) -> None:
    o = s["overall"]
    print(f"\n== {arm} ==  n={o['n']}  pass={o['pass_rate']:.0%}  "
          f"score={o['mean_score']:.2f}  p50={o['p50_latency_ms']:.0f}ms  "
          f"tokens={o['tokens']}  cost=${o['cost_usd']:.4f}")
    print(f"  {'type':<18}{'n':>3}{'pass':>7}{'score':>7}{'p50ms':>8}{'cost$':>9}")
    for t, a in sorted(s["by_type"].items()):
        print(f"  {t:<18}{a['n']:>3}{a['pass_rate']:>7.0%}{a['mean_score']:>7.2f}"
              f"{a['p50_latency_ms']:>8.0f}{a['cost_usd']:>9.4f}")
    if s["skipped"]:
        print(f"  skipped: {', '.join(s['skipped'])}")


def _print_delta(base: list, impr: list) -> None:
    bi = {r.id: r for r in base}
    regressions = [r.id for r in impr if r.id in bi and bi[r.id].passed and not r.passed]
    improvements = [r.id for r in impr if r.id in bi and not bi[r.id].passed and r.passed]
    bs, is_ = summarize(base)["overall"], summarize(impr)["overall"]
    print("\n== baseline → improved (rerank off → on) ==")
    print(f"  pass_rate  {bs['pass_rate']:.0%} → {is_['pass_rate']:.0%}")
    print(f"  mean_score {bs['mean_score']:.2f} → {is_['mean_score']:.2f} "
          f"({is_['mean_score'] - bs['mean_score']:+.2f})")
    print(f"  p50 latency {bs['p50_latency_ms']:.0f} → {is_['p50_latency_ms']:.0f} ms")
    print(f"  cost       ${bs['cost_usd']:.4f} → ${is_['cost_usd']:.4f}")
    print(f"  improvements: {', '.join(improvements) or 'none'}")
    print(f"  regressions:  {', '.join(regressions) or 'none'}")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cases", default=str(_CASES))
    ap.add_argument("--arms", default="both", choices=["both", "baseline", "improved"])
    ap.add_argument("--integration", action="store_true", help="also run doc_update cases")
    ap.add_argument("--out", help="write full per-case results + summaries to this JSON file")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    cases = load_cases(args.cases)
    print(f"loaded {len(cases)} cases from {args.cases}")
    judge = _judge_fn()

    arms = _ARMS if args.arms == "both" else {args.arms: _ARMS[args.arms]}
    results = {
        arm: run_suite(cases, rerank_enabled=rr, integration=args.integration, judge=judge)
        for arm, rr in arms.items()
    }
    for arm, rows in results.items():
        _print_summary(arm, summarize(rows))
    if "baseline" in results and "improved" in results:
        _print_delta(results["baseline"], results["improved"])

    if args.out:
        payload = {
            arm: {"summary": summarize(rows), "cases": [vars(r) for r in rows]}
            for arm, rows in results.items()
        }
        Path(args.out).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
