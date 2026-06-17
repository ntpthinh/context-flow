#!/usr/bin/env python3
"""
Claude Code chat-history viewer.

Scans ~/.claude/projects/<encoded-path>/*.jsonl (the transcripts Claude Code
writes for every session) and serves a small local web UI to browse them.

No third-party dependencies — stdlib only.

Usage:
    python3 server.py [--port 8765] [--root ~/.claude/projects]
Then open http://localhost:8765
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote, unquote

PROJECTS_ROOT = os.path.expanduser("~/.claude/projects")
CONTEXT_FLOW_DIR = os.path.join(PROJECTS_ROOT, "..", "context-flow")
CONTEXT_FLOW_DB = os.path.normpath(os.path.join(CONTEXT_FLOW_DIR, "contextflow.db"))


# ----------------------------------------------------------------------------
# Transcript parsing
# ----------------------------------------------------------------------------

def decode_project_name(dirname):
    """Fallback decode of an encoded dir name.

    Claude Code encodes the project path by replacing both '/' and '-' with
    '-', which is lossy (event-conductor -> event/conductor). We only use this
    when no transcript cwd is available; otherwise project_cwd() is accurate.
    """
    path = dirname
    if path.startswith("-"):
        path = "/" + path[1:]
    return path.replace("-", "/")


def project_cwd(project_dir):
    """Read the true cwd from the first transcript that has one (accurate path)."""
    pdir = os.path.join(PROJECTS_ROOT, project_dir)
    try:
        files = sorted(f for f in os.listdir(pdir) if f.endswith(".jsonl"))
    except OSError:
        return None
    for f in files:
        for obj in iter_jsonl(os.path.join(pdir, f)):
            if obj.get("cwd"):
                return obj["cwd"]
    return None


def short_project_label(path):
    parts = [p for p in (path or "").split("/") if p]
    return parts[-1] if parts else path


def iter_jsonl(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def extract_text(content):
    """Flatten message content (string or list of blocks) to a snippet of text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for block in content:
            if not isinstance(block, dict):
                continue
            t = block.get("type")
            if t == "text":
                out.append(block.get("text", ""))
            elif t == "thinking":
                out.append(block.get("thinking", ""))
            elif t == "tool_use":
                out.append(f"[tool: {block.get('name', '?')}]")
            elif t == "tool_result":
                out.append("[tool result]")
        return " ".join(out)
    return ""


def real_user_text(content):
    """Genuine typed text only — ignores tool_result/tool_use blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = [b.get("text", "") for b in content
               if isinstance(b, dict) and b.get("type") == "text"]
        return " ".join(t for t in out if t)
    return ""


def is_noise_user_msg(text):
    """Skip injected/local-command/system messages when picking a title."""
    if not text:
        return True
    t = text.strip()
    return (
        t.startswith("<local-command")
        or t.startswith("<command-name>")
        or t.startswith("<command-message>")
        or t.startswith("Caveat:")
        or t.startswith("<system-reminder>")
    )


def session_summary(path):
    """Lightweight metadata for the session list."""
    first_prompt = None
    start_ts = None
    end_ts = None
    branch = None
    version = None
    cwd = None
    msg_count = 0
    total_in = 0
    total_out = 0

    for obj in iter_jsonl(path):
        ts = obj.get("timestamp")
        if ts:
            if start_ts is None:
                start_ts = ts
            end_ts = ts
        if obj.get("gitBranch"):
            branch = obj["gitBranch"]
        if obj.get("version"):
            version = obj["version"]
        if obj.get("cwd"):
            cwd = obj["cwd"]

        typ = obj.get("type")
        if typ in ("user", "assistant"):
            msg = obj.get("message", {})
            if not obj.get("isMeta"):
                msg_count += 1
            if typ == "assistant":
                usage = msg.get("usage", {})
                total_in += usage.get("input_tokens", 0) or 0
                total_out += usage.get("output_tokens", 0) or 0
            if first_prompt is None and typ == "user" and not obj.get("isMeta"):
                text = real_user_text(msg.get("content"))
                if not is_noise_user_msg(text):
                    first_prompt = text.strip()[:200]

    sid = os.path.splitext(os.path.basename(path))[0]
    return {
        "id": sid,
        "title": first_prompt or "(no prompt)",
        "start": start_ts,
        "end": end_ts,
        "branch": branch,
        "version": version,
        "cwd": cwd,
        "messages": msg_count,
        "tokens_in": total_in,
        "tokens_out": total_out,
        "mtime": os.path.getmtime(path),
        "size": os.path.getsize(path),
    }


def list_projects():
    projects = []
    if not os.path.isdir(PROJECTS_ROOT):
        return projects
    for name in sorted(os.listdir(PROJECTS_ROOT)):
        pdir = os.path.join(PROJECTS_ROOT, name)
        if not os.path.isdir(pdir):
            continue
        sessions = [f for f in os.listdir(pdir) if f.endswith(".jsonl")]
        if not sessions:
            continue
        last = max(
            (os.path.getmtime(os.path.join(pdir, s)) for s in sessions),
            default=0,
        )
        real_path = project_cwd(name) or decode_project_name(name)
        projects.append({
            "dir": name,
            "label": short_project_label(real_path),
            "path": real_path,
            "sessions": len(sessions),
            "last": last,
        })
    projects.sort(key=lambda p: p["last"], reverse=True)
    return projects


def list_sessions(project_dir):
    pdir = os.path.join(PROJECTS_ROOT, project_dir)
    out = []
    if not os.path.isdir(pdir):
        return out
    for f in os.listdir(pdir):
        if not f.endswith(".jsonl"):
            continue
        try:
            out.append(session_summary(os.path.join(pdir, f)))
        except OSError:
            continue
    out.sort(key=lambda s: s["mtime"], reverse=True)
    return out


def load_session(project_dir, session_id):
    """Full event list for rendering a conversation."""
    # session_id is sanitized to avoid path traversal
    if not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", project_dir):
        return None
    path = os.path.join(PROJECTS_ROOT, project_dir, session_id + ".jsonl")
    if not os.path.isfile(path):
        return None

    events = []
    for obj in iter_jsonl(path):
        typ = obj.get("type")
        if typ not in ("user", "assistant"):
            continue
        msg = obj.get("message", {})
        role = msg.get("role", typ)
        content = msg.get("content")
        blocks = normalize_blocks(content)
        if not blocks:
            continue
        usage = msg.get("usage", {}) if typ == "assistant" else {}
        events.append({
            "role": role,
            "ts": obj.get("timestamp"),
            "isMeta": bool(obj.get("isMeta")),
            "isSidechain": bool(obj.get("isSidechain")),
            "model": msg.get("model"),
            "blocks": blocks,
            "usage": {
                "in": usage.get("input_tokens", 0),
                "out": usage.get("output_tokens", 0),
                "cache_read": usage.get("cache_read_input_tokens", 0),
            },
        })
    return {"id": session_id, "events": events}


def normalize_blocks(content):
    """Return a list of {type, ...} blocks for the UI."""
    blocks = []
    if isinstance(content, str):
        if content.strip():
            blocks.append({"type": "text", "text": content})
        return blocks
    if not isinstance(content, list):
        return blocks
    for b in content:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "text":
            blocks.append({"type": "text", "text": b.get("text", "")})
        elif t == "thinking":
            blocks.append({"type": "thinking", "text": b.get("thinking", "")})
        elif t == "tool_use":
            blocks.append({
                "type": "tool_use",
                "name": b.get("name", "?"),
                "input": b.get("input", {}),
            })
        elif t == "tool_result":
            blocks.append({
                "type": "tool_result",
                "text": extract_text(b.get("content")),
                "is_error": bool(b.get("is_error")),
            })
    return blocks


# ----------------------------------------------------------------------------
# Chat — drive the headless Claude Code CLI so history stays unified
# ----------------------------------------------------------------------------

def resolve_cwd(project_dir):
    cwd = project_cwd(project_dir) or decode_project_name(project_dir)
    if not cwd or not os.path.isdir(cwd):
        cwd = os.path.expanduser("~")
    return cwd


def transcript_path(project_dir, session_id):
    return os.path.join(PROJECTS_ROOT, project_dir, session_id + ".jsonl")


def build_chat_cmd(session_id, prompt, model, project_dir=""):
    """Resume an existing session (appends to same transcript) or start a new
    one with a known id. If a session_id is given whose transcript does not yet
    exist (e.g. assigned by the graph store), create it with that id so the
    graph and the real Claude session stay in sync. Full-access posture."""
    claude = shutil.which("claude") or "claude"
    cmd = [
        claude, "-p", prompt,
        "--output-format", "stream-json",
        "--verbose",
        "--dangerously-skip-permissions",
    ]
    if session_id:
        sid = session_id
        exists = project_dir and os.path.isfile(transcript_path(project_dir, sid))
        cmd += (["--resume", sid] if exists else ["--session-id", sid])
    else:
        sid = str(uuid.uuid4())
        cmd += ["--session-id", sid]
    if model:
        cmd += ["--model", model]
    return cmd, sid


# ----------------------------------------------------------------------------
# Context Flow — SQLite-backed GraphStore (sessions / messages / nodes / edges)
# ----------------------------------------------------------------------------

_db_lock = threading.Lock()


def _db():
    os.makedirs(CONTEXT_FLOW_DIR, exist_ok=True)
    conn = sqlite3.connect(CONTEXT_FLOW_DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_graph_db():
    with _db_lock, _db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (
          id TEXT PRIMARY KEY, project TEXT, label TEXT, type TEXT,
          created_at INTEGER, parent_session_id TEXT, fork_from_msg_id TEXT,
          seed_summary TEXT, return_to_msg_id TEXT, return_summary TEXT,
          status TEXT DEFAULT 'active'
        );
        CREATE TABLE IF NOT EXISTS messages (
          id TEXT PRIMARY KEY, project TEXT, session_id TEXT, role TEXT, type TEXT,
          content TEXT, created_at INTEGER, adr_json TEXT,
          spawned_session_id TEXT, from_session_id TEXT, return_summary TEXT
        );
        CREATE TABLE IF NOT EXISTS nodes (
          id TEXT PRIMARY KEY, project TEXT, type TEXT, label TEXT, state TEXT,
          meta_json TEXT, created_at INTEGER, updated_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS node_refs (
          node_id TEXT, project TEXT, session_id TEXT, message_id TEXT, reason TEXT,
          UNIQUE(node_id, message_id, reason)
        );
        CREATE TABLE IF NOT EXISTS edges (
          id TEXT PRIMARY KEY, project TEXT, from_id TEXT, to_id TEXT, type TEXT,
          created_at INTEGER, label TEXT,
          UNIQUE(project, from_id, to_id, type)
        );
        CREATE INDEX IF NOT EXISTS idx_msg_sess ON messages(project, session_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_refs_node ON node_refs(node_id);
        """)


def _now():
    return int(time.time() * 1000)


# --- light heuristic node extraction (phase 1, no LLM) ----------------------

_CODE_SPAN = re.compile(r"`([^`\n]{2,60})`")


def classify_token(tok):
    """Guess a NodeType from a backticked token. Returns None to ignore."""
    t = tok.strip()
    if not t or " " in t and not re.search(r"[._]", t):
        return None
    # API / method:  Service.Method, foo.bar(), GET /path
    if re.match(r"^[A-Z][A-Za-z0-9]+\.[A-Za-z][A-Za-z0-9]+$", t) or t.endswith("()") \
            or re.match(r"^(GET|POST|PUT|DELETE|PATCH)\s+/", t):
        return "api"
    # service: kebab with service-ish suffix, or *-svc / *-service
    if re.match(r"^[a-z0-9]+(-[a-z0-9]+)+$", t) and re.search(r"(svc|service|sync|infra|datastore|kafka|rms|tooling)", t):
        return "service"
    # schema / table / topic: snake_case or *_v\d
    if re.match(r"^[a-z][a-z0-9]*(_[a-z0-9]+)+$", t) or re.search(r"_v\d+$", t):
        return "schema"
    return None


def node_id_for(label):
    """Content-addressed id for KB-ish nodes so repeated mentions upsert."""
    return "kb_" + hashlib.sha1(label.strip().lower().encode()).hexdigest()[:12]


def extract_seed_nodes(content):
    """Return [(label, type)] of likely KB entities from a message body."""
    seen, out = set(), []
    for m in _CODE_SPAN.finditer(content or ""):
        tok = m.group(1).strip()
        typ = classify_token(tok)
        if typ and tok.lower() not in seen:
            seen.add(tok.lower())
            out.append((tok, typ))
    return out


def is_chat_noise(text):
    """Synthetic transcript markers that aren't real conversation."""
    t = (text or "").strip()
    return (not t
            or t.startswith("[Request interrupted")
            or t.startswith("[Request cancelled")
            or t.startswith("API Error")
            or t.startswith("(no content")
            or t.startswith("<command-")
            or t.startswith("<local-command")
            or t.startswith("Caveat:"))


def summarize_tool_input(inp):
    try:
        s = inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False)
    except (TypeError, ValueError):
        s = str(inp)
    return s[:400]


