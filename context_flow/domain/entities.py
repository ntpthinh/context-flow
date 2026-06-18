"""Domain entities — pure, dependency-free.

`Node` and `Edge` mirror the frontend graph contract (only the fields we populate).
`QAPair`, `Topic`, and `ConversationSource` are internal to the backend: `QAPair` is
parsed from a transcript, `Topic` is what an extractor produces, and
`ConversationSource` is the provenance/content record that lets the UI navigate from a
node back to the original conversation.

The `Literal` types spell out the full frontend taxonomy for documentation even though
the backend currently emits one `message` node per turn (label = short topic), plus
`tool` nodes and `schema`/`service`/`api` KB seeds, joined by `next`/`produces`/
`references` edges.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

NodeType = Literal[
    "service",
    "schema",
    "api",
    "owner",  # linkable (KB)
    "decision",
    "assumption",
    "risk",  # analyzable
    "todo",  # trackable
    "message",
    "branch",
    "adr",  # conversation structure
    "tool",  # a tool call made while answering (hangs off its message node)
    "subagent",  # a sub-agent spawned via the Agent/Task tool (hangs off its message)
]
NodeState = Literal["seed", "fetching", "linked", "gap", "understood", "blocked"]
EdgeType = Literal[
    "next",
    "references",
    "produces",
    "delegates",  # a subagent node → the messages the sub-agent exchanged
    "branch_fork",
    "branch_return",
    "depends_on",
    "supersedes",
    "resolves",
    "owns",
]
RefReason = Literal["created", "mentioned", "resolved", "branched", "returned"]


# ── internal: parsed conversation ───────────────────────────────────────────


@dataclass(frozen=True)
class Topic:
    """What an extractor derives from a Q→A pair.

    Two fields: a single ``keyword`` that best describes the pair, and a short
    ``description`` of the question.
    """

    keyword: str
    description: str = ""


@dataclass(frozen=True)
class ToolCall:
    """A tool invocation made while answering a pair (e.g. Bash, Read, Write).

    When the tool is a sub-agent spawn (``Agent``/``Task``), ``agent_id`` links to the
    sub-agent's own transcript (``subagents/agent-<agent_id>.jsonl``) and
    ``subagent_type``/``description`` describe what it was asked to do.
    """

    name: str
    input_summary: str = ""
    agent_id: str = ""  # set for Agent/Task spawns: the sub-agent transcript id
    subagent_type: str = ""  # e.g. "general-purpose"
    description: str = ""  # the task description handed to the sub-agent

    @property
    def is_subagent(self) -> bool:
        """True when this call spawned a sub-agent (the Agent/Task tool)."""
        return self.name in ("Agent", "Task")


@dataclass(frozen=True)
class QAPair:
    """One question→answer pair parsed from a transcript."""

    uuid: str
    session_id: str
    cwd: str
    question: str
    answer: str
    timestamp: str  # ISO-8601 from the user-prompt event
    model: str
    parent_uuid: str | None
    tool_calls: tuple[ToolCall, ...] = ()  # tool calls made within the answer span


# ── frontend graph contract ───────────────────────────────────────────────


@dataclass(frozen=True)
class MessageRef:
    """A conversation message that created/mentioned/resolved a node."""

    message_id: str
    session_id: str
    reason: RefReason


@dataclass(frozen=True)
class Node:
    """A graph node (frontend `Node` shape; `x`/`y` are layout-only, not stored)."""

    id: str
    type: NodeType
    label: str
    state: NodeState
    refs: list[MessageRef]
    meta: dict[str, Any]
    session_id: str
    created_at: int  # epoch ms
    updated_at: int  # epoch ms
    origin: str = "user"  # "user" (real dialogue) | "command" (slash-command/system)


@dataclass(frozen=True)
class Edge:
    """A graph edge (frontend `Edge` shape; `from`/`to` are node ids)."""

    id: str
    from_id: str
    to_id: str
    type: EdgeType
    session_id: str
    created_at: int  # epoch ms
    meta: dict[str, Any] | None = None


# ── internal: navigation/provenance ─────────────────────────────────────────


@dataclass(frozen=True)
class ConversationSource:
    """Original content behind a node, for click-through back to the conversation."""

    message_id: str
    session_id: str
    cwd: str
    transcript_path: str
    question: str
    answer: str
    keyword: str
    description: str
    model: str
    created_at: int  # epoch ms


# ── views ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TranscriptInfo:
    """A transcript discovered on disk (location is an opaque locator).

    ``project`` is the on-disk project directory the transcript lives in (the
    stable grouping key); ``cwd`` is the working directory read from inside the
    transcript and may be empty when the transcript never recorded one.
    """

    session_id: str
    location: str
    cwd: str
    mtime: float
    project: str = ""
    title: str = ""  # human label (first user prompt), for display instead of the id


@dataclass(frozen=True)
class SessionSummary:
    """A session listing entry: discovered on disk + whether it is indexed."""

    session_id: str
    cwd: str
    mtime: float
    indexed: bool
    nodes: int
    project: str = ""
    title: str = ""
