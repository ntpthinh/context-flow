"""Re-indexing: after switching the model, a session can be re-extracted."""

from context_flow.application.ports import TopicExtractor
from context_flow.application.use_cases import IngestTranscript, ReindexSession
from context_flow.domain.entities import Topic


class _StubExtractor(TopicExtractor):
    """Stands in for 'a different model' — returns a fixed, recognisable result."""

    def extract(self, question: str, answer: str) -> Topic:
        return Topic(keyword="reindexed", description="changed by new model")


def test_reindex_reextracts_with_new_extractor(container):
    # Initial index: the single turn node carries the topic label.
    container.index_session.execute("sess-1")
    messages = [
        n for n in container.get_session_graph.execute("sess-1")[0] if n.type == "message"
    ]
    assert messages and all(n.label != "reindexed" for n in messages)

    # Plain re-index is idempotent — labels unchanged.
    assert container.index_session.execute("sess-1") == 0

    # Swap in a "new model" and re-index: the topic labels must change.
    new_ingest = IngestTranscript(container.transcripts, _StubExtractor(), container.graph)
    reindex = ReindexSession(container.transcripts, container.graph, new_ingest)
    assert reindex.execute("sess-1") == 2  # both pairs re-extracted

    messages = [n for n in container.get_session_graph.execute("sess-1")[0] if n.type == "message"]
    assert messages and all(n.label == "reindexed" for n in messages)
    # Source content is refreshed too.
    src = container.get_node_source.execute("u1")
    assert src.keyword == "reindexed"


def test_reindex_missing_session_returns_minus_one(container):
    assert container.reindex_session.execute("nope") == -1


def test_delete_session_clears_graph(container):
    container.index_session.execute("sess-1")
    assert container.get_session_graph.execute("sess-1")[0]  # has nodes
    container.graph.delete_session("sess-1")
    assert container.get_session_graph.execute("sess-1") == ([], [])


def test_http_reindex(container):
    container.index_session.execute("sess-1")
    from context_flow.entrypoints import http_api

    status, payload = http_api.dispatch(container, "POST", "/sessions/sess-1/reindex")
    assert status == 200 and payload["reindexed"] is True and payload["pairs"] == 2
    assert http_api.dispatch(container, "POST", "/sessions/nope/reindex")[0] == 404
