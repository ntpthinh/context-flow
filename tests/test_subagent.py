"""Sub-agent capture: Agent/Task spawns become `subagent` nodes whose nested
conversation (the messages the sub-agent exchanged) hangs off them."""

import shutil
from pathlib import Path

import pytest

from conftest import build_settings
from context_flow.adapters.transcripts.filesystem import FilesystemTranscriptRepository
from context_flow.infrastructure.container import Container

FIX = Path(__file__).parent / "fixtures"
MAIN = FIX / "sample_subagent.jsonl"
REPO = FilesystemTranscriptRepository(Path("/nonexistent"))


# ── parsing ────────────────────────────────────────────────────────────────


def test_agent_spawn_captured_with_agent_id():
    pair = REPO.parse_pairs(str(MAIN))[0]
    spawns = [t for t in pair.tool_calls if t.is_subagent]
    assert len(spawns) == 1
    call = spawns[0]
    assert call.agent_id == "aTEST123"  # resolved from the tool_result's `agentId:`
    assert call.subagent_type == "general-purpose"
    assert call.description == "Update 4 Jira tickets"


def test_parse_subagent_reads_nested_turns():
    inner = REPO.parse_subagent(str(MAIN), "aTEST123")
    assert [p.uuid for p in inner] == ["su1"]
    assert inner[0].question == "Update 4 existing Jira issues."
    assert inner[0].answer == "All 4 issues updated."
    assert [t.name for t in inner[0].tool_calls] == ["Read"]


def test_parse_subagent_missing_file_is_empty():
    assert REPO.parse_subagent(str(MAIN), "does-not-exist") == []


def test_subagent_files_excluded_from_discovery(tmp_path):
    proj = tmp_path / "projects" / "-proj"
    proj.mkdir(parents=True)
    shutil.copy(MAIN, proj / "sess-sa.jsonl")
    shutil.copytree(FIX / "sample_subagent", proj / "sess-sa")  # the subagents/ tree
    repo = FilesystemTranscriptRepository(tmp_path / "projects")
    ids = {t.session_id for t in repo.list_available()}
    assert "sess-sa" in ids
    assert not any(s.startswith("agent-") for s in ids)  # sidechain files hidden


# ── full ingest (graph shape) ────────────────────────────────────────────────


@pytest.fixture
def sa_container(tmp_path):
    proj = tmp_path / "projects" / "-proj"
    proj.mkdir(parents=True)
    shutil.copy(MAIN, proj / "sess-sa.jsonl")
    shutil.copytree(FIX / "sample_subagent", proj / "sess-sa")
    return Container(build_settings(tmp_path, tmp_path / "projects"))


def test_ingest_nests_subagent_conversation(sa_container):
    assert sa_container.index_session.execute("sess-sa") == 1  # one top-level turn
    nodes, edges = sa_container.get_session_graph.execute("sess-sa")
    by_type = {}
    for n in nodes:
        by_type.setdefault(n.type, []).append(n)

    # the Agent spawn is a `subagent` node, not a generic `tool` node
    subs = by_type.get("subagent", [])
    assert len(subs) == 1
    assert subs[0].meta["agentId"] == "aTEST123"
    assert subs[0].id == "sess-sa:agent:aTEST123"

    # the sub-agent's own turn is a message node tagged with its subagent id
    nested = [n for n in by_type.get("message", []) if n.meta.get("subagentId")]
    assert [n.id for n in nested] == ["su1"]
    assert nested[0].meta["subagentId"] == "sess-sa:agent:aTEST123"

    # message → subagent (produces) and subagent → nested turn (delegates)
    assert any(e.type == "produces" and e.to_id == "sess-sa:agent:aTEST123" for e in edges)
    assert any(
        e.type == "delegates"
        and e.from_id == "sess-sa:agent:aTEST123"
        and e.to_id == "su1"
        for e in edges
    )
    # the sub-agent's Read tool is captured under its nested turn
    assert any(n.type == "tool" and n.label == "Read" for n in nodes)


def test_ingest_is_idempotent(sa_container):
    sa_container.index_session.execute("sess-sa")
    assert sa_container.index_session.execute("sess-sa") == 0
    nodes, _ = sa_container.get_session_graph.execute("sess-sa")
    assert len([n for n in nodes if n.type == "subagent"]) == 1
