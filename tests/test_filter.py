"""Origin filtering: clients choose whether command/system turns are returned."""


def test_command_turns_excluded_by_default(container):
    container.index_session.execute("sess-cmd")  # 3 pairs: 2 real + 1 command (/model)

    # conversation (default): command turn dropped
    nodes, _ = container.get_session_graph.execute("sess-cmd", ("user",))
    msg_ids = {n.id for n in nodes if n.type == "message"}
    assert msg_ids == {"c1", "c2"}
    assert all(n.origin == "user" for n in nodes)

    # all: command turn included
    nodes_all, _ = container.get_session_graph.execute("sess-cmd", None)
    msg_ids_all = {n.id for n in nodes_all if n.type == "message"}
    assert msg_ids_all == {"c1", "ccmd", "c2"}

    # commands only
    nodes_cmd, _ = container.get_session_graph.execute("sess-cmd", ("command",))
    assert {n.id for n in nodes_cmd if n.type == "message"} == {"ccmd"}


def test_filtered_edges_drop_excluded_endpoints(container):
    container.index_session.execute("sess-cmd")
    # The stored `next` edges are c1->ccmd and ccmd->c2; both touch the command node,
    # so the conversation view drops them (known gap — see diary).
    _, edges_conv = container.get_session_graph.execute("sess-cmd", ("user",))
    assert all("ccmd" not in (e.from_id, e.to_id) for e in edges_conv)

    _, edges_all = container.get_session_graph.execute("sess-cmd", None)
    assert any(e.type == "next" for e in edges_all)
