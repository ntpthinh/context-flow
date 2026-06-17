# Architecture

Backend that turns Claude Code conversations into a node/edge graph. Clean architecture;
dependencies point inward only.

## Layers

```
entrypoints/    hook · worker · http_api · cli            ← outermost
infrastructure/ config · container (composition root) · logging
adapters/       topics/ · persistence/ · transcripts/ · presenters
application/    ports · use_cases
domain/         entities · mapping · timeutil             ← pure, no deps
```

- **domain** — `Node`, `Edge`, `QAPair`, `Topic` (a `keyword` + a `description`),
  `ConversationSource`; `mapping.build_graph` turns a pair+topic into nodes/edges;
  `classification.classify_origin`; `timeutil.iso_to_ms`.
- **application** — `ports.py` defines `TopicExtractor`, `GraphRepository`,
  `TranscriptRepository`; `use_cases.py` has `IngestTranscript`, `IndexSession`, `IndexAll`,
  `ListSessions`, `GetSessionGraph`, `GetFullGraph`, `GetNodeSource`.
- **adapters** — `topics/{claude,keyword}.py`, `persistence/sqlite_repository.py`,
  `transcripts/filesystem.py` (discovery + JSONL parse), `presenters.py` (entity → JSON).
- **infrastructure** — `config.Settings` (env), `container.Container` (the only place adapters
  are wired into use cases).
- **entrypoints** — `hook` (Stop hook → spawns worker, exits 0), `worker` (detached ingest),
  `http_api` (stdlib server, pure `dispatch`), `cli`.

## Data flow

```
Claude turn ends
  → Stop hook (hook.py)            reads stdin JSON, spawns worker detached, exit 0
  → worker.py                      Container → IngestTranscript.execute(path, session_id)
      → TranscriptRepository.parse_pairs   JSONL → [QAPair]   (skips tool_result user events)
      → for each NEW pair (idempotent on prompt uuid):
          TopicExtractor.extract → Topic (keyword + question description)
          mapping.build_graph    → message node + decision node + produces/next edges + source
          GraphRepository.add_node/add_edge/save_source
```

The hook passes the full transcript each turn; only unseen pairs are processed (keyed on the
prompt uuid), so missed turns self-heal and rapid turns are race-safe (`INSERT OR IGNORE`).

## Graph model (frontend contract)

The extractor derives two things per pair: a **keyword** (best describes the exchange) and a
short **description** of the question. They map to:
- **`message`** node (id = prompt uuid) — `label` = description; `meta={type,messageId,
  role:"user",preview,description}`; `refs=[{messageId,sessionId,reason:"created"}]`.
- **`decision`** node (id = `<uuid>:decision`) — `label` = keyword; `meta={type,keyword}`.
- **`produces`** edge message→decision; **`next`** edge prev-message→this-message.

Nodes/edges serialize in the frontend's exact shape (`from`/`to`, camelCase, no `x`/`y`).
Full question/answer text is **not** in the node — it's in the `sources` table, served by
`GET /nodes/<id>/source` for click-through back to the conversation. `state` defaults to `seed`.

## Storage (SQLite, `~/.context-flow/graph.db`)

`nodes` · `edges` · `sources` (provenance/content for click-through). WAL; one connection per
call (thread-safe for the server).

## HTTP API (localhost:8765)

`GET /health` · `GET /sessions` · `GET /sessions/<id>/graph[?include=]` ·
`GET /graph[?include=]` · `GET /nodes/<id>/source` · `POST /sessions/<id>/index` ·
`POST /index {all|session_id}` · `GET /model` · `POST /model {model}`.

## Origin filtering

Each turn is tagged `origin`: `user` (real dialogue) or `command` (slash-commands /
injected system text, e.g. `<command-name>/model</command-name>`), via
`domain/classification.py`. Read endpoints take `?include=`: `conversation` (default —
`user` only), `all`, or `commands`. CLI: `graph --include`. Filtering also drops edges whose
endpoints are excluded (so the `next` chain can have a gap where a command turn was removed).

## Config (env)

`CONTEXT_FLOW_HOME`, `CONTEXT_FLOW_DB`, `CONTEXT_FLOW_PROJECTS_DIR`, `CONTEXT_FLOW_MODEL`,
`CONTEXT_FLOW_EXTRACTOR` (`claude`|`keyword`), `CONTEXT_FLOW_HOST`, `CONTEXT_FLOW_PORT`.

Resolution precedence: **env var > persisted config file (`~/.context-flow/config.json`) >
default**.

## Choosing the model (Claude only, MVP)

Supported set lives in `config.SUPPORTED_MODELS` (Opus 4.8/4.7/4.6, Sonnet 4.6, Haiku 4.5;
default `claude-opus-4-8`; Fable excluded by policy). Change it via CLI `context-flow model
<id>` or `POST /model {"model": ...}` — both validate against the supported set and persist to
`config.json`. The HTTP server re-wires its extractor in-process (`Container.set_model`);
per-turn hook workers and new CLI/server runs pick the value up from the file on startup.
Plain indexing is idempotent, so changing the model only affects **new** pairs; to relabel an
existing session, **re-index** it — `context-flow index <id> --reindex` or
`POST /sessions/<id>/reindex` (`ReindexSession` clears the session via
`GraphRepository.delete_session` then re-extracts with the current model).
`ClaudeTopicExtractor` takes the model in its constructor, so no model id is hardcoded.

## Boundaries

- Real-time capture (the Stop hook) runs on the **host**; the Docker image runs the server only.
- Backend emits only `message`/`decision` nodes and `next`/`produces` edges today; the rest of
  the frontend taxonomy (service/schema/branch/adr, cross-session edges) is future work.
