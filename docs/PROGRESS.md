# Progress log

Condensed record of what's been built. Newest first.

## Done

- **Capture pipeline** — Claude Code **Stop hook** → detached worker → SQLite. Idempotent on
  prompt uuid; full transcript re-parsed each turn so missed turns self-heal.
- **Topic extraction** — pluggable `TopicExtractor` port returning a `keyword` (best describes
  the pair) + a short `description` of the question. `ClaudeTopicExtractor` (Opus 4.8, structured
  output, `effort:"low"`); `KeywordTopicExtractor` (no-API fallback / offline / tests).
  Keyword → `decision` node label; description → `message` node label.
- **Old-session indexing** — `cli index <id>` / `--all`, `sessions` listing with indexed status;
  `scripts/backfill.py` wraps `index --all`.
- **Model selection (Claude only)** — choose the extraction model from a validated supported set
  (Fable excluded) via `cli model <id>` or `POST /model`; persisted to `config.json` (precedence
  env > file > default). Server re-wires live; hook workers pick it up per turn.
- **Re-index** — `cli index <id> --reindex` / `POST /sessions/<id>/reindex` clears a session and
  re-extracts it with the current model (for relabeling after a model switch).
- **HTTP API** — stdlib server, localhost-bound. Serves the graph, full graph, session list, and
  per-node source for click-through; indexes on demand.
- **Frontend Node/Edge alignment** — per pair: `message` + `decision` nodes, `produces` + `next`
  edges; emitted in the frontend's exact shape; click-through navigation via `/nodes/<id>/source`.
- **Clean architecture** — domain/application/adapters/infrastructure/entrypoints with ports +
  a composition root (`infrastructure/container.py`).
- **Tooling** — ruff linter/formatter, `Makefile` (`install`/`lint`/`format`/`test`/`check`/
  `serve`/`hook`/`docker`), Dockerfile + docker-compose (server only), console scripts
  `context-flow` / `context-flow-server`.

## Not yet / future

- Only `message`/`decision` nodes and `next`/`produces` edges are produced. Richer taxonomy
  (service/schema/api/owner/assumption/risk/todo/branch/adr) and cross-session edges
  (`branch_fork`/`branch_return`) need extraction we don't have yet.
- `ANTHROPIC_API_KEY` must be present in the hook's environment for Claude mode (else it falls
  back to keyword). MVP testing uses keyword mode to avoid this.
- Nothing committed to git yet. Open questions + assumptions live in `../diary.md`.

## Conventions

- Early stage: keep testing light.
- Default to Claude Opus 4.8 (`claude-opus-4-8`) for extraction.
- DB is global across projects at `~/.context-flow/graph.db`; nodes scope by `sessionId`/`cwd`.
