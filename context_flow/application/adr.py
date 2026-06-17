"""ADR use cases — record and list a session's Architecture Decision Records.

`CreateADR` persists a decision finalized in a session (with provenance back to the
turn it came from); `ListADRs` returns every ADR recorded for a session. Both depend
only on the :class:`GraphRepository` port — ADRs are just ``adr`` nodes in the graph.
"""

from __future__ import annotations

import time
import uuid

from ..domain.adr import ADR_STATUSES, build_adr
from ..domain.entities import Node
from .ports import GraphRepository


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
        context: str = "",
        consequences: str = "",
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
            context=(context or "").strip(),
            consequences=(consequences or "").strip(),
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
