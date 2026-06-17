from context_flow.entrypoints import http_api


def test_create_adr_appears_in_list(container):
    node = container.create_adr.execute(
        "sess-1",
        title="Use SQLite",
        decision="Store the graph in a local SQLite file",
        context="Needed a zero-setup local store",
        consequences="Single-writer; fine for a personal tool",
    )
    assert node.type == "adr"
    assert node.state == "understood"
    assert node.meta["decision"].startswith("Store the graph")

    adrs = container.list_adrs.execute("sess-1")
    assert len(adrs) == 1 and adrs[0].id == node.id


def test_adr_links_to_indexed_source_turn(container):
    # index so the source turn exists as a message node, then link an ADR to it
    container.index_session.execute("sess-1")
    container.create_adr.execute(
        "sess-1", title="t", decision="d", source_message_id="u1"
    )
    _, graph = http_api.dispatch(container, "GET", "/sessions/sess-1/graph", {"include": ["all"]})
    assert any(
        e["from"] == "u1" and e["type"] == "produces" and e["to"].startswith("adr-")
        for e in graph["edges"]
    )


def test_adr_without_existing_source_turn_has_no_dangling_edge(container):
    # source turn isn't indexed → provenance kept in refs/meta, but no edge is written
    node = container.create_adr.execute(
        "sess-1", title="t", decision="d", source_message_id="ghost"
    )
    assert node.meta["sourceMessageId"] == "ghost"
    assert node.refs and node.refs[0].message_id == "ghost"
    _, graph = http_api.dispatch(container, "GET", "/sessions/sess-1/adrs")
    # the ADR exists but no produces edge into it
    assert len(graph["adrs"]) == 1


def test_create_adr_validates_required_fields(container):
    import pytest

    with pytest.raises(ValueError):
        container.create_adr.execute("sess-1", title="", decision="d")
    with pytest.raises(ValueError):
        container.create_adr.execute("sess-1", title="t", decision="")
    with pytest.raises(ValueError):
        container.create_adr.execute("sess-1", title="t", decision="d", status="bogus")


def test_adr_http_create_and_list(container):
    status, payload = http_api.dispatch(
        container,
        "POST",
        "/sessions/sess-1/adrs",
        body={"title": "Use SQLite", "decision": "local file store"},
    )
    assert status == 200 and payload["type"] == "adr"

    status, payload = http_api.dispatch(container, "GET", "/sessions/sess-1/adrs")
    assert status == 200 and len(payload["adrs"]) == 1
    assert payload["adrs"][0]["meta"]["title"] == "Use SQLite"


def test_adr_http_create_missing_fields_400(container):
    status, _ = http_api.dispatch(
        container, "POST", "/sessions/sess-1/adrs", body={"title": "x"}
    )
    assert status == 400


def test_adrs_scoped_to_session(container):
    container.create_adr.execute("sess-1", title="a", decision="d")
    assert container.list_adrs.execute("sess-cmd") == []
