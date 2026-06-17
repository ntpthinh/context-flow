def test_list_sessions_reflects_indexed_status(container):
    before = {s.session_id: s.indexed for s in container.list_sessions.execute()}
    assert before["sess-1"] is False

    container.index_session.execute("sess-1")

    after = {s.session_id: s for s in container.list_sessions.execute()}
    assert after["sess-1"].indexed is True
    assert after["sess-1"].nodes == 2  # counts message nodes


def test_missing_session_returns_minus_one(container):
    assert container.index_session.execute("does-not-exist") == -1


def test_index_all(container):
    results = container.index_all.execute()
    assert ("sess-1", 2) in results
