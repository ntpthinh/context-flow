"""Stop-hook entry point.

Claude Code runs this synchronously and blocks the session until it exits, so it does
the minimum: read the hook JSON from stdin, spawn the ingest worker detached, exit 0.
The slow topic extraction happens in the detached worker — zero added session latency.

Registered in settings.json as: python -m context_flow.entrypoints.hook
"""

from __future__ import annotations

import json
import subprocess
import sys


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0

    transcript_path = payload.get("transcript_path")
    session_id = payload.get("session_id", "")
    if not transcript_path:
        return 0

    subprocess.Popen(
        [sys.executable, "-m", "context_flow.entrypoints.worker", transcript_path, session_id],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
