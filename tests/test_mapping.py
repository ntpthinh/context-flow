from context_flow.domain.entities import QAPair, Topic
from context_flow.domain.mapping import build_graph, message_id_of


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


def test_emits_one_message_node_labelled_by_topic():
    nodes, _edges, _source = build_graph(
        _pair(),
        Topic(keyword="db indexing", description="How to add a DB index"),
        updated_at_ms=123,
        transcript_path="/t.jsonl",
    )
    # one node per turn (no separate decision node)
    assert [n.type for n in nodes] == ["message"]
    node = nodes[0]
    assert node.id == "u2"
    # node name is the short topic (several words), not the question/description
    assert node.label == "db indexing"
    assert node.meta["topic"] == "db indexing"
    assert node.meta["description"] == "How to add a DB index"
    assert node.meta["role"] == "user"
    assert node.refs[0].message_id == "u2"


def test_next_edge_links_previous_turn():
    _, edges, _ = build_graph(
        _pair(parent="u1"),
        Topic(keyword="indexing", description="add an index"),
        updated_at_ms=1,
        transcript_path="x",
    )
    nxt = next(e for e in edges if e.type == "next")
    assert nxt.from_id == "u1" and nxt.to_id == "u2"
    # no produces edge without tools (no decision node any more)
    assert all(e.type != "produces" for e in edges)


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
    assert source.answer == "Run CREATE INDEX."  # full Q AND A live in the source
    assert source.keyword == "idx"
    assert source.created_at > 0  # ISO converted to epoch ms


def test_message_id_of():
    assert message_id_of("u2") == "u2"
    assert message_id_of("u2:tool:0") == "u2"  # tool node → its message
    assert message_id_of("u2:decision") == "u2"  # legacy graphs still resolve
