"""Settings — the single place environment configuration is read."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    db_path: Path
    log_path: Path
    projects_dir: Path
    model: str
    extractor: str
    host: str
    port: int


def from_env() -> Settings:
    data_dir = Path(os.environ.get("CONTEXT_FLOW_HOME", Path.home() / ".context-flow"))
    return Settings(
        data_dir=data_dir,
        db_path=Path(os.environ.get("CONTEXT_FLOW_DB", data_dir / "graph.db")),
        log_path=data_dir / "ingest.log",
        projects_dir=Path(
            os.environ.get("CONTEXT_FLOW_PROJECTS_DIR", Path.home() / ".claude" / "projects")
        ),
        model=os.environ.get("CONTEXT_FLOW_MODEL", "claude-opus-4-8"),
        extractor=os.environ.get("CONTEXT_FLOW_EXTRACTOR", "claude"),
        host=os.environ.get("CONTEXT_FLOW_HOST", "127.0.0.1"),
        port=int(os.environ.get("CONTEXT_FLOW_PORT", "8765")),
    )
