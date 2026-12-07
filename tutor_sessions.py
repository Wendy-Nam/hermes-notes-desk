"""Private, persistent tutor conversations and idempotent model turns."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


class TutorSessionError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


_LEASE_SECONDS = 660


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS tutor_preferences (
    owner TEXT PRIMARY KEY,
    backend TEXT NOT NULL CHECK (backend IN ('model', 'hermes')),
    default_mode TEXT NOT NULL DEFAULT 'auto' CHECK (default_mode IN ('auto', 'free')),
    inherit_backend INTEGER NOT NULL DEFAULT 0 CHECK (inherit_backend IN (0, 1))
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    client_id TEXT,
    title TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('note', 'all')),
    item_id TEXT,
    note_title TEXT NOT NULL,
    view_key TEXT,
    quote TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'tutor' CHECK (kind IN ('tutor', 'search')),
    UNIQUE(owner, client_id)
);
CREATE INDEX IF NOT EXISTS sessions_by_owner ON sessions(owner, updated_at DESC);
CREATE TABLE IF NOT EXISTS turns (
    session_id TEXT NOT NULL REFERENCES sessions(id),
    request_id TEXT NOT NULL,
    question TEXT NOT NULL,
    mode TEXT NOT NULL,
    quote TEXT NOT NULL,
    status TEXT NOT NULL,
    lease TEXT NOT NULL,
    expires_at REAL NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    answer TEXT,
    citations TEXT,
    PRIMARY KEY(session_id, request_id)
);
CREATE INDEX IF NOT EXISTS turns_by_session ON turns(session_id, status, completed_at);
"""


def _public_session(row: sqlite3.Row) -> dict:
    session = {key: row[key] for key in (
        "id", "title", "scope", "item_id", "note_title", "view_key", "quote", "created_at", "updated_at",
    )}
    session["kind"] = row["kind"] if "kind" in row.keys() and row["kind"] else "tutor"
    return session


