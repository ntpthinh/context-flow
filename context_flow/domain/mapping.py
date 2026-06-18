"""Map a parsed Q→A pair + its topic into frontend graph elements.

One node per pair: a single ``message`` node represents the whole question→answer turn.
Its ``label`` is the extracted short topic (a few words drawn from *both* question and
answer); the full Q/A text lives in the source store for click-through. We also emit:
  - a ``next`` edge from the previous pair's message node (conversation flow),
  - a ``tool`` node per tool call made while answering (``produces`` edge, hidden in the
    UI until the message node is clicked), and
  - a seed KB node (``schema``/``service``/``api``) per recognised backticked token
    (``references`` edge), left in ``seed`` state for a later grounding pass.

Node/edge ids are derived deterministically (prompt uuid for the turn; content-addressed
per session for KB seeds) so the whole mapping is idempotent: re-running yields identical
ids and storage de-dupes on them.
"""

from __future__ import annotations

import hashlib
import re

from .classification import classify_origin
from .entities import ConversationSource, Edge, MessageRef, Node, QAPair, Topic
from .heuristics import extract_seed_entities
from .timeutil import iso_to_ms

PREVIEW_LEN = 80
_TOOL_SUFFIX = re.compile(r":tool:\d+$")


def _seed_node_id(session_id: str, label: str) -> str:
    digest = hashlib.sha1(label.strip().lower().encode("utf-8")).hexdigest()[:12]
    return f"{session_id}:kb:{digest}"


def subagent_node_id(session_id: str, agent_id: str) -> str:
    """Deterministic id for a sub-agent node (keyed by its transcript id)."""
    return f"{session_id}:agent:{agent_id}"


def _subagent_label(call) -> str:  # call: ToolCall
    parts = [call.subagent_type or "agent"]
    if call.description:
        parts.append(call.description)
    return " · ".join(parts)[:PREVIEW_LEN]


def message_id_of(node_id: str) -> str:
    """Resolve a node id back to its originating message id (for source lookup).

    The turn node *is* the message (id == prompt uuid). Tool nodes carry a ``:tool:N``
    suffix; strip it so a tool's source resolves to its message. (``:decision`` is kept
    for backward-compatibility with any graphs built before the single-node model.)
    """
    if node_id.endswith(":decision"):
        return node_id[: -len(":decision")]
    return _TOOL_SUFFIX.sub("", node_id)


def build_graph(
    pair: QAPair,
    topic: Topic,
    *,
    updated_at_ms: int,
    transcript_path: str,
    fallback_session_id: str = "",
    subagent_id: str = "",
) -> tuple[list[Node], list[Edge], ConversationSource]:
    """Map one Q→A pair into graph elements.

    When ``subagent_id`` is set, the turn is one a sub-agent exchanged: the message node
    is tagged with ``meta.subagentId`` so the viewer nests it under that sub-agent rather
    than placing it on the main conversation timeline.
    """
    session_id = pair.session_id or fallback_session_id
    created = iso_to_ms(pair.timestamp)
    origin = classify_origin(pair.question)
    mid = pair.uuid
    ref = MessageRef(message_id=mid, session_id=session_id, reason="created")

    # one node per turn; label = the short topic (a few words from question + answer).
    label = topic.keyword or (topic.description or pair.question)[:PREVIEW_LEN] or "message"
    meta = {
        "type": "message",
        "messageId": mid,
        "role": "user",
        "topic": topic.keyword,
        "description": topic.description,
        "preview": pair.question[:PREVIEW_LEN],
    }
    if subagent_id:
        meta["subagentId"] = subagent_id
    message_node = Node(
        id=mid,
        type="message",
        label=label,
        state="seed",
        refs=[ref],
        meta=meta,
        session_id=session_id,
        created_at=created,
        updated_at=updated_at_ms,
        origin=origin,
    )

    nodes = [message_node]
    edges: list[Edge] = []
    if pair.parent_uuid:
        edges.append(
            Edge(
                id=f"{pair.parent_uuid}->{mid}:next",
                from_id=pair.parent_uuid,
                to_id=mid,
                type="next",
                session_id=session_id,
                created_at=created,
            )
        )

    # tool calls → hidden `tool` nodes hung off the message (deterministic per pair).
    # Sub-agent spawns (Agent/Task) become a richer `subagent` node instead, keyed by
    # the sub-agent's transcript id so the nested conversation can attach to it.
    for i, call in enumerate(pair.tool_calls):
        if call.is_subagent and call.agent_id:
            sid = subagent_node_id(session_id, call.agent_id)
            nodes.append(
                Node(
                    id=sid,
                    type="subagent",
                    label=_subagent_label(call),
                    state="linked",
                    refs=[ref],
                    meta={
                        "type": "subagent",
                        "agentId": call.agent_id,
                        "subagentType": call.subagent_type,
                        "description": call.description,
                        "input": call.input_summary,
                    },
                    session_id=session_id,
                    created_at=created,
                    updated_at=updated_at_ms,
                    origin=origin,
                )
            )
            edges.append(
                Edge(
                    id=f"{mid}->{sid}:produces",
                    from_id=mid,
                    to_id=sid,
                    type="produces",
                    session_id=session_id,
                    created_at=created,
                )
            )
            continue
        tid = f"{mid}:tool:{i}"
        nodes.append(
            Node(
                id=tid,
                type="tool",
                label=call.name or "tool",
                state="linked",
                refs=[ref],
                meta={"type": "tool", "name": call.name, "input": call.input_summary},
                session_id=session_id,
                created_at=created,
                updated_at=updated_at_ms,
                origin=origin,
            )
        )
        edges.append(
            Edge(
                id=f"{mid}->{tid}:produces",
                from_id=mid,
                to_id=tid,
                type="produces",
                session_id=session_id,
                created_at=created,
            )
        )

    # backticked KB references → seed nodes (content-addressed, shared within a session).
    for label, node_type in extract_seed_entities(pair.question, pair.answer):
        kid = _seed_node_id(session_id, label)
        nodes.append(
            Node(
                id=kid,
                type=node_type,
                label=label,
                state="seed",
                refs=[MessageRef(message_id=mid, session_id=session_id, reason="mentioned")],
                meta={"type": node_type, "label": label},
                session_id=session_id,
                created_at=created,
                updated_at=updated_at_ms,
                origin=origin,
            )
        )
        edges.append(
            Edge(
                id=f"{mid}->{kid}:references",
                from_id=mid,
                to_id=kid,
                type="references",
                session_id=session_id,
                created_at=created,
            )
        )

    source = ConversationSource(
        message_id=mid,
        session_id=session_id,
        cwd=pair.cwd,
        transcript_path=transcript_path,
        question=pair.question,
        answer=pair.answer,
        keyword=topic.keyword,
        description=topic.description,
        model=pair.model,
        created_at=created,
    )
    return nodes, edges, source
