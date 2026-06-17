"""Presenters — map domain entities to the JSON shapes clients consume.

Node/Edge are emitted in the frontend's contract (note `from`/`to` and camelCase
`sessionId`/`createdAt`). `x`/`y` are intentionally omitted — the frontend manages
layout. `source` is the internal click-through payload (full question/answer + where to
find the original conversation).
"""

from __future__ import annotations

from ..domain.adr import ADRDraft
from ..domain.entities import ConversationSource, Edge, Node, QAPair, SessionSummary


def node_to_dict(node: Node) -> dict:
    return {
        "id": node.id,
        "type": node.type,
        "label": node.label,
        "state": node.state,
        "refs": [
            {"messageId": r.message_id, "sessionId": r.session_id, "reason": r.reason}
            for r in node.refs
        ],
        "meta": node.meta,
        "sessionId": node.session_id,
        "createdAt": node.created_at,
        "updatedAt": node.updated_at,
        "origin": node.origin,
    }


def edge_to_dict(edge: Edge) -> dict:
    out = {
        "id": edge.id,
        "from": edge.from_id,
        "to": edge.to_id,
        "type": edge.type,
        "sessionId": edge.session_id,
        "createdAt": edge.created_at,
    }
    if edge.meta is not None:
        out["meta"] = edge.meta
    return out


def graph_to_dict(nodes: list[Node], edges: list[Edge]) -> dict:
    return {
        "nodes": [node_to_dict(n) for n in nodes],
        "edges": [edge_to_dict(e) for e in edges],
    }


def pair_to_dict(pair: QAPair) -> dict:
    """Raw conversation turn (used to show an un-indexed session's transcript)."""
    return {
        "uuid": pair.uuid,
        "question": pair.question,
        "answer": pair.answer,
        "model": pair.model,
        "tools": [{"name": t.name, "input": t.input_summary} for t in pair.tool_calls],
    }


def source_to_dict(source: ConversationSource) -> dict:
    return {
        "messageId": source.message_id,
        "sessionId": source.session_id,
        "cwd": source.cwd,
        "transcriptPath": source.transcript_path,
        "question": source.question,
        "answer": source.answer,
        "keyword": source.keyword,
        "description": source.description,
        "model": source.model,
        "createdAt": source.created_at,
    }


def adr_draft_to_dict(draft: ADRDraft, source_message_id: str) -> dict:
    """A prefilled ADR for the create form (the user reviews + edits before saving)."""
    return {
        "title": draft.title,
        "decision": draft.decision,
        "rationale": draft.rationale,
        "status": draft.status,
        "sourceMessageId": source_message_id,
    }


def session_to_dict(summary: SessionSummary) -> dict:
    return {
        "sessionId": summary.session_id,
        "cwd": summary.cwd,
        "project": summary.project,
        "title": summary.title,
        "mtime": summary.mtime,
        "indexed": summary.indexed,
        "nodes": summary.nodes,
    }
