"""ADR use cases — draft, record, and list a session's decision records.

ADRs are just ``adr`` nodes in the graph, linked to the conversation turn they came from.
`DraftADR` uses the drafting agent to prefill a record from a turn (so the user reviews
rather than writes); `CreateADR` persists the confirmed record; `ListADRs` returns a
session's records. All depend only on ports.
"""

from __future__ import annotations

import time
import uuid

from ..domain.adr import ADR_STATUSES, ADRDraft, build_adr
from ..domain.entities import Node
from ..domain.mapping import message_id_of
from .ports import ADRDrafter, GraphRepository


class DraftADR:
    """Prefill an ADR from the turn it came from, using the drafting agent.

    Returns an :class:`ADRDraft` for the user to review and edit — it does not persist
    anything. Raises ``ValueError`` if the turn has no stored conversation source (i.e.
    the session hasn't been indexed yet).
    """

    def __init__(self, graph: GraphRepository, drafter: ADRDrafter) -> None:
        self._graph = graph
        self._drafter = drafter

    def execute(self, source_message_id: str) -> ADRDraft:
        if not source_message_id:
            raise ValueError("source_message_id is required")
        source = self._graph.get_source(message_id_of(source_message_id))
        if source is None:
            raise ValueError(
                f"no conversation source for {source_message_id!r} — index the session first"
            )
        d = self._drafter.draft(source.question, source.answer)
        title = (d.title or source.keyword or "Decision").strip()[:120]
        return ADRDraft(
            title=title,
            decision=d.decision.strip(),
            rationale=d.rationale.strip(),
            status=d.status if d.status in ADR_STATUSES else "accepted",
        )


class CreateADR:
    """Record one ADR (an ``adr`` node) for a session, optionally linked to a turn."""

    def __init__(self, graph: GraphRepository) -> None:
        self._graph = graph

    def execute(
        self,
        session_id: str,
        title: str,
        decision: str,
        *,
        rationale: str = "",
        status: str = "accepted",
        source_message_id: str | None = None,
    ) -> Node:
        if not session_id:
            raise ValueError("session_id is required")
        if not (title or "").strip():
            raise ValueError("title is required")
        if not (decision or "").strip():
            raise ValueError("decision is required")
        if status not in ADR_STATUSES:
            raise ValueError(f"status must be one of {', '.join(ADR_STATUSES)}")

        now_ms = int(time.time() * 1000)
        node, edge = build_adr(
            adr_id=f"adr-{uuid.uuid4()}",
            session_id=session_id,
            title=title.strip(),
            decision=decision.strip(),
            rationale=(rationale or "").strip(),
            status=status,
            created_at_ms=now_ms,
            source_message_id=source_message_id or None,
        )
        self._graph.add_node(node)
        # Only link to the source turn if it actually exists in the graph (indexed);
        # the ADR keeps its provenance in `refs`/`meta` regardless.
        if edge is not None and self._graph.node_exists(edge.from_id):
            self._graph.add_edge(edge)
        return node


class ListADRs:
    """Return every ADR recorded for a session (newest first)."""

    def __init__(self, graph: GraphRepository) -> None:
        self._graph = graph

    def execute(self, session_id: str) -> list[Node]:
        nodes = [n for n in self._graph.list_nodes(session_id, None) if n.type == "adr"]
        return sorted(nodes, key=lambda n: n.created_at, reverse=True)
