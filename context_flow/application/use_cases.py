"""Use cases — application orchestration. Depend only on domain + ports."""

from __future__ import annotations

import logging
import time

from ..domain.entities import Edge, Node, QAPair, SessionSummary, Topic
from ..domain.mapping import build_graph, message_id_of, subagent_node_id
from .ports import GraphRepository, TopicExtractor, TranscriptRepository

log = logging.getLogger("context_flow")


class IngestTranscript:
    """Parse a transcript and persist graph elements for each new Q→A pair."""

    def __init__(
        self,
        transcripts: TranscriptRepository,
        extractor: TopicExtractor,
        graph: GraphRepository,
    ) -> None:
        self._transcripts = transcripts
        self._extractor = extractor
        self._graph = graph

    def execute(self, location: str, fallback_session_id: str = "") -> int:
        pairs = self._transcripts.parse_pairs(location)
        now_ms = int(time.time() * 1000)
        written = 0
        for pair in pairs:
            if not pair.uuid or self._graph.node_exists(pair.uuid):
                continue
            self._ingest_pair(pair, now_ms, location, fallback_session_id)
            written += 1
            # nest each spawned sub-agent's own conversation under its subagent node.
            for call in pair.tool_calls:
                if call.is_subagent and call.agent_id:
                    self._ingest_subagent(
                        pair, call.agent_id, now_ms, location, fallback_session_id
                    )
        return written

    def _topic(self, pair: QAPair) -> Topic:
        try:
            return self._extractor.extract(pair.question, pair.answer)
        except Exception as exc:
            log.warning("topic extraction failed for %s: %s", pair.uuid, exc)
            return Topic(keyword="unclassified", description="")

    def _ingest_pair(
        self, pair: QAPair, now_ms: int, location: str, fallback: str, subagent_id: str = ""
    ) -> None:
        nodes, edges, source = build_graph(
            pair,
            self._topic(pair),
            updated_at_ms=now_ms,
            transcript_path=location,
            fallback_session_id=fallback,
            subagent_id=subagent_id,
        )
        self._graph.save_source(source)
        for node in nodes:
            self._graph.add_node(node)
        for edge in edges:
            self._graph.add_edge(edge)

    def _ingest_subagent(
        self, parent: QAPair, agent_id: str, now_ms: int, location: str, fallback: str
    ) -> None:
        """Index the turns a sub-agent exchanged, hung off its subagent node."""
        inner = self._transcripts.parse_subagent(location, agent_id)
        if not inner:
            return
        session_id = parent.session_id or fallback
        sid_node = subagent_node_id(session_id, agent_id)
        for k, ip in enumerate(inner):
            if not ip.uuid:
                continue
            if not self._graph.node_exists(ip.uuid):
                self._ingest_pair(ip, now_ms, location, fallback, subagent_id=sid_node)
            # link the sub-agent node to the first turn it exchanged (idempotent).
            if k == 0:
                self._graph.add_edge(
                    Edge(
                        id=f"{sid_node}->{ip.uuid}:delegates",
                        from_id=sid_node,
                        to_id=ip.uuid,
                        type="delegates",
                        session_id=session_id,
                        created_at=now_ms,
                    )
                )


class IndexSession:
    """Index one session by id (process + persist). Returns new pairs, or -1 if absent."""

    def __init__(self, transcripts: TranscriptRepository, ingest: IngestTranscript) -> None:
        self._transcripts = transcripts
        self._ingest = ingest

    def execute(self, session_id: str) -> int:
        infos = self._transcripts.find(session_id)
        if not infos:
            return -1
        return sum(self._ingest.execute(i.location, session_id) for i in infos)


class ReindexSession:
    """Clear a session's graph and re-extract it (e.g. after switching the model).

    Unlike `IndexSession` (idempotent — skips stored pairs), this deletes the session's
    nodes/edges/sources first, so every pair is re-extracted with the current extractor.
    Returns re-extracted pairs, or -1 if the session has no transcript.
    """

    def __init__(
        self,
        transcripts: TranscriptRepository,
        graph: GraphRepository,
        ingest: IngestTranscript,
    ) -> None:
        self._transcripts = transcripts
        self._graph = graph
        self._ingest = ingest

    def execute(self, session_id: str) -> int:
        infos = self._transcripts.find(session_id)
        if not infos:
            return -1
        self._graph.delete_session(session_id)
        return sum(self._ingest.execute(i.location, session_id) for i in infos)


class IndexAll:
    """Index every transcript on disk. Returns (session_id, new_pairs) per transcript."""

    def __init__(self, transcripts: TranscriptRepository, ingest: IngestTranscript) -> None:
        self._transcripts = transcripts
        self._ingest = ingest

    def execute(self) -> list[tuple[str, int]]:
        return [
            (info.session_id, self._ingest.execute(info.location, info.session_id))
            for info in self._transcripts.list_available()
        ]


class ListSessions:
    """List on-disk sessions annotated with indexed status."""

    def __init__(self, transcripts: TranscriptRepository, graph: GraphRepository) -> None:
        self._transcripts = transcripts
        self._graph = graph

    def execute(self) -> list[SessionSummary]:
        counts = self._graph.counts_by_session()
        return [
            SessionSummary(
                session_id=t.session_id,
                cwd=t.cwd,
                mtime=t.mtime,
                indexed=t.session_id in counts,
                nodes=counts.get(t.session_id, 0),
                project=t.project,
                title=t.title,
            )
            for t in self._transcripts.list_available()
        ]


class GetSessionGraph:
    """Return the nodes + edges for one session (the renderer's read API).

    `origins` filters which turns to include: e.g. `("user",)` for real dialogue only,
    `None` for everything, `("command",)` for just command/system turns.
    """

    def __init__(self, graph: GraphRepository) -> None:
        self._graph = graph

    def execute(
        self, session_id: str, origins: tuple[str, ...] | None = None
    ) -> tuple[list[Node], list[Edge]]:
        return (
            self._graph.list_nodes(session_id, origins),
            self._graph.list_edges(session_id, origins),
        )


class GetFullGraph:
    """Return every node + edge across all sessions (sessions can be linked)."""

    def __init__(self, graph: GraphRepository) -> None:
        self._graph = graph

    def execute(self, origins: tuple[str, ...] | None = None) -> tuple[list[Node], list[Edge]]:
        return self._graph.all_nodes(origins), self._graph.all_edges(origins)


class GetNodeSource:
    """Resolve a node id back to its original conversation content (click-through)."""

    def __init__(self, graph: GraphRepository) -> None:
        self._graph = graph

    def execute(self, node_id: str):  # -> ConversationSource | None
        return self._graph.get_source(message_id_of(node_id))


class GetSessionConversation:
    """Parse a session's transcript into Q→A pairs, independent of indexing.

    Lets the viewer show the raw conversation for a session that hasn't been
    indexed yet (no graph nodes exist for it).
    """

    def __init__(self, transcripts: TranscriptRepository) -> None:
        self._transcripts = transcripts

    def execute(self, session_id: str):  # -> list[QAPair] | None
        infos = self._transcripts.find(session_id)
        if not infos:
            return None
        return self._transcripts.parse_pairs(infos[0].location)
