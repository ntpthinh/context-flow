"""Ingest worker — runs detached from the Stop hook.

Usage: python -m context_flow.entrypoints.worker <transcript_path> <session_id>
"""

from __future__ import annotations

import sys

from ..infrastructure.config import from_env
from ..infrastructure.container import Container
from ..infrastructure.logging import configure_file_logging


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) < 2:
        print(
            "usage: python -m context_flow.entrypoints.worker <transcript_path> <session_id>",
            file=sys.stderr,
        )
        return 2

    settings = from_env()
    log = configure_file_logging(settings.log_path)
    location, session_id = argv[0], argv[1]
    try:
        written = Container(settings).ingest.execute(location, session_id)
        if written:
            log.info("session %s: %d new pair(s) from %s", session_id, written, location)
    except Exception as exc:
        log.exception("ingest failed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
