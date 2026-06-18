# context-flow — diary

Non-blocking questions and considerations gathered during the build. None of these
blocked progress; they're decisions/cleanups to handle later. Roughly ordered by impact.

## Open questions (need a product/design decision)

1. ~~**Subagent sidechain transcripts.**~~ **RESOLVED** — instead of filtering them out, we
   surface sub-agents as first-class graph elements. The `Agent`/`Task` tool call becomes a
   `subagent` node, and its sidechain transcript (`<session>/subagents/agent-<id>.jsonl`,
   linked via the `agentId:` in the tool result) is parsed and nested under it via `delegates`
   edges. Sub-agent files are excluded from session discovery (`_is_subagent_path`) so they no
   longer appear as standalone sessions. See `parse_subagent`, `subagent_node_id`, and
   `IngestTranscript._ingest_subagent`.

2. **Skill-launch / injected user messages.** When a skill is invoked, Claude Code writes
   a `user`-role text message (e.g. the `claude-api` skill's "Base directory…" message).
   These currently count as Q→A pairs. If we only want genuine human prompts, filter on
   `promptSource`/`userType` in `_is_real_user_prompt`. Decision: which message sources
   count as a "question"?

3. **Global DB vs per-project.** By design the hook is global and all projects' nodes land
   in one `~/.context-flow/nodes.db` (each node keeps `cwd`/`session_id`). Confirm that's
   desired, or do we want per-project databases / a project filter in the fetch API?

4. **Topic-extraction cost model.** Every new pair = one Opus 4.8 call. For heavy users
   this adds up. Options to consider: cheaper model for classification, the keyword
   extractor as default with Claude on-demand, batching, or caching by question hash.

5. **Privacy / retention.** Questions and answers are stored verbatim in plaintext SQLite
   and may contain secrets or PII. Decide on redaction, retention/TTL, or an opt-out per
   project before this is used broadly.

## Considerations / risks (FYI, lower urgency)

6. **Live Claude extractor is unverified.** No API key in the build sandbox, so
   `ClaudeTopicExtractor` was never exercised. The riskiest unknown: whether the installed
   `anthropic` SDK accepts `output_config` carrying **both** `effort` and `format`. If it
   400s, split it — use `messages.parse()` for the schema and drop `effort` (or set effort
   via a path the SDK supports). Validate with one real call after `pip install -e .`.

7. **`ANTHROPIC_API_KEY` in the hook environment.** The detached worker needs the key.
   Confirm it's present in the environment Claude Code launches hooks with; if not, decide
   how to source it (e.g. read from a config file, or document an env setup step). Today,
   a missing key silently degrades to the keyword extractor (logged, not fatal).

8. **Last-turn failure has no auto-retry.** Ingest is retried on the *next* Stop hook
   because we re-parse the full transcript. But if extraction fails on the **final** turn
   of a session, there's no future hook to retry it — the pair stays unindexed until a
   manual `index <session_id>`. Consider a small retry, or a "reconcile recent sessions"
   sweep.

9. **Duplicate topic calls under rapid turns.** `INSERT OR IGNORE` prevents duplicate
   *rows*, but two detached workers racing on the same brand-new pair could both make the
   (paid) topic API call before either writes. A per-pair claim/lock would save tokens.

10. **Python version mismatch.** `pyproject.toml` says `requires-python >=3.10`, but the
    local machine is 3.9.6. Code runs on 3.9 thanks to `from __future__ import annotations`.
    Decide: officially support 3.9, or require 3.10+ (and run under a 3.10+ venv).

11. **Hook command pins `sys.executable`.** `install_hook.py` writes the absolute Python
    path captured at install time. If the user switches venv/Python, the hook breaks until
    re-run. Acceptable, but worth a note in setup docs.

12. **Remote URL looks unusual.** `https://github.com/kellnguyen_axoncorp/context-flow` —
    `kellnguyen_axoncorp` is an atypical GitHub owner. If a push 404s, verify the org/user
    name first.

13. **`seq` semantics.** `seq` is the pair's position in the full-transcript parse. Stable
    as long as Claude Code only appends. If transcripts are ever rewritten/compacted on
    disk, `seq` could shift for unindexed pairs. Not an issue today; flagging the assumption.

14. **Resumed sessions / cross-session threading.** `parent_id` links pairs only within one
    session. Resumed sessions (`--resume`) or sessions that fork aren't threaded together.
    If the graph should span resumes, we'd need a session-lineage concept.

15. **Docker image not live-verified.** The build sandbox had Docker installed but the
    daemon was not running, so `docker compose up --build` was never actually executed.
    I validated `docker compose config` (renders correctly) and the Dockerfile is a plain
    `python:3.12-slim` + `pip install .`. Run `docker compose up --build` once on a machine
    with the daemon running to confirm.

16. **Container hosts the API only, not live capture.** The real-time Stop hook must run on
    the host (Claude Code invokes it in your shell), so Docker covers query + index + serve,
    while `install_hook.py` on the host covers real-time capture. If we ever want capture
    fully containerized, we'd need a different mechanism (e.g. a file watcher on the mounted
    transcripts dir) — flagged as a possible future direction.

