"""Put the sibling `app/` directory on sys.path so the worker can reuse the
app's flat-imported modules (config, db, isbn, observability, models, tools).

Import this FIRST — `from . import _app_path  # noqa: F401` — in any worker
module before it does a flat `from isbn import ...` / `from config import ...`.
Same cross-package trick `db/build_catalog_from_kb.py` already uses.

The worker's own modules import each other with RELATIVE imports
(`from .config import IngestConfig`), so there is no clash between the worker's
`config.py`/`models.py` and the app's — flat names resolve to `app/`, dotted
names to the `worker` package.
"""
from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
if APP_DIR.is_dir() and str(APP_DIR) not in sys.path:
    # Front of the path: the app's modules own the flat names (config, models, …).
    sys.path.insert(0, str(APP_DIR))