class GraphStore:
    """Thin data-access layer matching the Context Flow data model."""

    # ---- sessions ----
    @staticmethod
    def session_exists(project, sid):
        with _db_lock, _db() as c:
            return c.execute("SELECT 1 FROM sessions WHERE id=? AND project=?",
                             (sid, project)).fetchone() is not None

    @staticmethod
    def create_session(project, label, stype, parent=None, sid=None):
        sid = sid or str(uuid.uuid4())
        with _db_lock, _db() as c:
            c.execute(
                """INSERT INTO sessions(id,project,label,type,created_at,
                   parent_session_id,fork_from_msg_id,seed_summary,status)
                   VALUES(?,?,?,?,?,?,?,?,'active')""",
                (sid, project, label, stype, _now(),
                 (parent or {}).get("sessionId"), (parent or {}).get("fromMsgId"),
                 (parent or {}).get("seedSummary")))
        return sid

    @staticmethod
    def set_session_return(project, branch_id, return_to_msg_id, return_summary):
        with _db_lock, _db() as c:
            c.execute("""UPDATE sessions SET return_to_msg_id=?, return_summary=?,
                         status='returned' WHERE id=? AND project=?""",
                      (return_to_msg_id, return_summary, branch_id, project))

    # ---- messages ----
    @staticmethod
    def add_message(project, session_id, role, mtype, content, extra=None):
        mid = str(uuid.uuid4())
        extra = extra or {}
        ts = _now()
        with _db_lock, _db() as c:
            c.execute(
                """INSERT INTO messages(id,project,session_id,role,type,content,
                   created_at,adr_json,spawned_session_id,from_session_id,return_summary)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (mid, project, session_id, role, mtype, content, ts,
                 json.dumps(extra["adrData"]) if extra.get("adrData") else None,
                 extra.get("spawnedSessionId"), extra.get("fromSessionId"),
                 extra.get("returnSummary")))
            # conversation-flow edge from the previous message in this session
            prev = c.execute(
                """SELECT id FROM messages WHERE project=? AND session_id=? AND id!=?
                   ORDER BY created_at DESC LIMIT 1""",
                (project, session_id, mid)).fetchone()
            if prev:
                GraphStore._edge(c, project, prev["id"], mid, "next")
        return mid, ts

    @staticmethod
    def attach_heuristic_nodes(project, session_id, message_id, content):
        """Create/Upsert seed KB nodes referenced by a message + edges."""
        created = []
        with _db_lock, _db() as c:
            for label, ntype in extract_seed_nodes(content):
                nid = node_id_for(label)
                row = c.execute("SELECT id FROM nodes WHERE id=? AND project=?",
                                (nid, project)).fetchone()
                if row:
                    c.execute("UPDATE nodes SET updated_at=? WHERE id=?", (_now(), nid))
                    reason = "mentioned"
                else:
                    c.execute("""INSERT INTO nodes(id,project,type,label,state,meta_json,
                                 created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)""",
                              (nid, project, ntype, label, "seed", "{}", _now(), _now()))
                    reason = "created"
                    created.append(nid)
                c.execute("""INSERT OR IGNORE INTO node_refs(node_id,project,session_id,
                             message_id,reason) VALUES(?,?,?,?,?)""",
                          (nid, project, session_id, message_id, reason))
                GraphStore._edge(c, project, message_id, nid,
                                 "produces" if reason == "created" else "references")
        return created

    @staticmethod
    def add_tool_node(project, session_id, message_id, name, input_summary):
        """A tool call becomes a node hung off the message that issued it."""
        nid = "tool_" + hashlib.sha1(
            (message_id + (name or "") + (input_summary or "") + str(uuid.uuid4())).encode()
        ).hexdigest()[:12]
        with _db_lock, _db() as c:
            c.execute("""INSERT INTO nodes(id,project,type,label,state,meta_json,
                         created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)""",
                      (nid, project, "tool", name or "tool", "linked",
                       json.dumps({"name": name, "input": input_summary}), _now(), _now()))
            c.execute("""INSERT OR IGNORE INTO node_refs(node_id,project,session_id,
                         message_id,reason) VALUES(?,?,?,?,?)""",
                      (nid, project, session_id, message_id, "created"))
            GraphStore._edge(c, project, message_id, nid, "produces")
        return nid

    @staticmethod
    def add_decision_node(project, session_id, message_id, adr):
        nid = "dec_" + hashlib.sha1((adr.get("title", "") + str(_now())).encode()).hexdigest()[:12]
        with _db_lock, _db() as c:
            c.execute("""INSERT INTO nodes(id,project,type,label,state,meta_json,
                         created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)""",
                      (nid, project, "decision", adr.get("title", "Decision"),
                       "understood", json.dumps(adr), _now(), _now()))
            c.execute("""INSERT OR IGNORE INTO node_refs(node_id,project,session_id,
                         message_id,reason) VALUES(?,?,?,?,?)""",
                      (nid, project, session_id, message_id, "created"))
            GraphStore._edge(c, project, message_id, nid, "produces")
        return nid

    @staticmethod
    def _edge(c, project, frm, to, etype, label=None):
        c.execute("""INSERT OR IGNORE INTO edges(id,project,from_id,to_id,type,
                     created_at,label) VALUES(?,?,?,?,?,?,?)""",
                  (str(uuid.uuid4()), project, frm, to, etype, _now(), label))

    @staticmethod
    def add_edge(project, frm, to, etype, label=None):
        with _db_lock, _db() as c:
            GraphStore._edge(c, project, frm, to, etype, label)

    @staticmethod
    def set_node_state(project, node_id, state):
        with _db_lock, _db() as c:
            c.execute("UPDATE nodes SET state=?, updated_at=? WHERE id=? AND project=?",
                      (state, _now(), node_id, project))

    # ---- serialize ----
    @staticmethod
    def snapshot(project):
        with _db_lock, _db() as c:
            sessions = [dict(r) for r in c.execute(
                "SELECT * FROM sessions WHERE project=? ORDER BY created_at", (project,))]
            messages = [dict(r) for r in c.execute(
                "SELECT * FROM messages WHERE project=? ORDER BY created_at", (project,))]
            nodes = [dict(r) for r in c.execute(
                "SELECT * FROM nodes WHERE project=? ORDER BY created_at", (project,))]
            edges = [dict(r) for r in c.execute(
                "SELECT * FROM edges WHERE project=?", (project,))]
            refs = [dict(r) for r in c.execute(
                "SELECT * FROM node_refs WHERE project=?", (project,))]
        refs_by_node = {}
        for r in refs:
            refs_by_node.setdefault(r["node_id"], []).append(
                {"sessionId": r["session_id"], "messageId": r["message_id"], "reason": r["reason"]})
        for n in nodes:
            n["refs"] = refs_by_node.get(n["id"], [])
            try:
                n["meta"] = json.loads(n.pop("meta_json") or "{}")
            except (ValueError, TypeError):
                n["meta"] = {}
        for m in messages:
            if m.get("adr_json"):
                try:
                    m["adrData"] = json.loads(m["adr_json"])
                except (ValueError, TypeError):
                    pass
            m.pop("adr_json", None)
        for e in edges:
            e["from"] = e.pop("from_id")   # data model uses Edge.from / Edge.to
            e["to"] = e.pop("to_id")
        return {"project": project, "sessions": sessions,
                "messages": messages, "nodes": nodes, "edges": edges}


# ----------------------------------------------------------------------------
# HTTP server
# ----------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def _json(self, payload, code=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, html):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        q = parse_qs(parsed.query)

        if path == "/":
            return self._html(INDEX_HTML)
        if path == "/chat":
            return self._html(CHAT_HTML)
        if path == "/flow":
            return self._html(CONTEXT_FLOW_HTML)
        if path == "/api/flow/graph":
            project = q.get("project", [""])[0]
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", project):
                return self._json({"error": "bad project"}, 400)
            return self._json(GraphStore.snapshot(project))
        if path == "/api/projects":
            return self._json(list_projects())
        if path == "/api/sessions":
            project = q.get("project", [""])[0]
            return self._json(list_sessions(project))
        if path == "/api/session":
            project = q.get("project", [""])[0]
            sid = q.get("id", [""])[0]
            data = load_session(project, sid)
            if data is None:
                return self._json({"error": "not found"}, 404)
            return self._json(data)
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._json({"error": "bad request"}, 400)

        if path == "/api/chat":
            return self._handle_chat(req)
        if path.startswith("/api/flow/"):
            return self._handle_flow(path, req)
        return self._json({"error": "not found"}, 404)

    # ---- Context Flow write endpoints --------------------------------------
    def _handle_flow(self, path, req):
        project = req.get("project") or ""
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", project):
            return self._json({"error": "bad project"}, 400)

        if path == "/api/flow/session":
            # main or branch session. parent = {sessionId, fromMsgId, seedSummary}
            parent = req.get("parent")
            label = (req.get("label") or "").strip()
            stype = "branch" if parent else "main"
            sid = GraphStore.create_session(project, label or stype, stype, parent)
            spawn_mid = None
            if parent:
                # marker in the parent thread + structural fork edge
                spawn_mid, _ = GraphStore.add_message(
                    project, parent["sessionId"], "agent", "branch_spawn",
                    parent.get("seedSummary") or "Forked a branch.",
                    {"spawnedSessionId": sid})
                GraphStore.add_edge(project, spawn_mid, sid, "session_fork")
            return self._json({"sessionId": sid, "spawnMessageId": spawn_mid})

        if path == "/api/flow/import":
            # ingest an existing Claude transcript as a main flow session
            sid = req.get("sessionId") or ""
            if not re.fullmatch(r"[A-Za-z0-9_-]+", sid):
                return self._json({"error": "bad session id"}, 400)
            if GraphStore.session_exists(project, sid):
                return self._json({"sessionId": sid, "imported": False})
            data = load_session(project, sid)
            if data is None:
                return self._json({"error": "transcript not found"}, 404)
            label = (req.get("label") or "").strip() or "imported"
            GraphStore.create_session(project, label, "main", sid=sid)
            # Collapse each run of consecutive Claude turns into ONE message node
            # (the final text). Intermediate "I'll look at…" narration is dropped
            # entirely — no message and no node. All tool calls in the run attach
            # to that final message.
            count = {"m": 0, "t": 0}
            st = {"last_mid": None, "text": None, "tools": []}

            def flush_run():
                anchor = st["last_mid"]
                if st["text"] is not None:
                    anchor, _ = GraphStore.add_message(project, sid, "agent", "text", st["text"])
                    GraphStore.attach_heuristic_nodes(project, sid, anchor, st["text"])
                    st["last_mid"] = anchor
                    count["m"] += 1
                if anchor:
                    for name, inp in st["tools"]:
                        GraphStore.add_tool_node(project, sid, anchor, name, inp)
                        count["t"] += 1
                st["text"] = None
                st["tools"] = []

            for ev in data["events"]:
                if ev.get("isMeta"):
                    continue
                text = " ".join(b.get("text", "") for b in ev["blocks"]
                                if b.get("type") == "text" and b.get("text")).strip()
                tus = [(b.get("name", "tool"), summarize_tool_input(b.get("input")))
                       for b in ev["blocks"] if b.get("type") == "tool_use"]
                if ev["role"] == "user" and text and not is_chat_noise(text):
                    flush_run()  # close the Claude run before the user's turn
                    mid, _ = GraphStore.add_message(project, sid, "user", "text", text)
                    GraphStore.attach_heuristic_nodes(project, sid, mid, text)
                    st["last_mid"] = mid
                    count["m"] += 1
                    for name, inp in tus:
                        GraphStore.add_tool_node(project, sid, mid, name, inp)
                        count["t"] += 1
                else:
                    if ev["role"] != "user" and text and not is_chat_noise(text):
                        st["text"] = text  # only the latest Claude text survives the run
                    st["tools"].extend(tus)
            flush_run()
            return self._json({"sessionId": sid, "imported": True,
                               "messages": count["m"], "tools": count["t"]})

        if path == "/api/flow/message":
            session_id = req.get("sessionId") or ""
            role = req.get("role") or "user"
            mtype = req.get("type") or "text"
            content = req.get("content") or ""
            if role not in ("user", "agent") or not session_id:
                return self._json({"error": "bad message"}, 400)
            extra = {}
            adr = req.get("adrData")
            if mtype == "decision" and adr:
                extra["adrData"] = adr
            mid, ts = GraphStore.add_message(project, session_id, role, mtype, content, extra)
            nodes = GraphStore.attach_heuristic_nodes(project, session_id, mid, content)
            for t in (req.get("tools") or []):
                GraphStore.add_tool_node(project, session_id, mid, t.get("name", "tool"),
                                         summarize_tool_input(t.get("input")))
            decision_node = None
            if mtype == "decision" and adr:
                decision_node = GraphStore.add_decision_node(project, session_id, mid, adr)
            return self._json({"messageId": mid, "createdAt": ts,
                               "seedNodes": nodes, "decisionNode": decision_node})

        if path == "/api/flow/return":
            # branch returns a finding to a message in its parent
            branch_id = req.get("sessionId") or ""
            to_msg = req.get("returnToMsgId") or ""
            summary = req.get("returnSummary") or ""
            parent_session = req.get("parentSessionId") or ""
            if not (branch_id and parent_session):
                return self._json({"error": "bad return"}, 400)
            mid, _ = GraphStore.add_message(
                project, parent_session, "agent", "branch_return", summary,
                {"fromSessionId": branch_id, "returnSummary": summary})
            GraphStore.set_session_return(project, branch_id, to_msg or mid, summary)
            GraphStore.add_edge(project, branch_id, mid, "session_return")
            return self._json({"messageId": mid})

        if path == "/api/flow/link":
            session_id = req.get("sessionId") or ""
            message_id = req.get("messageId") or ""
            if not (session_id and message_id):
                return self._json({"error": "bad link"}, 400)
            GraphStore.add_edge(project, session_id, message_id, "session_link",
                                req.get("label"))
            return self._json({"ok": True})

        if path == "/api/flow/nodestate":
            GraphStore.set_node_state(project, req.get("nodeId") or "",
                                      req.get("state") or "seed")
            return self._json({"ok": True})

        return self._json({"error": "not found"}, 404)

    # ---- streaming chat -----------------------------------------------------
    def _handle_chat(self, req):
        prompt = (req.get("prompt") or "").strip()
        project = req.get("project") or ""
        session_id = req.get("sessionId") or None
        model = req.get("model") or None

        if not prompt:
            return self._json({"error": "empty prompt"}, 400)
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", project):
            return self._json({"error": "bad project"}, 400)
        if session_id and not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
            return self._json({"error": "bad session id"}, 400)
        if model and not re.fullmatch(r"[A-Za-z0-9_.\[\]-]+", model):
            return self._json({"error": "bad model"}, 400)

        cmd, sid = build_chat_cmd(session_id, prompt, model, project)
        cwd = resolve_cwd(project)

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(obj):
            self.wfile.write((json.dumps(obj) + "\n").encode("utf-8"))
            self.wfile.flush()

        emit({"type": "_meta", "sessionId": sid, "project": project, "cwd": cwd})

        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, bufsize=1, env=os.environ.copy(),
            )
        except OSError as e:
            return emit({"type": "error", "message": f"failed to launch claude: {e}"})

        try:
            for line in proc.stdout:
                line = line.rstrip("\n")
                if not line:
                    continue
                try:
                    emit(json.loads(line))
                except json.JSONDecodeError:
                    emit({"type": "_log", "text": line})
            proc.wait()
            if proc.returncode:
                err = (proc.stderr.read() or "").strip()
                emit({"type": "error",
                      "message": err or f"claude exited with code {proc.returncode}"})
            emit({"type": "_done", "sessionId": sid})
        except (BrokenPipeError, ConnectionResetError):
            proc.kill()  # client navigated away — stop the agent


INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Claude Code History</title>
<style>
  :root {
    --bg:#1a1a1a; --panel:#222; --panel2:#2a2a2a; --border:#383838;
    --text:#e6e6e6; --muted:#9a9a9a; --accent:#d97757; --user:#2d3b4d;
    --tool:#2a3326; --think:#332a3d; --err:#4d2a2a;
  }
  * { box-sizing:border-box; }
  body { margin:0; font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
         background:var(--bg); color:var(--text); height:100vh; display:flex; }
  #sidebar { width:330px; min-width:330px; border-right:1px solid var(--border);
             display:flex; flex-direction:column; background:var(--panel); }
  #sidebar h1 { font-size:14px; margin:0; padding:14px 16px; border-bottom:1px solid var(--border);
                color:var(--accent); letter-spacing:.3px; display:flex; justify-content:space-between; }
  #live { font-size:11px; color:#5fb87a; cursor:pointer; font-weight:600;
          animation:pulse 2s infinite; }
  #live.off { color:var(--muted); animation:none; }
  @keyframes pulse { 0%,100%{opacity:1;} 50%{opacity:.45;} }
  #search { margin:10px; padding:7px 10px; background:var(--panel2); border:1px solid var(--border);
            border-radius:6px; color:var(--text); }
  #search::placeholder { color:var(--muted); }
  #list { overflow-y:auto; flex:1; }
  .proj { padding:9px 16px; cursor:pointer; border-bottom:1px solid var(--border);
          display:flex; justify-content:space-between; gap:8px; }
  .proj:hover { background:var(--panel2); }
  .proj .name { font-weight:600; }
  .proj .meta { color:var(--muted); font-size:12px; white-space:nowrap; }
  .proj.open { background:var(--panel2); }
  .sess { padding:8px 16px 8px 24px; cursor:pointer; border-bottom:1px solid var(--border);
          font-size:13px; }
  .sess:hover { background:#303030; }
  .sess.active { background:#3a3024; border-left:3px solid var(--accent); padding-left:21px; }
  .sess .title { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .sess .sub { color:var(--muted); font-size:11px; margin-top:2px;
               display:flex; gap:8px; flex-wrap:wrap; }
  #main { flex:1; display:flex; flex-direction:column; overflow:hidden; }
  #header { background:var(--bg); border-bottom:1px solid var(--border); padding:12px 20px; }
  #header .h-title { font-size:16px; font-weight:600; }
  #header .h-meta { color:var(--muted); font-size:12px; margin-top:4px; display:flex; gap:14px; flex-wrap:wrap;}
  #conv { flex:1; overflow-y:auto; padding:18px 20px 24px; }
  #composer { border-top:1px solid var(--border); background:var(--panel); padding:10px 14px;
              display:flex; gap:8px; align-items:flex-end; }
  #newchat { background:var(--panel2); border:1px solid var(--border); color:var(--text);
             border-radius:6px; padding:0 12px; height:42px; cursor:pointer; white-space:nowrap; }
  #newchat:hover { border-color:var(--accent); }
  #prompt { flex:1; resize:none; min-height:42px; max-height:180px; background:var(--panel2);
            color:var(--text); border:1px solid var(--border); border-radius:6px; padding:10px 12px;
            font:inherit; }
  #prompt:focus { outline:none; border-color:var(--accent); }
  #send { background:var(--accent); border:none; color:#fff; border-radius:6px; padding:0 20px;
          height:42px; cursor:pointer; font-weight:600; }
  #send:disabled { opacity:.45; cursor:default; }
  .turn.streaming { box-shadow:0 0 0 1px var(--accent) inset; }
  #ctx { color:var(--muted); font-size:11px; padding:4px 16px 0; min-height:14px; }
  .turn { margin-bottom:14px; border-radius:8px; border:1px solid var(--border); overflow:hidden; }
  .turn .role { font-size:11px; text-transform:uppercase; letter-spacing:.6px; padding:6px 12px;
                color:var(--muted); display:flex; justify-content:space-between; }
  .turn.user { background:var(--user); }
  .turn.assistant { background:var(--panel); }
  .turn.meta { opacity:.55; }
  .block { padding:4px 12px 10px; }
  .block pre { white-space:pre-wrap; word-break:break-word; margin:0; font-family:inherit; }
  .block.text { line-height:1.55; }
  .block.text > :first-child { margin-top:0; }
  .block.text > :last-child { margin-bottom:0; }
  .block.text p { margin:0 0 8px; white-space:pre-wrap; }
  .block.text h1,.block.text h2,.block.text h3,
  .block.text h4,.block.text h5,.block.text h6 { margin:14px 0 6px; line-height:1.3; }
  .block.text h1{font-size:1.4em;} .block.text h2{font-size:1.25em;}
  .block.text h3{font-size:1.1em;} .block.text h4{font-size:1em;}
  .block.text ul,.block.text ol { margin:4px 0 8px; padding-left:22px; }
  .block.text li { margin:2px 0; }
  .block.text code { background:#00000045; padding:1px 5px; border-radius:4px;
                     font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:.88em; }
  .block.text pre.md-code { background:#0e0e0e; border:1px solid var(--border); border-radius:6px;
                            padding:10px 12px; overflow:auto; margin:8px 0; white-space:pre; }
  .block.text pre.md-code code { background:none; padding:0; font-size:12px; }
  .block.text blockquote { border-left:3px solid var(--border); margin:8px 0;
                           padding:2px 12px; color:var(--muted); }
  .block.text a { color:#6db3f2; }
  .block.text hr { border:none; border-top:1px solid var(--border); margin:12px 0; }
  .block.text strong { font-weight:600; }
  .block.thinking { background:var(--think); border-left:3px solid #6b5b7d; }
  .block.thinking .lbl { color:#b39ddb; }
  .block.tool_use { background:var(--tool); border-left:3px solid #6b8c4a; }
  .block.tool_use .lbl { color:#a5d66f; }
  .block.tool_result { background:var(--panel2); border-left:3px solid #555; }
  .block.tool_result.err { background:var(--err); border-left-color:#c0392b; }
  .lbl { font-size:11px; text-transform:uppercase; letter-spacing:.5px; margin-bottom:4px;
         color:var(--muted); cursor:pointer; user-select:none; }
  .lbl .chev { display:inline-block; transition:transform .15s; }
  .collapsed .body { display:none; }
  .collapsed .chev { transform:rotate(-90deg); }
  code, .mono { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; }
  .toolcode pre { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px;
                  max-height:380px; overflow:auto; }
  .empty { color:var(--muted); padding:40px; text-align:center; }
  .badge { background:var(--panel2); border:1px solid var(--border); border-radius:4px;
           padding:0 6px; font-size:11px; }
</style>
</head>
<body>
  <div id="sidebar">
    <h1>Claude Code History <span><a href="/chat" style="color:#6db3f2;text-decoration:none;font-size:12px;margin-right:8px;">💬 Chat</a><span id="live" title="Click to pause/resume auto-refresh">● live</span></span></h1>
    <input id="search" placeholder="Filter projects / sessions…">
    <div id="list"></div>
  </div>
  <div id="main">
    <div id="header"><div class="h-title">Select a session</div></div>
    <div id="conv"><div class="empty">Pick a project on the left, then a session — or open a project and start a new chat below.</div></div>
    <div id="ctx"></div>
    <div id="composer">
      <button id="newchat" title="Start a new session in the open project">＋ New</button>
      <textarea id="prompt" rows="1" placeholder="Message Claude…  (Enter to send · Shift+Enter for newline)"></textarea>
      <button id="send">Send</button>
    </div>
  </div>

<script>
let projects = [], openProj = null, sessionsCache = {}, activeSess = null, filter = "";
let activeProj = null, lastEventCount = -1, liveOn = true;

const $ = s => document.querySelector(s);
const esc = s => (s||"").replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const fmtNum = n => (n||0).toLocaleString();
const fmtTime = t => t ? new Date(t).toLocaleString() : "";
const fmtDate = t => t ? new Date(t).toLocaleDateString(undefined,{month:'short',day:'numeric'}) : "";

async function getJSON(u){ const r = await fetch(u); return r.json(); }

async function loadProjects(){
  projects = await getJSON("/api/projects");
  renderList();
}

function renderList(){
  const el = $("#list"); el.innerHTML = "";
  const f = filter.toLowerCase();
  for(const p of projects){
    if(f && !p.label.toLowerCase().includes(f) && !p.path.toLowerCase().includes(f)
        && openProj !== p.dir) {
      // still show project if a cached session matches
      const sess = sessionsCache[p.dir];
      const hit = sess && sess.some(s => (s.title||"").toLowerCase().includes(f));
      if(!hit) continue;
    }
    const pd = document.createElement("div");
    pd.className = "proj" + (openProj===p.dir ? " open":"");
    pd.innerHTML = `<span class="name">${esc(p.label)}</span>
                    <span class="meta">${p.sessions} · ${fmtDate(p.last*1000)}</span>`;
    pd.title = p.path;
    pd.onclick = () => toggleProject(p.dir);
    el.appendChild(pd);
    if(openProj===p.dir){
      const sess = sessionsCache[p.dir] || [];
      for(const s of sess){
        if(f && !(s.title||"").toLowerCase().includes(f) && !p.label.toLowerCase().includes(f)) continue;
        const sd = document.createElement("div");
        sd.className = "sess" + (activeSess===s.id ? " active":"");
        const dur = s.tokens_out ? `${fmtNum(s.tokens_in)}↓ ${fmtNum(s.tokens_out)}↑ tok` : "";
        sd.innerHTML = `<div class="title">${esc(s.title)}</div>
          <div class="sub"><span>${fmtDate(s.end)}</span>
          <span>${s.messages} msgs</span>
          ${s.branch?`<span>⎇ ${esc(s.branch)}</span>`:""}</div>`;
        sd.onclick = e => { e.stopPropagation(); openSession(p.dir, s.id); };
        el.appendChild(sd);
      }
    }
  }
}

async function toggleProject(dir){
  if(openProj===dir){ openProj=null; renderList(); return; }
  openProj = dir;
  if(!sessionsCache[dir]){
    renderList();
    sessionsCache[dir] = await getJSON("/api/sessions?project="+encodeURIComponent(dir));
  }
  renderList();
  refreshCtx();
}

async function openSession(dir, id){
  activeSess = id; activeProj = dir; renderList();
  const data = await getJSON(`/api/session?project=${encodeURIComponent(dir)}&id=${encodeURIComponent(id)}`);
  const sess = (sessionsCache[dir]||[]).find(s=>s.id===id) || {};
  lastEventCount = data.events.length;
  renderConversation(sess, data, false);
  refreshCtx();
}

function renderConversation(meta, data, keepScroll){
  const h = $("#header");
  h.innerHTML = `<div class="h-title">${esc(meta.title||data.id)}</div>
    <div class="h-meta">
      <span>${fmtTime(meta.start)} → ${fmtTime(meta.end)}</span>
      <span>${data.events.length} turns</span>
      ${meta.branch?`<span>⎇ ${esc(meta.branch)}</span>`:""}
      ${meta.version?`<span>v${esc(meta.version)}</span>`:""}
      <span>${fmtNum(meta.tokens_in)}↓ ${fmtNum(meta.tokens_out)}↑ tokens</span>
      <span class="mono">${esc(data.id)}</span>
    </div>`;

  const c = $("#conv"); c.innerHTML = "";
  if(!data.events.length){ c.innerHTML = '<div class="empty">No renderable messages.</div>'; return; }
  for(const ev of data.events){
    const turn = document.createElement("div");
    turn.className = "turn " + ev.role + (ev.isMeta?" meta":"");
    let usage = "";
    if(ev.usage && (ev.usage.out||ev.usage.in))
      usage = `${fmtNum(ev.usage.in)}↓ ${fmtNum(ev.usage.out)}↑`;
    turn.innerHTML = `<div class="role"><span>${ev.role}${ev.isSidechain?" · sidechain":""}${ev.isMeta?" · meta":""}</span>
                      <span>${usage} ${ev.ts?fmtTime(ev.ts):""}</span></div>`;
    for(const b of ev.blocks) turn.appendChild(renderBlock(b));
    c.appendChild(turn);
  }
  if(!keepScroll) $("#conv").scrollTop = 0;
}

function mdInline(s){
  // s is already HTML-escaped. Stash code/links so emphasis can't touch their
  // internals (e.g. the _ in target="_blank" or in file_name_here).
  const stash = [];
  const keep = h => { stash.push(h); return `@@S${stash.length-1}@@`; };
  s = s.replace(/`([^`]+)`/g, (m,c)=>keep(`<code>${c}</code>`));
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g,
        (m,t,u)=>keep(`<a href="${u}" target="_blank" rel="noopener">${t}</a>`));
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/__([^_]+)__/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*\w])\*([^*\s][^*]*?)\*/g, "$1<em>$2</em>");
  s = s.replace(/(^|[^\w])_([^_]+)_(?=[^\w]|$)/g, "$1<em>$2</em>");
  s = s.replace(/~~([^~]+)~~/g, "<del>$1</del>");
  s = s.replace(/@@S(\d+)@@/g, (m,i)=>stash[+i]);
  return s;
}

function mdToHtml(src){
  let text = esc(src || "");
  const codes = [];
  text = text.replace(/```([^\n]*)\n([\s\S]*?)```/g, (m, lang, code) => {
    codes.push(code.replace(/\n$/, ""));
    return `@@CB${codes.length-1}@@`;
  });
  const lines = text.split("\n");
  let html = "", inList = null, para = [];
  const closeList = () => { if(inList){ html += `</${inList}>`; inList = null; } };
  const flushPara = () => { if(para.length){ html += `<p>${mdInline(para.join("\n"))}</p>`; para = []; } };
  for(const line of lines){
    let m = line.match(/^@@CB(\d+)@@$/);
    if(m){ flushPara(); closeList(); html += `<pre class="md-code"><code>${codes[+m[1]]}</code></pre>`; continue; }
    if(/^\s*$/.test(line)){ flushPara(); closeList(); continue; }
    if(m = line.match(/^(#{1,6})\s+(.*)$/)){ flushPara(); closeList();
      const lvl = m[1].length; html += `<h${lvl}>${mdInline(m[2])}</h${lvl}>`; continue; }
    if(/^\s*([-*_])\1{2,}\s*$/.test(line)){ flushPara(); closeList(); html += "<hr>"; continue; }
    if(m = line.match(/^&gt;\s?(.*)$/)){ flushPara(); closeList(); html += `<blockquote>${mdInline(m[1])}</blockquote>`; continue; }
    if(m = line.match(/^\s*[-*+]\s+(.*)$/)){ flushPara();
      if(inList!=="ul"){ closeList(); html += "<ul>"; inList="ul"; } html += `<li>${mdInline(m[1])}</li>`; continue; }
    if(m = line.match(/^\s*\d+[.)]\s+(.*)$/)){ flushPara();
      if(inList!=="ol"){ closeList(); html += "<ol>"; inList="ol"; } html += `<li>${mdInline(m[1])}</li>`; continue; }
    closeList(); para.push(line.trim());
  }
  flushPara(); closeList();
  return html;
}

function renderBlock(b){
  const d = document.createElement("div");
  if(b.type==="text"){
    d.className = "block text";
    d.innerHTML = mdToHtml(b.text);
  } else if(b.type==="thinking"){
    d.className = "block thinking collapsed";
    d.innerHTML = `<div class="lbl"><span class="chev">▾</span> thinking</div>
                   <div class="body"><pre>${esc(b.text)}</pre></div>`;
    wireToggle(d);
  } else if(b.type==="tool_use"){
    d.className = "block tool_use collapsed toolcode";
    const inp = typeof b.input==="string"?b.input:JSON.stringify(b.input,null,2);
    d.innerHTML = `<div class="lbl"><span class="chev">▾</span> tool · ${esc(b.name)}</div>
                   <div class="body"><pre>${esc(inp)}</pre></div>`;
    wireToggle(d);
  } else if(b.type==="tool_result"){
    d.className = "block tool_result collapsed toolcode" + (b.is_error?" err":"");
    d.innerHTML = `<div class="lbl"><span class="chev">▾</span> tool result${b.is_error?" (error)":""}</div>
                   <div class="body"><pre>${esc(b.text)}</pre></div>`;
    wireToggle(d);
  }
  return d;
}

function wireToggle(d){
  d.querySelector(".lbl").onclick = () => d.classList.toggle("collapsed");
}

async function refresh(){
  if(!liveOn || document.hidden || sending) return;
  try {
    projects = await getJSON("/api/projects");
    if(openProj)
      sessionsCache[openProj] = await getJSON("/api/sessions?project="+encodeURIComponent(openProj));
    renderList();
    if(activeProj && activeSess){
      const data = await getJSON(`/api/session?project=${encodeURIComponent(activeProj)}&id=${encodeURIComponent(activeSess)}`);
      if(data.events && data.events.length !== lastEventCount){
        const sess = (sessionsCache[activeProj]||[]).find(s=>s.id===activeSess) || {};
        const m = $("#conv");
        const atBottom = m.scrollTop + m.clientHeight >= m.scrollHeight - 60;
        lastEventCount = data.events.length;
        renderConversation(sess, data, true);
        if(atBottom) m.scrollTop = m.scrollHeight;
      }
    }
  } catch(e){ /* transient; try again next tick */ }
}

function toggleLive(){
  liveOn = !liveOn;
  const el = $("#live");
  el.textContent = liveOn ? "● live" : "○ paused";
  el.classList.toggle("off", !liveOn);
  if(liveOn) refresh();
}

// ---- chat / sync with Claude Code -----------------------------------------
let sending = false;

function setCtx(msg){ $("#ctx").textContent = msg || ""; }

function chatTarget(){
  // resume the active session, else start a new chat in the open project
  const project = activeProj || openProj;
  return { project, sessionId: activeSess || null };
}

function refreshCtx(){
  const t = chatTarget();
  if(!t.project){ setCtx("Open a project to chat."); return; }
  const label = (projects.find(p=>p.dir===t.project)||{}).label || t.project;
  setCtx(t.sessionId ? `Replying in ${label} · session ${t.sessionId.slice(0,8)}…`
                     : `New chat in ${label}`);
}

function newChat(){
  if(!openProj){ setCtx("Select a project first (left)."); return; }
  activeProj = openProj; activeSess = null; lastEventCount = -1;
  $("#conv").innerHTML = '<div class="empty">New chat — type a message below.</div>';
  $("#header").innerHTML = `<div class="h-title">New chat</div>`;
  renderList(); refreshCtx(); $("#prompt").focus();
}

function flattenContent(c){
  if(typeof c === "string") return c;
  if(Array.isArray(c)) return c.map(b => b && b.type==="text" ? b.text : "").join("");
  return "";
}

function rawToBlock(b){
  if(!b || typeof b !== "object") return null;
  if(b.type==="text")     return {type:"text", text:b.text||""};
  if(b.type==="thinking") return {type:"thinking", text:b.thinking||""};
  if(b.type==="tool_use") return {type:"tool_use", name:b.name||"?", input:b.input||{}};
  if(b.type==="tool_result")
    return {type:"tool_result", text:flattenContent(b.content), is_error:!!b.is_error};
  return null;
}

function appendTurn(role, blocks, streaming){
  const c = $("#conv");
  if(c.querySelector(".empty")) c.innerHTML = "";
  const turn = document.createElement("div");
  turn.className = "turn " + role + (streaming ? " streaming" : "");
  turn.innerHTML = `<div class="role"><span>${role}${streaming?" · streaming":""}</span><span></span></div>`;
  (blocks||[]).forEach(b => turn.appendChild(renderBlock(b)));
  c.appendChild(turn);
  c.scrollTop = c.scrollHeight;
  return turn;
}

function addBlocks(turn, blocks){
  blocks.forEach(b => { if(b) turn.appendChild(renderBlock(b)); });
  $("#conv").scrollTop = $("#conv").scrollHeight;
}

function handleEvent(ev, asst){
  if(ev.type === "_meta"){ asst._sid = ev.sessionId; return; }
  if(ev.type === "_done"){ asst._sid = ev.sessionId || asst._sid; return; }
  if(ev.type === "assistant" && ev.message){
    addBlocks(asst, (ev.message.content||[]).map(rawToBlock).filter(Boolean));
  } else if(ev.type === "user" && ev.message){
    // tool results come back as user-role events
    const blocks = (Array.isArray(ev.message.content)?ev.message.content:[])
      .map(rawToBlock).filter(b => b && b.type==="tool_result");
    if(blocks.length) addBlocks(asst, blocks);
  } else if(ev.type === "error" || ev.type === "_log"){
    addBlocks(asst, [{type:"tool_result", text:ev.message||ev.text||"", is_error:ev.type==="error"}]);
  }
}

function setSendUI(){
  $("#send").disabled = sending;
  $("#send").textContent = sending ? "…" : "Send";
  $("#prompt").disabled = sending;
}

async function sendPrompt(){
  if(sending) return;
  const ta = $("#prompt"); const text = ta.value.trim();
  if(!text) return;
  const t = chatTarget();
  if(!t.project){ setCtx("Open a project first."); return; }

  sending = true; setSendUI(); setCtx("Claude is working…");
  appendTurn("user", [{type:"text", text}], false);
  ta.value = ""; autoGrow();
  const asst = appendTurn("assistant", [], true);

  try {
    const resp = await fetch("/api/chat", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({ project:t.project, sessionId:t.sessionId, prompt:text }),
    });
    const reader = resp.body.getReader(); const dec = new TextDecoder(); let buf = "";
    while(true){
      const {value, done} = await reader.read(); if(done) break;
      buf += dec.decode(value, {stream:true});
      let nl;
      while((nl = buf.indexOf("\n")) >= 0){
        const line = buf.slice(0, nl); buf = buf.slice(nl+1);
        if(!line.trim()) continue;
        try { handleEvent(JSON.parse(line), asst); } catch(e){}
      }
    }
    asst.classList.remove("streaming");
    asst.querySelector(".role span").textContent = "assistant";
    // reconcile against the canonical transcript Claude Code just wrote
    const sid = asst._sid || t.sessionId;
    if(sid){
      activeProj = t.project; activeSess = sid;
      sessionsCache[t.project] = await getJSON("/api/sessions?project="+encodeURIComponent(t.project));
      await openSession(t.project, sid);
    }
  } catch(e){
    addBlocks(asst, [{type:"tool_result", text:"Request failed: "+e, is_error:true}]);
  } finally {
    sending = false; setSendUI(); refreshCtx();
  }
}

function autoGrow(){
  const ta = $("#prompt"); ta.style.height = "auto";
  ta.style.height = Math.min(ta.scrollHeight, 180) + "px";
}

$("#search").addEventListener("input", e => { filter = e.target.value; renderList(); });
$("#live").addEventListener("click", toggleLive);
$("#newchat").addEventListener("click", newChat);
$("#send").addEventListener("click", sendPrompt);
$("#prompt").addEventListener("input", autoGrow);
$("#prompt").addEventListener("keydown", e => {
  if(e.key === "Enter" && !e.shiftKey){ e.preventDefault(); sendPrompt(); }
});
loadProjects();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""


CHAT_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Claude Chat</title>
<style>
  :root {
    --bg:#1a1a1a; --panel:#222; --panel2:#2a2a2a; --border:#383838;
    --text:#e9e9e9; --muted:#9a9a9a; --accent:#d97757; --think:#332a3d; --tool:#2a3326;
  }
  * { box-sizing:border-box; }
  body { margin:0; height:100vh; display:flex; background:var(--bg); color:var(--text);
         font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; }

  /* sidebar */
  #side { width:270px; min-width:270px; background:var(--panel); border-right:1px solid var(--border);
          display:flex; flex-direction:column; }
  #side .top { padding:14px 16px; border-bottom:1px solid var(--border); }
  #side .top .row { display:flex; justify-content:space-between; align-items:center; }
  #side h1 { font-size:15px; margin:0; color:var(--accent); }
  #side .top a { color:#6db3f2; text-decoration:none; font-size:12px; }
  #proj { width:100%; margin-top:10px; background:var(--panel2); color:var(--text);
          border:1px solid var(--border); border-radius:8px; padding:7px 9px; font:inherit; }
  #newbtn { width:100%; margin-top:8px; background:var(--accent); color:#fff; border:none;
            border-radius:8px; padding:9px; font-weight:600; cursor:pointer; }
  #chats { overflow-y:auto; flex:1; padding:6px; }
  .chat { padding:9px 11px; border-radius:8px; cursor:pointer; margin-bottom:2px; }
  .chat:hover { background:var(--panel2); }
  .chat.active { background:#3a3024; }
  .chat .t { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; font-size:13.5px; }
  .chat .s { color:var(--muted); font-size:11px; margin-top:2px; }

  /* main */
  #main { flex:1; display:flex; flex-direction:column; overflow:hidden; }
  #stream { flex:1; overflow-y:auto; padding:26px 0 16px; }
  #thread { max-width:780px; margin:0 auto; padding:0 22px; display:flex; flex-direction:column; gap:16px; }
  .greet { color:var(--muted); text-align:center; margin-top:18vh; }
  .greet b { color:var(--text); font-size:18px; display:block; margin-bottom:6px; }

  .msg { display:flex; }
  .msg.user { justify-content:flex-end; }
  .msg .wrap { max-width:86%; min-width:0; display:flex; flex-direction:column; }
  .msg.user .wrap { margin-left:auto; align-items:flex-end; }
  .msg.assistant .wrap { flex:1; }
  .msg .bubble { max-width:100%; border-radius:16px; padding:11px 15px;
                 overflow-wrap:anywhere; word-break:break-word; min-width:0; }
  .msg.user .bubble { background:var(--accent); color:#fff; border-bottom-right-radius:5px; }
  .msg.assistant { justify-content:flex-start; }
  .msg.assistant .bubble { background:var(--panel); border:1px solid var(--border);
                           border-bottom-left-radius:5px; width:100%; }
  .who { font-size:11px; color:var(--muted); margin:0 6px 4px; }
  .msg.user .who { text-align:right; }
  .bubble.streaming { box-shadow:0 0 0 1px var(--accent) inset; }

  /* blocks inside bubbles */
  .block { margin:0; }
  .block + .block { margin-top:8px; }
  .block.text { line-height:1.6; }
  .block.text > :first-child { margin-top:0; }
  .block.text > :last-child { margin-bottom:0; }
  .block.text p { margin:0 0 8px; white-space:pre-wrap; }
  .block.text h1,.block.text h2,.block.text h3,
  .block.text h4,.block.text h5,.block.text h6 { margin:14px 0 6px; line-height:1.3; }
  .block.text h1{font-size:1.4em;} .block.text h2{font-size:1.25em;}
  .block.text h3{font-size:1.1em;} .block.text h4{font-size:1em;}
  .block.text ul,.block.text ol { margin:4px 0 8px; padding-left:22px; }
  .block.text li { margin:2px 0; }
  .block.text code { background:#00000045; padding:1px 5px; border-radius:4px;
                     font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:.86em; }
  .msg.user .block.text code { background:#ffffff2e; }
  .block.text pre.md-code { background:#0e0e0e; border:1px solid var(--border); border-radius:8px;
                            padding:10px 12px; overflow:auto; margin:8px 0; white-space:pre; }
  .block.text pre.md-code code { background:none; padding:0; font-size:12.5px; }
  .block.text blockquote { border-left:3px solid var(--border); margin:8px 0; padding:2px 12px; color:var(--muted); }
  .block.text a { color:#6db3f2; }
  .msg.user .block.text a { color:#fff; text-decoration:underline; }
  .block.text hr { border:none; border-top:1px solid var(--border); margin:12px 0; }

  .block.aux { border-radius:8px; font-size:12.5px; }
  .block.thinking { background:var(--think); border-left:3px solid #6b5b7d; }
  .block.tool_use { background:var(--tool); border-left:3px solid #6b8c4a; }
  .block.tool_result { background:var(--panel2); border-left:3px solid #555; }
  .block.tool_result.err { background:#4d2a2a; border-left-color:#c0392b; }
  .block.aux .lbl { cursor:pointer; padding:6px 10px; color:var(--muted); user-select:none;
                    text-transform:uppercase; letter-spacing:.5px; font-size:11px; white-space:nowrap; }
  .block.aux .chev { display:inline-block; transition:transform .15s; }
  .block.aux .body { padding:0 10px 9px; }
  .block.aux .body pre { white-space:pre-wrap; word-break:break-word; margin:0;
                         font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px;
                         max-height:340px; overflow:auto; }
  .block.aux.collapsed .body { display:none; }
  .block.aux.collapsed .chev { transform:rotate(-90deg); }

  /* composer */
  #composer { border-top:1px solid var(--border); background:var(--bg); padding:12px 0 16px; }
  #cwrap { max-width:780px; margin:0 auto; padding:0 22px; display:flex; gap:8px; align-items:flex-end; }
  #prompt { flex:1; resize:none; min-height:48px; max-height:220px; background:var(--panel2);
            color:var(--text); border:1px solid var(--border); border-radius:14px;
            padding:13px 16px; font:inherit; }
  #prompt:focus { outline:none; border-color:var(--accent); }
  #send { background:var(--accent); border:none; color:#fff; border-radius:12px; width:48px;
          height:48px; font-size:18px; cursor:pointer; }
  #send:disabled { opacity:.45; cursor:default; }
  #hint { max-width:780px; margin:6px auto 0; padding:0 22px; color:var(--muted); font-size:11px; }
</style>
</head>
<body>
  <div id="side">
    <div class="top">
      <div class="row"><h1>Claude Chat</h1><a href="/">History ↗</a></div>
      <select id="proj"></select>
      <button id="newbtn">＋ New chat</button>
    </div>
    <div id="chats"></div>
  </div>
  <div id="main">
    <div id="stream"><div id="thread"><div class="greet"><b>New chat</b>Pick a project and start typing.</div></div></div>
    <div id="composer">
      <div id="cwrap">
        <textarea id="prompt" rows="1" placeholder="Message Claude…"></textarea>
        <button id="send" title="Send (Enter)">➤</button>
      </div>
      <div id="hint"></div>
    </div>
  </div>

<script>
let projects=[], curProj=null, sessions=[], activeSess=null, lastCount=-1, sending=false;
const $=s=>document.querySelector(s);
const esc=s=>(s||"").replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
const fmtDate=t=>t?new Date(t).toLocaleString(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):"";
async function getJSON(u){ const r=await fetch(u); return r.json(); }

/* ---- markdown ---- */
function mdInline(s){
  const stash=[]; const keep=h=>{stash.push(h);return `@@S${stash.length-1}@@`;};
  s=s.replace(/`([^`]+)`/g,(m,c)=>keep(`<code>${c}</code>`));
  s=s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g,(m,t,u)=>keep(`<a href="${u}" target="_blank" rel="noopener">${t}</a>`));
  s=s.replace(/\*\*([^*]+)\*\*/g,"<strong>$1</strong>");
  s=s.replace(/__([^_]+)__/g,"<strong>$1</strong>");
  s=s.replace(/(^|[^*\w])\*([^*\s][^*]*?)\*/g,"$1<em>$2</em>");
  s=s.replace(/(^|[^\w])_([^_]+)_(?=[^\w]|$)/g,"$1<em>$2</em>");
  s=s.replace(/~~([^~]+)~~/g,"<del>$1</del>");
  s=s.replace(/@@S(\d+)@@/g,(m,i)=>stash[+i]);
  return s;
}
function mdToHtml(src){
  let text=esc(src||""); const codes=[];
  text=text.replace(/```([^\n]*)\n([\s\S]*?)```/g,(m,lang,code)=>{codes.push(code.replace(/\n$/,""));return `@@CB${codes.length-1}@@`;});
  const lines=text.split("\n"); let html="",inList=null,para=[];
  const closeList=()=>{if(inList){html+=`</${inList}>`;inList=null;}};
  const flushPara=()=>{if(para.length){html+=`<p>${mdInline(para.join("\n"))}</p>`;para=[];}};
  for(const line of lines){
    let m=line.match(/^@@CB(\d+)@@$/);
    if(m){flushPara();closeList();html+=`<pre class="md-code"><code>${codes[+m[1]]}</code></pre>`;continue;}
    if(/^\s*$/.test(line)){flushPara();closeList();continue;}
    if(m=line.match(/^(#{1,6})\s+(.*)$/)){flushPara();closeList();const l=m[1].length;html+=`<h${l}>${mdInline(m[2])}</h${l}>`;continue;}
    if(/^\s*([-*_])\1{2,}\s*$/.test(line)){flushPara();closeList();html+="<hr>";continue;}
    if(m=line.match(/^&gt;\s?(.*)$/)){flushPara();closeList();html+=`<blockquote>${mdInline(m[1])}</blockquote>`;continue;}
    if(m=line.match(/^\s*[-*+]\s+(.*)$/)){flushPara();if(inList!=="ul"){closeList();html+="<ul>";inList="ul";}html+=`<li>${mdInline(m[1])}</li>`;continue;}
    if(m=line.match(/^\s*\d+[.)]\s+(.*)$/)){flushPara();if(inList!=="ol"){closeList();html+="<ol>";inList="ol";}html+=`<li>${mdInline(m[1])}</li>`;continue;}
    closeList(); para.push(line.trim());
  }
  flushPara(); closeList(); return html;
}

/* ---- block rendering inside a bubble ---- */
function makeBlock(b){
  const d=document.createElement("div");
  if(b.type==="text"){ d.className="block text"; d.innerHTML=mdToHtml(b.text); return d; }
  if(b.type==="thinking"){
    d.className="block aux thinking collapsed";
    d.innerHTML=`<div class="lbl"><span class="chev">▾</span> thinking</div><div class="body"><pre>${esc(b.text)}</pre></div>`;
  } else if(b.type==="tool_use"){
    d.className="block aux tool_use collapsed";
    const inp=typeof b.input==="string"?b.input:JSON.stringify(b.input,null,2);
    d.innerHTML=`<div class="lbl"><span class="chev">▾</span> 🔧 ${esc(b.name)}</div><div class="body"><pre>${esc(inp)}</pre></div>`;
  } else if(b.type==="tool_result"){
    d.className="block aux tool_result collapsed"+(b.is_error?" err":"");
    d.innerHTML=`<div class="lbl"><span class="chev">▾</span> result${b.is_error?" (error)":""}</div><div class="body"><pre>${esc(b.text)}</pre></div>`;
  }
  const lbl=d.querySelector(".lbl"); if(lbl) lbl.onclick=()=>d.classList.toggle("collapsed");
  return d;
}

function flatten(c){
  if(typeof c==="string") return c;
  if(Array.isArray(c)) return c.map(b=>b&&b.type==="text"?b.text:"").join("");
  return "";
}
function rawToBlock(b){
  if(!b||typeof b!=="object") return null;
  if(b.type==="text") return {type:"text",text:b.text||""};
  if(b.type==="thinking") return {type:"thinking",text:b.thinking||""};
  if(b.type==="tool_use") return {type:"tool_use",name:b.name||"?",input:b.input||{}};
  if(b.type==="tool_result") return {type:"tool_result",text:flatten(b.content),is_error:!!b.is_error};
  return null;
}

function addBubble(role, blocks, streaming){
  const t=$("#thread"); const g=t.querySelector(".greet"); if(g) g.remove();
  const row=document.createElement("div"); row.className="msg "+role;
  const bub=document.createElement("div"); bub.className="bubble"+(streaming?" streaming":"");
  const who=document.createElement("div"); who.className="who"; who.textContent=role==="user"?"You":"Claude";
  (blocks||[]).forEach(b=>{ if(b) bub.appendChild(makeBlock(b)); });
  const wrap=document.createElement("div"); wrap.className="wrap";
  wrap.appendChild(who); wrap.appendChild(bub); row.appendChild(wrap); t.appendChild(row);
  scrollDown(); return bub;
}
function appendTo(bub, blocks){ blocks.forEach(b=>{ if(b) bub.appendChild(makeBlock(b)); }); scrollDown(); }
function scrollDown(){ const s=$("#stream"); s.scrollTop=s.scrollHeight; }

/* ---- load + render a stored session as bubbles ---- */
function renderSession(events){
  const t=$("#thread"); t.innerHTML="";
  let lastAsst=null;
  for(const ev of events){
    if(ev.isMeta) continue;
    const texts=ev.blocks.filter(b=>b.type==="text"&&b.text.trim());
    const results=ev.blocks.filter(b=>b.type==="tool_result");
    if(ev.role==="user"){
      if(texts.length){ addBubble("user", texts); lastAsst=null; }
      else if(results.length && lastAsst){ appendTo(lastAsst, results); }
    } else {
      lastAsst=addBubble("assistant", ev.blocks);
    }
  }
  if(!t.children.length) t.innerHTML='<div class="greet"><b>Empty session</b>Send a message to continue it.</div>';
  scrollDown();
}

/* ---- sidebar ---- */
function renderChats(){
  const el=$("#chats"); el.innerHTML="";
  for(const s of sessions){
    const d=document.createElement("div"); d.className="chat"+(activeSess===s.id?" active":"");
    d.innerHTML=`<div class="t">${esc(s.title)}</div><div class="s">${fmtDate(s.end)} · ${s.messages} msgs</div>`;
    d.onclick=()=>openSession(s.id);
    el.appendChild(d);
  }
}
function renderProjects(){
  const sel=$("#proj"); sel.innerHTML="";
  for(const p of projects){
    const o=document.createElement("option"); o.value=p.dir; o.textContent=`${p.label} (${p.sessions})`;
    sel.appendChild(o);
  }
  sel.value=curProj;
}

async function selectProject(dir){
  curProj=dir; activeSess=null; lastCount=-1;
  sessions=await getJSON("/api/sessions?project="+encodeURIComponent(dir));
  renderChats(); newChat();
}
async function openSession(id){
  activeSess=id; renderChats(); setHint();
  const data=await getJSON(`/api/session?project=${encodeURIComponent(curProj)}&id=${encodeURIComponent(id)}`);
  lastCount=data.events.length; renderSession(data.events);
}
function newChat(){
  activeSess=null; lastCount=-1; renderChats(); setHint();
  $("#thread").innerHTML='<div class="greet"><b>New chat</b>'+(curProj? "Type a message to start a new session.":"Pick a project first.")+'</div>';
  $("#prompt").focus();
}
function setHint(){
  const p=projects.find(x=>x.dir===curProj)||{};
  $("#hint").textContent = activeSess
    ? `Continuing session ${activeSess.slice(0,8)}… in ${p.label} · runs with full tool access`
    : `New chat in ${p.label||"—"} · runs with full tool access (--dangerously-skip-permissions)`;
}

/* ---- send ---- */
function setSendUI(){ $("#send").disabled=sending; $("#send").textContent=sending?"…":"➤"; $("#prompt").disabled=sending; }
function autoGrow(){ const ta=$("#prompt"); ta.style.height="auto"; ta.style.height=Math.min(ta.scrollHeight,220)+"px"; }

async function send(){
  if(sending) return;
  const ta=$("#prompt"); const text=ta.value.trim();
  if(!text){ return; }
  if(!curProj){ setHint(); return; }
  sending=true; setSendUI();
  addBubble("user",[{type:"text",text}]);
  ta.value=""; autoGrow();
  const asst=addBubble("assistant",[],true);
  let sid=activeSess;
  try{
    const resp=await fetch("/api/chat",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({project:curProj,sessionId:activeSess,prompt:text})});
    const reader=resp.body.getReader(); const dec=new TextDecoder(); let buf="";
    while(true){
      const {value,done}=await reader.read(); if(done) break;
      buf+=dec.decode(value,{stream:true}); let nl;
      while((nl=buf.indexOf("\n"))>=0){
        const line=buf.slice(0,nl); buf=buf.slice(nl+1);
        if(!line.trim()) continue;
        let ev; try{ev=JSON.parse(line);}catch{continue;}
        if(ev.type==="_meta"||ev.type==="_done"){ sid=ev.sessionId||sid; }
        else if(ev.type==="assistant"&&ev.message){ appendTo(asst,(ev.message.content||[]).map(rawToBlock).filter(Boolean)); }
        else if(ev.type==="user"&&ev.message){ appendTo(asst,(Array.isArray(ev.message.content)?ev.message.content:[]).map(rawToBlock).filter(b=>b&&b.type==="tool_result")); }
        else if(ev.type==="error"||ev.type==="_log"){ appendTo(asst,[{type:"tool_result",text:ev.message||ev.text||"",is_error:ev.type==="error"}]); }
      }
    }
    asst.classList.remove("streaming");
    if(sid){ activeSess=sid; sessions=await getJSON("/api/sessions?project="+encodeURIComponent(curProj));
             await openSession(sid); }
  }catch(e){ appendTo(asst,[{type:"tool_result",text:"Request failed: "+e,is_error:true}]); }
  finally{ sending=false; setSendUI(); setHint(); }
}

/* ---- light live refresh of the open session (external terminal edits) ---- */
async function tick(){
  if(sending||document.hidden||!curProj) return;
  try{
    sessions=await getJSON("/api/sessions?project="+encodeURIComponent(curProj)); renderChats();
    if(activeSess){
      const data=await getJSON(`/api/session?project=${encodeURIComponent(curProj)}&id=${encodeURIComponent(activeSess)}`);
      if(data.events.length!==lastCount){
        const s=$("#stream"); const atBottom=s.scrollTop+s.clientHeight>=s.scrollHeight-80;
        lastCount=data.events.length; renderSession(data.events); if(atBottom) scrollDown();
      }
    }
  }catch(e){}
}

$("#proj").addEventListener("change",e=>selectProject(e.target.value));
$("#newbtn").addEventListener("click",newChat);
$("#send").addEventListener("click",send);
$("#prompt").addEventListener("input",autoGrow);
$("#prompt").addEventListener("keydown",e=>{ if(e.key==="Enter"&&!e.shiftKey){ e.preventDefault(); send(); } });

(async function init(){
  projects=await getJSON("/api/projects");
  if(!projects.length){ $("#thread").innerHTML='<div class="greet"><b>No projects found</b></div>'; return; }
  const params=new URLSearchParams(location.search);
  curProj = params.get("project") || projects[0].dir;
  renderProjects(); $("#proj").value=curProj;
  sessions=await getJSON("/api/sessions?project="+encodeURIComponent(curProj));
  renderChats();
  const wantSess=params.get("session");
  if(wantSess) openSession(wantSess); else newChat();
  setInterval(tick,3000);
})();
</script>
</body>
</html>
"""


CONTEXT_FLOW_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Context Flow</title>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Serif:ital,wght@0,400;0,500;0,600;1,400&family=IBM+Plex+Mono:wght@400;500&family=Inter:wght@400;500;600&display=swap" rel="stylesheet">
<style>
*,*::before,*::after{box-sizing:border-box;margin:0;padding:0;}
:root{
  --paper:#F7F5F0;--paper2:#F0EDE6;--ink:#1A1A24;--ink2:#3D3D50;--ink3:#7A7A96;--ink4:#AEAEC4;
  --rule:#DDD9D0;--branch:#3B5BDB;--branch-bg:#EEF2FF;--branch-rule:#C5CEFA;
  --adr:#0F7B6C;--adr-bg:#EDFAF7;--adr-rule:#9EE4D8;--graph-bg:#0A0C14;
  --serif:'IBM Plex Serif',Georgia,serif;--mono:'IBM Plex Mono',monospace;--ui:'Inter',system-ui,sans-serif;
}
html,body{height:100vh;width:100%;overflow:hidden;background:var(--paper);color:var(--ink);font-family:var(--ui);font-size:14px;}
.app{display:flex;flex-direction:column;height:100vh;}
.topbar{height:46px;display:flex;align-items:center;padding:0 16px;gap:12px;background:var(--paper);border-bottom:1px solid var(--rule);z-index:100;flex-shrink:0;}
.logo{font-size:13px;font-weight:600;display:flex;align-items:center;gap:7px;}
.logo-mark{width:20px;height:20px;border:1.5px solid var(--ink);border-radius:4px;display:flex;align-items:center;justify-content:center;font-size:9px;font-family:var(--mono);}
#cf-proj,#cf-sess{font-family:var(--mono);font-size:11px;color:var(--ink2);background:var(--paper2);border:1px solid var(--rule);border-radius:5px;padding:4px 8px;max-width:200px;}
#cf-sess{color:var(--branch);border-color:var(--branch-rule);}
.launcher{max-width:360px;margin:11vh auto 0;display:flex;flex-direction:column;gap:8px;}
.lc-h{font-family:var(--serif);font-size:19px;font-weight:600;}
.lc-sub{font-family:var(--ui);font-size:12px;color:var(--ink3);margin-bottom:6px;}
.lc-new{font-family:var(--ui);font-size:13px;font-weight:600;padding:11px;border-radius:8px;background:var(--ink);color:var(--paper);border:none;cursor:pointer;}
.lc-new:hover{opacity:.88;}
.lc-lbl{font-family:var(--mono);font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:var(--ink4);margin:12px 0 2px;}
.lc-row{padding:9px 11px;border:1px solid var(--rule);border-radius:7px;cursor:pointer;transition:all .1s;}
.lc-row:hover{border-color:var(--branch-rule);background:var(--branch-bg);}
.lc-t{font-family:var(--serif);font-size:13px;color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.lc-s{font-family:var(--mono);font-size:10px;color:var(--ink3);margin-top:2px;}
.lc-empty{font-family:var(--mono);font-size:11px;color:var(--ink4);font-style:italic;}
.branch-tabs{display:flex;gap:3px;align-items:center;}
.btab{display:flex;align-items:center;gap:5px;padding:4px 10px;border-radius:5px;font-family:var(--mono);font-size:11px;cursor:pointer;border:1px solid var(--rule);background:transparent;color:var(--ink3);transition:all .12s;}
.btab:hover{color:var(--ink2);border-color:var(--ink4);}
.btab.active{background:var(--ink);color:var(--paper);border-color:var(--ink);}
.btab.branch-tab.active{background:var(--branch);border-color:var(--branch);}
.btab-dot{width:5px;height:5px;border-radius:50%;flex-shrink:0;}
.btab.active .btab-dot{background:var(--paper);}
.btab:not(.active).branch-tab .btab-dot{background:var(--branch);}
.btab:not(.active).main-tab .btab-dot{background:var(--ink);}
.topbar-right{margin-left:auto;display:flex;gap:8px;align-items:center;}
.adr-pill{font-family:var(--mono);font-size:11px;color:var(--adr);border:1px solid var(--adr-rule);background:var(--adr-bg);padding:3px 9px;border-radius:4px;}
.tbtn{font-family:var(--ui);font-size:12px;font-weight:500;padding:5px 11px;border-radius:5px;cursor:pointer;border:1px solid var(--rule);background:transparent;color:var(--ink2);transition:all .12s;}
.tbtn:hover{border-color:var(--ink4);background:var(--paper2);color:var(--ink);}
.tbtn.primary{background:var(--ink);color:var(--paper);border-color:var(--ink);}
.tbtn.primary:hover{opacity:.85;color:var(--paper);}
a.histlink{font-family:var(--mono);font-size:11px;color:var(--branch);text-decoration:none;}
.split-body{flex:1;display:flex;overflow:hidden;min-height:0;}
.chat-side{width:440px;flex-shrink:0;display:flex;flex-direction:column;border-right:1px solid var(--rule);background:var(--paper);overflow:hidden;position:relative;}
.chat-scroll{flex:1;overflow-y:auto;padding:24px 20px 170px;}
.msg-group{margin-bottom:22px;}
.msg-user{display:flex;justify-content:flex-end;}
.msg-user-bubble{max-width:90%;background:var(--ink);color:var(--paper);border-radius:12px 12px 3px 12px;padding:10px 14px;font-family:var(--serif);font-size:14px;line-height:1.65;}
.msg-user-bubble code{font-family:var(--mono);font-size:11px;background:rgba(255,255,255,.15);padding:1px 5px;border-radius:3px;}
.msg-agent-label{font-family:var(--mono);font-size:10px;font-weight:500;letter-spacing:.06em;text-transform:uppercase;color:var(--ink4);margin-bottom:5px;}
.msg-agent{font-family:var(--serif);font-size:14px;line-height:1.75;color:var(--ink);}
.msg-agent p{margin-bottom:9px;}.msg-agent p:last-child{margin-bottom:0;}
.msg-agent code{font-family:var(--mono);font-size:11px;background:var(--paper2);border:1px solid var(--rule);padding:1px 5px;border-radius:3px;color:var(--ink2);}
.msg-agent strong{color:var(--ink);font-weight:600;}
.msg-agent h1,.msg-agent h2,.msg-agent h3{font-family:var(--ui);margin:10px 0 5px;line-height:1.3;}
.msg-agent h1{font-size:1.25em;}.msg-agent h2{font-size:1.15em;}.msg-agent h3{font-size:1.05em;}
.msg-agent ul,.msg-agent ol{margin:4px 0 9px;padding-left:20px;}
.msg-agent pre.md-code{background:#15151f;color:#e6e6e6;border-radius:7px;padding:9px 12px;overflow:auto;margin:8px 0;white-space:pre;}
.msg-agent pre.md-code code{background:none;border:none;color:#e6e6e6;padding:0;}
.msg-agent blockquote{border-left:3px solid var(--rule);padding-left:10px;color:var(--ink3);margin:6px 0;}
.msg-agent a{color:var(--branch);}
.msg-actions{display:flex;flex-wrap:wrap;gap:5px;margin-top:8px;opacity:0;transition:opacity .15s;}
.msg-group:hover .msg-actions{opacity:1;}
.mact{font-family:var(--ui);font-size:11px;font-weight:500;padding:3px 8px;border-radius:4px;cursor:pointer;border:1px solid var(--rule);background:var(--paper);color:var(--ink3);transition:all .1s;}
.mact:hover{color:var(--ink);border-color:var(--ink4);background:var(--paper2);}
.mact.branch{color:var(--branch);border-color:var(--branch-rule);background:var(--branch-bg);}
.mact.branch:hover{border-color:var(--branch);}
.mact.adr{color:var(--adr);border-color:var(--adr-rule);background:var(--adr-bg);}
.mact.adr:hover{border-color:var(--adr);}
.branch-origin{border-left:2px solid var(--branch);padding-left:12px;margin:4px 0 16px;cursor:pointer;}
.branch-origin-lbl{font-family:var(--mono);font-size:10px;font-weight:500;color:var(--branch);letter-spacing:.05em;text-transform:uppercase;margin-bottom:4px;}
.branch-origin-q{font-family:var(--serif);font-size:13px;color:var(--ink3);font-style:italic;}
.branch-return{border:1px solid var(--branch-rule);border-left:3px solid var(--branch);border-radius:0 6px 6px 0;background:var(--branch-bg);padding:10px 14px;margin:0 0 18px;}
.branch-return-lbl{font-family:var(--mono);font-size:10px;font-weight:500;letter-spacing:.06em;text-transform:uppercase;color:var(--branch);margin-bottom:5px;}
.branch-return-text{font-family:var(--serif);font-size:13px;line-height:1.65;color:var(--ink2);}
.adr-inline{border:1px solid var(--adr-rule);border-left:3px solid var(--adr);border-radius:0 7px 7px 0;background:var(--adr-bg);margin:0 0 20px;overflow:hidden;}
.adr-inline-hdr{padding:9px 14px;border-bottom:1px solid var(--adr-rule);display:flex;align-items:center;gap:8px;}
.adr-badge{font-family:var(--mono);font-size:9px;font-weight:500;letter-spacing:.08em;text-transform:uppercase;color:var(--adr);background:rgba(15,123,108,.1);padding:2px 6px;border-radius:3px;}
.adr-inline-title{font-family:var(--serif);font-size:13px;font-weight:600;color:var(--ink);}
.adr-inline-body{padding:10px 14px;display:flex;flex-direction:column;gap:8px;}
.adr-field-lbl{font-family:var(--mono);font-size:9px;font-weight:500;letter-spacing:.08em;text-transform:uppercase;color:var(--adr);margin-bottom:3px;}
.adr-field-val{font-family:var(--serif);font-size:13px;line-height:1.6;color:var(--ink2);}
.thinking{display:flex;align-items:center;gap:8px;padding:8px 0;color:var(--ink3);font-family:var(--mono);font-size:11px;}
.tdots{display:flex;gap:3px;}.tdot{width:4px;height:4px;border-radius:50%;background:var(--ink3);animation:td 1.4s ease-in-out infinite;}
.tdot:nth-child(2){animation-delay:.2s}.tdot:nth-child(3){animation-delay:.4s}
@keyframes td{0%,60%,100%{opacity:.3;transform:translateY(0)}30%{opacity:1;transform:translateY(-3px)}}
.toolnote{font-family:var(--mono);font-size:10px;color:var(--ink4);margin-top:4px;}
.input-wrap{position:absolute;bottom:0;left:0;right:0;background:linear-gradient(to top,var(--paper) 75%,transparent);padding:16px 20px 18px;}
.input-box{background:var(--paper);border:1px solid var(--rule);border-radius:9px;padding:10px 12px;display:flex;align-items:flex-end;gap:8px;box-shadow:0 1px 8px rgba(26,26,36,.07);transition:border-color .15s;}
.input-box:focus-within{border-color:var(--ink3);}
.input-box.branch-mode{border-color:var(--branch);}
.ifield{flex:1;border:none;background:transparent;outline:none;font-family:var(--serif);font-size:14px;color:var(--ink);resize:none;line-height:1.6;max-height:120px;min-height:22px;}
.ifield::placeholder{color:var(--ink4);}
.isend{width:30px;height:30px;border-radius:5px;background:var(--ink);border:none;cursor:pointer;color:var(--paper);font-size:14px;flex-shrink:0;display:flex;align-items:center;justify-content:center;}
.isend:disabled{opacity:.4;}
.ihints{display:flex;gap:12px;margin-top:6px;}
.ihint{font-family:var(--mono);font-size:10px;color:var(--ink4);display:flex;align-items:center;gap:4px;}
.ihint kbd{background:var(--paper2);border:1px solid var(--rule);padding:1px 4px;border-radius:3px;font-size:9px;color:var(--ink3);}
.jump-highlight{animation:jumpFlash .9s ease-out forwards;}
@keyframes jumpFlash{0%,60%{outline:2px solid var(--branch);outline-offset:4px;border-radius:6px}100%{outline:2px solid transparent}}
.drag-handle{width:4px;flex-shrink:0;background:var(--rule);cursor:col-resize;transition:background .15s;}
.drag-handle:hover,.drag-handle.dragging{background:var(--branch);}
.graph-side{flex:1;overflow:hidden;background:var(--graph-bg);position:relative;}
#graph-canvas{position:absolute;inset:0;width:100%;height:100%;display:block;}
.graph-controls{position:absolute;top:12px;right:12px;display:flex;flex-direction:column;gap:6px;}
.graph-ctrl-btn{width:28px;height:28px;border-radius:5px;background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.1);color:rgba(200,211,240,.6);font-size:13px;cursor:pointer;display:flex;align-items:center;justify-content:center;transition:all .12s;}
.graph-ctrl-btn:hover{background:rgba(255,255,255,.1);color:rgba(200,211,240,.9);}
.graph-legend{position:absolute;bottom:12px;left:12px;display:flex;flex-direction:column;gap:5px;}
.gl-item{display:flex;align-items:center;gap:6px;font-family:var(--mono);font-size:10px;color:rgba(200,211,240,.3);}
.gl-dot{width:8px;height:8px;border-radius:50%;flex-shrink:0;}
.node-panel{position:absolute;top:12px;left:12px;width:248px;background:rgba(8,10,18,.96);backdrop-filter:blur(16px);border:1px solid rgba(255,255,255,.1);border-radius:10px;overflow:hidden;z-index:10;display:none;box-shadow:0 8px 32px rgba(0,0,0,.6);flex-direction:column;}
.node-panel.visible{display:flex;}
.np-hdr{padding:11px 32px 11px 12px;border-bottom:1px solid rgba(255,255,255,.07);display:flex;align-items:flex-start;gap:9px;}
.np-type-dot{width:8px;height:8px;border-radius:50%;flex-shrink:0;margin-top:4px;}
.np-label{font-family:var(--ui);font-size:12px;font-weight:600;color:rgba(200,211,240,.95);margin-bottom:2px;}
.np-role{font-family:var(--mono);font-size:10px;color:rgba(200,211,240,.32);}
.np-body{padding:11px 12px;display:flex;flex-direction:column;gap:9px;overflow-y:auto;max-height:60vh;}
.np-desc{font-family:var(--serif);font-size:12px;line-height:1.6;color:rgba(200,211,240,.5);}
.np-connections-label{font-family:var(--mono);font-size:9px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:rgba(200,211,240,.25);margin-bottom:4px;}
.np-conn-list{display:flex;flex-direction:column;gap:3px;}
.np-conn-row{display:flex;align-items:center;gap:7px;padding:4px 7px;border-radius:5px;background:rgba(255,255,255,.03);border:1px solid rgba(255,255,255,.06);cursor:pointer;transition:all .1s;}
.np-conn-row:hover{background:rgba(255,255,255,.07);}
.np-conn-dot{width:6px;height:6px;border-radius:50%;flex-shrink:0;}
.np-conn-name{font-family:var(--mono);font-size:10px;color:rgba(200,211,240,.55);flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.np-conn-edge{font-family:var(--mono);font-size:9px;color:rgba(200,211,240,.2);}
.np-jump{display:flex;align-items:center;gap:6px;padding:6px 10px;border-radius:5px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);font-family:var(--ui);font-size:11px;font-weight:500;color:rgba(200,211,240,.65);cursor:pointer;width:100%;}
.np-jump:hover{background:rgba(255,255,255,.1);color:rgba(200,211,240,1);}
.np-no-link{font-family:var(--mono);font-size:10px;color:rgba(200,211,240,.22);font-style:italic;}
.np-close{position:absolute;top:8px;right:8px;width:18px;height:18px;border-radius:4px;background:rgba(255,255,255,.06);border:none;color:rgba(200,211,240,.4);font-size:12px;cursor:pointer;}
.np-close:hover{background:rgba(255,255,255,.12);color:rgba(200,211,240,.8);}
.adr-modal-bg{position:fixed;inset:0;background:rgba(247,245,240,.88);backdrop-filter:blur(4px);z-index:200;display:none;align-items:center;justify-content:center;padding:24px;}
.adr-modal-bg.open{display:flex;}
.adr-modal{background:var(--paper);border:1px solid var(--rule);border-radius:10px;width:100%;max-width:540px;box-shadow:0 8px 40px rgba(26,26,36,.14);overflow:hidden;}
.adr-modal-hdr{padding:14px 18px;border-bottom:1px solid var(--rule);display:flex;align-items:center;gap:10px;}
.adr-modal-title{font-size:13px;font-weight:600;color:var(--ink);}
.adr-modal-close{margin-left:auto;border:none;background:none;font-size:18px;color:var(--ink3);cursor:pointer;}
.adr-modal-body{padding:18px;display:flex;flex-direction:column;gap:14px;}
.adr-modal-field{display:flex;flex-direction:column;gap:5px;}
.adr-modal-lbl{font-family:var(--mono);font-size:10px;font-weight:500;letter-spacing:.08em;text-transform:uppercase;color:var(--adr);}
.adr-modal-input{width:100%;border:1px solid var(--rule);border-radius:5px;padding:8px 10px;font-family:var(--serif);font-size:14px;color:var(--ink);background:var(--paper);outline:none;resize:vertical;min-height:56px;line-height:1.6;}
.adr-modal-input:focus{border-color:var(--adr);}
input.adr-modal-input{min-height:auto;resize:none;}
.adr-modal-ftr{padding:12px 18px;border-top:1px solid var(--rule);display:flex;gap:8px;align-items:center;}
.adr-save{font-family:var(--ui);font-size:12px;font-weight:600;padding:6px 14px;border-radius:5px;cursor:pointer;background:var(--adr);color:#fff;border:none;}
.adr-cancel{font-family:var(--ui);font-size:12px;padding:6px 10px;border-radius:5px;cursor:pointer;background:transparent;color:var(--ink3);border:1px solid var(--rule);}
.adr-hint{font-family:var(--mono);font-size:10px;color:var(--ink4);margin-left:auto;}
::-webkit-scrollbar{width:5px;}::-webkit-scrollbar-thumb{background:rgba(122,122,150,.3);border-radius:2px;}
.graph-side ::-webkit-scrollbar-thumb{background:rgba(200,211,240,.12);}
</style>
</head>
<body>
<div class="app">
  <div class="topbar">
    <div class="logo"><div class="logo-mark">cf</div>Context Flow</div>
    <select id="cf-proj" title="Project"></select>
    <select id="cf-sess" title="Start / switch session"></select>
    <div class="branch-tabs" id="branch-tabs"></div>
    <div class="topbar-right">
      <div class="adr-pill" id="adr-pill">0 decisions</div>
      <button class="tbtn" id="btn-new-adr">+ Decision</button>
      <button class="tbtn primary" id="btn-fork">&#8962; Branch</button>
      <a class="histlink" href="/chat">chat &#8599;</a>
    </div>
  </div>
  <div class="split-body" id="split-body">
    <div class="chat-side" id="chat-side">
      <div class="chat-scroll" id="chat-scroll"><div id="thread"></div></div>
      <div class="input-wrap">
        <div class="input-box" id="ibox">
          <textarea class="ifield" id="ifield" rows="1" placeholder="Ask anything… prefix ? to branch" oninput="onInput(this)" onkeydown="onKey(event)"></textarea>
          <button class="isend" id="isend" onclick="sendMsg()">&#8593;</button>
        </div>
        <div class="ihints">
          <div class="ihint"><kbd>Enter</kbd> send</div>
          <div class="ihint"><kbd>?…</kbd> branch</div>
          <div class="ihint"><kbd>&#8984;D</kbd> decision</div>
        </div>
      </div>
    </div>
    <div class="drag-handle" id="drag-handle"></div>
    <div class="graph-side" id="graph-side">
      <canvas id="graph-canvas"></canvas>
      <div class="graph-controls">
        <button class="graph-ctrl-btn" onclick="fitGraph()" title="Fit all">&#8862;</button>
        <button class="graph-ctrl-btn" onclick="graphZoom(1.2)">+</button>
        <button class="graph-ctrl-btn" onclick="graphZoom(.83)">&#8722;</button>
      </div>
      <div class="node-panel" id="node-panel">
        <button class="np-close" onclick="closePanel()">&times;</button>
        <div class="np-hdr"><div class="np-type-dot" id="np-dot"></div><div><div class="np-label" id="np-label"></div><div class="np-role" id="np-role"></div></div></div>
        <div class="np-body"><div class="np-desc" id="np-desc"></div><div id="np-connections"></div><div id="np-action"></div></div>
      </div>
      <div class="graph-legend">
        <div class="gl-item"><div class="gl-dot" style="background:#C8D3F0"></div>message</div>
        <div class="gl-item"><div class="gl-dot" style="background:#2DD4A0"></div>decision</div>
        <div class="gl-item"><div class="gl-dot" style="background:#6B8AFF"></div>branch</div>
        <div class="gl-item"><div class="gl-dot" style="background:#A78BFA"></div>schema/service</div>
        <div class="gl-item"><div class="gl-dot" style="background:#F0A500"></div>gap/todo</div>
        <div class="gl-item"><div class="gl-dot" style="background:#5FB8A6"></div>tool · click a message</div>
      </div>
    </div>
  </div>
</div>
<div class="adr-modal-bg" id="adr-bg">
  <div class="adr-modal">
    <div class="adr-modal-hdr"><div class="adr-badge">New Decision</div><div class="adr-modal-title">Capture what was decided</div><button class="adr-modal-close" onclick="closeADR()">&times;</button></div>
    <div class="adr-modal-body">
      <div class="adr-modal-field"><div class="adr-modal-lbl">Title</div><input type="text" class="adr-modal-input" id="am-title"></div>
      <div class="adr-modal-field"><div class="adr-modal-lbl">Context</div><textarea class="adr-modal-input" id="am-ctx"></textarea></div>
      <div class="adr-modal-field"><div class="adr-modal-lbl">Decision</div><textarea class="adr-modal-input" id="am-dec"></textarea></div>
      <div class="adr-modal-field"><div class="adr-modal-lbl">Consequences</div><textarea class="adr-modal-input" id="am-con"></textarea></div>
    </div>
    <div class="adr-modal-ftr"><button class="adr-save" onclick="saveADR()">Save decision</button><button class="adr-cancel" onclick="closeADR()">Cancel</button><span class="adr-hint">saves to project graph</span></div>
  </div>
</div>
<script>
let PROJECT=null, GRAPH={sessions:[],messages:[],nodes:[],edges:[]}, curSess=null, sending=false, branchMode=false, histSessions=[];
const $=s=>document.querySelector(s);
const esc=s=>(s||"").replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
async function getJSON(u){const r=await fetch(u);return r.json();}
async function postJSON(u,b){const r=await fetch(u,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)});return r.json();}

/* markdown */
function mdInline(s){const st=[];const k=h=>{st.push(h);return "@@S"+(st.length-1)+"@@";};
  s=s.replace(/`([^`\n]+)`/g,(m,c)=>k("<code>"+c+"</code>"));
  s=s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g,(m,t,u)=>k('<a href="'+u+'" target="_blank" rel="noopener">'+t+'</a>'));
  s=s.replace(/\*\*([^*]+)\*\*/g,"<strong>$1</strong>");
  s=s.replace(/(^|[^*\w])\*([^*\s][^*]*?)\*/g,"$1<em>$2</em>");
  s=s.replace(/~~([^~]+)~~/g,"<del>$1</del>");
  s=s.replace(/@@S(\d+)@@/g,(m,i)=>st[+i]);return s;}
function mdToHtml(src){let t=esc(src||"");const cs=[];
  t=t.replace(/```([^\n]*)\n([\s\S]*?)```/g,(m,l,c)=>{cs.push(c.replace(/\n$/,""));return "@@CB"+(cs.length-1)+"@@";});
  const ls=t.split("\n");let h="",inL=null,p=[];
  const cl=()=>{if(inL){h+="</"+inL+">";inL=null;}};
  const fp=()=>{if(p.length){h+="<p>"+mdInline(p.join("\n"))+"</p>";p=[];}};
  for(const ln of ls){let m=ln.match(/^@@CB(\d+)@@$/);
    if(m){fp();cl();h+='<pre class="md-code"><code>'+cs[+m[1]]+"</code></pre>";continue;}
    if(/^\s*$/.test(ln)){fp();cl();continue;}
    if(m=ln.match(/^(#{1,4})\s+(.*)$/)){fp();cl();const L=m[1].length;h+="<h"+L+">"+mdInline(m[2])+"</h"+L+">";continue;}
    if(m=ln.match(/^&gt;\s?(.*)$/)){fp();cl();h+="<blockquote>"+mdInline(m[1])+"</blockquote>";continue;}
    if(m=ln.match(/^\s*[-*+]\s+(.*)$/)){fp();if(inL!=="ul"){cl();h+="<ul>";inL="ul";}h+="<li>"+mdInline(m[1])+"</li>";continue;}
    if(m=ln.match(/^\s*\d+[.)]\s+(.*)$/)){fp();if(inL!=="ol"){cl();h+="<ol>";inL="ol";}h+="<li>"+mdInline(m[1])+"</li>";continue;}
    cl();p.push(ln.trim());}
  fp();cl();return h;}

/* ---- data helpers ---- */
function sess(id){return GRAPH.sessions.find(s=>s.id===id);}
function msgsOf(id){return GRAPH.messages.filter(m=>m.session_id===id).sort((a,b)=>a.created_at-b.created_at);}
function mainSess(){return GRAPH.sessions.find(s=>s.type==="main");}
function lastMsgId(id){const a=msgsOf(id);return a.length?a[a.length-1].id:null;}

/* ---- load + hydrate ---- */
async function loadGraph(){GRAPH=await getJSON("/api/flow/graph?project="+encodeURIComponent(PROJECT));}

/* ---- session picker ---- */
function renderSessionPicker(){
  const sel=$("#cf-sess");
  const inFlow=new Set(GRAPH.sessions.map(s=>s.id));
  const hist=histSessions.filter(h=>!inFlow.has(h.id));
  let html='<option value="__new__">＋ New session</option>';
  if(GRAPH.sessions.length)
    html+='<optgroup label="In this flow">'+GRAPH.sessions.map(s=>'<option value="'+s.id+'">'+esc(s.label||s.type)+'</option>').join("")+'</optgroup>';
  if(hist.length)
    html+='<optgroup label="Continue from history">'+hist.slice(0,40).map(h=>'<option value="import:'+h.id+'">'+esc((h.title||h.id).slice(0,42))+'</option>').join("")+'</optgroup>';
  sel.innerHTML=html;
  sel.value=(curSess&&GRAPH.sessions.some(s=>s.id===curSess))?curSess:"__new__";
}
function renderLauncher(){
  const t=$("#thread");
  const inFlow=new Set(GRAPH.sessions.map(s=>s.id));
  const hist=histSessions.filter(h=>!inFlow.has(h.id)).slice(0,12);
  const rows=hist.length?hist.map(h=>'<div class="lc-row" onclick="importSession(\''+h.id+'\')"><div class="lc-t">'+esc((h.title||h.id).slice(0,64))+'</div><div class="lc-s">'+(h.messages||0)+' msgs · '+(h.branch?esc(h.branch):'')+'</div></div>').join("")
    :'<div class="lc-empty">No prior conversations in this project.</div>';
  t.innerHTML='<div class="launcher"><div class="lc-h">Start a session</div>'+
    '<div class="lc-sub">Begin a fresh thread, or continue an existing conversation — it gets imported into the graph.</div>'+
    '<button class="lc-new" onclick="createMainSession()">＋ New session</button>'+
    '<div class="lc-lbl">Continue from history</div>'+rows+'</div>';
}
async function createMainSession(){
  const r=await postJSON("/api/flow/session",{project:PROJECT,label:"main"});
  await loadGraph();curSess=r.sessionId;
  renderSessionPicker();renderTabs();renderChat();layoutAndDraw();$("#ifield").focus();
}
async function importSession(id){
  $("#thread").innerHTML='<div class="launcher"><div class="lc-empty">Importing conversation into the graph…</div></div>';
  const r=await postJSON("/api/flow/import",{project:PROJECT,sessionId:id});
  await loadGraph();
  histSessions=await getJSON("/api/sessions?project="+encodeURIComponent(PROJECT));
  curSess=r.sessionId||id;
  renderSessionPicker();renderTabs();renderChat();layoutAndDraw();$("#ifield").focus();
}

/* ---- topbar tabs ---- */
function renderTabs(){
  const el=$("#branch-tabs");el.innerHTML="";
  GRAPH.sessions.forEach(s=>{
    const d=document.createElement("div");
    d.className="btab "+(s.type==="branch"?"branch-tab":"main-tab")+(curSess===s.id?" active":"");
    d.innerHTML='<div class="btab-dot"></div>'+esc(s.label||s.type);
    d.onclick=()=>switchSess(s.id);el.appendChild(d);
  });
  const add=document.createElement("div");add.className="btab";add.style.borderStyle="dashed";
  add.textContent="+";add.title="Branch (or prefix ? in the input)";
  add.onclick=()=>{enterBranchMode();$("#ifield").focus();};el.appendChild(add);
  const decs=GRAPH.messages.filter(m=>m.type==="decision").length;
  $("#adr-pill").textContent=decs+" decision"+(decs!==1?"s":"");
}

/* ---- chat render ---- */
function renderChat(){
  const t=$("#thread");t.innerHTML="";
  const s=sess(curSess);
  if(s&&s.type==="branch"){
    const bar=document.createElement("div");
    bar.style.cssText="padding:8px 0 16px;border-bottom:1px solid var(--rule);margin-bottom:20px;font-family:var(--mono);font-size:10px;color:var(--ink4);text-align:center;";
    bar.innerHTML=esc(s.label)+' · isolated branch · <a href="#" style="color:var(--branch);text-decoration:none;">← main</a>'+
      (s.status!=="returned"?' · <a href="#" id="do-return" style="color:var(--branch);text-decoration:none;">return findings ↩</a>':' · returned');
    bar.querySelector("a").onclick=e=>{e.preventDefault();switchSess(mainSess().id);};
    const rr=bar.querySelector("#do-return");if(rr)rr.onclick=e=>{e.preventDefault();returnToMain();};
    t.appendChild(bar);
  }
  // Show only the LAST message of each run of consecutive Claude text turns —
  // the intermediate "I'll look at…" narration is stripped from the chat
  // (those messages still live in the graph as clickable nodes).
  const list=msgsOf(curSess).filter(m=>!isNoise(m));
  list.forEach((m,i)=>{
    if(m.role==="agent"&&m.type==="text"){
      const nx=list[i+1];
      if(nx&&nx.role==="agent"&&nx.type==="text") return; // narration — skip
    }
    t.appendChild(renderMsg(m));
  });
  $("#chat-scroll").scrollTop=999999;
}
function isNoise(m){const t=(m.content||"").trim();
  return m.type==="text"&&(!t||/^\[Request (interrupted|cancelled)/.test(t)||/^API Error/.test(t)||/^<(command-|local-command)/.test(t)||/^Caveat:/.test(t));}
function renderMsg(m){
  const g=document.createElement("div");g.id="msg-"+m.id;
  if(m.type==="branch_spawn"){
    g.className="branch-origin";const sp=sess(m.spawned_session_id);
    g.innerHTML='<div class="branch-origin-lbl">⦂ branched · '+esc(sp?sp.label:"branch")+'</div><div class="branch-origin-q">'+esc(m.content)+'</div>';
    g.onclick=()=>{if(sp)switchSess(sp.id);};return g;
  }
  if(m.type==="branch_return"){
    g.className="branch-return";
    g.innerHTML='<div class="branch-return-lbl">↩ branch returned</div><div class="branch-return-text">'+mdToHtml(m.content)+'</div>';return g;
  }
  if(m.type==="decision"){
    const a=m.adrData||{};g.className="adr-inline";
    g.innerHTML='<div class="adr-inline-hdr"><div class="adr-badge">Decision</div><div class="adr-inline-title">'+esc(a.title||m.content)+'</div></div>'+
      '<div class="adr-inline-body">'+
      (a.decision?'<div><div class="adr-field-lbl">Decision</div><div class="adr-field-val">'+esc(a.decision)+'</div></div>':'')+
      (a.consequences?'<div><div class="adr-field-lbl">Consequences</div><div class="adr-field-val">'+esc(a.consequences)+'</div></div>':'')+'</div>';
    return g;
  }
  g.className="msg-group";
  if(m.role==="user"){
    g.innerHTML='<div class="msg-user"><div class="msg-user-bubble">'+mdToHtml(m.content)+'</div></div>';
  } else {
    const id=m.id;
    g.innerHTML='<div class="msg-agent-label">Claude</div><div class="msg-agent">'+mdToHtml(m.content)+'</div>'+
      '<div class="msg-actions">'+
      '<button class="mact branch" onclick="branchFromHere(\''+id+'\')">⦂ Branch</button>'+
      '<button class="mact adr" onclick="openADR(\''+id+'\')">◈ Save decision</button></div>';
  }
  return g;
}

/* ---- send / stream ---- */
function setSendUI(){$("#isend").disabled=sending;$("#ifield").disabled=sending;}
function thinkingEl(){
  const t=$("#thread");const d=document.createElement("div");d.className="msg-group";d.id="live-agent";
  d.innerHTML='<div class="msg-agent-label">Claude</div><div class="thinking"><div class="tdots"><div class="tdot"></div><div class="tdot"></div><div class="tdot"></div></div>thinking</div><div class="msg-agent" id="live-text" style="display:none"></div><div class="toolnote" id="live-tools" style="display:none"></div>';
  t.appendChild(d);$("#chat-scroll").scrollTop=999999;return d;
}
async function streamAgent(sessionId,prompt){
  // returns {text, tools:[{name,input}]}; updates the live element
  const live=thinkingEl();const txtEl=live.querySelector("#live-text");const toolEl=live.querySelector("#live-tools");
  let answer="";const toolList=[];
  const resp=await fetch("/api/chat",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({project:PROJECT,sessionId,prompt})});
  const rd=resp.body.getReader();const dec=new TextDecoder();let buf="";
  const show=()=>{live.querySelector(".thinking").style.display="none";txtEl.style.display="";txtEl.innerHTML=mdToHtml(answer);$("#chat-scroll").scrollTop=999999;};
  while(true){const{value,done}=await rd.read();if(done)break;buf+=dec.decode(value,{stream:true});let nl;
    while((nl=buf.indexOf("\n"))>=0){const line=buf.slice(0,nl);buf=buf.slice(nl+1);if(!line.trim())continue;
      let ev;try{ev=JSON.parse(line);}catch{continue;}
      if(ev.type==="assistant"&&ev.message){
        let evText="";
        for(const b of (ev.message.content||[])){
          if(b.type==="text"&&b.text)evText+=b.text;
          else if(b.type==="tool_use"){toolList.push({name:b.name||"tool",input:b.input});toolEl.style.display="";toolEl.textContent="⚙ "+toolList.length+" tool call"+(toolList.length!==1?"s":"")+" → graph (latest: "+(b.name||"?")+")";}
        }
        if(evText.trim()){answer=evText;show();}   // last text turn wins — earlier narration is dropped
      }
      else if(ev.type==="error"){answer=(answer?answer+"\n\n":"")+"⚠ "+(ev.message||"error");show();}
      else $("#chat-scroll").scrollTop=999999;
    }}
  live.remove();
  return {text:answer.trim()||"(no text response)",tools:toolList};
}
async function sendMsg(){
  if(sending)return;
  const f=$("#ifield");let v=f.value.trim();if(!v)return;
  if(!curSess){await createMainSession();}   // typing with no session starts one
  const isBranch=branchMode||v.startsWith("?");
  if(isBranch){v=v.replace(/^\?\s*/,"");exitBranchMode();f.value="";f.style.height="auto";return branchFlow(v);}
  f.value="";f.style.height="auto";sending=true;setSendUI();
  await postJSON("/api/flow/message",{project:PROJECT,sessionId:curSess,role:"user",type:"text",content:v});
  await loadGraph();renderChat();
  const res=await streamAgent(curSess,v);
  await postJSON("/api/flow/message",{project:PROJECT,sessionId:curSess,role:"agent",type:"text",content:res.text,tools:res.tools});
  await loadGraph();renderChat();renderTabs();layoutAndDraw();
  sending=false;setSendUI();$("#ifield").focus();
}

/* ---- branching ---- */
async function branchFromHere(msgId){const q=window.prompt("Side question to explore in a new branch:");if(q&&q.trim())branchFlow(q.trim(),msgId);}
async function branchFlow(question,fromMsgId){
  if(sending)return;sending=true;setSendUI();
  const parentSess=curSess, from=fromMsgId||lastMsgId(parentSess);
  const r=await postJSON("/api/flow/session",{project:PROJECT,label:"branch·"+(GRAPH.sessions.filter(s=>s.type==="branch").length+1),
    parent:{sessionId:parentSess,fromMsgId:from,seedSummary:question}});
  await loadGraph();curSess=r.sessionId;renderTabs();renderChat();
  // seed the branch session with the question as its first user message
  await postJSON("/api/flow/message",{project:PROJECT,sessionId:curSess,role:"user",type:"text",content:question});
  await loadGraph();renderChat();
  const res=await streamAgent(curSess,question);
  await postJSON("/api/flow/message",{project:PROJECT,sessionId:curSess,role:"agent",type:"text",content:res.text,tools:res.tools});
  await loadGraph();renderChat();renderTabs();layoutAndDraw();
  sending=false;setSendUI();
}
async function returnToMain(){
  const s=sess(curSess);if(!s||s.type!=="branch")return;
  const msgs=msgsOf(curSess).filter(m=>m.role==="agent"&&m.type==="text");
  const draft=msgs.length?msgs[msgs.length-1].content.slice(0,240):"";
  const summary=window.prompt("One-line finding to return to "+(sess(s.parent_session_id)||{}).label+":",draft);
  if(summary===null)return;
  await postJSON("/api/flow/return",{project:PROJECT,sessionId:curSess,parentSessionId:s.parent_session_id,
    returnToMsgId:lastMsgId(s.parent_session_id),returnSummary:summary||draft});
  await loadGraph();curSess=s.parent_session_id;renderTabs();renderChat();layoutAndDraw();
}

/* ---- ADR ---- */
let adrForMsg=null;
function openADR(msgId){
  adrForMsg=msgId||curSess&&lastMsgId(curSess);
  let draft="";if(msgId){const m=GRAPH.messages.find(x=>x.id===msgId);if(m)draft=m.content.split("\n")[0].slice(0,80);}
  $("#am-title").value="";$("#am-ctx").value="";$("#am-dec").value=draft;$("#am-con").value="";
  $("#adr-bg").classList.add("open");setTimeout(()=>$("#am-title").focus(),40);
}
function closeADR(){$("#adr-bg").classList.remove("open");}
async function saveADR(){
  const title=$("#am-title").value.trim();if(!title)return;
  const adr={title,context:$("#am-ctx").value.trim(),decision:$("#am-dec").value.trim(),consequences:$("#am-con").value.trim()};
  await postJSON("/api/flow/message",{project:PROJECT,sessionId:curSess,role:"agent",type:"decision",content:title,adrData:adr});
  closeADR();await loadGraph();renderChat();renderTabs();layoutAndDraw();
}

/* ---- session switch ---- */
function switchSess(id){curSess=id;renderSessionPicker();renderTabs();renderChat();layoutAndDraw();}

/* ---- input ---- */
function enterBranchMode(){branchMode=true;$("#ibox").classList.add("branch-mode");$("#ifield").placeholder="Branch — ask your side question…";}
function exitBranchMode(){branchMode=false;$("#ibox").classList.remove("branch-mode");$("#ifield").placeholder="Ask anything… prefix ? to branch";}
function onInput(el){el.style.height="auto";el.style.height=Math.min(el.scrollHeight,120)+"px";
  if(el.value.startsWith("?")&&!branchMode)enterBranchMode();else if(!el.value.startsWith("?")&&branchMode)exitBranchMode();}
function onKey(e){if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();sendMsg();}
  if((e.metaKey||e.ctrlKey)&&e.key==="d"){e.preventDefault();openADR();}}

/* ════════════ GRAPH CANVAS ════════════ */
const COL={umsg:"#C8D3F0",amsg:"#9FB0E0",branch:"#6B8AFF",decision:"#2DD4A0",schema:"#A78BFA",service:"#4B9FFF",api:"#4B9FFF",owner:"#4B9FFF",gap:"#F0A500",todo:"#F0A500",risk:"#F25C5C",assumption:"#AEAEC4",tool:"#5FB8A6"};
const RAD={decision:13,branch:11,tool:6};
let V=[], POS={}, cam={x:0,y:0,zoom:1}, animT=0, hov=null, sel=null, expandedMsgId=null;
const gCanvas=$("#graph-canvas"),gCtx=gCanvas.getContext("2d");
const GW=()=>gCanvas.width,GH=()=>gCanvas.height;
function resizeGraph(){const r=$("#graph-side").getBoundingClientRect();gCanvas.width=Math.floor(r.width)||600;gCanvas.height=Math.floor(r.height)||400;}
function toScreen(wx,wy){return{x:(wx+cam.x)*cam.zoom+GW()/2,y:(wy+cam.y)*cam.zoom+GH()/2};}
function toWorld(sx,sy){return{x:(sx-GW()/2)/cam.zoom-cam.x,y:(sy-GH()/2)/cam.zoom-cam.y};}

function buildVertices(){
  V=[];POS={};
  const STEP=64,LANE=190;
  const sessions=GRAPH.sessions.slice();
  const lane={};let bl=1;const mn=mainSess();if(mn)lane[mn.id]=0;
  sessions.filter(s=>s.type==="branch").forEach(s=>lane[s.id]=bl++);
  // messages along session spines
  sessions.forEach(s=>{
    const L=lane[s.id]||0;let baseY=0;
    if(s.type==="branch"&&s.fork_from_msg_id&&POS[s.fork_from_msg_id])baseY=POS[s.fork_from_msg_id].y+STEP*0.6;
    msgsOf(s.id).forEach((m,i)=>{
      const x=L*LANE,y=baseY+i*STEP;POS[m.id]={x,y};
      let vt=m.type==="decision"?"decision":(m.type==="branch_spawn"||m.type==="branch_return")?"branch":(m.role==="user"?"umsg":"amsg");
      V.push({id:m.id,x,y,vtype:vt,kind:"message",label:msgLabel(m),data:m});
    });
    if(s.type==="branch"){const f=POS[s.fork_from_msg_id];const y=(f?f.y:0)+STEP*0.3;
      POS[s.id]={x:L*LANE,y};V.push({id:s.id,x:L*LANE,y,vtype:"branch",kind:"session",label:s.label,data:s});}
  });
  // nodes: decisions anchored to producer; KB-ish clustered on the left.
  // tool nodes are HIDDEN until their message node is expanded (clicked).
  let kbI=0;
  GRAPH.nodes.forEach(n=>{
    if(n.type==="tool")return;
    const prod=GRAPH.edges.find(e=>e.to===n.id&&POS[e.from]);
    if(n.type==="decision"&&prod){const p=POS[prod.from];POS[n.id]={x:p.x+95,y:p.y};}
    else{POS[n.id]={x:-230-(kbI%2)*70,y:kbI*54-20};kbI++;}
    V.push({id:n.id,x:POS[n.id].x,y:POS[n.id].y,vtype:n.type,kind:"node",label:n.label,data:n});
  });
  // reveal tool nodes of the expanded message, fanned to its right
  if(expandedMsgId&&POS[expandedMsgId]){
    const base=POS[expandedMsgId];
    const tn=GRAPH.edges.filter(e=>e.from===expandedMsgId).map(e=>GRAPH.nodes.find(n=>n&&n.id===e.to&&n.type==="tool")).filter(Boolean);
    tn.forEach((n,i)=>{const x=base.x+90,y=base.y+(i-(tn.length-1)/2)*32;POS[n.id]={x,y};
      V.push({id:n.id,x,y,vtype:"tool",kind:"node",label:n.label,data:n});});
  }
}
function msgLabel(m){
  if(m.type==="branch_spawn")return "⦂ fork";
  if(m.type==="branch_return")return "↩ return";
  if(m.type==="decision")return (m.adrData&&m.adrData.title)||"decision";
  const t=(m.content||"").replace(/`/g,"").replace(/\s+/g," ").trim();
  return t.length>22?t.slice(0,21)+"…":t||(m.role==="user"?"question":"answer");
}
function fitGraph(){const W=GW(),H=GH();if(!W||!H||!V.length)return;
  const xs=V.map(v=>v.x),ys=V.map(v=>v.y);
  const a=Math.min(...xs)-60,b=Math.max(...xs)+60,c=Math.min(...ys)-60,d=Math.max(...ys)+60;
  const cw=b-a,ch=d-c;if(!cw||!ch)return;cam.zoom=Math.max(.25,Math.min(1.5,Math.min(W/cw,H/ch)*.9));
  cam.x=-((a+b)/2);cam.y=-((c+d)/2);}
