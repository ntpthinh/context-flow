"""Graph enrichment: tool nodes, heuristic KB seed nodes, noise classification."""

from context_flow.domain.classification import classify_origin
from context_flow.domain.entities import QAPair, ToolCall, Topic
from context_flow.domain.heuristics import classify_token, extract_seed_entities
from context_flow.domain.mapping import build_graph


def _pair(question="q", answer="a", tool_calls=()):
    return QAPair(
        uuid="m1",
        session_id="s",
        cwd="/p",
        question=question,
        answer=answer,
        timestamp="2026-06-17T19:01:00Z",
        model="claude-opus-4-8",
        parent_uuid=None,
        tool_calls=tool_calls,
    )


# ── heuristic token classification ──────────────────────────────────────────


def test_classify_token_shapes():
    assert classify_token("agency_config_v3") == "schema"
    assert classify_token("partner_events") == "schema"
    assert classify_token("partner-sync") == "service"
    assert classify_token("AgencyConfig.Get") == "api"
    assert classify_token("doThing()") == "api"
    # plain prose / single words are ignored
    assert classify_token("hello") is None
    assert classify_token("the table") is None


def test_extract_seed_entities_dedupes():
    found = extract_seed_entities(
        "migrate `agency_config_v3` via `partner-sync`",
        "again `agency_config_v3` and `AgencyConfig.Get`",
    )
    assert ("agency_config_v3", "schema") in found
    assert ("partner-sync", "service") in found
    assert ("AgencyConfig.Get", "api") in found
    assert [lbl for lbl, _ in found].count("agency_config_v3") == 1  # de-duped


# ── tool nodes ───────────────────────────────────────────────────────────────


def test_build_graph_emits_tool_nodes():
    nodes, edges, _ = build_graph(
        _pair(tool_calls=(ToolCall("Bash", "ls"), ToolCall("Read", "x.py"))),
        Topic(keyword="k", description="d"),
        updated_at_ms=1,
        transcript_path="t",
    )
    tools = [n for n in nodes if n.type == "tool"]
    assert [t.label for t in tools] == ["Bash", "Read"]
    assert tools[0].id == "m1:tool:0" and tools[0].state == "linked"
    assert tools[0].meta["input"] == "ls"
    # each tool hangs off the message via a produces edge
    assert {e.to_id for e in edges if e.type == "produces"} >= {"m1:tool:0", "m1:tool:1"}


# ── seed KB nodes ────────────────────────────────────────────────────────────


def test_build_graph_emits_seed_nodes():
    nodes, edges, _ = build_graph(
        _pair(question="how does `partner_events` flow through `partner-sync`?"),
        Topic(keyword="k", description="d"),
        updated_at_ms=1,
        transcript_path="t",
    )
    seeds = {n.label: n for n in nodes if n.type in ("schema", "service", "api")}
    assert seeds["partner_events"].type == "schema" and seeds["partner_events"].state == "seed"
    assert seeds["partner-sync"].type == "service"
    assert any(e.type == "references" for e in edges)


# ── noise classification ─────────────────────────────────────────────────────


def test_interrupt_and_command_noise_is_command_origin():
    assert classify_origin("[Request interrupted by user for tool use]") == "command"
    assert classify_origin("API Error: overloaded") == "command"
    assert classify_origin("<command-name>/model</command-name>") == "command"
    assert classify_origin("How do I do X?") == "user"
