"""rerank — an optional relevance reranking stage for RAG retrieval.

Sits between retrieval and answer generation: given a query and a list of
already-retrieved candidates, it reorders them by relevance (via a Bedrock
rerank model) and returns the top `top_n`. The candidate objects pass through
unchanged, so every source reference (`source_id`, isbn, ...) is preserved — the
reranker only decides the order.

Design points (DESIGN §reranking, requirement #1):
- **Opt-in.** Off unless RERANK_ENABLED=1, so the app runs without a rerank model
  and the same code path serves the "reranking disabled" baseline for A/B eval.
- **Fails safe.** Any Bedrock error, or a disabled/too-small input, falls back to
  the retrieval order (`items[:top_n]`) and logs the fallback — never raises.
- **Toggleable for A/B.** Flip RERANK_ENABLED to compare on vs off on one dataset.

Auth/region come from the standard AWS chain. The Bedrock `rerank` operation
lives on the same `bedrock-agent-runtime` client used for `retrieve`.
"""
from __future__ import annotations

import logging
from typing import Callable, Sequence, TypeVar

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from config import RerankConfig

logger = logging.getLogger(__name__)

T = TypeVar("T")


def rerank(
    query: str,
    items: Sequence[T],
    get_text: Callable[[T], str],
    *,
    top_n: int,
    config: RerankConfig | None = None,
    client=None,
) -> list[T]:
    """Reorder `items` by relevance to `query` and return the top `top_n`.

    Args:
        query: What to score relevance against (the reader's question/intent).
        items: Retrieved candidates, already in their retrieval order (so the
            fallback is "keep retrieval order").
        get_text: Extracts the text to rerank from each item (e.g. a passage or
            snippet). The item itself is returned, so references are preserved.
        top_n: How many to return after reranking.
        config: RerankConfig; defaults to RerankConfig.from_env().
        client: Injectable boto3 'bedrock-agent-runtime' client (for tests).

    Returns:
        The top `top_n` items. When reranking is disabled, the input is too small
        to reorder, or the Bedrock call fails, this is simply `items[:top_n]` in
        the original order — the tool degrades instead of failing.
    """
    cfg = config or RerankConfig.from_env()
    items = list(items)
    # Nothing to reorder: disabled, empty, or a single candidate.
    if not cfg.enabled or len(items) <= 1 or top_n < 1:
        return items[:top_n]

    try:
        order = _bedrock_rerank(
            query=query,
            texts=[get_text(it) or "" for it in items],
            top_n=min(top_n, len(items)),
            config=cfg,
            client=client,
        )
    except (ClientError, BotoCoreError, RerankError) as exc:
        logger.warning(
            "rerank: falling back to retrieval order (%s): %s", type(exc).__name__, exc
        )
        return items[:top_n]

    return [items[i] for i in order][:top_n]


class RerankError(RuntimeError):
    """Raised internally when the rerank response can't be interpreted."""


def _bedrock_rerank(
    *,
    query: str,
    texts: list[str],
    top_n: int,
    config: RerankConfig,
    client,
) -> list[int]:
    """Call Bedrock's rerank model; return candidate indices, best first.

    Uses the `bedrock-agent-runtime` `rerank` operation with an inline list of
    text documents. The response gives each kept document's original `index` and
    a `relevanceScore`, already ordered best first.
    """
    client = client or boto3.client("bedrock-agent-runtime", region_name=config.region)
    # The model ARN needs an explicit region; prefer the configured one, else the
    # region boto3 resolved for this client.
    region = config.region or getattr(getattr(client, "meta", None), "region_name", None)
    if not region:
        raise RerankError("No AWS region available to build the rerank model ARN.")
    model_arn = f"arn:aws:bedrock:{region}::foundation-model/{config.model_id}"

    response = client.rerank(
        queries=[{"type": "TEXT", "textQuery": {"text": query}}],
        sources=[
            {
                "type": "INLINE",
                "inlineDocumentSource": {
                    "type": "TEXT",
                    "textDocument": {"text": text},
                },
            }
            for text in texts
        ],
        rerankingConfiguration={
            "type": "BEDROCK_RERANKING_MODEL",
            "bedrockRerankingConfiguration": {
                "numberOfResults": top_n,
                "modelConfiguration": {"modelArn": model_arn},
            },
        },
    )

    results = response.get("results")
    if not isinstance(results, list):
        raise RerankError(f"Unexpected rerank response: {response!r}")

    order: list[int] = []
    for r in results:
        idx = r.get("index")
        if isinstance(idx, int) and 0 <= idx < len(texts):
            order.append(idx)
    if not order:
        raise RerankError("Rerank returned no usable indices.")
    return order
