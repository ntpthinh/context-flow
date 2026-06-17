"""One-off backfill: index every existing Claude Code transcript.

Thin wrapper around `context-flow index --all`. Idempotent; set
CONTEXT_FLOW_EXTRACTOR=keyword to backfill without spending API tokens.

Usage: python scripts/backfill.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from context_flow.entrypoints.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["index", "--all"]))
