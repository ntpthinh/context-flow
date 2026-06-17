"""Composition root — wires adapters into use cases.

This is the only place concrete adapters are constructed. The extraction wiring can be
rebuilt at runtime (`set_model`) so the model can change without restarting the process.
If the Claude extractor can't initialise (missing API key/SDK), we fall back to the
keyword extractor so capture degrades instead of failing.
"""

from __future__ import annotations

from ..adapters.persistence.sqlite_repository import SqliteGraphRepository
from ..adapters.topics.keyword import KeywordTopicExtractor
from ..adapters.transcripts.filesystem import FilesystemTranscriptRepository
from ..application.adr import CreateADR, DraftADR, ListADRs
from ..application.ports import ADRDrafter, TopicExtractor
from ..application.branch import BranchSession
from ..application.use_cases import (
    GetFullGraph,
    GetNodeSource,
    GetSessionConversation,
    GetSessionGraph,
    IndexAll,
    IndexSession,
    IngestTranscript,
    ListSessions,
    ReindexSession,
)
from .config import Settings


class Container:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.graph = SqliteGraphRepository(settings.db_path)
        self.transcripts = FilesystemTranscriptRepository(settings.projects_dir)

        self._extractor_name = settings.extractor
        self.model = settings.model
        self._wire_extraction(self.model)

        # Read-only use cases (independent of the extractor / model).
        self.list_sessions = ListSessions(self.transcripts, self.graph)
        self.get_session_graph = GetSessionGraph(self.graph)
        self.get_full_graph = GetFullGraph(self.graph)
        self.get_node_source = GetNodeSource(self.graph)
        self.get_conversation = GetSessionConversation(self.transcripts)
        self.branch_session = BranchSession(
            self.transcripts, self.graph, settings.projects_dir, settings.model
        )
        self.create_adr = CreateADR(self.graph)
        self.list_adrs = ListADRs(self.graph)
        self.draft_adr = DraftADR(self.graph, self._build_drafter(self._extractor_name, self.model))

    def set_model(self, model: str) -> None:
        """Re-wire extraction to use `model` (in-process). Persist separately via config."""
        self.model = model
        self._wire_extraction(model)

    def _wire_extraction(self, model: str) -> None:
        self.extractor = self._build_extractor(self._extractor_name, model)
        self.ingest = IngestTranscript(self.transcripts, self.extractor, self.graph)
        self.index_session = IndexSession(self.transcripts, self.ingest)
        self.index_all = IndexAll(self.transcripts, self.ingest)
        self.reindex_session = ReindexSession(self.transcripts, self.graph, self.ingest)

    @staticmethod
    def _build_extractor(name: str, model: str) -> TopicExtractor:
        """Build the configured extractor.

        ``keyword`` is the explicit offline extractor (no API key, used by tests).
        Everything else uses the Anthropic API (``ClaudeTopicExtractor``), which
        requires ``ANTHROPIC_API_KEY``. The Claude CLI is never used for extraction,
        and there is no silent keyword fallback — a missing key fails loudly.
        """
        if name == "keyword":
            return KeywordTopicExtractor()
        from ..adapters.topics.claude import ClaudeTopicExtractor

        return ClaudeTopicExtractor(model)

    @staticmethod
    def _build_drafter(name: str, model: str) -> ADRDrafter:
        """Build the ADR drafting agent (same selection rule as the extractor).

        ``keyword`` is the offline drafter (no API key, used by tests); everything else
        uses the Anthropic API (``ClaudeADRDrafter``).
        """
        if name == "keyword":
            from ..adapters.adr.keyword import KeywordADRDrafter

            return KeywordADRDrafter()
        from ..adapters.adr.claude import ClaudeADRDrafter

        return ClaudeADRDrafter(model)
