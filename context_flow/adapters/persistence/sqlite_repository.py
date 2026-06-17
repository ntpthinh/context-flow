"""SQLite implementation of :class:`GraphRepository`.

Three tables: ``nodes`` and ``edges`` hold the frontend-shaped graph; ``sources`` holds
the per-message provenance/content used for click-through back to the conversation.
Inserts are idempotent (``INSERT OR IGNORE`` on the deterministic id), WAL mode allows
concurrent readers with one writer, and a fresh connection is opened per call so the
repository is safe to share across the HTTP server's threads.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ...application.ports import GraphRepository
from ...domain.entities import ConversationSource, Edge, MessageRef, Node

_SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    id          TEXT PRIMARY KEY,
    type        TEXT NOT NULL,
    label       TEXT NOT NULL,
    state       TEXT NOT NULL,
    refs        TEXT NOT NULL,      -- JSON array of MessageRef
    meta        TEXT NOT NULL,      -- JSON object
    session_id  TEXT NOT NULL,
    created_at  INTEGER NOT NULL,   -- epoch ms
    updated_at  INTEGER NOT NULL,
    origin      TEXT NOT NULL DEFAULT 'user'   -- 'user' | 'command'
);
CREATE INDEX IF NOT EXISTS idx_nodes_session ON nodes (session_id, created_at);

CREATE TABLE IF NOT EXISTS edges (
    id          TEXT PRIMARY KEY,
    from_id     TEXT NOT NULL,
    to_id       TEXT NOT NULL,
    type        TEXT NOT NULL,
    session_id  TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    meta        TEXT                -- JSON object or NULL
);
CREATE INDEX IF NOT EXISTS idx_edges_session ON edges (session_id, created_at);

CREATE TABLE IF NOT EXISTS sources (
    message_id      TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL,
    cwd             TEXT,
    transcript_path TEXT,
    question        TEXT NOT NULL,
    answer          TEXT NOT NULL,
    keyword         TEXT,
    description     TEXT,
    model           TEXT,
    created_at      INTEGER NOT NULL
);
"""


