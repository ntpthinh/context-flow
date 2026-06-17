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


def test_project_derived_from_directory(container):
    sessions = {s.session_id: s for s in container.list_sessions.execute()}
    # the fixtures live under projects_dir/-proj/, so that dir is the project key
    assert sessions["sess-1"].project == "-proj"


def test_session_title_is_first_prompt(container):
    sessions = {s.session_id: s for s in container.list_sessions.execute()}
    assert sessions["sess-1"].title == "How do I create a SQLite table in Python?"


def test_project_groups_sessions_without_cwd(tmp_path):
    # a transcript that never records a cwd still belongs to its on-disk project
    from context_flow.infrastructure.container import Container

    from conftest import build_settings

    proj = tmp_path / "projects" / "-no-cwd-proj"
    proj.mkdir(parents=True)
    (proj / "sess-x.jsonl").write_text(
        '{"type": "user", "uuid": "u1", "sessionId": "sess-x", '
        '"timestamp": "2026-06-17T19:00:01Z", "promptSource": "cli", '
        '"message": {"role": "user", "content": "hi"}}\n'
    )
    container = Container(build_settings(tmp_path, tmp_path / "projects"))
    sessions = {s.session_id: s for s in container.list_sessions.execute()}
    assert sessions["sess-x"].cwd == ""
    assert sessions["sess-x"].project == "-no-cwd-proj"