function graphZoom(f){cam.zoom=Math.max(.2,Math.min(3,cam.zoom*f));}
function vertAt(wx,wy){for(let i=V.length-1;i>=0;i--){const v=V[i],r=(RAD[v.vtype]||9)+5;if((wx-v.x)**2+(wy-v.y)**2<=r*r)return v;}return null;}
function layoutAndDraw(){buildVertices();fitGraph();}

function drawGraph(){
  const W=GW(),H=GH();if(!W||!H)return;
  gCtx.clearRect(0,0,W,H);gCtx.fillStyle="#0A0C14";gCtx.fillRect(0,0,W,H);
  if(!drawGraph._s)drawGraph._s=Array.from({length:150},()=>({x:Math.random()*2400-1200,y:Math.random()*1800-900,r:Math.random()*1.2,a:Math.random()*.16+.03}));
  for(const s of drawGraph._s){const sc=toScreen(s.x,s.y);if(sc.x<0||sc.x>W||sc.y<0||sc.y>H)continue;gCtx.beginPath();gCtx.arc(sc.x,sc.y,s.r*Math.min(cam.zoom,1),0,7);gCtx.fillStyle="rgba(200,211,240,"+s.a+")";gCtx.fill();}
  // edges
  for(const e of GRAPH.edges){const A=POS[e.from],B=POS[e.to];if(!A||!B)continue;
    const sa=toScreen(A.x,A.y),sb=toScreen(B.x,B.y);
    const hl=sel&&(sel===e.from||sel===e.to);
    const fork=e.type==="session_fork",ret=e.type==="session_return",link=e.type==="session_link";
    if(fork||ret||link){const mx=(sa.x+sb.x)/2+(ret?-30:30)*cam.zoom,my=(sa.y+sb.y)/2;
      gCtx.beginPath();gCtx.moveTo(sa.x,sa.y);gCtx.quadraticCurveTo(mx,my,sb.x,sb.y);
      gCtx.strokeStyle=ret?"rgba(45,212,160,"+(hl?.7:.4)+")":"rgba(107,138,255,"+(hl?.75:.5)+")";
      gCtx.lineWidth=1.5*cam.zoom;gCtx.setLineDash(ret||link?[4*cam.zoom,3*cam.zoom]:[]);gCtx.stroke();gCtx.setLineDash([]);
    }else{const isNode=e.type!=="next";const al=hl?.4:isNode?.13:.2;
      gCtx.beginPath();gCtx.moveTo(sa.x,sa.y);gCtx.lineTo(sb.x,sb.y);
      gCtx.strokeStyle="rgba(200,211,240,"+al+")";gCtx.lineWidth=(hl?1.6:1)*cam.zoom;gCtx.stroke();}
  }
  // vertices
  for(const v of V){const s=toScreen(v.x,v.y);if(s.x<-50||s.x>W+50||s.y<-50||s.y>H+50)continue;
    const col=COL[v.vtype]||"#C8D3F0",r=Math.max(2,(RAD[v.vtype]||9)*cam.zoom);
    const isSel=sel===v.id,isHov=hov===v.id&&!isSel;
    const isGap=v.vtype==="gap"||v.vtype==="todo",isBr=v.vtype==="branch",isDec=v.vtype==="decision";
    const ha=isGap?7+Math.sin(animT*.06)*4:isBr?5+Math.sin(animT*.05)*3:isSel?9+Math.sin(animT*.04)*3:isHov?6:0;
    const [rr,gg,bb]=[parseInt(col.slice(1,3),16),parseInt(col.slice(3,5),16),parseInt(col.slice(5,7),16)];
    if(ha>0){const gr=gCtx.createRadialGradient(s.x,s.y,r*.3,s.x,s.y,r+ha*cam.zoom+8);gr.addColorStop(0,"rgba("+rr+","+gg+","+bb+",.28)");gr.addColorStop(1,"rgba("+rr+","+gg+","+bb+",0)");gCtx.fillStyle=gr;gCtx.beginPath();gCtx.arc(s.x,s.y,r+ha*cam.zoom+8,0,7);gCtx.fill();}
    if(isDec){roundRect(s.x-r*1.3,s.y-r*.85,r*2.6,r*1.7,r*.45);}else{gCtx.beginPath();gCtx.arc(s.x,s.y,r,0,7);}
    const op=v.kind==="node"&&v.vtype!=="decision"?(v.data.state==="seed"?.16:.26):.26;
    const fg=gCtx.createRadialGradient(s.x-r*.25,s.y-r*.25,0,s.x,s.y,r);fg.addColorStop(0,"rgba("+rr+","+gg+","+bb+","+(op+.14)+")");fg.addColorStop(1,"rgba("+rr+","+gg+","+bb+","+op+")");
    gCtx.fillStyle=fg;gCtx.fill();gCtx.strokeStyle="rgba("+rr+","+gg+","+bb+","+(isSel?.95:.6)+")";gCtx.lineWidth=(isDec||isBr||isSel?1.5:1)*cam.zoom;gCtx.stroke();
    if(cam.zoom>.4){const fs=Math.max(8,Math.min(11,r*.9));gCtx.font="500 "+fs+"px Inter,sans-serif";gCtx.fillStyle="rgba(200,211,240,"+(v.kind==="node"&&v.data.state==="seed"?.45:.72)+")";gCtx.textAlign="center";gCtx.textBaseline="top";gCtx.fillText(v.label,s.x,s.y+r+3*cam.zoom);}
  }
}
function roundRect(x,y,w,h,r){gCtx.beginPath();gCtx.moveTo(x+r,y);gCtx.lineTo(x+w-r,y);gCtx.quadraticCurveTo(x+w,y,x+w,y+r);gCtx.lineTo(x+w,y+h-r);gCtx.quadraticCurveTo(x+w,y+h,x+w-r,y+h);gCtx.lineTo(x+r,y+h);gCtx.quadraticCurveTo(x,y+h,x,y+h-r);gCtx.lineTo(x,y+r);gCtx.quadraticCurveTo(x,y,x+r,y);gCtx.closePath();}

