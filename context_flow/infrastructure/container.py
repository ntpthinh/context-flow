"""Composition root — wires adapters into use cases.

This is the only place concrete adapters are constructed. The extraction wiring can be
rebuilt at runtime (`set_model`) so the model can change without restarting the process.

LLM-backed steps (topic extraction, ADR drafting) prefer the Anthropic API, but when it
isn't available (no `ANTHROPIC_API_KEY` or the SDK can't import) they fall back to the
local `claude` CLI instead of failing — so capture works without an API key. `keyword`
is the explicit offline path (no LLM at all); `claude-cli` forces the CLI.
"""

from __future__ import annotations

import os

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
    def _anthropic_available() -> bool:
        """True only if the Anthropic API can be used (key set + SDK importable)."""
        if not os.environ.get("ANTHROPIC_API_KEY"):
            return False
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return False
        return True

    @staticmethod
    def _build_extractor(name: str, model: str) -> TopicExtractor:
        """Build the configured extractor.

        ``keyword`` is the explicit offline extractor (no LLM, used by tests). Otherwise
        we use the Anthropic API (``ClaudeTopicExtractor``) when it's available, and fall
        back to the local ``claude`` CLI (``ClaudeCliTopicExtractor``) when it isn't —
        ``claude-cli`` forces the CLI path regardless.
        """
        if name == "keyword":
            return KeywordTopicExtractor()
        if name == "claude-cli" or not Container._anthropic_available():
            from ..adapters.topics.claude_cli import ClaudeCliTopicExtractor

            return ClaudeCliTopicExtractor(model)
        from ..adapters.topics.claude import ClaudeTopicExtractor

        return ClaudeTopicExtractor(model)

    @staticmethod
    def _build_drafter(name: str, model: str) -> ADRDrafter:
        """Build the ADR drafting agent (same selection rule as the extractor)."""
        if name == "keyword":
            from ..adapters.adr.keyword import KeywordADRDrafter

            return KeywordADRDrafter()
        if name == "claude-cli" or not Container._anthropic_available():
            from ..adapters.adr.claude_cli import ClaudeCliADRDrafter

            return ClaudeCliADRDrafter(model)
        from ..adapters.adr.claude import ClaudeADRDrafter

        return ClaudeADRDrafter(model)
