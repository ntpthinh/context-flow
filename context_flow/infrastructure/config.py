"""Settings — the single place configuration is resolved.

Resolution precedence: environment variable > persisted config file
(`~/.context-flow/config.json`) > built-in default. The persisted file is how a user
"changes the model": the CLI/HTTP write it, and every process (including each per-turn
hook worker) reads it on startup.

MVP supports Claude models only.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

# Selectable Claude models for extraction. Fable is intentionally excluded (org policy).
SUPPORTED_MODELS = (
    "claude-opus-4-8",
    "claude-opus-4-7",
    "claude-opus-4-6",
    "claude-sonnet-4-6",
    "claude-haiku-4-5",
)
# Topic extraction runs once per Q→A turn — a cheap, high-volume classification task — so
# the default is the lowest-cost model. Bump it (CLI/HTTP `/model`) for richer node labels.
DEFAULT_MODEL = "claude-haiku-4-5"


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


def _default_data_dir() -> Path:
    return Path(os.environ.get("CONTEXT_FLOW_HOME", Path.home() / ".context-flow"))


def config_path(data_dir: Path | None = None) -> Path:
    return (data_dir or _default_data_dir()) / "config.json"


def read_config(data_dir: Path | None = None) -> dict:
    """Read the persisted config file (empty dict if absent/unreadable)."""
    path = config_path(data_dir)
    if path.exists():
        try:
            return json.loads(path.read_text() or "{}")
        except json.JSONDecodeError:
            return {}
    return {}


def set_model(model: str, data_dir: Path | None = None) -> None:
    """Persist the chosen extraction model. Raises ValueError on an unsupported model."""
    if model not in SUPPORTED_MODELS:
        raise ValueError(
            f"unsupported model {model!r}; choose one of: {', '.join(SUPPORTED_MODELS)}"
        )
    cfg = read_config(data_dir)
    cfg["model"] = model
    path = config_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2) + "\n")


def from_env() -> Settings:
    data_dir = _default_data_dir()
    file_cfg = read_config(data_dir)

    model = os.environ.get("CONTEXT_FLOW_MODEL") or file_cfg.get("model") or DEFAULT_MODEL
    if model not in SUPPORTED_MODELS:
        model = DEFAULT_MODEL  # lenient at runtime; the setter validates strictly

    extractor = os.environ.get("CONTEXT_FLOW_EXTRACTOR") or file_cfg.get("extractor") or "claude"

    return Settings(
        data_dir=data_dir,
        db_path=Path(os.environ.get("CONTEXT_FLOW_DB", data_dir / "graph.db")),
        log_path=data_dir / "ingest.log",
        projects_dir=Path(
            os.environ.get("CONTEXT_FLOW_PROJECTS_DIR", Path.home() / ".claude" / "projects")
        ),
        model=model,
        extractor=extractor,
        host=os.environ.get("CONTEXT_FLOW_HOST", "127.0.0.1"),
        port=int(os.environ.get("CONTEXT_FLOW_PORT", "8765")),
    )