class TutorSessions:
    def __init__(self, path: Path):
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.path.parent.is_symlink() or self.path.is_symlink():
            raise OSError("Tutor storage must use a private local path")
        if self.path.parent.stat().st_mode & 0o077:
            self.path.parent.chmod(0o700)
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if self.path.stat().st_mode & 0o077:
                self.path.chmod(0o600)
        else:
            os.close(fd)
        conn = sqlite3.connect(self.path, timeout=5)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(_SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()}
            if "kind" not in columns:
                conn.execute("ALTER TABLE sessions ADD COLUMN kind TEXT NOT NULL DEFAULT 'tutor'")
            pref_cols = {row["name"] for row in conn.execute("PRAGMA table_info(tutor_preferences)")}
            if not {"default_mode", "inherit_backend"} <= pref_cols:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    pref_cols = {row["name"] for row in conn.execute("PRAGMA table_info(tutor_preferences)")}
                    if "default_mode" not in pref_cols:
                        conn.execute("ALTER TABLE tutor_preferences ADD COLUMN default_mode TEXT NOT NULL DEFAULT 'auto'")
                    if "inherit_backend" not in pref_cols:
                        conn.execute("ALTER TABLE tutor_preferences ADD COLUMN inherit_backend INTEGER NOT NULL DEFAULT 0")
        except Exception:
            conn.close()
            raise
        return conn

    @staticmethod
    def _owned_session(conn, owner, session_id):
        session = conn.execute("SELECT * FROM sessions WHERE id = ? AND owner = ?", (session_id, owner)).fetchone()
        if session is None:
            raise TutorSessionError(404, "대화를 찾을 수 없습니다.")
        return session

    @staticmethod
    def _messages(conn, session_id, turn_limit=None):
        query = """SELECT * FROM turns WHERE session_id = ? AND status = 'done'
                   ORDER BY completed_at DESC, rowid DESC"""
        args = (session_id,)
        if turn_limit is not None:
            query += " LIMIT ?"
            args += (turn_limit,)
        messages = []
        for row in reversed(conn.execute(query, args).fetchall()):
            request_id = row["request_id"]
            messages.extend((
                {"id": request_id + ":user", "request_id": request_id, "role": "user", "content": row["question"],
                 "mode": row["mode"], "quote": row["quote"], "created_at": row["created_at"]},
                {"id": request_id + ":assistant", "request_id": request_id, "role": "assistant", "content": row["answer"],
                 "citations": json.loads(row["citations"]), "created_at": row["completed_at"]},
            ))
        return messages

    def backend(self, owner: str, default: str) -> str:
        return self.backend_preference(owner) or default

    def backend_preference(self, owner: str) -> str | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT backend FROM tutor_preferences WHERE owner = ? AND inherit_backend = 0", (owner,)).fetchone()
        return row["backend"] if row else None

    def set_backend(self, owner: str, backend: str) -> None:
        inherit = backend == "inherit"
        with closing(self._connect()) as conn, conn:
            conn.execute("""INSERT INTO tutor_preferences(owner, backend, inherit_backend) VALUES (?, ?, ?)
                            ON CONFLICT(owner) DO UPDATE SET backend = excluded.backend,
                            inherit_backend = excluded.inherit_backend""", (owner, "model" if inherit else backend, inherit))

    def default_mode(self, owner: str, default: str = "auto") -> str:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT default_mode FROM tutor_preferences WHERE owner = ?", (owner,)).fetchone()
        mode = row["default_mode"] if row and row["default_mode"] else default
        return mode if mode in ("auto", "free") else default

    def set_default_mode(self, owner: str, mode: str, fallback_backend: str = "model") -> None:
        if mode not in ("auto", "free"):
            raise TutorSessionError(400, "질문 모드를 확인하세요.")
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """INSERT INTO tutor_preferences(owner, backend, default_mode, inherit_backend) VALUES (?, ?, ?, 1)
                   ON CONFLICT(owner) DO UPDATE SET default_mode = excluded.default_mode""",
                (owner, fallback_backend, mode),
            )

    def list(self, owner: str) -> list[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM sessions WHERE owner = ? ORDER BY updated_at DESC, id", (owner,))
            return [_public_session(row) for row in rows]

    def get(self, owner: str, session_id: str) -> dict:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            session = self._owned_session(conn, owner, session_id)
            return {"session": _public_session(session), "messages": self._messages(conn, session_id)}

    def delete(self, owner: str, session_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._owned_session(conn, owner, session_id)
            conn.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM sessions WHERE id = ? AND owner = ?", (session_id, owner))

    def create(self, owner: str, scope: str, item_id: str | None, note_title: str,
               view_key: str | None, quote: str, client_id: str | None = None, *, kind: str = "tutor") -> dict:
        if kind not in ("tutor", "search"):
            raise TutorSessionError(400, "대화 유형을 확인하세요.")
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if client_id:
                session = conn.execute("SELECT * FROM sessions WHERE owner = ? AND client_id = ?", (owner, client_id)).fetchone()
                if session:
                    session_kind = session["kind"] if "kind" in session.keys() and session["kind"] else "tutor"
                    if (session_kind, session["scope"], session["item_id"], session["view_key"], session["quote"]) != (
                        kind, scope, item_id, view_key, quote
                    ):
                        raise TutorSessionError(409, "다른 대화에 사용한 요청입니다.")
                    return {"session": _public_session(session), "messages": self._messages(conn, session["id"])}
            session_id, created = uuid.uuid4().hex, _now()
            conn.execute(
                """INSERT INTO sessions (
                       id, owner, client_id, title, scope, item_id, note_title, view_key, quote, created_at, updated_at, kind
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    session_id, owner, client_id, note_title or ("노트 검색" if kind == "search" else "전체 노트"),
                    scope, item_id, note_title, view_key, quote, created, created, kind,
                ),
            )
            return {"session": _public_session(self._owned_session(conn, owner, session_id)), "messages": []}

    def reserve(self, owner: str, session_id: str, request_id: str, question: str, mode: str, quote: str | None):
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            session = self._owned_session(conn, owner, session_id)
            quote = session["quote"] if quote is None else quote
            row = conn.execute("SELECT * FROM turns WHERE session_id = ? AND request_id = ?", (session_id, request_id)).fetchone()
            if row:
                if (row["question"], row["mode"], row["quote"]) != (question, mode, quote):
                    raise TutorSessionError(409, "같은 요청으로 질문 내용이 바뀌었습니다.")
                if row["status"] == "done":
                    return {"session": _public_session(session), "messages": self._messages(conn, session_id)}, None
            now = time.time()
            if conn.execute(
                "SELECT 1 FROM turns WHERE session_id = ? AND status = 'pending' AND expires_at > ?",
                (session_id, now),
            ).fetchone():
                raise TutorSessionError(409, "이 대화의 답변을 작성 중입니다.")
            lease = uuid.uuid4().hex
            conn.execute("""
                INSERT INTO turns (session_id, request_id, question, mode, quote, status, lease, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                ON CONFLICT(session_id, request_id) DO UPDATE
                SET status = 'pending', lease = excluded.lease, expires_at = excluded.expires_at, created_at = excluded.created_at
            """, (session_id, request_id, question, mode, quote, lease, now + _LEASE_SECONDS, _now()))
            return {"session": _public_session(session), "messages": self._messages(conn, session_id, 4), "quote": quote}, lease

    def fail(self, owner: str, session_id: str, request_id: str, lease: str) -> None:
        with closing(self._connect()) as conn, conn:
            self._owned_session(conn, owner, session_id)
            conn.execute("""UPDATE turns SET status = 'failed', expires_at = 0
                            WHERE session_id = ? AND request_id = ? AND lease = ? AND status = 'pending'""",
                         (session_id, request_id, lease))

    def complete(self, owner: str, session_id: str, request_id: str, lease: str, answer: str, citations: list) -> dict:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            session = self._owned_session(conn, owner, session_id)
            completed = _now()
            first_turn = not conn.execute(
                "SELECT 1 FROM turns WHERE session_id = ? AND status = 'done'", (session_id,)
            ).fetchone()
            changed = conn.execute("""
                UPDATE turns SET status = 'done', answer = ?, citations = ?, completed_at = ?, expires_at = 0
                WHERE session_id = ? AND request_id = ? AND lease = ? AND status = 'pending' AND expires_at > ?
            """, (answer, json.dumps(citations, ensure_ascii=False), completed, session_id, request_id, lease, time.time()))
            if changed.rowcount != 1:
                raise TutorSessionError(409, "답변 저장 시간이 지났습니다. 질문을 다시 보내 주세요.")
            title = session["title"]
            if first_turn:
                question = conn.execute(
                    "SELECT question FROM turns WHERE session_id = ? AND request_id = ?", (session_id, request_id)
                ).fetchone()["question"]
                title = " ".join(question.split())[:80]
            conn.execute("UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?", (title, completed, session_id))
            return {"session": _public_session(self._owned_session(conn, owner, session_id)),
                    "messages": self._messages(conn, session_id)}
