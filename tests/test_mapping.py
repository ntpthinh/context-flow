from context_flow.domain.entities import QAPair, Topic
from context_flow.domain.mapping import build_graph, decision_node_id, message_id_of


def _pair(parent="u1"):
    return QAPair(
        uuid="u2",
        session_id="s",
        cwd="/p",
        question="How to add an index?",
        answer="Run CREATE INDEX.",
        timestamp="2026-06-17T19:01:00Z",
        model="claude-opus-4-8",
        parent_uuid=parent,
    )


def test_emits_message_and_decision_nodes():
    nodes, _edges, _source = build_graph(
        _pair(),
        Topic(keyword="indexing", description="How to add a DB index"),
        updated_at_ms=123,
        transcript_path="/t.jsonl",
    )
    by_type = {n.type: n for n in nodes}
    assert set(by_type) == {"message", "decision"}
    assert by_type["message"].id == "u2"
    assert by_type["decision"].id == "u2:decision" == decision_node_id("u2")
    # decision node labelled by the keyword; message node labelled by the description
    assert by_type["decision"].label == "indexing"
    assert by_type["decision"].meta["keyword"] == "indexing"
    assert by_type["message"].label == "How to add a DB index"
    assert by_type["message"].meta["role"] == "user"
    assert by_type["message"].meta["preview"].startswith("How to add")
    assert by_type["message"].refs[0].message_id == "u2"


def test_produces_and_next_edges():
    _, edges, _ = build_graph(
        _pair(parent="u1"),
        Topic(keyword="indexing", description="add an index"),
        updated_at_ms=1,
        transcript_path="x",
    )
    produces = next(e for e in edges if e.type == "produces")
    assert produces.from_id == "u2" and produces.to_id == "u2:decision"
    nxt = next(e for e in edges if e.type == "next")
    assert nxt.from_id == "u1" and nxt.to_id == "u2"


def test_no_next_edge_without_parent():
    _, edges, _ = build_graph(
        _pair(parent=None),
        Topic(keyword="t", description="d"),
        updated_at_ms=1,
        transcript_path="x",
    )
    assert all(e.type != "next" for e in edges)


def test_source_carries_provenance_and_ms_timestamp():
    _, _, source = build_graph(
        _pair(),
        Topic(keyword="idx", description="add an index"),
        updated_at_ms=1,
        transcript_path="/t.jsonl",
    )
    assert source.transcript_path == "/t.jsonl"
    assert source.question.startswith("How to add")
    assert source.keyword == "idx"
    assert source.description == "add an index"
    assert source.created_at > 0  # ISO converted to epoch ms


def test_message_id_of():
    assert message_id_of("u2:decision") == "u2"
    assert message_id_of("u2") == "u2"