class SqliteGraphRepository(GraphRepository):
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        # Add `origin` to pre-existing databases created before this column existed.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(nodes)")}
        if "origin" not in cols:
            conn.execute("ALTER TABLE nodes ADD COLUMN origin TEXT NOT NULL DEFAULT 'user'")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    # ── writes ───────────────────────────────────────────────────────────────

    def add_node(self, node: Node) -> bool:
        refs = json.dumps(
            [
                {"message_id": r.message_id, "session_id": r.session_id, "reason": r.reason}
                for r in node.refs
            ]
        )
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO nodes "
                "(id, type, label, state, refs, meta, session_id, created_at, updated_at, origin) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    node.id,
                    node.type,
                    node.label,
                    node.state,
                    refs,
                    json.dumps(node.meta),
                    node.session_id,
                    node.created_at,
                    node.updated_at,
                    node.origin,
                ),
            )
            return cur.rowcount > 0

    def add_edge(self, edge: Edge) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO edges "
                "(id, from_id, to_id, type, session_id, created_at, meta) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    edge.id,
                    edge.from_id,
                    edge.to_id,
                    edge.type,
                    edge.session_id,
                    edge.created_at,
                    json.dumps(edge.meta) if edge.meta is not None else None,
                ),
            )
            return cur.rowcount > 0

    def save_source(self, source: ConversationSource) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sources "
                "(message_id, session_id, cwd, transcript_path, question, answer, "
                " keyword, description, model, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    source.message_id,
                    source.session_id,
                    source.cwd,
                    source.transcript_path,
                    source.question,
                    source.answer,
                    source.keyword,
                    source.description,
                    source.model,
                    source.created_at,
                ),
            )

    def delete_session(self, session_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM nodes WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM edges WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM sources WHERE session_id = ?", (session_id,))

    # ── reads ────────────────────────────────────────────────────────────────

    def node_exists(self, node_id: str) -> bool:
        with self._connect() as conn:
            return (
                conn.execute("SELECT 1 FROM nodes WHERE id = ?", (node_id,)).fetchone() is not None
            )

    def get_source(self, message_id: str) -> ConversationSource | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sources WHERE message_id = ?", (message_id,)
            ).fetchone()
        return self._row_to_source(row) if row else None

    def list_nodes(self, session_id: str, origins: tuple[str, ...] | None = None) -> list[Node]:
        sql = "SELECT * FROM nodes WHERE session_id = ?"
        params: list = [session_id]
        sql += self._origin_filter(origins, params)
        sql += " ORDER BY created_at"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_node(r) for r in rows]

    def list_edges(self, session_id: str, origins: tuple[str, ...] | None = None) -> list[Edge]:
        sql = "SELECT * FROM edges WHERE session_id = ?"
        params: list = [session_id]
        sql += self._edge_origin_filter(origins, params)
        sql += " ORDER BY created_at"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_edge(r) for r in rows]

    def all_nodes(self, origins: tuple[str, ...] | None = None) -> list[Node]:
        sql = "SELECT * FROM nodes WHERE 1=1"
        params: list = []
        sql += self._origin_filter(origins, params)
        sql += " ORDER BY created_at"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_node(r) for r in rows]

    def all_edges(self, origins: tuple[str, ...] | None = None) -> list[Edge]:
        sql = "SELECT * FROM edges WHERE 1=1"
        params: list = []
        sql += self._edge_origin_filter(origins, params)
        sql += " ORDER BY created_at"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_edge(r) for r in rows]

    @staticmethod
    def _origin_filter(origins: tuple[str, ...] | None, params: list) -> str:
        """Append a node-origin filter; mutates `params`. Empty when origins is None."""
        if not origins:
            return ""
        placeholders = ",".join("?" * len(origins))
        params.extend(origins)
        return f" AND origin IN ({placeholders})"

    @staticmethod
    def _edge_origin_filter(origins: tuple[str, ...] | None, params: list) -> str:
        """Keep only edges whose both endpoints are nodes with an allowed origin."""
        if not origins:
            return ""
        placeholders = ",".join("?" * len(origins))
        params.extend(origins)
        params.extend(origins)
        return (
            f" AND from_id IN (SELECT id FROM nodes WHERE origin IN ({placeholders}))"
            f" AND to_id IN (SELECT id FROM nodes WHERE origin IN ({placeholders}))"
        )

    def counts_by_session(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT session_id, COUNT(*) AS n FROM nodes "
                "WHERE type = 'message' GROUP BY session_id"
            ).fetchall()
        return {r["session_id"]: r["n"] for r in rows}

    # ── row mappers ────────────────────────────────────────────────────────────

    @staticmethod
    def _row_to_node(row: sqlite3.Row) -> Node:
        refs = [
            MessageRef(message_id=r["message_id"], session_id=r["session_id"], reason=r["reason"])
            for r in json.loads(row["refs"])
        ]
        return Node(
            id=row["id"],
            type=row["type"],
            label=row["label"],
            state=row["state"],
            refs=refs,
            meta=json.loads(row["meta"]),
            session_id=row["session_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            origin=row["origin"],
        )

    @staticmethod
    def _row_to_edge(row: sqlite3.Row) -> Edge:
        return Edge(
            id=row["id"],
            from_id=row["from_id"],
            to_id=row["to_id"],
            type=row["type"],
            session_id=row["session_id"],
            created_at=row["created_at"],
            meta=json.loads(row["meta"]) if row["meta"] else None,
        )

    @staticmethod
    def _row_to_source(row: sqlite3.Row) -> ConversationSource:
        return ConversationSource(
            message_id=row["message_id"],
            session_id=row["session_id"],
            cwd=row["cwd"],
            transcript_path=row["transcript_path"],
            question=row["question"],
            answer=row["answer"],
            keyword=row["keyword"],
            description=row["description"],
            model=row["model"],
            created_at=row["created_at"],
        )
