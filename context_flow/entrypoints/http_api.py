"""HTTP server exposing the graph API.

Stdlib-only, localhost-bound by default (serves conversation content). Routing is the
pure :func:`dispatch` function for testability; the handler just does I/O.

Endpoints
---------
GET  /  ·  /flow                      → read-only graph viewer (HTML, served from adapters/web)
GET  /health                          → {"status": "ok"}
GET  /sessions                        → on-disk sessions + indexed status
GET  /model                           → {model, supported}
POST /model   {"model": "claude-…"}   → set the extraction model (Claude only)
GET  /sessions/<id>/graph[?include=]  → {nodes, edges} for one session
GET  /sessions/<id>/conversation      → {pairs} parsed from the transcript (works un-indexed)
GET  /graph[?include=]                → {nodes, edges} across all sessions
GET  /nodes/<node_id>/source          → original conversation content (click-through)
POST /sessions/<id>/index             → index one old session (idempotent)
POST /sessions/<id>/reindex           → clear + re-extract a session (e.g. after model switch)
POST /sessions/<id>/branch            → create branch at turn {"turn_index": N, "summary_type": "ai"|"compressed"}
GET  /sessions/<id>/adrs              → list the session's decision records (ADRs)
POST /sessions/<id>/adrs/draft        → agent-prefilled ADR from a turn {"source_message_id"}
POST /sessions/<id>/adrs              → record an ADR {"title", "decision", "rationale",
                                       "status", "source_message_id"}
POST /index   {"all": true} | {"session_id": …}
POST /api/chat {"sessionId": …, "prompt": …}  → stream `claude -p` (NDJSON), then index the
                                       session so the new turn folds into the graph

`include` selects which turns to return: `conversation` (default — real dialogue only),
`all` (everything), or `commands` (only slash-command/system turns).

Run: python -m context_flow.entrypoints.http_api [--host H] [--port N]
"""

from __future__ import annotations

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from ..adapters import presenters, web
from ..adapters.chat import claude_cli as chat_cli
from ..infrastructure import config
from ..infrastructure.config import from_env
from ..infrastructure.container import Container

_GRAPH_RE = re.compile(r"^/sessions/([^/]+)/graph$")
_CONVO_RE = re.compile(r"^/sessions/([^/]+)/conversation$")
_INDEX_RE = re.compile(r"^/sessions/([^/]+)/index$")
_REINDEX_RE = re.compile(r"^/sessions/([^/]+)/reindex$")
_BRANCH_RE = re.compile(r"^/sessions/([^/]+)/branch$")
_ADRS_RE = re.compile(r"^/sessions/([^/]+)/adrs$")
_ADR_DRAFT_RE = re.compile(r"^/sessions/([^/]+)/adrs/draft$")
_SOURCE_RE = re.compile(r"^/nodes/([^/]+)/source$")

# include= → which node origins to return
_INCLUDE = {
    "conversation": ("user",),  # default: real dialogue only
    "all": None,  # everything
    "commands": ("command",),  # only slash-command / system turns
}


def _origins(query: dict[str, list[str]] | None) -> tuple[str, ...] | None:
    include = (query or {}).get("include", ["conversation"])[0]
    return _INCLUDE.get(include, ("user",))


def dispatch(
    container: Container,
    method: str,
    path: str,
    query: dict[str, list[str]] | None = None,
    body: dict | None = None,
) -> tuple[int, dict]:
    if method == "GET" and path == "/health":
        return 200, {"status": "ok"}

    if method == "GET" and path == "/sessions":
        sessions = container.list_sessions.execute()
        return 200, {"sessions": [presenters.session_to_dict(s) for s in sessions]}

    if method == "GET" and path == "/model":
        return 200, {"model": container.model, "supported": list(config.SUPPORTED_MODELS)}

    if method == "POST" and path == "/model":
        model = (body or {}).get("model")
        try:
            config.set_model(model, container.settings.data_dir)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        container.set_model(model)
        return 200, {"model": container.model}

    if method == "GET" and path == "/graph":
        nodes, edges = container.get_full_graph.execute(_origins(query))
        return 200, presenters.graph_to_dict(nodes, edges)

    m = _GRAPH_RE.match(path)
    if method == "GET" and m:
        nodes, edges = container.get_session_graph.execute(m.group(1), _origins(query))
        return 200, presenters.graph_to_dict(nodes, edges)

    m = _CONVO_RE.match(path)
    if method == "GET" and m:
        pairs = container.get_conversation.execute(m.group(1))
        if pairs is None:
            return 404, {"error": f"no transcript found for session {m.group(1)!r}"}
        return 200, {"pairs": [presenters.pair_to_dict(p) for p in pairs]}

    m = _ADR_DRAFT_RE.match(path)
    if m and method == "POST":
        smid = (body or {}).get("source_message_id")
        if not smid:
            return 400, {"error": "source_message_id is required"}
        try:
            draft = container.draft_adr.execute(smid)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 200, presenters.adr_draft_to_dict(draft, smid)

    m = _ADRS_RE.match(path)
    if m and method == "GET":
        adrs = container.list_adrs.execute(m.group(1))
        return 200, {"adrs": [presenters.node_to_dict(n) for n in adrs]}
    if m and method == "POST":
        return _create_adr(container, m.group(1), body or {})

    m = _SOURCE_RE.match(path)
    if method == "GET" and m:
        source = container.get_node_source.execute(m.group(1))
        if source is None:
            return 404, {"error": f"no source for node {m.group(1)!r}"}
        return 200, presenters.source_to_dict(source)

    m = _INDEX_RE.match(path)
    if method == "POST" and m:
        return _index_one(container, m.group(1))

    m = _REINDEX_RE.match(path)
    if method == "POST" and m:
        session_id = m.group(1)
        written = container.reindex_session.execute(session_id)
        if written < 0:
            return 404, {"error": f"no transcript found for session {session_id!r}"}
        return 200, {"session_id": session_id, "reindexed": True, "pairs": written}

    m = _BRANCH_RE.match(path)
    if method == "POST" and m:
        session_id = m.group(1)
        body = body or {}
        turn_index = body.get("turn_index")

        if turn_index is None:
            return 400, {"error": "turn_index is required"}

        summary_type = body.get("summary_type", "ai")
        if summary_type not in ("ai", "compressed"):
            return 400, {"error": "summary_type must be 'ai' or 'compressed'"}
        try:
            result = container.branch_session.execute(
                session_id=session_id,
                turn_index=turn_index,
                summary_type=summary_type
            )
            return 200, result
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except Exception as exc:
            return 500, {"error": str(exc)}

    if method == "POST" and path == "/index":
        body = body or {}
        if body.get("session_id"):
            return _index_one(container, body["session_id"])
        if body.get("all"):
            results = container.index_all.execute()
            return 200, {"all": True, "new_pairs": sum(w for _, w in results)}
        return 400, {"error": 'POST /index requires {"all": true} or {"session_id": "..."}'}

    return 404, {"error": "not found", "method": method, "path": path}


