# MVP quickstart — capture new conversations

Goal: prove the Stop hook captures new Claude Code conversations into the graph DB.
Runs in **keyword mode** (stdlib only — no API key, no `pip install`).

## 1. Install the hook (once)

```bash
python3 scripts/install_hook.py --extractor keyword
```

Adds a `Stop` hook to `~/.claude/settings.json` (other settings preserved). It fires once
per assistant turn in *any* Claude Code session and writes to `~/.context-flow/graph.db`.

## 2. Generate a conversation

Open a **new** Claude Code session in any project and send a prompt. When the turn finishes,
the hook spawns a detached worker that ingests the new Q→A pair. (Your current session is
captured too, going forward.)

## 3. Inspect what was captured

```bash
export CONTEXT_FLOW_EXTRACTOR=keyword           # silences the optional anthropic import
python3 -m context_flow.entrypoints.cli sessions          # list sessions + node counts
python3 -m context_flow.entrypoints.cli graph <session_id># nodes + edges as JSON
```

Or via the HTTP server:

```bash
python3 -m context_flow.entrypoints.http_api              # http://127.0.0.1:8765
curl localhost:8765/sessions
curl localhost:8765/sessions/<session_id>/graph                  # real dialogue only (default)
curl "localhost:8765/sessions/<session_id>/graph?include=all"    # include command/system turns
```

`?include=` is `conversation` (default), `all`, or `commands` — clients choose which turns
to return. CLI equivalent: `context-flow graph <id> --include all`.

## Change the model (Claude only)

```bash
context-flow model                       # show current + supported models
context-flow model claude-sonnet-4-6     # switch (validated, persisted to config.json)
# or over HTTP: GET /model, POST /model {"model": "..."}
```

New conversations use the new model automatically. To relabel an **already-indexed** session:

```bash
context-flow index <session_id> --reindex          # clear + re-extract with the current model
# or: curl -X POST localhost:8765/sessions/<session_id>/reindex
```

## Switch to Claude topic labels (later)

Keyword mode labels topics from the first line + keywords. For real Opus 4.8 labels:

```bash
pip install -e .                 # needs Python ≥ 3.10
export ANTHROPIC_API_KEY=sk-...  # must be visible to the hook's environment
python3 scripts/install_hook.py  # re-install without --extractor (uses claude)
```

## Uninstall

```bash
python3 scripts/install_hook.py --uninstall
```

## Where things live

- DB: `~/.context-flow/graph.db`  ·  worker log: `~/.context-flow/ingest.log`
- Hook config: `~/.claude/settings.json` → `hooks.Stop`
