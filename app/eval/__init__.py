"""Evaluation suite (requirement #5).

A typed dataset (`cases.jsonl`) of domain cases, a `runner` that executes each
case against the real retrieval/assistant stack and scores it, and scorers +
cost helpers in `schema`/`cost`. Driven by `scripts/eval.py` (CLI) or the
`POST /api/admin/eval` endpoint. See app/README.md "Evaluation".
"""
