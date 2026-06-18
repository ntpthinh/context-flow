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
import re
from pathlib import Path

from ...application.ports import TranscriptRepository
from ...domain.entities import QAPair, ToolCall, TranscriptInfo

_TOOL_INPUT_MAX = 300
_TITLE_MAX = 80
_AGENT_ID = re.compile(r"agentId:\s*([0-9A-Za-z]+)")


def _clean_title(text: str) -> str:
    """Collapse whitespace and truncate `text` for a one-line session label."""
    line = " ".join((text or "").split())
    return line[:_TITLE_MAX].rstrip()


def _summarize_tool_input(value: object) -> str:
    try:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    return text[:_TOOL_INPUT_MAX]


def _is_subagent_path(p: Path) -> bool:
    """True for a sub-agent transcript (``<session>/subagents/agent-*.jsonl``).

    These are not standalone sessions; they're reachable only through the ``Agent``/
    ``Task`` call that spawned them, so they must be excluded from session discovery.
    """
    return "subagents" in p.parts or p.name.startswith("agent-")


def _tool_result_text(block: dict) -> str:
    """Flatten a tool_result block's content to plain text."""
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict))
    return ""


def _make_tool_call(block: dict, agent_id: str) -> ToolCall:
    name = block.get("name", "tool")
    inp = block.get("input")
    subagent_type, description = "", ""
    if isinstance(inp, dict):
        subagent_type = inp.get("subagent_type", "") or ""
        description = inp.get("description", "") or ""
    return ToolCall(
        name=name,
        input_summary=_summarize_tool_input(inp),
        agent_id=agent_id if name in ("Agent", "Task") else "",
        subagent_type=subagent_type,
        description=description,
    )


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
    # System-injected user-role events aren't questions the user typed: `isMeta`
    # marks skill loads / harness notes. `origin` marks where the user-role event
    # came from — newer transcripts tag real typed prompts as {"kind": "human"},
    # while task notifications (e.g. the "◇ ultraplan …" status lines streamed in by
    # a background task) carry a non-human kind. Keep human prompts; drop the rest.
    # When `origin` is absent (older transcripts) the event is treated as a prompt.
    if event.get("isMeta"):
        return False
    origin = event.get("origin")
    if origin is not None:
        kind = origin.get("kind") if isinstance(origin, dict) else origin
        if kind != "human":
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
        infos = [
            self._info(p)
            for p in self._projects_dir.glob("**/*.jsonl")
            if not _is_subagent_path(p)
        ]
        infos.sort(key=lambda t: t.mtime, reverse=True)
        return infos

    def find(self, session_id: str) -> list[TranscriptInfo]:
        return [
            self._info(p)
            for p in sorted(self._projects_dir.glob(f"**/{session_id}.jsonl"))
            if not _is_subagent_path(p)
        ]

    def _info(self, p: Path) -> TranscriptInfo:
        cwd, title = self._head(p)
        return TranscriptInfo(p.stem, str(p), cwd, p.stat().st_mtime, self._project(p), title)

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
            tool_uses: list[dict] = []  # tool_use blocks, in call order
            agent_ids: dict[str, str] = {}  # tool_use_id → spawned sub-agent id
            model = ""
            j = i + 1
            while j < n and not _is_real_user_prompt(events[j]):
                ev = events[j]
                if ev.get("type") == "assistant":
                    text = _text(ev)
                    if text:
                        answer_parts.append(text)
                    model = ev.get("message", {}).get("model", model) or model
                # tool_use blocks live on assistant events; the matching tool_result
                # (carrying the sub-agent's `agentId`) comes back as a user event.
                for block in _blocks(ev.get("message", {})):
                    if block.get("type") == "tool_use":
                        tool_uses.append(block)
                    elif block.get("type") == "tool_result":
                        m = _AGENT_ID.search(_tool_result_text(block))
                        if m:
                            agent_ids[block.get("tool_use_id", "")] = m.group(1)
                j += 1

            tool_calls = tuple(
                _make_tool_call(b, agent_ids.get(b.get("id", ""), "")) for b in tool_uses
            )
            pairs.append(
                QAPair(
                    uuid=event.get("uuid", ""),
                    session_id=event.get("sessionId", ""),
                    cwd=event.get("cwd", ""),
                    question=_text(event),
                    # only Claude's final message — skip preambles like "I'll check …"
                    # and inter-tool narration that precede the substantive answer.
                    answer=(answer_parts[-1].strip() if answer_parts else ""),
                    timestamp=event.get("timestamp", ""),
                    model=model,
                    parent_uuid=prev_uuid,
                    tool_calls=tool_calls,
                )
            )
            prev_uuid = event.get("uuid", "")
            i = j
        return pairs

    def parse_subagent(self, parent_location: str, agent_id: str) -> list[QAPair]:
        """Parse the turns a sub-agent exchanged, from its own sidechain transcript.

        The file lives at ``<parent-dir>/<parent-stem>/subagents/agent-<agent_id>.jsonl``.
        Returns an empty list if it does not exist.
        """
        parent = Path(parent_location)
        sub = parent.parent / parent.stem / "subagents" / f"agent-{agent_id}.jsonl"
        if not sub.exists():
            return []
        return self.parse_pairs(str(sub))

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
    def _head(path: Path) -> tuple[str, str]:
        """Scan a transcript once for its cwd and a human title (first user prompt).

        Branch sessions open with an assistant summary and no user prompt; we fall
        back to that first assistant text so they still get a readable title.
        """
        cwd, title, first_text = "", "", ""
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
                    if not cwd and event.get("cwd"):
                        cwd = event["cwd"]
                    if not title and _is_real_user_prompt(event):
                        title = _text(event)
                    if not first_text and event.get("type") in ("user", "assistant"):
                        first_text = _text(event)
                    if cwd and title:
                        break
        except OSError:
            pass
        return cwd, _clean_title(title or first_text)
