"""Ports — the interfaces the application depends on.

Adapters (SQLite, the Claude SDK, the filesystem) implement these. The application
and domain layers never import a concrete adapter, only these abstractions.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..domain.adr import ADRDraft
from ..domain.entities import (
    ConversationSource,
    Edge,
    Node,
    QAPair,
    Topic,
    TranscriptInfo,
)


class TopicExtractor(ABC):
    """Identifies the main topic of a Q→A pair. Implementations are swappable."""

    @abstractmethod
    def extract(self, question: str, answer: str) -> Topic: ...


class ADRDrafter(ABC):
    """Drafts a decision record from a conversation turn. Implementations are swappable."""

    @abstractmethod
    def draft(self, question: str, answer: str) -> ADRDraft: ...


class TranscriptRepository(ABC):
    """Reads Claude Code session transcripts from wherever they live."""

    @abstractmethod
    def list_available(self) -> list[TranscriptInfo]: ...

    @abstractmethod
    def find(self, session_id: str) -> list[TranscriptInfo]: ...

    @abstractmethod
    def parse_pairs(self, location: str) -> list[QAPair]: ...

    @abstractmethod
    def parse_subagent(self, parent_location: str, agent_id: str) -> list[QAPair]:
        """Parse the turns a sub-agent exchanged, from its sidechain transcript."""


class GraphRepository(ABC):
    """Stores and serves the node/edge graph plus per-node source provenance."""

    @abstractmethod
    def node_exists(self, node_id: str) -> bool: ...

    @abstractmethod
    def add_node(self, node: Node) -> bool:
        """Insert a node; return True if newly inserted (idempotent on id)."""

    @abstractmethod
    def add_edge(self, edge: Edge) -> bool:
        """Insert an edge; return True if newly inserted (idempotent on id)."""

    @abstractmethod
    def save_source(self, source: ConversationSource) -> None: ...

    @abstractmethod
    def delete_session(self, session_id: str) -> None:
        """Remove all nodes, edges, and sources for a session (for re-indexing)."""

    @abstractmethod
    def get_source(self, message_id: str) -> ConversationSource | None: ...

    @abstractmethod
    def list_nodes(self, session_id: str, origins: tuple[str, ...] | None = None) -> list[Node]: ...

    @abstractmethod
    def list_edges(self, session_id: str, origins: tuple[str, ...] | None = None) -> list[Edge]: ...

    @abstractmethod
    def all_nodes(self, origins: tuple[str, ...] | None = None) -> list[Node]: ...

    @abstractmethod
    def all_edges(self, origins: tuple[str, ...] | None = None) -> list[Edge]: ...

    @abstractmethod
    def counts_by_session(self) -> dict[str, int]: ...
