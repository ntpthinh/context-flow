def test_index_builds_graph_and_is_idempotent(container):
    assert container.index_session.execute("sess-1") == 2
    assert container.index_session.execute("sess-1") == 0  # idempotent re-run

    nodes, edges = container.get_session_graph.execute("sess-1")
    messages = [n for n in nodes if n.type == "message"]
    decisions = [n for n in nodes if n.type == "decision"]
    tools = [n for n in nodes if n.type == "tool"]
    assert len(messages) == 2 and len(decisions) == 2
    # the `Write` tool call in u1's answer span becomes a hidden tool node on u1
    assert len(tools) == 1 and tools[0].label == "Write"
    assert tools[0].refs[0].message_id == "u1"

    next_edges = [e for e in edges if e.type == "next"]
    assert len(next_edges) == 1
    assert next_edges[0].from_id == "u1" and next_edges[0].to_id == "u2"
    # 2 message→decision + 1 message→tool
    assert len([e for e in edges if e.type == "produces"]) == 3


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
    # 2 message + 2 decision + 1 tool (the Write call on u1)
    assert len(nodes) == 5
    assert {e.type for e in edges} == {"produces", "next"}
