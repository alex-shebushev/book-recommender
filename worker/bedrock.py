"""bedrock — start ONE Knowledge Base ingestion job and wait for it to complete.

The last pipeline step (DESIGN.md ingestion §2 step 6). After the batch's S3 docs are
written, start a single `StartIngestionJob` and poll `GetIngestionJob` until it
reaches a terminal state, so the watermark only advances once Bedrock has really
ingested the new documents. Includes the fencing checks from §5: Bedrock allows
one ingestion job per data source, so we refuse to start a second if one is
already running.

Uses the `bedrock-agent` client (same as db/build_catalog_from_kb.py). The client
and sleep are injectable so the pipeline can be driven without AWS.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

import boto3

from .config import IngestConfig

logger = logging.getLogger(__name__)

_TERMINAL_OK = {"COMPLETE"}
_TERMINAL_BAD = {"FAILED"}
_IN_FLIGHT = {"STARTING", "IN_PROGRESS"}


class BedrockIngestionError(RuntimeError):
    """Raised when ingestion could not be started or did not complete."""


def resolve_data_source_id(config: IngestConfig, agent: Any) -> str:
    """The configured data source id, or the KB's first one (as build_catalog does)."""
    if config.data_source_id:
        return config.data_source_id
    sources = agent.list_data_sources(knowledgeBaseId=config.knowledge_base_id)
    summaries = sources.get("dataSourceSummaries") or []
    if not summaries:
        raise BedrockIngestionError("The knowledge base has no data source.")
    return summaries[0]["dataSourceId"]


def has_job_in_flight(config: IngestConfig, agent: Any, data_source_id: str) -> bool:
    """True if Bedrock already has a STARTING/IN_PROGRESS ingestion job (fencing)."""
    resp = agent.list_ingestion_jobs(
        knowledgeBaseId=config.knowledge_base_id, dataSourceId=data_source_id
    )
    for job in resp.get("ingestionJobSummaries") or []:
        if job.get("status") in _IN_FLIGHT:
            return True
    return False


def start_and_wait(
    config: IngestConfig,
    *,
    agent: Any | None = None,
    sleep: Callable[[float], None] | None = None,
) -> str:
    """Start one ingestion job and poll until COMPLETE. Returns the final status.

    Raises BedrockIngestionError if the KB id is missing, a job is already in
    flight, the job fails, or the 1h cap is exceeded before completion.
    """
    if not config.knowledge_base_id:
        raise BedrockIngestionError("BEDROCK_KB_ID is not set.")
    agent = agent or boto3.client("bedrock-agent", region_name=config.region)
    nap = sleep or time.sleep

    ds_id = resolve_data_source_id(config, agent)
    if has_job_in_flight(config, agent, ds_id):
        raise BedrockIngestionError("A Bedrock ingestion job is already in progress.")

    started = agent.start_ingestion_job(
        knowledgeBaseId=config.knowledge_base_id, dataSourceId=ds_id
    )
    job_id = started["ingestionJob"]["ingestionJobId"]
    logger.info("bedrock: started ingestion job %s.", job_id)

    deadline = time.monotonic() + config.lock_timeout_min * 60
    while True:
        status = agent.get_ingestion_job(
            knowledgeBaseId=config.knowledge_base_id,
            dataSourceId=ds_id,
            ingestionJobId=job_id,
        )["ingestionJob"]["status"]
        if status in _TERMINAL_OK:
            logger.info("bedrock: ingestion job %s COMPLETE.", job_id)
            return status
        if status in _TERMINAL_BAD:
            raise BedrockIngestionError(f"Ingestion job {job_id} failed (status {status}).")
        if time.monotonic() > deadline:
            raise BedrockIngestionError(
                f"Ingestion job {job_id} did not complete within the {config.lock_timeout_min}m cap."
            )
        nap(config.ingestion_poll_seconds)
