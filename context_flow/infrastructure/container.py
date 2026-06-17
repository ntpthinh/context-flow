"""Composition root — wires adapters into use cases.

This is the only place concrete adapters are constructed. Everything else depends on
ports. The Claude extractor is resolved here; if it can't initialise (e.g. missing API
key or SDK), we fall back to the keyword extractor so capture degrades instead of failing.
"""

from __future__ import annotations

import logging

from ..adapters.persistence.sqlite_repository import SqliteGraphRepository
from ..adapters.topics.keyword import KeywordTopicExtractor
from ..adapters.transcripts.filesystem import FilesystemTranscriptRepository
from ..application.ports import TopicExtractor
from ..application.use_cases import (
    GetFullGraph,
    GetNodeSource,
    GetSessionGraph,
    IndexAll,
    IndexSession,
    IngestTranscript,
    ListSessions,
)
from .config import Settings

log = logging.getLogger("context_flow")


class Container:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.graph = SqliteGraphRepository(settings.db_path)
        self.transcripts = FilesystemTranscriptRepository(settings.projects_dir)
        self.extractor = self._build_extractor(settings)

        self.ingest = IngestTranscript(self.transcripts, self.extractor, self.graph)
        self.index_session = IndexSession(self.transcripts, self.ingest)
        self.index_all = IndexAll(self.transcripts, self.ingest)
        self.list_sessions = ListSessions(self.transcripts, self.graph)
        self.get_session_graph = GetSessionGraph(self.graph)
        self.get_full_graph = GetFullGraph(self.graph)
        self.get_node_source = GetNodeSource(self.graph)

    @staticmethod
    def _build_extractor(settings: Settings) -> TopicExtractor:
        if settings.extractor == "keyword":
            return KeywordTopicExtractor()
        try:
            from ..adapters.topics.claude import ClaudeTopicExtractor

            return ClaudeTopicExtractor(settings.model)
        except Exception as exc:
            log.warning("claude extractor unavailable (%s); using keyword fallback", exc)
            return KeywordTopicExtractor()
