"""Composition root — wires adapters into use cases.

This is the only place concrete adapters are constructed. The extraction wiring can be
rebuilt at runtime (`set_model`) so the model can change without restarting the process.
If the Claude extractor can't initialise (missing API key/SDK), we fall back to the
keyword extractor so capture degrades instead of failing.
"""

from __future__ import annotations

import logging

from ..adapters.persistence.sqlite_repository import SqliteGraphRepository
from ..adapters.topics.keyword import KeywordTopicExtractor
from ..adapters.transcripts.filesystem import FilesystemTranscriptRepository
from ..application.ports import TopicExtractor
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

log = logging.getLogger("context_flow")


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
        self.branch_session = BranchSession(self.transcripts, self.graph, settings.projects_dir)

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

        ``keyword`` and ``claude_cli`` are explicit. The default ``claude`` prefers the
        SDK, then the ``claude`` CLI (no API key needed), then the keyword fallback — so
        indexing produces real topic names wherever the environment allows.
        """
        if name == "keyword":
            return KeywordTopicExtractor()
        if name == "claude_cli":
            return Container._cli_or_keyword(model)
        try:
            from ..adapters.topics.claude import ClaudeTopicExtractor

            return ClaudeTopicExtractor(model)
        except Exception as exc:
            log.warning("claude SDK extractor unavailable (%s); trying claude CLI", exc)
            return Container._cli_or_keyword(model)

    @staticmethod
    def _cli_or_keyword(model: str) -> TopicExtractor:
        try:
            from ..adapters.topics.claude_cli import ClaudeCliTopicExtractor

            return ClaudeCliTopicExtractor(model)
        except Exception as exc:
            log.warning("claude CLI extractor unavailable (%s); using keyword fallback", exc)
            return KeywordTopicExtractor()
