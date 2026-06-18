# context-flow

Watches Claude Code conversations, identifies the main topic of each question→answer pair,
and stores the result as a **node/edge graph**. The backend emits the `Node`/`Edge` shapes and
also ships a **read-only graph viewer** served from `GET /` (and `/flow`) — a single-page UI
(in `adapters/web/`) that consumes the same JSON API. Layout is still client-side; the server
never stores `x`/`y`.

## Graph model (frontend contract)

Each Q→A pair produces **one** `message` node — the whole question→answer turn:

- its **`label`** is a short topic (a few words) extracted from **both** the question and the
  answer; `meta` also carries the longer `description` and a `preview`;
- it carries provenance (`refs` + `meta.messageId`) so clicking it navigates back to the
  original conversation (full Q/A text lives in the source store, not the node);
- a **`next`** edge links it from the previous pair's node (conversation flow).

Enrichments emitted alongside the pair (all idempotent, ids derived deterministically):

- **`tool`** nodes — one per tool call made while answering (`Bash`, `Read`, …), hung off the
  message via a `produces` edge. The viewer keeps them hidden until you click the message node.
- **`subagent`** nodes — one per sub-agent spawned via the `Agent`/`Task` tool, hung off the
  message via `produces` (instead of a generic `tool` node). The sub-agent's own conversation —
  stored separately in `<session>/subagents/agent-<id>.jsonl` — is parsed and nested under it:
  each sub-agent turn becomes a `message` node (tagged `meta.subagentId`, with its own `tool`
  nodes) linked from the `subagent` via a `delegates` edge. So the graph shows *which* agent used
  *which* sub-agent and the messages that sub-agent exchanged. (Sub-agent transcripts are never
  listed as standalone sessions.)
- seed **KB** nodes (**`schema`** / **`service`** / **`api`**) — recognised from backticked
  tokens in the turn, linked by a `references` edge and left in `state="seed"` for a later
  grounding pass.

Non-dialogue turns (slash-commands, `[Request interrupted …]`, `Caveat:`, `API Error`) are tagged
`origin="command"` and filtered from the default `conversation` view.

`Node`/`Edge` are emitted in the frontend's exact shape (`from`/`to`, camelCase `sessionId`/
`createdAt`, etc.). `x`/`y` are intentionally omitted — the frontend owns layout. Full
question/answer text is **not** in the node; it lives in an internal source store and is served
by the click-through endpoint (`GET /nodes/<id>/source`) so the UI can jump back to the
conversation. Edges carry `sessionId`, so sessions can be linked together in one graph.

## Architecture (clean architecture)

```
entrypoints/      hook · worker · http_api · cli         (frameworks / drivers)
        │  depends on ↓
infrastructure/   config · container (composition root) · logging
        │
adapters/         topics/ · persistence/ · transcripts/ · presenters   (interface adapters)
        │
application/      ports (interfaces) · use_cases
        │
domain/           entities · mapping · timeutil           (pure, no deps)
```

**Dependency rule:** dependencies point inward only. `domain` imports nothing; `application`
depends on `domain` and defines the **ports** (`TopicExtractor`, `GraphRepository`,
`TranscriptRepository`); `adapters` implement those ports; `infrastructure/container.py` is the
single place concrete adapters are wired into use cases; `entrypoints` are thin shells over the
container.

## Install

```bash
pip install -e ".[dev]"     # or: make install   (adds ruff + pytest)
export ANTHROPIC_API_KEY=... # required for the Claude topic extractor
python scripts/install_hook.py   # or: make hook  — registers the Stop hook on this host
```

The hook is global — it captures **every** project's conversations into one DB
(`~/.context-flow/graph.db`). Each node keeps `sessionId` (and source provenance) for scoping.

## New sessions vs. old sessions

- **New sessions** (after `install_hook.py`) are captured **automatically** by the Stop hook.
- **Old sessions** (predating setup) are indexed **on demand** via the `index` command.

## CLI

