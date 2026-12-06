"""Worker entrypoint.

    python -m worker            # schedule loop: run, sleep (cadence), repeat
    python -m worker --once     # a single sync run, then exit (for testing/cron)

Opens the shared DB pool (app/db.py) for the process, then drives
`pipeline.run_sync`. Structured logs go to stdout (JSON) via the app's
observability module and, when configured, to CloudWatch.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time

from . import _app_path  # noqa: F401
from db import pool  # app/db.py — shared psycopg pool (opened here for the worker)

from .config import IngestConfig
from .pipeline import run_sync


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="worker", description="Book Recommender ingestion worker.")
    parser.add_argument("--once", action="store_true", help="run a single sync and exit")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    config = IngestConfig.from_env()

    pool.open()
    try:
        if args.once:
            run_sync(config)
            return 0
        _loop(config)
        return 0
    finally:
        pool.close()


def _loop(config: IngestConfig) -> None:
    """Schedule loop: run a sync, then sleep for the cadence, forever."""
    logging.getLogger(__name__).info(
        "worker: starting schedule loop (every %ss). Ctrl-C to stop.", config.cadence_seconds
    )
    while True:
        try:
            run_sync(config)
        except Exception:  # a run should never kill the loop
            logging.getLogger(__name__).exception("worker: run_sync crashed; continuing")
        try:
            time.sleep(config.cadence_seconds)
        except KeyboardInterrupt:
            logging.getLogger(__name__).info("worker: stopped.")
            return


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
