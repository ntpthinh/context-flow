"""Invoke the local ``claude`` CLI for one-shot prompts (no API key).

Shared by the CLI-backed topic extractor and ADR drafter (which want a JSON object back)
and the branch summariser (which wants free text). Runs ``claude -p … --output-format
json`` and pulls the model's text out of the result envelope. This is the fallback used
whenever the Anthropic API key/SDK isn't available — heavier than the SDK (a subprocess
per call) but needs no key.
"""

from __future__ import annotations

import json
import shutil
import subprocess

_TIMEOUT_S = 120


def run_claude_text(prompt: str, model: str = "", timeout_s: int = _TIMEOUT_S) -> str:
    """Run ``claude -p`` and return the model's response text (the result envelope's text)."""
    binary = shutil.which("claude") or "claude"
    cmd = [binary, "-p", prompt, "--output-format", "json"]
    if model:
        cmd += ["--model", model]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or "claude CLI failed").strip()[:200])
    envelope = json.loads(proc.stdout)
    return envelope.get("result", "") if isinstance(envelope, dict) else ""


def parse_json_object(text: str) -> dict:
    """Best-effort: unwrap a ``json`` code fence and parse the first JSON object found."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        nl = text.find("\n")
        if nl != -1 and text[:nl].strip().lower() in ("json", ""):
            text = text[nl + 1 :]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        i, j = text.find("{"), text.rfind("}")
        if i != -1 and j > i:
            try:
                return json.loads(text[i : j + 1])
            except json.JSONDecodeError:
                return {}
        return {}


def run_claude_json(prompt: str, model: str = "", timeout_s: int = _TIMEOUT_S) -> dict:
    """Run ``claude -p`` and parse a JSON object out of its response."""
    return parse_json_object(run_claude_text(prompt, model, timeout_s))
