# Context Flow — prototype (single-file)

A self-contained, dependency-free prototype of Context Flow, kept here alongside the
structured `context_flow/` package as a reference / playground. **This is not the
production backend** — it's a single Python file (stdlib only) that bundles the backend
*and* the frontend so the whole experience can be run with one command.

It started life as a Claude Code chat-history viewer and grew the Context Flow features:
grounded chat over real Claude Code sessions, session branching, ADR capture, and a live
knowledge graph.

## Run

```bash
python3 server.py --port 8765
# then open:
#   http://localhost:8765/        history viewer (browse all Claude Code sessions)
#   http://localhost:8765/chat    plain chat UI
#   http://localhost:8765/flow    Context Flow (split chat + graph)
```

No dependencies — Python 3 stdlib only.

## What it does

- **Chat = real Claude Code sessions.** Streams `claude -p --output-format stream-json`,
  so conversations are real `~/.claude/projects/<proj>/<id>.jsonl` transcripts and stay
  unified with the CLI. Branches are new `claude --session-id` sessions seeded with a summary.
- **Graph store = SQLite** at `~/.claude/context-flow/contextflow.db` (sessions / messages /
  nodes / edges), scoped per project. Serialized in the frontend's `Node`/`Edge` shape
  (`from`/`to`, camelCase ids).
- **Nodes:** message + decision (ADR) + session nodes, plus heuristic KB seed nodes from
  backticked tokens (schema / service / api), and **tool nodes** hung off their message,
  hidden until you click that message node.
- **Narration collapse:** a run of consecutive Claude turns renders/stores only the final
  answer; intermediate "I'll look at…" narration is dropped (no bubble, no node). Synthetic
  transcript markers (`[Request interrupted…]`, `<command-…>`, `Caveat:`) are filtered.
- **Session picker / import:** start a new session or continue an existing Claude conversation
  (it gets ingested into the graph).

## Relationship to the main package

The production direction is the clean-architecture `context_flow/` package (backend only,
frontend elsewhere). This prototype overlaps in concept but is intentionally monolithic for
fast iteration. Treat the package as source of truth; mine this for UI/UX ideas.
