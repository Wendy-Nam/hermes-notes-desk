#!/usr/bin/env python3
"""notes-desk web server (Tailscale-ready Editorial Light Study & Transcript Desk).

Runs standalone (container or local) OR on the Docker host behind `tailscale serve --set-path /notes`.
When running on the host without local LLM/container Python deps, heavy engine actions delegate cleanly
to the Hermes container via `docker exec`.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import yaml

HOST = os.environ.get("NOTES_DESK_HOST", "127.0.0.1")
PORT = int(os.environ.get("NOTES_DESK_PORT", "8767"))
BASE_PATH = "/" + os.environ.get("NOTES_DESK_BASE_PATH", "/notes").strip("/")
if BASE_PATH == "/":
    BASE_PATH = ""

HERE = Path(__file__).resolve().parent
IN_CONTAINER = Path("/.dockerenv").exists()
CONTAINER_NAME = os.environ.get("NOTES_DESK_CONTAINER", "").strip()
CONTAINER_DATA_DIR = Path(os.environ.get("NOTES_DESK_CONTAINER_DATA_DIR", "/opt/data"))


def _detect_data_dir() -> Path:
    configured = os.environ.get("NOTES_DESK_DATA_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    if CONTAINER_NAME:
        if HERE.parent.name == "apps":
            return HERE.parent.parent
        raise SystemExit("Set NOTES_DESK_DATA_DIR to the host path of the container data mount.")
    if IN_CONTAINER and Path("/opt/data").is_dir():
        return Path("/opt/data")
    return HERE / ".notes-data"

DATA_DIR = _detect_data_dir()
CONTAINER_APP_DIR = Path(os.environ.get(
    "NOTES_DESK_CONTAINER_APP_DIR", str(CONTAINER_DATA_DIR / "apps/notes-desk"),
))

os.environ["NOTES_DESK_DATA_DIR"] = str(DATA_DIR)
os.environ.setdefault("NOTES_DESK_APP_DIR", str(HERE))

import doc_ingest  # noqa: E402
import connection_settings  # noqa: E402
import poster_design  # noqa: E402
import notes_engine as ne  # noqa: E402
from tutor_sessions import TutorSessionError, TutorSessions  # noqa: E402

ALLOWED_LOGINS_FILE = Path(os.environ.get("NOTES_DESK_ALLOWED_LOGINS_FILE", "/var/lib/notes-desk/allowed_logins.txt"))
ALLOW_LOCALHOST = os.environ.get("NOTES_DESK_ALLOW_LOCALHOST", "1" if IN_CONTAINER and not CONTAINER_NAME else "0") == "1"
SAFE_NAME_RE = re.compile(r"(?!\.{1,2}$)[a-zA-Z0-9._가-힣-]{1,180}\Z")
SAFE_ID_RE = re.compile(r"(?!\.{1,2}$)[a-zA-Z0-9._-]{1,120}\Z")
DIAGRAM_CSP = (
    "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)
DIAGRAM_MEDIA_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
    ".mmd": "text/plain; charset=utf-8",
}
BROWSER_FORM_TYPES = {"application/x-www-form-urlencoded", "multipart/form-data", "text/plain"}

TUTOR_SESSION_ROUTE = re.compile(r"/api/tutor/sessions(?:/([a-f0-9]{32})(/messages)?)?\Z")
TUTOR_REQUEST_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")

JOBS_LOCK = threading.Lock()
JOBS: dict[str, dict[str, Any]] = {}


def _http_origin(value: str, *, from_referrer: bool = False) -> tuple[str, str, int] | None:
    if not value or re.search(r"[\s,\\\x00-\x1f\x7f]", value):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or "%" in parsed.netloc
                or not from_referrer and (parsed.path or "?" in value or "#" in value)):
            return None
        port = parsed.port
    except ValueError:
        return None
    return parsed.scheme, parsed.hostname, port if port is not None else (443 if parsed.scheme == "https" else 80)


_public_origin = os.environ.get("NOTES_DESK_PUBLIC_ORIGIN", "").strip().rstrip("/")
PUBLIC_ORIGIN = _http_origin(_public_origin) if _public_origin else None
if _public_origin and PUBLIC_ORIGIN is None:
    raise SystemExit("NOTES_DESK_PUBLIC_ORIGIN must be an HTTP(S) origin such as https://notes.example.org.")


def _call_engine(func, *args, **kwargs) -> Any:
    if not CONTAINER_NAME:
        return func(*args, **kwargs)

    payload = json.dumps([args, kwargs], ensure_ascii=False)
    script = (
        f"import sys, json; sys.path.insert(0, {str(CONTAINER_APP_DIR)!r}); "
        f"from {func.__module__} import {func.__name__}; "
        "args, kwargs = json.load(sys.stdin); "
        f"print(json.dumps({func.__name__}(*args, **kwargs), ensure_ascii=False))"
    )
    env = {
        "NOTES_DESK_DATA_DIR": str(CONTAINER_DATA_DIR),
        "NOTES_DESK_APP_DIR": str(CONTAINER_APP_DIR),
    }
    for key in ("NOTES_DESK_STATE_DIR", "NOTES_DESK_INBOX_DIR", "NOTES_DESK_STUDY_DIR", "NOTES_DESK_AUDIO_DIR", "NOTES_DESK_ENV_PATH"):
        value = os.environ.get(key)
        if value:
            env[key] = str(_container_path(Path(value)))
    if func is connection_settings.service_settings:
        for key in ("NOTES_DESK_SETTINGS_ADMIN_LOGIN", "NOTES_DESK_HERMES_TUTOR_LOGIN"):
            if key in os.environ:
                env[key] = os.environ[key]
    env_args = [arg for name, value in env.items() for arg in ("-e", f"{name}={value}")]
    proc = subprocess.run(
        ["docker", "exec", "-i", "-u", "hermes", *env_args, CONTAINER_NAME, "python3", "-c", script],
        input=payload, text=True, capture_output=True, timeout=600,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"docker exec rc={proc.returncode}")
    out = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "{}"
    return json.loads(out)


def _container_path(path: Path) -> Path:
    return CONTAINER_DATA_DIR / path.resolve().relative_to(DATA_DIR) if CONTAINER_NAME else path


def _audio_path(metadata: dict[str, Any]) -> Path | None:
    raw = metadata.get("audio_path")
    if not raw:
        return None
    path = Path(raw)
    if CONTAINER_NAME and path.is_relative_to(CONTAINER_DATA_DIR):
        path = DATA_DIR / path.relative_to(CONTAINER_DATA_DIR)
    return path if ne.is_allowed_audio_path(path) else None


def _add_audio_availability(metadata: dict[str, Any], result: dict[str, Any]) -> None:
    path = _audio_path(metadata)
    result["has_audio"] = path is not None and path.is_file()


def start_job(label: str, fn) -> str:
    jid = hashlib.sha1(f"{label}:{time.time()}".encode()).hexdigest()[:12]
    with JOBS_LOCK:
        JOBS[jid] = {"id": jid, "label": label, "status": "running", "created_at": time.time(), "result": None, "error": None}
    def _worker():
        try:
            res = fn()
            with JOBS_LOCK:
                JOBS[jid]["status"] = "done"
                JOBS[jid]["result"] = res
        except Exception as e:
            with JOBS_LOCK:
                JOBS[jid]["status"] = "error"
                JOBS[jid]["error"] = str(e)
    threading.Thread(target=_worker, daemon=True).start()
    return jid


class NotesHandler(BaseHTTPRequestHandler):
    server_version = "notes-desk/2.5"

    def log_message(self, fmt, *args):
        who = self.headers.get("Tailscale-User-Login", "-")
        sys.stderr.write(f"[{who}] {fmt % args}\n")

    def who(self) -> str:
        return self.headers.get("Tailscale-User-Login", "").strip()

    def guard(self) -> bool:
        who = self.who()
        if who:
            if ALLOWED_LOGINS_FILE.is_file():
                allowed = {
                    ln.strip() for ln in ALLOWED_LOGINS_FILE.read_text(encoding="utf-8").splitlines()
                    if ln.strip() and not ln.startswith("#")
                }
                if allowed and who not in allowed:
                    self.send_json(403, {"ok": False, "error": f"Unauthorized login: {who}"})
                    return False
            return True
        if ALLOW_LOCALHOST and self.client_address[0] in ("127.0.0.1", "::1"):
            return True
        self.send_json(403, {"ok": False, "error": "Tailscale Serve auth required (Tailscale-User-Login missing)"})
        return False

    def guard_write(self) -> bool:
        if not self.guard():
            return False
        if self._same_origin_write():
            return True
        self.send_json(403, {"ok": False, "error": "같은 Notes Desk 주소에서 요청해 주세요."})
        return False

    def _same_origin_write(self) -> bool:
        fields = [self.headers.get_all(name, []) for name in ("Sec-Fetch-Site", "Origin", "Referer", "Host")]
        if any(len(values) > 1 for values in fields):
            return False
        fetch_site, origin, referrer, host = (values[0] if values else None for values in fields)
        if fetch_site is not None and fetch_site.casefold() != "same-origin":
            return False
        if origin is None and referrer is None:
            if fetch_site is not None:
                return True
            # Origin-free clients can still use the API. Browser form media types require provenance.
            return not self.headers.get("Content-Type") or self.headers.get_content_type() not in BROWSER_FORM_TYPES
        source = _http_origin(origin if origin is not None else referrer, from_referrer=origin is None)
        if source is None:
            return False
        if PUBLIC_ORIGIN is not None:
            return source == PUBLIC_ORIGIN

        # Tailscale TCP Serve and other host-preserving proxies send the public Host. Fetch Metadata
        # confirms the browser's scheme when HTTPS terminates upstream. Without it, expect local
        # HTTP or the Tailscale HTTPS service. Rewriting proxies can configure a public origin.
        request_host = _http_origin(f"http://{host}") if host else None
        if request_host is None:
            return False
        scheme = source[0] if fetch_site is not None else ("https" if request_host[1].endswith(".ts.net") else "http")
        return source == _http_origin(f"{scheme}://{host}")

    def norm_path(self) -> tuple[str, dict[str, list[str]]]:
        raw_path, _, qs = self.path.partition("?")
        if BASE_PATH:
            if raw_path == BASE_PATH or raw_path == BASE_PATH + "/":
                raw_path = "/"
            elif raw_path.startswith(BASE_PATH + "/"):
                raw_path = raw_path[len(BASE_PATH):]
        return raw_path, parse_qs(qs, keep_blank_values=True)

    def read_json_body(self, limit: int = 40 * 1024 * 1024) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > limit:
            raise ValueError("Payload too large")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def send_json(self, code: int, obj: Any) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def send_settings_result(self, label: str, operation) -> None:
        try:
            result = operation()
        except Exception as error:
            self.log_message("Settings %s unavailable (%s)", label, type(error).__name__)
            busy = isinstance(error, sqlite3.OperationalError) and "locked" in str(error).lower()
            return self.send_json(
                503 if busy else 500,
                {"ok": False, "error": f"{label} 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요."},
            )
        return self.send_json(200, {"ok": True, **result})

    def connection_settings(self, *, write: bool = False, probe: bool = False, discover: bool = False) -> None:
        login = self.who()
        local_admin = not login and ALLOW_LOCALHOST and self.client_address[0] in ("127.0.0.1", "::1")
        payload = None
        if write or probe or discover:
            if self.headers.get_content_type() != "application/json":
                return self.send_json(415, {"ok": False, "error": "JSON 요청 형식을 확인하세요."})
            try:
                payload = self.read_json_body(limit=128 * 1024)
            except (UnicodeError, ValueError):
                return self.send_json(400, {"ok": False, "error": "연결 설정 요청 형식을 확인해 주세요."})
        try:
            status, result = _call_engine(connection_settings.service_settings, login, local_admin,
                                          payload=payload, write=write, probe=probe, discover=discover)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            self.log_message("Connection settings unavailable (%s)", type(error).__name__)
            status, result = 503, {"ok": False, "error": "연결 설정을 열지 못했습니다. 잠시 후 다시 시도해 주세요."}
        try:
            return self.send_json(status, result)
        except (BrokenPipeError, ConnectionResetError):
            if not (probe or discover):
                raise

    def tutor_result(self, operation, *, status: int = 200) -> None:
        try:
            result = operation()
        except TutorSessionError as error:
            return self.send_json(error.status, {"ok": False, "error": str(error)})
        except (OSError, sqlite3.Error) as error:
            self.log_message("Tutor storage unavailable (%s)", type(error).__name__)
            return self.send_json(503, {"ok": False, "error": "대화를 저장소에서 열지 못했습니다. 잠시 후 다시 시도해 주세요."})
        return self.send_json(status, {"ok": True, **result})

    def note_edit_proposal(self, item_id: str, *, apply: bool) -> None:
        if not SAFE_ID_RE.fullmatch(item_id):
            return self.send_json(400, {"ok": False, "error": "수정할 노트를 확인해 주세요."})
        if self.headers.get_content_type() != "application/json":
            return self.send_json(415, {"ok": False, "error": "JSON 요청 형식을 확인하세요."})
        try:
            data = self.read_json_body(limit=512 * 1024)
            if not isinstance(data, dict):
                raise ValueError()
        except (UnicodeError, ValueError):
            return self.send_json(400, {"ok": False, "error": "노트 수정 요청 형식을 확인해 주세요."})
        try:
            if apply:
                result = _call_engine(ne.apply_note_edit, item_id, data.get("view_key"),
                                      data.get("base_hash"), data.get("edits"))
            else:
                attempt = os.urandom(16).hex()
                hermes = self.tutor_hermes_context(owner=self.tutor_owner(), session_id=f"edit-{attempt}", request_id=attempt)
                if hermes is not None:
                    hermes.pop("account_scope", None)
                result = _call_engine(ne.propose_note_edit, item_id, data.get("view_key"), data.get("instruction"),
                                      selection=data.get("selection", ""), selection_occurrence=data.get("selection_occurrence"),
                                      expected_text=data.get("expected_text"), hermes=hermes)
        except TutorSessionError as error:
            return self.send_json(error.status, {"ok": False, "error": str(error)})
        except (RuntimeError, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as error:
            self.log_message("Note edit unavailable (%s)", type(error).__name__)
            return self.send_json(503, {"ok": False, "error": "노트 수정 요청을 완료하지 못했습니다. 다시 시도해 주세요."})
        return self.send_json(200 if result.get("ok") else result.pop("status", 409), result)

    def tutor_owner(self) -> str:
        login = self.who().strip().casefold()
        return hashlib.sha256((f"tailscale:{login}" if login else "localhost").encode("utf-8")).hexdigest()

    def tutor_backend(self, owner: str, config: dict) -> str:
        default = config.get("NOTES_DESK_TUTOR_BACKEND", "model").strip().lower()
        if default == "hermes" and not self.hermes_login_matches(config):
            default = "model"
        return TutorSessions(ne.STATE_DIR / "private-tutor" / "sessions.db").backend(owner, default)

    def hermes_login_matches(self, config: dict) -> bool:
        login = config.get("NOTES_DESK_HERMES_TUTOR_LOGIN", "").strip()
        return bool(login and login.casefold() == self.who().strip().casefold())

    def tutor_preferences(self, body: dict | None = None) -> dict:
        owner = self.tutor_owner()
        config = ne.runtime_config()
        profile = {"available": False, "name": "Hermes"}
        if self.hermes_login_matches(config):
            try:
                profile = _call_engine(ne.hermes_tutor_profile, check_connection=isinstance(body, dict) and body.get("backend") == "hermes")
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
                self.log_message("Tutor profile unavailable (%s)", type(error).__name__)
        if body is not None:
            backend = body.get("backend") if isinstance(body, dict) else None
            if backend not in ("hermes", "model"):
                raise TutorSessionError(400, "튜터 연결 방식을 선택하세요.")
            if backend == "hermes" and not self.hermes_login_matches(config):
                raise TutorSessionError(403, "이 계정에 연결된 Hermes가 없습니다.")
            if backend == "hermes" and not profile["available"]:
                raise TutorSessionError(503, "Hermes에 연결하지 못했습니다. 게이트웨이 주소와 API 키를 확인하세요.")
            TutorSessions(ne.STATE_DIR / "private-tutor" / "sessions.db").set_backend(owner, backend)
        else:
            backend = self.tutor_backend(owner, config)
        return {"backend": backend, "hermes_available": profile["available"],
                "hermes_name": profile["name"],
                "display_name": profile["name"] if backend == "hermes" and profile["available"] else "AI 튜터"}

    def tutor_hermes_context(self, *, owner: str, session_id: str, request_id: str) -> dict[str, str] | None:
        config = ne.runtime_config()
        backend = self.tutor_backend(owner, config)
        if backend == "model":
            return None
        if backend != "hermes":
            raise TutorSessionError(503, "AI 튜터 연결 설정을 확인해 주세요.")

        bound_login = os.getenv("NOTES_DESK_HERMES_TUTOR_LOGIN", config.get("NOTES_DESK_HERMES_TUTOR_LOGIN", "")).strip()
        if not bound_login:
            raise TutorSessionError(503, "Hermes 튜터에 연결할 로그인 계정을 설정해 주세요.")
        if not self.hermes_login_matches(config):
            raise TutorSessionError(403, "이 계정에는 Hermes 튜터 연결 권한이 없습니다.")
        return {"session_id": f"notes-desk-{owner[:24]}-{session_id}", "request_id": request_id, "account_scope": owner}

    def tutor_get(self, session_id: str | None) -> dict:
        store = TutorSessions(ne.STATE_DIR / "private-tutor" / "sessions.db")
        owner = self.tutor_owner()
        if session_id:
            result = store.get(owner, session_id)
            session = result["session"]
            session["note_available"] = not session["item_id"] or ne.item_available(session["item_id"])
            return result
        sessions = store.list(owner)
        if any(session["item_id"] for session in sessions):
            with closing(ne.get_db()) as db:
                available = {row["id"] for row in db.execute("SELECT id FROM items")}
        else:
            available = set()
        for session in sessions:
            session["note_available"] = not session["item_id"] or session["item_id"] in available
        return {"sessions": sessions}

    def tutor_create(self, body: dict) -> dict:
        scope, item_id, view_key = body.get("scope"), body.get("item_id"), body.get("view_key")
        quote, client_id = body.get("quote", ""), body.get("client_session_id")
        if scope not in ("note", "all") or not isinstance(quote, str) or len(quote) > 12_000:
            raise TutorSessionError(400, "질문할 범위나 선택한 문장을 확인하세요.")
        if client_id is not None and (not isinstance(client_id, str) or not TUTOR_REQUEST_ID.fullmatch(client_id)):
            raise TutorSessionError(400, "대화 요청 값을 확인하세요.")
        note_title = ""
        if scope == "note":
            if not isinstance(item_id, str) or not SAFE_ID_RE.fullmatch(item_id):
                raise TutorSessionError(400, "질문할 노트를 선택해 주세요.")
            if view_key not in (None, "") and (not isinstance(view_key, str) or not ne._valid_view_key(view_key)
                                                or ne._legacy_summary_view(view_key)):
                raise TutorSessionError(400, "질문할 노트 보기를 확인하세요.")
            if not ne.item_available(item_id):
                raise TutorSessionError(404, "대화에 연결할 노트를 찾을 수 없습니다.")
            note_title = str(ne.load_meta(item_id).get("title") or item_id)
        else:
            item_id, view_key = None, None
        store = TutorSessions(ne.STATE_DIR / "private-tutor" / "sessions.db")
        result = store.create(self.tutor_owner(), scope, item_id, note_title, view_key or None, quote.strip(), client_id)
        result["session"]["note_available"] = True
        return result

    def tutor_message(self, session_id: str, body: dict) -> dict:
        question, request_id = body.get("question"), body.get("request_id")
        mode, quote = body.get("mode", "free"), body.get("quote")
        if (not isinstance(question, str) or not question.strip() or len(question) > 6_000
                or not isinstance(request_id, str) or not TUTOR_REQUEST_ID.fullmatch(request_id)
                or mode not in ("free", "analogy", "work", "evidence", "quiz")
                or (quote is not None and (not isinstance(quote, str) or len(quote) > 12_000))):
            raise TutorSessionError(400, "질문과 대화 요청 값을 확인하세요.")
        owner = self.tutor_owner()
        hermes = self.tutor_hermes_context(owner=owner, session_id=session_id, request_id=request_id)
        store = TutorSessions(ne.STATE_DIR / "private-tutor" / "sessions.db")
        pending, lease = store.reserve(owner, session_id, request_id, question.strip(), mode, quote.strip() if quote is not None else None)
        session = pending["session"]
        if lease is None:
            session["note_available"] = not session["item_id"] or ne.item_available(session["item_id"])
            return pending
        history = pending["messages"]
        selected = pending["quote"]
        backend = {"hermes": hermes} if hermes is not None else {}
        try:
            if session["scope"] == "note":
                if not ne.item_available(session["item_id"]):
                    raise TutorSessionError(404, "이 대화에 연결된 노트를 찾을 수 없습니다.")
                answer = _call_engine(ne.ask_tutor, session["item_id"], question.strip(), quote=selected,
                                      mode=mode, history=history, view_key=session["view_key"], cite=True, **backend)
            else:
                answer = _call_engine(ne.rag_ask, question.strip(), history=history, quote=selected, **backend)
            content = answer.get("answer") if isinstance(answer, dict) and answer.get("ok") else None
            if not isinstance(content, str) or not content.strip():
                raise ValueError("Empty tutor answer")
            citations = answer.get("citations")
            result = store.complete(owner, session_id, request_id, lease, content.strip(),
                                    citations if isinstance(citations, list) else [])
        except Exception as error:
            store.fail(owner, session_id, request_id, lease)
            if isinstance(error, TutorSessionError):
                raise
            self.log_message("Tutor answer unavailable (%s)", type(error).__name__)
            if hermes is not None:
                raise TutorSessionError(503, "Hermes에서 답변을 받지 못했습니다. 같은 질문을 다시 보내 주세요.") from error
            raise TutorSessionError(503, "답변을 받지 못했습니다. 같은 질문을 다시 보내 주세요.") from error
        result["session"]["note_available"] = not session["item_id"] or ne.item_available(session["item_id"])
        return result

    def send_bytes(self, code: int, data: bytes, ctype: str, *, cache: str = "no-store", csp: str = "") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        if csp:
            self.send_header("Content-Security-Policy", csp)
            self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def send_file_range(self, file_path: Path, ctype: str) -> None:
        size = file_path.stat().st_size
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            spec = rng[6:].split(",")[0].strip()
            s_str, _, e_str = spec.partition("-")
            start = int(s_str) if s_str else 0
            end = int(e_str) if e_str else size - 1
            end = min(end, size - 1)
            if start < 0 or start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            chunk_len = end - start + 1
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(chunk_len))
            self.end_headers()
            with file_path.open("rb") as fh:
                fh.seek(start)
                remaining = chunk_len
                while remaining > 0:
                    buf = fh.read(min(65536, remaining))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    remaining -= len(buf)
            return

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with file_path.open("rb") as fh:
            while True:
                buf = fh.read(65536)
                if not buf:
                    break
                self.wfile.write(buf)

    def do_GET(self) -> None:
        if not self.guard():
            return
        path, q = self.norm_path()

        if path == "/" or path == "/index.html":
            html_p = HERE / "index.html"
            raw = html_p.read_text(encoding="utf-8")
            prefix = BASE_PATH or ""
            raw = raw.replace("__NOTES_BASE_PATH__", prefix)
            return self.send_bytes(200, raw.encode("utf-8"), "text/html; charset=utf-8")

        if path in ("/assets/mermaid-10.9.8.min.js", "/assets/render-mermaid.js"):
            asset = HERE / path.lstrip("/")
            if asset.is_file():
                cache = "private, max-age=31536000, immutable" if asset.name.endswith(".min.js") else "no-cache"
                return self.send_bytes(200, asset.read_bytes(), "application/javascript; charset=utf-8", cache=cache)
            return self.send_json(404, {"ok": False, "error": "Mermaid asset missing"})

        if path == "/api/health":
            return self.send_json(200, {
                "ok": True,
                "user": self.who() or "localhost",
                "in_container": IN_CONTAINER,
                "engine_mode": "docker" if CONTAINER_NAME else "local",
                "base_path": BASE_PATH or "/",
            })

        if path == "/api/settings/tutor":
            return self.tutor_result(self.tutor_preferences)

        if path == "/api/settings/connections":
            return self.connection_settings()

        tutor_route = TUTOR_SESSION_ROUTE.fullmatch(path)
        if tutor_route and not tutor_route[2]:
            return self.tutor_result(lambda: self.tutor_get(tutor_route[1]))

        if path == "/api/items":
            query = (q.get("q") or [""])[0]
            kind = (q.get("kind") or [""])[0]
            cat = (q.get("category") or [""])[0]
            source_category = (q.get("source_category") or [""])[0]
            items = ne.search_items(query=query, kind=kind, category=cat, limit=-1, source_category=source_category)
            for item in items:
                _add_audio_availability(item, item)
            return self.send_json(200, {"ok": True, "items": items})

        if path == "/api/poster-templates":
            return self.send_json(200, {"ok": True, "templates": poster_design.template_options()})

        if path == "/api/templates":
            return self.send_settings_result("템플릿 불러오기", lambda: {"templates": ne.load_templates()})

        if path == "/api/glossary":
            return self.send_settings_result("사전 불러오기", lambda: {"glossary": ne.load_glossary()})

        if path == "/api/rag/status":
            return self.send_settings_result("검색 상태 확인", ne.rag_status)

        if path == "/api/settings/preferences":
            return self.send_settings_result("작업공간 설정 불러오기", ne.get_workspace_preferences)

        if path == "/api/actions":
            return self.send_json(200, {"ok": True, "actions": ne.list_actions()})

        if path.startswith("/api/jobs/"):
            jid = path[len("/api/jobs/"):]
            with JOBS_LOCK:
                job = JOBS.get(jid)
            if not job:
                return self.send_json(404, {"ok": False, "error": "Job not found"})
            return self.send_json(200, {"ok": True, "job": job})

        if path.startswith("/api/audio/"):
            item_id = unquote(path[len("/api/audio/"):])
            if not SAFE_ID_RE.match(item_id):
                return self.send_json(400, {"ok": False, "error": "Invalid id"})
            meta_path = ne.ITEMS_DIR / item_id / "meta.json"
            ap = _audio_path(ne.load_meta(item_id)) if meta_path.is_file() and ne.item_available(item_id) else None
            if ap is None or not ap.is_file():
                return self.send_json(404, {"ok": False, "error": "Audio file not found"})
            ctype = mimetypes.guess_type(ap.name)[0] or "audio/mpeg"
            return self.send_file_range(ap, ctype)

        for prefix, sub, default_ctype in (
            ("/api/pages/", "pages", "image/png"),
            ("/api/diagrams/", "diagrams", ""),
            ("/api/images/", "images", "image/png"),
            ("/api/exports/", "exports", "application/pdf"),
        ):
            if path.startswith(prefix):
                rest = path[len(prefix):].split("/", 1)
                if len(rest) != 2:
                    return self.send_json(400, {"ok": False, "error": "Bad asset path"})
                item_id, fname = unquote(rest[0]), unquote(rest[1])
                if not SAFE_ID_RE.match(item_id) or not SAFE_NAME_RE.match(fname):
                    return self.send_json(400, {"ok": False, "error": "Invalid asset path"})
                folder = ne.ITEMS_DIR / item_id / sub
                expected_dir = folder.resolve()
                target = (expected_dir / fname).resolve()
                if folder.is_symlink() or target.parent != expected_dir or not target.is_file() or not ne.item_available(item_id):
                    return self.send_json(404, {"ok": False, "error": "Asset not found"})
                content = target.read_bytes()
                content_type = default_ctype
                csp = ""
                if sub == "diagrams":
                    content_type = DIAGRAM_MEDIA_TYPES.get(target.suffix.lower())
                    if not content_type:
                        return self.send_json(404, {"ok": False, "error": "Unsupported diagram file"})
                    csp = DIAGRAM_CSP
                if sub == "images":
                    from pdf_export import raster_media_type
                    content_type = raster_media_type(content)
                    if not content_type:
                        return self.send_json(404, {"ok": False, "error": "Image asset is unreadable"})
                return self.send_bytes(200, content, content_type, csp=csp)

        if path.startswith("/api/items/"):
            item_id = unquote(path[len("/api/items/"):])
            if not SAFE_ID_RE.match(item_id):
                return self.send_json(400, {"ok": False, "error": "Invalid id"})
            if not ne.item_available(item_id) or not (ne.ITEMS_DIR / item_id / "meta.json").is_file():
                return self.send_json(404, {"ok": False, "error": "Item not found"})
            detail = ne.get_item_detail(item_id)
            _add_audio_availability(detail["meta"], detail)
            return self.send_json(200, {"ok": True, **detail})

        return self.send_json(404, {"ok": False, "error": "Not found"})

    def do_PUT(self) -> None:
        if not self.guard_write():
            return
        path, _ = self.norm_path()
        if path == "/api/settings/connections":
            return self.connection_settings(write=True)
        try:
            body = self.read_json_body()
        except Exception as e:
            return self.send_json(400, {"ok": False, "error": str(e)})

        if path == "/api/glossary":
            if not isinstance(body, dict):
                return self.send_json(400, {"ok": False, "error": "사전 입력 형식을 확인하세요."})
            terms = body.get("terms")
            corrections = body.get("corrections")
            if (terms is not None and not isinstance(terms, list)) or (corrections is not None and not isinstance(corrections, dict)):
                return self.send_json(400, {"ok": False, "error": "사전 입력 형식을 확인하세요."})
            try:
                saved = ne.save_local_glossary(terms, corrections)
            except (ValueError, OSError, yaml.YAMLError):
                return self.send_json(500, {"ok": False, "error": "개인 사전 파일의 형식과 쓰기 권한을 확인하세요."})
            return self.send_json(200, {"ok": True, "glossary": ne.load_glossary(), "saved": saved})

        if path.startswith("/api/glossary/sections/"):
            section = path.rsplit("/", 1)[-1]
            if not isinstance(body, dict):
                return self.send_json(400, {"ok": False, "error": "사전 입력 형식을 확인하세요."})
            try:
                result = ne.edit_glossary_entry(
                    section, str(body.get("key") or ""), body.get("values", {}), str(body.get("action") or "save"),
                )
            except ValueError as e:
                return self.send_json(400, {"ok": False, "error": str(e)})
            except (OSError, yaml.YAMLError):
                return self.send_json(500, {"ok": False, "error": "개인 사전 파일의 형식과 쓰기 권한을 확인하세요."})
            return self.send_json(200, {"ok": True, **result})

        m_view = re.match(r"^/api/items/([^/]+)/view$", path)
        if m_view:
            item_id = unquote(m_view.group(1))
            if not SAFE_ID_RE.match(item_id):
                return self.send_json(400, {"ok": False, "error": "Invalid id"})
            if not ne.item_available(item_id) or not (ne.ITEMS_DIR / item_id / "meta.json").is_file():
                return self.send_json(404, {"ok": False, "error": "Item not found"})
            res = _call_engine(ne.save_view_edit, item_id, str(body.get("view_key") or ""), str(body.get("content") or ""))
            return self.send_json(200 if res.get("ok") else 409, res)

        return self.send_json(404, {"ok": False, "error": "Not found"})

    def do_DELETE(self) -> None:
        if not self.guard_write():
            return
        path, _ = self.norm_path()
        visual = re.fullmatch(r"/api/items/([^/]+)/(diagrams|images)", path)
        if visual:
            item_id, folder = unquote(visual[1]), visual[2]
            label = "포스터" if folder == "images" else "도해"
            if not SAFE_ID_RE.fullmatch(item_id):
                return self.send_json(400, {"ok": False, "error": "잘못된 노트입니다."})
            try:
                target = self.read_json_body(limit=512 * 1024)
                removed = ne.delete_visual(item_id, target, folder)
            except ValueError as error:
                return self.send_json(400, {"ok": False, "error": str(error)})
            except (OSError, sqlite3.Error):
                return self.send_json(503, {"ok": False, "error": f"{label}를 삭제하지 못했습니다. 다시 시도해 주세요."})
            if not removed:
                return self.send_json(404, {"ok": False, "error": f"삭제할 {label}를 찾을 수 없습니다."})
            return self.send_json(200, {"ok": True})
        view = re.fullmatch(r"/api/items/([^/]+)/views/([^/]+)", path)
        if view:
            item_id, view_key = map(unquote, view.groups())
            if not SAFE_ID_RE.fullmatch(item_id):
                return self.send_json(400, {"ok": False, "error": "잘못된 노트입니다."})
            try:
                removed = ne.delete_view(item_id, view_key)
            except ValueError as e:
                return self.send_json(400, {"ok": False, "error": str(e)})
            except (OSError, sqlite3.Error):
                return self.send_json(503, {"ok": False, "error": "보기를 삭제하지 못했습니다. 다시 시도해 주세요."})
            if not removed:
                return self.send_json(404, {"ok": False, "error": "삭제할 보기를 찾을 수 없습니다."})
            return self.send_json(200, {"ok": True, "item_id": item_id, "view_key": view_key})
        if path.startswith("/api/templates/"):
            key = unquote(path[len("/api/templates/"):])
            ok = ne.delete_custom_template(key)
            return self.send_json(200 if ok else 404, {"ok": ok})
        return self.send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        if not self.guard_write():
            return
        path, _ = self.norm_path()
        if path == "/api/settings/connections/test":
            return self.connection_settings(probe=True)
        if path == "/api/settings/connections/models":
            return self.connection_settings(discover=True)
        edit_proposal = re.fullmatch(r"/api/items/([^/]+)/edit-proposals(/apply)?", path)
        if edit_proposal:
            return self.note_edit_proposal(unquote(edit_proposal[1]), apply=bool(edit_proposal[2]))
        tutor_route = TUTOR_SESSION_ROUTE.fullmatch(path)
        if tutor_route and self.headers.get_content_type() != "application/json":
            return self.send_json(415, {"ok": False, "error": "JSON 요청 형식을 확인하세요."})
        try:
            body = self.read_json_body()
        except Exception as e:
            return self.send_json(400, {"ok": False, "error": str(e)})

        if tutor_route and (not tutor_route[1] or tutor_route[2]):
            if not isinstance(body, dict):
                return self.send_json(400, {"ok": False, "error": "대화 요청을 확인하세요."})
            if tutor_route[2]:
                return self.tutor_result(lambda: self.tutor_message(tutor_route[1], body))
            return self.tutor_result(lambda: self.tutor_create(body), status=201)

        if path == "/api/settings/tutor":
            if self.headers.get_content_type() != "application/json" or not isinstance(body, dict):
                return self.send_json(400, {"ok": False, "error": "튜터 설정 값을 확인하세요."})
            return self.tutor_result(lambda: self.tutor_preferences(body))

        if path == "/api/settings/preferences":
            value = body.get("recommend_recording_template") if isinstance(body, dict) else None
            if not isinstance(value, bool):
                return self.send_json(400, {"ok": False, "error": "추천 템플릿 설정 값을 확인하세요."})
            return self.send_settings_result("작업공간 설정 저장", lambda: ne.set_workspace_preferences(value))

        if path == "/api/sync-index":
            if isinstance(body, dict) and body.get("async") is True:
                jid = start_job("sync_index", lambda: _call_engine(ne.sync_index))
                return self.send_json(202, {"ok": True, "job_id": jid})
            return self.send_settings_result("Obsidian 동기화", lambda: _call_engine(ne.sync_index))

        if path == "/api/glossary/learn":
            payload = {"limit": int(body.get("limit") or 25), "force": bool(body.get("force"))}
            jid = start_job("learn_glossary", lambda: _call_engine(ne.learn_glossary_from_corpus, **payload))
            return self.send_json(202, {"ok": True, "job_id": jid})

        if path == "/api/rag/reindex":
            payload = {"limit": int(body.get("limit") or 0), "force": bool(body.get("force"))}
            jid = start_job("rag_reindex", lambda: _call_engine(ne.build_rag_index, **payload))
            return self.send_json(202, {"ok": True, "job_id": jid})

        if path == "/api/rag/search":
            payload = {
                "query": str(body.get("query") or ""),
                "top_k": int(body.get("top_k") or 8),
                "kind": str(body.get("kind") or ""),
                "category": str(body.get("category") or ""),
                "item_ids": body.get("item_ids") or None,
            }
            hits = _call_engine(ne.rag_search, **payload)
            return self.send_json(200, {"ok": True, "hits": hits})

        if path == "/api/rag/ask":
            payload = {
                "question": str(body.get("question") or ""),
                "top_k": int(body.get("top_k") or 8),
                "kind": str(body.get("kind") or ""),
                "category": str(body.get("category") or ""),
                "item_ids": body.get("item_ids") or None,
            }
            res = _call_engine(ne.rag_ask, **payload)
            return self.send_json(200, res)

        if path == "/api/templates":
            res = ne.save_custom_template(
                key=str(body.get("key") or ""),
                name=str(body.get("name") or ""),
                description=str(body.get("description") or ""),
                prompt=str(body.get("prompt") or ""),
                icon=str(body.get("icon") or "✨"),
                target=str(body.get("target") or "both"),
            )
            return self.send_json(200, {"ok": True, "template": res})

        if path in ("/api/actions/toggle", "/api/actions/save"):
            item_id = str(body.get("item_id") or "")
            view_key = str(body.get("view_key") or "")
            save = path.endswith("/save")
            value = body.get("saved" if save else "done")
            if not SAFE_ID_RE.fullmatch(item_id) or not SAFE_NAME_RE.fullmatch(view_key) or not isinstance(value, bool):
                return self.send_json(400, {"ok": False, "error": "할 일 요청을 확인하세요."})
            try:
                ok = _call_engine(ne.save_action if save else ne.toggle_action, item_id, view_key, str(body.get("text") or ""), value)
            except (OSError, RuntimeError, sqlite3.Error):
                return self.send_json(503, {"ok": False, "error": "변경 사항을 저장하지 못했습니다."})
            if not ok:
                return self.send_json(404, {"ok": False, "error": "노트에서 이 할 일을 찾을 수 없습니다."})
            return self.send_json(200, {"ok": True})

        if path == "/api/series/rollup":
            title = str(body.get("title") or "").strip() or "통합 노트"
            ids = body.get("item_ids") or None
            jid = start_job("rollup", lambda: _call_engine(ne.generate_series_rollup, title, ids))
            return self.send_json(202, {"ok": True, "job_id": jid})

        if path == "/api/ingest/url":
            url = str(body.get("url") or "").strip()
            if not url:
                return self.send_json(400, {"ok": False, "error": "URL required"})
            payload = {
                "url": url,
                "title": str(body.get("title") or ""),
                "series": str(body.get("series") or ""),
                "difficulty": str(body.get("difficulty") or "standard"),
            }
            if body.get("generate_notes") is False:
                payload["templates"] = ()
            jid = start_job("ingest_url", lambda: _call_engine(doc_ingest.ingest_url, **payload))
            return self.send_json(202, {"ok": True, "job_id": jid})

        if path == "/api/ingest/upload":
            fname = os.path.basename(str(body.get("filename") or "upload.pdf"))
            b64 = str(body.get("content_b64") or "")
            if not b64:
                return self.send_json(400, {"ok": False, "error": "content_b64 required"})
            try:
                raw_bytes = base64.b64decode(b64, validate=True)
            except (ValueError, binascii.Error):
                return self.send_json(400, {"ok": False, "error": "Invalid upload encoding"})
            up_dir = ne.STATE_DIR / "uploads"
            up_dir.mkdir(parents=True, exist_ok=True)
            safe_fn = re.sub(r"[^a-zA-Z0-9._가-힣-]", "_", fname)
            with tempfile.NamedTemporaryFile(dir=up_dir, suffix=f"_{safe_fn}", delete=False) as upload:
                upload.write(raw_bytes)
                saved_path = Path(upload.name)
            payload = {
                "title": str(body.get("title") or Path(fname).stem),
                "series": str(body.get("series") or ""),
                "difficulty": str(body.get("difficulty") or "standard"),
            }
            if body.get("generate_notes") is False:
                payload["templates"] = ()

            def _ingest_upload():
                try:
                    return _call_engine(doc_ingest.ingest_file, str(_container_path(saved_path)), **payload)
                finally:
                    saved_path.unlink(missing_ok=True)

            jid = start_job("ingest_file", _ingest_upload)
            return self.send_json(202, {"ok": True, "job_id": jid})

        m_item = re.match(r"^/api/items/([^/]+)/(meta|generate|refine|chat|pin-qa|diagram|image|export-pdf|delete)$", path)
        if m_item:
            item_id = unquote(m_item.group(1))
            action = m_item.group(2)
            if not SAFE_ID_RE.match(item_id):
                return self.send_json(400, {"ok": False, "error": "Invalid id"})

            if action == "delete":
                try:
                    removed = ne.delete_item(item_id)
                except sqlite3.Error:
                    return self.send_json(503, {"ok": False, "error": "노트를 삭제하지 못했습니다. 다시 시도해 주세요."})
                return self.send_json(200, {"ok": True}) if removed else self.send_json(404, {"ok": False, "error": "노트를 찾을 수 없습니다."})

            if not ne.item_available(item_id):
                return self.send_json(404, {"ok": False, "error": "노트를 찾을 수 없습니다."})
            if action == "meta":
                meta = ne.load_meta(item_id)
                for k in ("title", "category", "series"):
                    if k in body and body[k] is not None:
                        value = str(body[k]).strip()
                        if k == "category" and value != meta.get("category"):
                            meta["category_source"] = "manual"
                        meta[k] = value
                ne.save_meta(item_id, meta)
                ne.index_item(item_id)
                return self.send_json(200, {"ok": True, "meta": meta})

            if action == "pin-qa":
                res = _call_engine(
                    ne.pin_qa,
                    item_id,
                    str(body.get("question") or ""),
                    str(body.get("answer") or ""),
                    str(body.get("quote") or ""),
                )
                return self.send_json(200, res)

            if action == "chat":
                payload = {
                    "item_id": item_id,
                    "question": str(body.get("question") or ""),
                    "quote": str(body.get("quote") or ""),
                    "mode": str(body.get("mode") or "free"),
                    "history": body.get("history") or [],
                }
                res = _call_engine(ne.ask_tutor, **payload)
                return self.send_json(200, res)

            if action == "generate":
                template_key = str(body.get("template_key") or "detailed")
                difficulty = str(body.get("difficulty") or "standard")
                visual = body.get("visual", "auto")
                if visual not in ("auto", "none", "diagram", "image"):
                    return self.send_json(400, {"ok": False, "error": "지원하지 않는 시각 자료 설정입니다."})
                try:
                    view_key = ne.generation_view_key(template_key, difficulty)
                except ValueError as e:
                    return self.send_json(400, {"ok": False, "error": str(e)})
                if ne.google_meet_managed_view(ne.load_meta(item_id), view_key):
                    return self.send_json(409, {"ok": False, "error": "Google Meet가 제공한 요약은 Google 문서에서 동기화됩니다."})
                if not ne.get_template_def(template_key):
                    return self.send_json(400, {"ok": False, "error": "템플릿을 찾을 수 없습니다."})
                payload = {
                    "item_id": item_id,
                    "template_key": template_key,
                    "difficulty": difficulty,
                    "model": body.get("model") or None,
                    "restore_deleted": True,
                    "expected_revision": ne.view_revision(item_id, view_key),
                    "visual": visual,
                }
                jid = start_job("generate", lambda: _call_engine(ne.generate_view, **payload))
                return self.send_json(202, {"ok": True, "job_id": jid})

            if action == "refine":
                if ne.google_meet_managed_view(ne.load_meta(item_id), "refined"):
                    return self.send_json(409, {"ok": False, "error": "Google Meet가 제공한 스크립트를 사용합니다."})
                jid = start_job("refine", lambda: _call_engine(ne.re_refine_item, item_id))
                return self.send_json(202, {"ok": True, "job_id": jid})

            if action in ("diagram", "image"):
                view_key = str(body.get("view_key") or "") or None
                try:
                    anchor = ne.passage_visual_anchor(body.get("anchor"), view_key)
                except ValueError as error:
                    return self.send_json(400, {"ok": False, "error": str(error)})
                payload = {
                    "item_id": item_id,
                    "focus": str(body.get("focus") or ""),
                    "view_key": view_key,
                }
                if anchor:
                    payload["anchor"] = anchor
                if action == "diagram":
                    payload["diagram_type"] = str(body.get("diagram_type") or "auto")
                    generator = ne.generate_diagram
                else:
                    mode = body.get("mode") or "auto"
                    if not isinstance(mode, str) or (mode != "auto" and mode not in poster_design.POSTER_TEMPLATES):
                        return self.send_json(400, {"ok": False, "error": "지원하지 않는 포스터 형식입니다."})
                    payload["mode"] = mode
                    generator = ne.generate_visual_image
                jid = start_job(action, lambda: _call_engine(generator, **payload))
                return self.send_json(202, {"ok": True, "job_id": jid})

            if action == "export-pdf":
                payload = {"item_id": item_id, "view_key": body.get("view_key") or None}
                jid = start_job("export_pdf", lambda: _call_engine(ne.export_editorial_pdf, **payload))
                return self.send_json(202, {"ok": True, "job_id": jid})

        return self.send_json(404, {"ok": False, "error": "Not found"})


def main() -> int:
    try:
        _call_engine(ne.sync_index)
    except Exception as e:
        if CONTAINER_NAME and not ne.DB_PATH.is_file():
            raise SystemExit(f"Could not initialize notes index with the container engine: {e}") from e
        sys.stderr.write(f"initial sync_index warn: {e}\n")
    srv = ThreadingHTTPServer((HOST, PORT), NotesHandler)
    mode = "docker" if CONTAINER_NAME else "local"
    sys.stderr.write(f"notes-desk listening on http://{HOST}:{PORT}{BASE_PATH or '/'} (engine={mode}, data={DATA_DIR})\n")
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