def _create_adr(container: Container, session_id: str, body: dict) -> tuple[int, dict]:
    try:
        node = container.create_adr.execute(
            session_id=session_id,
            title=body.get("title") or "",
            decision=body.get("decision") or "",
            rationale=body.get("rationale") or "",
            status=body.get("status") or "accepted",
            source_message_id=body.get("source_message_id"),
        )
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, presenters.node_to_dict(node)


def _index_one(container: Container, session_id: str) -> tuple[int, dict]:
    written = container.index_session.execute(session_id)
    if written < 0:
        return 404, {"error": f"no transcript found for session {session_id!r}"}
    return 200, {"session_id": session_id, "indexed": True, "new_pairs": written}


def _make_handler(container: Container) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "context-flow/0.1"

        def _respond(self, method: str) -> None:
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            body = None
            if method == "POST":
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                if raw:
                    try:
                        body = json.loads(raw)
                    except json.JSONDecodeError:
                        self._write(400, {"error": "invalid JSON body"})
                        return
            try:
                status, payload = dispatch(container, method, parsed.path, query, body)
            except Exception as exc:
                status, payload = 500, {"error": str(exc)}
            self._write(status, payload)

        def _write(self, status: int, payload: dict) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _write_html(self, html: str) -> None:
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            # served fresh from disk each request; don't let the browser cache a stale UI
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            # web routes serve the read-only viewer (HTML); everything else is JSON
            html = web.html_for(urlparse(self.path).path)
            if html is not None:
                self._write_html(html)
                return
            self._respond("GET")

        def do_POST(self) -> None:
            if urlparse(self.path).path == "/api/chat":
                self._chat()
                return
            self._respond("POST")

        def _chat(self) -> None:
            # Stream `claude -p` for the chat pane, then fold the new turn into the graph.
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            except json.JSONDecodeError:
                self._write(400, {"error": "invalid JSON body"})
                return
            prompt = (body.get("prompt") or "").strip()
            session_id = body.get("sessionId") or None
            if not prompt:
                self._write(400, {"error": "empty prompt"})
                return
            if session_id and not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
                self._write(400, {"error": "bad session id"})
                return

            infos = container.transcripts.find(session_id) if session_id else []
            cwd = infos[0].cwd if infos else (body.get("cwd") or "")
            cmd, sid = chat_cli.build_command(session_id, prompt, bool(infos))

            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            def emit(obj: dict) -> None:
                self.wfile.write((json.dumps(obj) + "\n").encode("utf-8"))
                self.wfile.flush()

            try:
                emit({"type": "_meta", "sessionId": sid})
                for line in chat_cli.stream(cmd, cwd):
                    self.wfile.write((line + "\n").encode("utf-8"))
                    self.wfile.flush()
                # fold the new turn(s) into the graph (idempotent; names via extraction)
                try:
                    container.index_session.execute(sid)
                except Exception as exc:  # pragma: no cover - best-effort
                    emit({"type": "error", "message": f"index after chat failed: {exc}"})
                emit({"type": "_done", "sessionId": sid})
            except (BrokenPipeError, ConnectionResetError):
                pass  # client navigated away

        def log_message(self, fmt: str, *args) -> None:
            sys.stderr.write(f"{self.address_string()} - {fmt % args}\n")

    return Handler


def serve(
    container: Container | None = None, host: str | None = None, port: int | None = None
) -> None:
    settings = from_env()
    container = container or Container(settings)
    host = host or settings.host
    port = port or settings.port
    httpd = ThreadingHTTPServer((host, port), _make_handler(container))
    print(f"context-flow server listening on http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down")
        httpd.shutdown()


def main(argv: list[str] | None = None) -> int:
    import argparse

    settings = from_env()
    parser = argparse.ArgumentParser(prog="context_flow.entrypoints.http_api")
    parser.add_argument("--host", default=settings.host)
    parser.add_argument("--port", type=int, default=settings.port)
    args = parser.parse_args(argv)
    serve(Container(settings), args.host, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
