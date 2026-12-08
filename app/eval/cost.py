"""Estimated model cost for eval runs (requirement #5: "estimated cost").

List prices in USD per 1M tokens for the project model. Update when the model or
pricing changes; these are approximate and only used to compare configurations,
not for billing. Overridable via env (EVAL_PRICE_IN_1M / EVAL_PRICE_OUT_1M).
"""
from __future__ import annotations

import os

# Approx Claude Sonnet list price (USD / 1M tokens). Adjust to the deployed model.
PRICE_IN_PER_1M = float(os.getenv("EVAL_PRICE_IN_1M", "3.0"))
PRICE_OUT_PER_1M = float(os.getenv("EVAL_PRICE_OUT_1M", "15.0"))

# The assistant reports only a combined token count per turn; assume this
# input:output split to estimate a blended cost from a total. Documented, not exact.
_INPUT_SHARE = 0.75


def cost_from_io(input_tokens: int, output_tokens: int) -> float:
    """Exact estimate when input/output are known (e.g. from call_model logs)."""
    return (input_tokens / 1e6) * PRICE_IN_PER_1M + (output_tokens / 1e6) * PRICE_OUT_PER_1M


def cost_from_total(total_tokens: int) -> float:
    """Blended estimate when only a combined token count is available."""
    inp = total_tokens * _INPUT_SHARE
    out = total_tokens * (1 - _INPUT_SHARE)
    return cost_from_io(int(inp), int(out))