/* node panel */
function neighbors(id){const out=[];GRAPH.edges.forEach(e=>{if(e.from===id)out.push({id:e.to,t:e.type,d:"out"});if(e.to===id)out.push({id:e.from,t:e.type,d:"in"});});return out;}
function showPanel(v){
  sel=v.id;
  // clicking a message reveals its tool nodes; clicking a KB/decision/session collapses
  if(v.kind==="message"){expandedMsgId=v.id;buildVertices();}
  else if(v.vtype!=="tool"){expandedMsgId=null;buildVertices();}
  const col=COL[v.vtype]||"#fff";
  $("#np-dot").style.cssText="background:"+col+";box-shadow:0 0 6px "+col;
  $("#np-label").textContent=v.label;
  $("#np-role").textContent=v.kind==="message"?(v.data.role==="user"?"User · ":"Agent · ")+(sess(v.data.session_id)||{}).label:(v.kind==="session"?"Branch session":(v.vtype==="tool"?"Tool call":(v.vtype+" · "+(v.data.state||""))));
  let desc="";
  if(v.kind==="message"){const tc=GRAPH.edges.filter(e=>e.from===v.id&&(GRAPH.nodes.find(n=>n.id===e.to)||{}).type==="tool").length;
    desc=(v.data.content||"").replace(/[`*#]/g,"").slice(0,240)+(tc?"  ·  "+tc+" tool call"+(tc!==1?"s":"")+" (shown on graph)":"");}
  else if(v.vtype==="tool")desc=(v.data.meta&&v.data.meta.input)||"Tool call.";
  else if(v.kind==="node")desc=v.vtype==="decision"&&v.data.meta?(v.data.meta.decision||v.data.label):("Referenced in "+(v.data.refs||[]).length+" message(s).");
  else desc=v.data.seed_summary||"Branch session.";
  $("#np-desc").textContent=desc||"—";
  const nb=neighbors(v.id);const ce=$("#np-connections");
  if(nb.length){ce.innerHTML='<div class="np-connections-label">Connections ('+nb.length+')</div><div class="np-conn-list">'+nb.map(n=>{const tv=V.find(x=>x.id===n.id);if(!tv)return"";const tc=COL[tv.vtype]||"#fff";return '<div class="np-conn-row" onclick="panTo(\''+n.id+'\')"><div class="np-conn-dot" style="background:'+tc+'"></div><div class="np-conn-name">'+esc(tv.label)+'</div><div class="np-conn-edge">'+(n.d==="out"?"→":"←")+" "+n.t+'</div></div>';}).join("")+'</div>';}else ce.innerHTML="";
  const ae=$("#np-action");let jump=null;
  if(v.kind==="message")jump={sess:v.data.session_id,dom:"msg-"+v.id};
  else if(v.kind==="session")jump={sess:v.id,dom:null};
  else{const ref=(v.data.refs||[])[0];if(ref)jump={sess:ref.sessionId,dom:"msg-"+ref.messageId};}
  ae.innerHTML=jump?'<button class="np-jump" onclick="jumpTo(\''+jump.sess+'\',\''+(jump.dom||"")+'\')">↗ Jump to conversation</button>':'<div class="np-no-link">no conversation link</div>';
  $("#node-panel").classList.add("visible");
}
function closePanel(){sel=null;if(expandedMsgId){expandedMsgId=null;buildVertices();}$("#node-panel").classList.remove("visible");}
function panTo(id){const v=V.find(x=>x.id===id);if(!v)return;cam.x=-v.x;cam.y=-v.y;showPanel(v);}
function jumpTo(sessId,dom){if(sessId&&sessId!==curSess)switchSess(sessId);setTimeout(()=>{if(!dom)return;const el=document.getElementById(dom);if(!el)return;el.scrollIntoView({behavior:"smooth",block:"center"});el.classList.add("jump-highlight");setTimeout(()=>el.classList.remove("jump-highlight"),1000);},90);}

/* canvas interaction */
(function(){let drag=false,ds={x:0,y:0},dc={x:0,y:0},moved=false;
  gCanvas.addEventListener("mousedown",e=>{drag=true;moved=false;ds={x:e.clientX,y:e.clientY};dc={...cam};});
  window.addEventListener("mousemove",e=>{if(drag){const dx=e.clientX-ds.x,dy=e.clientY-ds.y;if(Math.hypot(dx,dy)>3)moved=true;cam.x=dc.x+dx/cam.zoom;cam.y=dc.y+dy/cam.zoom;}
    const w=toWorld(e.offsetX,e.offsetY);const h=vertAt(w.x,w.y);gCanvas.style.cursor=h?"pointer":(drag?"grabbing":"grab");hov=h?h.id:null;});
  window.addEventListener("mouseup",e=>{if(!moved){const r=gCanvas.getBoundingClientRect();const w=toWorld(e.clientX-r.left,e.clientY-r.top);const h=vertAt(w.x,w.y);if(h)showPanel(h);else closePanel();}drag=false;});
  gCanvas.addEventListener("wheel",e=>{e.preventDefault();const f=e.deltaY<0?1.1:.91;const b=toWorld(e.offsetX,e.offsetY);cam.zoom=Math.max(.2,Math.min(3,cam.zoom*f));const a=toWorld(e.offsetX,e.offsetY);cam.x+=a.x-b.x;cam.y+=a.y-b.y;},{passive:false});
  resizeGraph();new ResizeObserver(()=>{resizeGraph();}).observe($("#graph-side"));
  (function tick(){animT++;drawGraph();requestAnimationFrame(tick);})();
})();

/* drag handle */
(function(){const h=$("#drag-handle"),cs=$("#chat-side");let d=false,sx=0,cw=0;
  h.addEventListener("mousedown",e=>{d=true;sx=e.clientX;cw=cs.offsetWidth;h.classList.add("dragging");e.preventDefault();});
  window.addEventListener("mousemove",e=>{if(!d)return;cs.style.width=Math.max(300,Math.min(720,cw+(e.clientX-sx)))+"px";resizeGraph();});
  window.addEventListener("mouseup",()=>{d=false;h.classList.remove("dragging");});})();

/* topbar buttons */
$("#btn-new-adr").addEventListener("click",()=>openADR());
$("#btn-fork").addEventListener("click",()=>{enterBranchMode();$("#ifield").focus();});
$("#adr-bg").addEventListener("click",e=>{if(e.target===$("#adr-bg"))closeADR();});
document.addEventListener("keydown",e=>{if(e.key==="Escape")closeADR();});

/* project switch */
$("#cf-proj").addEventListener("change",async e=>{PROJECT=e.target.value;curSess=null;const u=new URL(location);u.searchParams.set("project",PROJECT);history.replaceState({},"",u);await boot();});
$("#cf-sess").addEventListener("change",e=>{const v=e.target.value;
  if(v==="__new__")return createMainSession();
  if(v.startsWith("import:"))return importSession(v.slice(7));
  switchSess(v);});

async function boot(){
  await loadGraph();
  histSessions=await getJSON("/api/sessions?project="+encodeURIComponent(PROJECT));
  if(!curSess||!sess(curSess)) curSess=(GRAPH.sessions.find(s=>s.type==="main")||{}).id||null;
  renderSessionPicker();renderTabs();
  if(curSess) renderChat(); else renderLauncher();
  layoutAndDraw();
}
(async function init(){
  const projects=await getJSON("/api/projects");
  const sel=$("#cf-proj");sel.innerHTML=projects.map(p=>'<option value="'+p.dir+'">'+esc(p.label)+'</option>').join("");
  const want=new URLSearchParams(location.search).get("project");
  PROJECT=(want&&projects.some(p=>p.dir===want))?want:(projects[0]&&projects[0].dir);
  sel.value=PROJECT;
  await boot();
})();
</script>
</body>
</html>
"""


def main():
    global PROJECTS_ROOT
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--root", default=PROJECTS_ROOT)
    args = ap.parse_args()
    PROJECTS_ROOT = os.path.expanduser(args.root)

    init_graph_db()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    print(f"Claude Code history viewer + Context Flow")
    print(f"  transcripts: {PROJECTS_ROOT}")
    print(f"  graph db:    {CONTEXT_FLOW_DB}")
    print(f"  history:     http://localhost:{args.port}/")
    print(f"  chat:        http://localhost:{args.port}/chat")
    print(f"  flow:        http://localhost:{args.port}/flow")
    print("  (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
