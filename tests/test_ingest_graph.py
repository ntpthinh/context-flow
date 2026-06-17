def test_index_builds_graph_and_is_idempotent(container):
    assert container.index_session.execute("sess-1") == 2
    assert container.index_session.execute("sess-1") == 0  # idempotent re-run

    nodes, edges = container.get_session_graph.execute("sess-1")
    messages = [n for n in nodes if n.type == "message"]
    decisions = [n for n in nodes if n.type == "decision"]
    assert len(messages) == 2 and len(decisions) == 2

    next_edges = [e for e in edges if e.type == "next"]
    assert len(next_edges) == 1
    assert next_edges[0].from_id == "u1" and next_edges[0].to_id == "u2"
    assert len([e for e in edges if e.type == "produces"]) == 2


def test_node_source_enables_click_through(container):
    container.index_session.execute("sess-1")
    # A decision node id resolves back to its message's source content.
    src = container.get_node_source.execute("u1:decision")
    assert src is not None
    assert src.message_id == "u1"
    assert "SQLite" in src.question
    assert src.session_id == "sess-1"


def test_full_graph_spans_sessions(container):
    container.index_session.execute("sess-1")
    nodes, edges = container.get_full_graph.execute()
    assert len(nodes) == 4
    assert {e.type for e in edges} == {"produces", "next"}
