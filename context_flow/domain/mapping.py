"""Map a parsed Q→A pair + its topic into frontend graph elements.

Per pair we emit:
  - a ``message`` node (the conversational turn; carries provenance to navigate back),
  - a ``decision`` node (carries the extracted topic), and
  - a ``produces`` edge message→decision,
  - plus a ``next`` edge from the previous pair's message node (conversation flow),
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

from .classification import classify_origin
from .entities import ConversationSource, Edge, MessageRef, Node, QAPair, Topic
from .heuristics import extract_seed_entities
from .timeutil import iso_to_ms

PREVIEW_LEN = 80


def _seed_node_id(session_id: str, label: str) -> str:
    digest = hashlib.sha1(label.strip().lower().encode("utf-8")).hexdigest()[:12]
    return f"{session_id}:kb:{digest}"


def decision_node_id(message_id: str) -> str:
    return f"{message_id}:decision"


def message_id_of(node_id: str) -> str:
    """Resolve any node id back to its originating message id (for source lookup)."""
    suffix = ":decision"
    return node_id[: -len(suffix)] if node_id.endswith(suffix) else node_id


def build_graph(
    pair: QAPair,
    topic: Topic,
    *,
    updated_at_ms: int,
    transcript_path: str,
    fallback_session_id: str = "",
) -> tuple[list[Node], list[Edge], ConversationSource]:
    session_id = pair.session_id or fallback_session_id
    created = iso_to_ms(pair.timestamp)
    origin = classify_origin(pair.question)
    mid = pair.uuid
    did = decision_node_id(mid)
    ref = MessageRef(message_id=mid, session_id=session_id, reason="created")

    # message node label = short description of the question; decision node label = keyword.
    message_node = Node(
        id=mid,
        type="message",
        label=(topic.description or pair.question[:PREVIEW_LEN] or "message"),
        state="seed",
        refs=[ref],
        meta={
            "type": "message",
            "messageId": mid,
            "role": "user",
            "preview": pair.question[:PREVIEW_LEN],
            "description": topic.description,
        },
        session_id=session_id,
        created_at=created,
        updated_at=updated_at_ms,
        origin=origin,
    )
    decision_node = Node(
        id=did,
        type="decision",
        label=topic.keyword or "topic",
        state="seed",
        refs=[ref],
        meta={"type": "decision", "keyword": topic.keyword},
        session_id=session_id,
        created_at=created,
        updated_at=updated_at_ms,
        origin=origin,
    )

    nodes = [message_node, decision_node]
    edges = [
        Edge(
            id=f"{mid}->{did}:produces",
            from_id=mid,
            to_id=did,
            type="produces",
            session_id=session_id,
            created_at=created,
        )
    ]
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
    for i, call in enumerate(pair.tool_calls):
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
