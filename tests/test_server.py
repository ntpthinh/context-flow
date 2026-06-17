from context_flow.entrypoints import http_api


def test_health(container):
    assert http_api.dispatch(container, "GET", "/health") == (200, {"status": "ok"})


def test_graph_flow(container):
    status, payload = http_api.dispatch(container, "POST", "/sessions/sess-1/index")
    assert status == 200 and payload["new_pairs"] == 2

    status, payload = http_api.dispatch(container, "GET", "/sessions/sess-1/graph")
    assert status == 200
    # one node per turn (2) + 1 tool node (the `Write` call in u1's answer span)
    assert len(payload["nodes"]) == 3
    assert any(n["type"] == "tool" and n["label"] == "Write" for n in payload["nodes"])
    assert any(e["type"] == "next" for e in payload["edges"])
    assert all("from" in e and "to" in e for e in payload["edges"])
    assert all(n["origin"] == "user" for n in payload["nodes"])

    # click-through: node id → original conversation content
    status, payload = http_api.dispatch(container, "GET", "/nodes/u1/source")
    assert status == 200 and payload["messageId"] == "u1"
    assert "SQLite" in payload["question"]

    status, payload = http_api.dispatch(container, "GET", "/graph")
    assert status == 200 and len(payload["nodes"]) == 3


def test_include_filter(container):
    http_api.dispatch(container, "POST", "/sessions/sess-cmd/index")

    # default (no query) = conversation: command turn excluded
    _, default = http_api.dispatch(container, "GET", "/sessions/sess-cmd/graph")
    assert {n["id"] for n in default["nodes"] if n["type"] == "message"} == {"c1", "c2"}

    # include=all: command turn present
    _, full = http_api.dispatch(container, "GET", "/sessions/sess-cmd/graph", {"include": ["all"]})
    assert {n["id"] for n in full["nodes"] if n["type"] == "message"} == {"c1", "ccmd", "c2"}

    # include=commands: only the command turn
    _, only = http_api.dispatch(
        container, "GET", "/sessions/sess-cmd/graph", {"include": ["commands"]}
    )
    assert {n["id"] for n in only["nodes"] if n["type"] == "message"} == {"ccmd"}


def test_sessions_endpoint(container):
    status, payload = http_api.dispatch(container, "GET", "/sessions")
    assert status == 200
    assert any(s["sessionId"] == "sess-1" for s in payload["sessions"])


def test_conversation_available_before_indexing(container):
    # the transcript is browsable even though no graph nodes exist yet
    _, graph = http_api.dispatch(container, "GET", "/sessions/sess-1/graph")
    assert graph["nodes"] == []

    status, payload = http_api.dispatch(container, "GET", "/sessions/sess-1/conversation")
    assert status == 200
    assert len(payload["pairs"]) == 2
    assert "SQLite" in payload["pairs"][0]["question"]
    assert any(t["name"] == "Write" for t in payload["pairs"][0]["tools"])


def test_conversation_missing_session_404(container):
    assert http_api.dispatch(container, "GET", "/sessions/nope/conversation")[0] == 404


def test_index_missing_session_404(container):
    assert http_api.dispatch(container, "POST", "/sessions/nope/index")[0] == 404


def test_unknown_route_404(container):
    assert http_api.dispatch(container, "GET", "/nope")[0] == 404


def test_index_bad_body_400(container):
    assert http_api.dispatch(container, "POST", "/index", body={})[0] == 400


def test_source_missing_404(container):
    assert http_api.dispatch(container, "GET", "/nodes/ghost/source")[0] == 404