17. **Bulk index over HTTP is synchronous.** `POST /index {"all": true}` indexes every
    session in the request thread and only responds when done — slow with the Claude
    extractor over many sessions, and it holds the HTTP connection open. Consider running it
    in a background thread with a job id + a status endpoint if bulk indexing via HTTP
    becomes common. (Per-session index is fast and fine synchronously.)

18. **No auth / rate limiting on the server.** The HTTP API is unauthenticated. It's bound
    to localhost by default which is acceptable for a local tool, but if it's ever exposed
    beyond localhost (or proxied), it needs auth — it serves full conversation content and
    can trigger paid indexing.

## Clean-architecture + frontend-model alignment round

19. **Node/Edge model now follows the frontend contract.** Per the frontend team's spec we
    emit, per Q→A pair: a `message` node + a `decision` node, joined by a `produces` edge,
    with `next` edges chaining message nodes. Decisions taken (confirm if you disagree):
    - **NodeType for the topic is `decision`** (per your choice "message + decision node").
      Semantically our topic isn't always a literal decision; if that bothers the frontend,
      the alternative is a generic/`assumption` node or a dedicated `topic` type.
    - **`state` defaults to `seed`** for both node types — we don't do KB fetch/linking, and
      `seed` ("placed, no KB context yet") is the most honest of the available states.
      Revisit if the UI expects `understood` for processed nodes.
    - **decision node id = `<messageId>:decision`** (deterministic, so ingest stays idempotent
      and `source` lookup can strip the suffix). Change the scheme if the frontend wants
      content-addressed ids for analyzable nodes.

20. **We only emit `message`/`decision` nodes and `next`/`produces` edges.** The rest of the
    frontend taxonomy (service/schema/api/owner/assumption/risk/todo/branch/adr; edges
    references/depends_on/supersedes/resolves/owns/branch_fork/branch_return) needs richer
    extraction we don't have yet. `branch_fork`/`branch_return` in particular means
    cross-session linking is **declared in the contract but not produced** — our edges are
    currently within-session. Flag for when branch detection is built.

21. **Click-through navigation depends on `transcriptPath` + `messageId`.** `GET
    /nodes/<id>/source` returns the original question/answer plus `sessionId`, `cwd`, and the
    transcript file path. Confirm what the frontend actually needs to "navigate back to the
    original conversation" — a deep link by sessionId+messageId, or the raw transcript path?
    Right now we hand over all of it; we can trim or add a canonical link format on request.

22. **DB filename changed `nodes.db` → `graph.db`** (schema is now nodes/edges/sources, not a
    single table). Any DB created by the earlier version is orphaned — re-index to repopulate.
    `*.db` is gitignored so nothing to clean up in the repo.

23. **Linter = ruff** (configured in `pyproject.toml`: E/F/I/UP/B/SIM/C4/N/RUF, line-length
    100). `make lint` / `make format` / `make check`. The architectural dependency rule is
    documented in the README but **not machine-enforced** — if you want it enforced in CI,
    add `import-linter` with a layered contract (domain ← application ← adapters ←
    infrastructure ← entrypoints). Left out for now to avoid another dependency.

24. **Origin filtering (command/system turns).** Each turn is classified `user` vs `command`
    (`domain/classification.py`) and stored on the node; read endpoints filter via
    `?include=conversation|all|commands` (default `conversation`). Two follow-ups:
    - **`next`-chain gap:** filtering drops edges touching excluded nodes, so removing a
      mid-conversation command turn leaves a gap (prev message no longer links to next).
      Acceptable for MVP; if the frontend wants an unbroken chain, bridge across removed
      nodes at read time (reconnect predecessor→successor).
    - **Re-classification / relabeling:** ingest is idempotent on uuid, so changing the
      classifier or the model doesn't update already-stored nodes. **Resolved** for a single
      session via re-index (`index <id> --reindex` / `POST /sessions/<id>/reindex`, which
      clears the session then re-extracts). There's no bulk "reindex --all" yet — add if needed.
    - **`origin` is emitted on each node** (extra key beyond the strict frontend contract) so
      the UI can also filter/style client-side; drop it from `presenters.node_to_dict` if the
      frontend wants the exact interface.
