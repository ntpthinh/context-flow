"""Build an Architecture Decision Record (ADR) into frontend graph elements.

An ADR captures a decision finalized in a working session. It is deliberately small:
just *what* was decided (``decision``) and *why* (``rationale``). It does not duplicate
the surrounding context as prose — instead the ADR node is **linked to the chat turn it
came from** (a ``produces`` edge), so "where it came from" is the conversation itself,
one click away. The full text lives in the node's ``meta`` (JSON-serialized to the
frontend as-is), so no separate source row is needed.
"""

from __future__ import annotations

from dataclasses import dataclass

from .entities import Edge, MessageRef, Node

# ADR lifecycle states (kept small and conventional).
ADR_STATUSES = ("proposed", "accepted", "superseded", "deprecated", "rejected")


@dataclass(frozen=True)
class ADRDraft:
    """A prefilled ADR proposed by the drafting agent, before the user confirms it."""

    title: str
    decision: str
    rationale: str = ""
    status: str = "accepted"


def build_adr(
    *,
    adr_id: str,
    session_id: str,
    title: str,
    decision: str,
    rationale: str = "",
    status: str = "accepted",
    created_at_ms: int,
    source_message_id: str | None = None,
) -> tuple[Node, Edge | None]:
    """Map ADR fields into an ``adr`` node and (optionally) a link to its source turn.

    The returned edge is non-``None`` only when ``source_message_id`` is given; callers
    decide whether to persist it (e.g. skip if the source turn isn't in the graph yet).
    """
    refs = (
        [MessageRef(message_id=source_message_id, session_id=session_id, reason="created")]
        if source_message_id
        else []
    )
    node = Node(
        id=adr_id,
        type="adr",
        label=title,
        state="understood",  # an ADR is a finalized, understood decision
        refs=refs,
        meta={
            "type": "adr",
            "title": title,
            "decision": decision,
            "rationale": rationale,
            "status": status,
            "sourceMessageId": source_message_id,
        },
        session_id=session_id,
        created_at=created_at_ms,
        updated_at=created_at_ms,
        origin="user",
    )

    edge: Edge | None = None
    if source_message_id:
        edge = Edge(
            id=f"{source_message_id}->{adr_id}:produces",
            from_id=source_message_id,
            to_id=adr_id,
            type="produces",
            session_id=session_id,
            created_at=created_at_ms,
            meta={"adr": True},
        )
    return node, edge
