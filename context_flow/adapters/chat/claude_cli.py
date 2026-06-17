"""Interactive chat — drives the local ``claude`` CLI and streams its output.

This powers the viewer's chat pane: it runs ``claude -p --output-format stream-json`` to
continue (or start) a real Claude Code session, yielding the CLI's NDJSON events as they
arrive. Because it's the real CLI, the conversation lands in the normal transcript on
disk, so the existing index/extraction pipeline can fold it into the graph afterwards.

Stdlib + the ``claude`` binary only — no API key. The *chat* uses the user's default
Claude model (capable), separate from the cheap *extraction* model.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path


def build_command(session_id: str | None, prompt: str, transcript_exists: bool) -> tuple[list[str], str]:
    """Build the ``claude -p`` argv. Resume an existing session, else create one with a
    known id so the graph and the real session stay in sync. Returns (argv, session_id)."""
    claude = shutil.which("claude") or "claude"
    cmd = [
        claude, "-p", prompt,
        "--output-format", "stream-json",
        "--verbose",
        "--dangerously-skip-permissions",
    ]
    if session_id:
        sid = session_id
        cmd += (["--resume", sid] if transcript_exists else ["--session-id", sid])
    else:
        sid = str(uuid.uuid4())
        cmd += ["--session-id", sid]
    return cmd, sid


def stream(cmd: list[str], cwd: str) -> Iterator[str]:
    """Run the command and yield its stdout lines (NDJSON), then a final marker on error."""
    work_dir = cwd if cwd and os.path.isdir(cwd) else os.path.expanduser("~")
    try:
        proc = subprocess.Popen(
            cmd, cwd=work_dir,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, env=os.environ.copy(),
        )
    except OSError as exc:
        yield '{"type":"error","message":%r}' % f"failed to launch claude: {exc}"
        return
    try:
        for line in proc.stdout:
            line = line.rstrip("\n")
            if line:
                yield line
        proc.wait()
        if proc.returncode:
            err = (proc.stderr.read() or "").strip()
            import json
            yield json.dumps({"type": "error", "message": err or f"claude exited {proc.returncode}"})
    except (BrokenPipeError, ConnectionResetError):
        proc.kill()
