"""Filesystem transcript repository.

Implements :class:`TranscriptRepository` over Claude Code's on-disk layout
(``<projects_dir>/<encoded-cwd>/<session-id>.jsonl``). Handles both discovery
(listing/finding transcripts) and JSONL parsing into Q→A pairs.

A *real user prompt* is a ``user`` event with a non-empty text block and no
``tool_result`` block (tool-result user events are the harness feeding output back to
the model, not questions). The answer is the assistant ``text`` that follows, up to the
next real prompt.
"""

from __future__ import annotations

import json
from pathlib import Path

from ...application.ports import TranscriptRepository
from ...domain.entities import QAPair, ToolCall, TranscriptInfo

_TOOL_INPUT_MAX = 300


def _summarize_tool_input(value: object) -> str:
    try:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    return text[:_TOOL_INPUT_MAX]


def _blocks(message: dict) -> list:
    content = message.get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return content
    return []


def _is_real_user_prompt(event: dict) -> bool:
    if event.get("type") != "user":
        return False
    blocks = _blocks(event.get("message", {}))
    if not blocks:
        return False
    has_text = any(b.get("type") == "text" and b.get("text", "").strip() for b in blocks)
    has_tool_result = any(b.get("type") == "tool_result" for b in blocks)
    return has_text and not has_tool_result


def _text(event: dict) -> str:
    return "\n".join(
        b.get("text", "") for b in _blocks(event.get("message", {})) if b.get("type") == "text"
    ).strip()


class FilesystemTranscriptRepository(TranscriptRepository):
    def __init__(self, projects_dir: Path) -> None:
        self._projects_dir = projects_dir

    # ── discovery ────────────────────────────────────────────────────────────

    def list_available(self) -> list[TranscriptInfo]:
        infos = [self._info(p) for p in self._projects_dir.glob("**/*.jsonl")]
        infos.sort(key=lambda t: t.mtime, reverse=True)
        return infos

    def find(self, session_id: str) -> list[TranscriptInfo]:
        return [
            self._info(p)
            for p in sorted(self._projects_dir.glob(f"**/{session_id}.jsonl"))
        ]

    def _info(self, p: Path) -> TranscriptInfo:
        return TranscriptInfo(
            p.stem, str(p), self._first_cwd(p), p.stat().st_mtime, self._project(p)
        )

    def _project(self, p: Path) -> str:
        """The project directory key: the path under projects_dir holding the file."""
        try:
            return str(p.parent.relative_to(self._projects_dir))
        except ValueError:
            return p.parent.name

    # ── parsing ──────────────────────────────────────────────────────────────

    def parse_pairs(self, location: str) -> list[QAPair]:
        events = self._load_events(location)
        pairs: list[QAPair] = []
        prev_uuid: str | None = None

        i, n = 0, len(events)
        while i < n:
            event = events[i]
            if not _is_real_user_prompt(event):
                i += 1
                continue

            answer_parts: list[str] = []
            tool_calls: list[ToolCall] = []
            model = ""
            j = i + 1
            while j < n and not _is_real_user_prompt(events[j]):
                ev = events[j]
                if ev.get("type") == "assistant":
                    text = _text(ev)
                    if text:
                        answer_parts.append(text)
                    model = ev.get("message", {}).get("model", model) or model
                    for block in _blocks(ev.get("message", {})):
                        if block.get("type") == "tool_use":
                            tool_calls.append(
                                ToolCall(
                                    name=block.get("name", "tool"),
                                    input_summary=_summarize_tool_input(block.get("input")),
                                )
                            )
                j += 1

            pairs.append(
                QAPair(
                    uuid=event.get("uuid", ""),
                    session_id=event.get("sessionId", ""),
                    cwd=event.get("cwd", ""),
                    question=_text(event),
                    answer="\n\n".join(answer_parts).strip(),
                    timestamp=event.get("timestamp", ""),
                    model=model,
                    parent_uuid=prev_uuid,
                    tool_calls=tuple(tool_calls),
                )
            )
            prev_uuid = event.get("uuid", "")
            i = j
        return pairs

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _load_events(location: str) -> list[dict]:
        events: list[dict] = []
        with open(location, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # tolerate a partially-written final line
        return events

    @staticmethod
    def _first_cwd(path: Path) -> str:
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get("cwd"):
                        return event["cwd"]
        except OSError:
            pass
        return ""