```bash
context-flow sessions              # on-disk sessions + indexed status
context-flow index <session_id>    # index one old session
context-flow index <session_id> --reindex  # clear + re-extract (after a model switch)
context-flow index --all           # index every session on disk
context-flow graph <session_id>    # nodes + edges for a session, as JSON
context-flow graph --all           # full graph across sessions
context-flow source <node_id>      # original conversation content for a node
context-flow model                 # show current + supported Claude models
context-flow model claude-sonnet-4-6   # set the extraction model (Claude only)
```

(`python -m context_flow.entrypoints.cli ...` works too. `scripts/backfill.py` = `index --all`.)
Indexing is idempotent; set `CONTEXT_FLOW_EXTRACTOR=keyword` to index without API tokens.

## HTTP server

Stdlib-only, **localhost-bound by default** (serves conversation content).

```bash
make serve     # or: python -m context_flow.entrypoints.http_api --port 9000
```

| Method | Path | Purpose |
|---|---|---|
| `GET`  | `/health` | liveness |
| `GET`  | `/sessions` | on-disk sessions + indexed status |
| `GET`  | `/sessions/<id>/graph` | `{nodes, edges}` for one session |
| `GET`  | `/graph` | `{nodes, edges}` across all sessions |
| `GET`  | `/nodes/<node_id>/source` | original conversation content (click-through) |
| `POST` | `/sessions/<id>/index` | index one old session (idempotent) |
| `POST` | `/sessions/<id>/reindex` | clear + re-extract a session (after model switch) |
| `POST` | `/index` body `{"all": true}` / `{"session_id": "..."}` | bulk / by-id index |
| `GET`  | `/model` | current model + supported Claude models |
| `POST` | `/model` body `{"model": "claude-..."}` | set the extraction model (validated) |

## Run with Docker (one command)

The container runs the **HTTP server** (reads host transcripts read-only, persists the graph
in a volume). Real-time hook capture stays on the host — see below.

```bash
ANTHROPIC_API_KEY=sk-... docker compose up --build     # or: make docker
curl localhost:8765/health
```

### What Docker does *not* do

The **Stop hook** must run on the host — Claude Code invokes it in your shell, so it can't run
in the container. Run `scripts/install_hook.py` on the host for live capture of new sessions;
use the container (or CLI) to index old sessions and serve the graph.

## Development

```bash
make lint      # ruff check
make format    # ruff format
make test      # pytest
make check     # lint + tests
```

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `CONTEXT_FLOW_HOME` | `~/.context-flow` | data directory (DB + log) |
| `CONTEXT_FLOW_DB` | `$CONTEXT_FLOW_HOME/graph.db` | SQLite path |
| `CONTEXT_FLOW_PROJECTS_DIR` | `~/.claude/projects` | where transcripts are read from |
| `CONTEXT_FLOW_MODEL` | `claude-haiku-4-5` | extraction model (cheapest by default; raise for richer labels) |
| `CONTEXT_FLOW_EXTRACTOR` | `claude` | `claude` (Anthropic SDK, needs `ANTHROPIC_API_KEY`) or `keyword` (offline) |
| `CONTEXT_FLOW_HOST` / `CONTEXT_FLOW_PORT` | `127.0.0.1` / `8765` | server bind |

## Topic extractors

`TopicExtractor` (an application port) is the plug point, and it determines the **node names**
(decision label = `keyword`, message label = `description`). Two implementations:

- `ClaudeTopicExtractor` — Anthropic **SDK** with structured output (`effort: "low"`); requires
  `ANTHROPIC_API_KEY`. This is the default and the only LLM extractor — the Claude CLI is **not**
  used for extraction (or branching).
- `KeywordTopicExtractor` — no-API offline extractor (crude single-word names); used for tests
  and selectable via `CONTEXT_FLOW_EXTRACTOR=keyword`.

The default `claude` extractor uses the API key and **fails loudly** if it is missing rather than
falling back silently. Add your own by implementing the port and wiring it into
`infrastructure/container.py`.
