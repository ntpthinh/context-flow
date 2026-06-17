"""Register (or remove) the context-flow Stop hook in ~/.claude/settings.json.

The Stop event ignores matchers and fires once per assistant turn. We register a command
that sets PYTHONPATH to this repo root so ``-m context_flow.entrypoints.hook`` resolves no
matter which project the session runs in (no pip install required). Existing hooks are
preserved; re-running is idempotent.

Usage:
  python scripts/install_hook.py                       # install (uses ambient extractor)
  python scripts/install_hook.py --extractor keyword   # install, pin keyword mode (no API key)
  python scripts/install_hook.py --uninstall           # remove our hook
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = Path.home() / ".claude" / "settings.json"
MARKER = "context_flow.entrypoints.hook"


def _command(extractor: str | None) -> str:
    parts: list[str] = []
    if extractor:
        parts.append(f"CONTEXT_FLOW_EXTRACTOR={shlex.quote(extractor)}")
    parts.append(f"PYTHONPATH={shlex.quote(str(REPO_ROOT))}")
    parts.append(shlex.quote(sys.executable))
    parts.append("-m context_flow.entrypoints.hook")
    return " ".join(parts)


def _load() -> dict:
    if SETTINGS_PATH.exists():
        return json.loads(SETTINGS_PATH.read_text() or "{}")
    return {}


def _write(settings: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2) + "\n")


def install(extractor: str | None) -> None:
    command = _command(extractor)
    settings = _load()
    stop_entries = settings.setdefault("hooks", {}).setdefault("Stop", [])

    for entry in stop_entries:
        for hook in entry.get("hooks", []):
            if MARKER in hook.get("command", ""):
                hook["command"] = command  # refresh (repo moved / extractor changed)
                _write(settings)
                print(f"Refreshed context-flow Stop hook in {SETTINGS_PATH}")
                return

    stop_entries.append({"hooks": [{"type": "command", "command": command}]})
    _write(settings)
    print(f"Installed context-flow Stop hook in {SETTINGS_PATH}")


def uninstall() -> None:
    settings = _load()
    stop_entries = settings.get("hooks", {}).get("Stop", [])
    kept = [
        entry
        for entry in stop_entries
        if not any(MARKER in h.get("command", "") for h in entry.get("hooks", []))
    ]
    if "hooks" in settings:
        if kept:
            settings["hooks"]["Stop"] = kept
        else:
            settings["hooks"].pop("Stop", None)
        if not settings["hooks"]:
            settings.pop("hooks", None)
    _write(settings)
    print(f"Removed context-flow Stop hook from {SETTINGS_PATH}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="install_hook")
    parser.add_argument(
        "--extractor",
        choices=["claude", "keyword"],
        default=None,
        help="pin the extractor in the hook command (default: ambient env)",
    )
    parser.add_argument("--uninstall", action="store_true", help="remove the hook")
    args = parser.parse_args(argv)
    if args.uninstall:
        uninstall()
    else:
        install(args.extractor)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
