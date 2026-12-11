"""Keep private reader memos and text anchors outside regenerated note files."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import notes_engine as ne

ROUTE = re.compile(r"/api/items/((?!\.{1,2}/)[A-Za-z0-9._-]{1,120})/annotations")
_RECORD_ID = re.compile(r"[a-f0-9]{32}")
_MAX_TEXT = 4000
_MAX_CONTEXT = 64
_MAX_ITEMS = 1000
_MAX_RECORDING_MEMOS = 200
_MAX_TIME_MS = 7 * 24 * 60 * 60 * 1000
_SCHEMA = """
CREATE TABLE IF NOT EXISTS annotations (
    owner TEXT NOT NULL,
    item_id TEXT NOT NULL,
    id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('memo', 'underline')),
    view_key TEXT,
    text TEXT NOT NULL,
    anchor TEXT,
    time_ms INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(owner, item_id, id)
);
"""


class AnnotationError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _text(value, *, required=False) -> str:
    if not isinstance(value, str) or len(value) > _MAX_TEXT or (required and not value.strip()):
        raise AnnotationError(400, "메모는 4,000자 이내로 입력해 주세요.")
    return value.strip()


def _identifier(value) -> str:
    if not isinstance(value, str) or not _RECORD_ID.fullmatch(value):
        raise AnnotationError(400, "수정할 메모 또는 주석을 확인해 주세요.")
    return value


def _anchor(value) -> dict:
    if not isinstance(value, dict):
        raise AnnotationError(400, "밑줄을 그을 구절을 선택해 주세요.")
    quote, prefix, suffix = (value.get(key) for key in ("quote", "prefix", "suffix"))
    multiple = value.get("multiple")
    if (not isinstance(quote, str) or not quote.strip() or len(quote) > _MAX_TEXT
            or not isinstance(prefix, str) or not isinstance(suffix, str)
            or len(prefix) > _MAX_CONTEXT or len(suffix) > _MAX_CONTEXT
            or type(multiple) is not bool):
        raise AnnotationError(400, "선택한 구절 정보를 확인해 주세요.")
    return {"quote": quote, "prefix": prefix, "suffix": suffix, "multiple": multiple}


def _create_values(payload: dict, *, recording: bool = False) -> tuple:
    kind = "memo" if recording else payload.get("kind")
    record_id = _identifier(payload["id"]) if "id" in payload else uuid.uuid4().hex
    if kind == "memo":
        time_ms = payload.get("time_ms")
        if ((recording or time_ms is not None)
                and (type(time_ms) is not int or not 0 <= time_ms <= _MAX_TIME_MS)):
            raise AnnotationError(400, "녹음 메모 시간을 확인해 주세요.")
        return record_id, kind, None, _text(payload.get("text"), required=True), None, time_ms
    if kind == "underline":
        view_key = payload.get("view_key")
        if not isinstance(view_key, str) or not ne._valid_view_key(view_key):
            raise AnnotationError(400, "밑줄을 저장할 노트 탭을 확인해 주세요.")
        anchor = json.dumps(_anchor(payload.get("anchor")), ensure_ascii=False)
        return record_id, kind, view_key, _text(payload.get("text", "")), anchor, None
    raise AnnotationError(400, "메모 또는 밑줄을 선택해 주세요.")


class NoteAnnotations:
    def __init__(self, path: Path):
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.path.parent.is_symlink() or self.path.is_symlink():
            raise OSError("Annotations storage must use a private local path")
        if self.path.parent.stat().st_mode & 0o077:
            self.path.parent.chmod(0o700)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if self.path.stat().st_mode & 0o077:
                self.path.chmod(0o600)
        else:
            os.close(fd)
        conn = sqlite3.connect(self.path, timeout=5)
        try:
            conn.row_factory = sqlite3.Row
            conn.executescript(_SCHEMA)
            return conn
        except Exception:
            conn.close()
            raise

    @staticmethod
    def _list(conn: sqlite3.Connection, owner: str, item_id: str) -> list[dict]:
        rows = conn.execute(
            "SELECT id, kind, view_key, text, anchor, time_ms, created_at, updated_at FROM annotations "
            "WHERE owner = ? AND item_id = ? ORDER BY created_at DESC, id",
            (owner, item_id),
        )
        return [dict(row, anchor=json.loads(row["anchor"]) if row["anchor"] else None) for row in rows]

    @staticmethod
    def _insert(conn, owner, item_id, records, stamp):
        conn.executemany(
            "INSERT INTO annotations "
            "(owner, item_id, id, kind, view_key, text, anchor, time_ms, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(owner, item_id, id) DO NOTHING",
            ((owner, item_id, *values, stamp, stamp) for values in records),
        )
        total = conn.execute("SELECT COUNT(*) FROM annotations WHERE owner = ? AND item_id = ?",
                             (owner, item_id)).fetchone()[0]
        if total > _MAX_ITEMS:
            raise AnnotationError(409, "이 노트의 메모와 주석이 1,000개를 넘었습니다.")

    def list(self, owner: str, item_id: str) -> list[dict]:
        with closing(self._connect()) as conn:
            return self._list(conn, owner, item_id)

    def write(self, owner: str, item_id: str, payload: dict) -> list[dict]:
        if not isinstance(payload, dict):
            raise AnnotationError(400, "메모 요청을 확인해 주세요.")
        with closing(self._connect()) as conn, conn:
            stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            if "memos" in payload:
                memos = payload["memos"]
                if (not isinstance(memos, list) or not 1 <= len(memos) <= _MAX_RECORDING_MEMOS
                        or any(not isinstance(memo, dict) for memo in memos)):
                    raise AnnotationError(400, "녹음 메모는 한 번에 200개까지 저장할 수 있습니다.")
                self._insert(conn, owner, item_id, [_create_values(memo, recording=True) for memo in memos], stamp)
            elif payload.get("action") == "create":
                self._insert(conn, owner, item_id, [_create_values(payload)], stamp)
            elif payload.get("action") in ("update", "delete"):
                ident = (owner, item_id, _identifier(payload.get("id")))
                if payload["action"] == "delete":
                    result = conn.execute("DELETE FROM annotations WHERE owner = ? AND item_id = ? AND id = ?", ident)
                else:
                    value = _text(payload.get("text"))
                    result = conn.execute(
                        "UPDATE annotations SET text = ?, updated_at = ? WHERE owner = ? AND item_id = ? AND id = ? "
                        "AND (kind = 'underline' OR ? <> '')", (value, stamp, *ident, value),
                    )
                    if not result.rowcount and not value and conn.execute(
                        "SELECT 1 FROM annotations WHERE owner = ? AND item_id = ? AND id = ?", ident,
                    ).fetchone():
                        raise AnnotationError(400, "메모 내용을 입력해 주세요.")
                if not result.rowcount:
                    raise AnnotationError(404, "메모 또는 주석을 찾지 못했습니다.")
            else:
                raise AnnotationError(400, "메모 요청을 확인해 주세요.")
            return self._list(conn, owner, item_id)


def handle(handler, item_id: str, *, write: bool = False) -> None:
    """Called only after the normal read or write authentication guard."""
    try:
        payload = None
        if write:
            if handler.headers.get_content_type() != "application/json":
                handler.close_connection = True
                raise AnnotationError(415, "JSON 요청 형식을 확인하세요.")
            try:
                payload = handler.read_json_body(limit=4 * 1024 * 1024)
            except (UnicodeError, ValueError):
                handler.close_connection = True
                raise AnnotationError(400, "메모 요청 형식이나 분량을 확인해 주세요.") from None
        if not ne.item_available(item_id):
            raise AnnotationError(404, "노트를 찾지 못했습니다.")
        owner = handler.tutor_owner()
        store = NoteAnnotations(ne.STATE_DIR / "private-annotations" / "annotations.db")
        result = store.write(owner, item_id, payload) if write else store.list(owner, item_id)
        return handler.send_json(200, {"ok": True, "annotations": result})
    except AnnotationError as error:
        return handler.send_json(error.status, {"ok": False, "error": str(error)})
    except (OSError, sqlite3.Error) as error:
        handler.log_message("Annotations unavailable (%s)", type(error).__name__)
        return handler.send_json(503, {"ok": False, "error": "메모를 열지 못했습니다. 다시 시도해 주세요."})
