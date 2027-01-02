#!/usr/bin/env python3
"""notes-desk web server (Tailscale-ready Editorial Light Study & Transcript Desk).

Runs standalone (container or local) OR on the Docker host behind `tailscale serve --set-path /notes`.
When running on the host without local LLM/container Python deps, heavy engine actions delegate cleanly
to the Hermes container via `docker exec`.
"""
from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import json
import mimetypes
import os
import re
import secrets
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
from urllib.parse import parse_qs, quote, unquote, urlsplit

import yaml

HOST = os.environ.get("NOTES_DESK_HOST", "127.0.0.1")
PORT = int(os.environ.get("NOTES_DESK_PORT", "8767"))
BASE_PATH = "/" + os.environ.get("NOTES_DESK_BASE_PATH", "/notes").strip("/")
if BASE_PATH == "/":
    BASE_PATH = ""

HERE = Path(__file__).resolve().parent
IN_CONTAINER = Path("/.dockerenv").exists()
CONTAINER_NAME = os.environ.get("NOTES_DESK_CONTAINER", "").strip()
TRANSCRIPTION_CONTAINER = os.environ.get("NOTES_DESK_TRANSCRIPTION_CONTAINER", "").strip()
TRANSCRIPTION_USER = os.environ.get("NOTES_DESK_TRANSCRIPTION_USER", "").strip()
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

import notes_projects  # noqa: E402
import doc_ingest  # noqa: E402
import live_captions  # noqa: E402
import note_annotations  # noqa: E402
import notion_import  # noqa: E402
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
_TUTOR_PROVIDER_NAME = r"(?:ai\s*튜터|ai\s*tutor|개인\s*hermes|hermes|헤르메스|일반\s*모델)"
_TUTOR_SELF_QUESTION = r"(?:(?:지금(?:은)?|현재|너(?:는)?|넌)\s*){0,3}"
_TUTOR_QUESTION_END = r"(?:인지|인가요|인가|이에요|예요|이야|이니|이냐|니|야|냐|입니까)?"
_TUTOR_NAME = rf"(?:{_TUTOR_PROVIDER_NAME}|[가-힣a-z0-9_.-]{{1,24}})"
_TUTOR_IDENTITY_PAIR = re.compile(
    rf"{_TUTOR_SELF_QUESTION}(?P<first>{_TUTOR_NAME}){_TUTOR_QUESTION_END}\s*"
    rf"(?:아님|아니면|vs\.?)\s*(?P<second>{_TUTOR_NAME}){_TUTOR_QUESTION_END}(?:\s*지금)?",
    re.I,
)
_TUTOR_IDENTITY_ONLY = re.compile(
    rf"{_TUTOR_SELF_QUESTION}(?:누구(?:야|니|인가요|예요)|정체가\s*뭐(?:야|니|예요)|"
    rf"(?:어떤|어느)\s*(?:튜터|모델|제공자)(?:에|로)?\s*(?:연결(?:돼|되어)\s*있(?:어|나요|니)|"
    rf"사용\s*중(?:이야|인가요)|{_TUTOR_QUESTION_END})|{_TUTOR_PROVIDER_NAME}{_TUTOR_QUESTION_END})"
    rf"|(?:who are you|which (?:tutor|backend|provider) are you (?:using|connected to))",
    re.I,
)


def _is_tutor_identity_question(text: str) -> bool:
    if len(text) > 80 or "\n" in text:
        return False
    stripped = text.strip()
    question = stripped.rstrip("?？.!").rstrip()
    if re.fullmatch(_TUTOR_PROVIDER_NAME, question, re.I) and not stripped.endswith(("?", "？")):
        return False
    pair = _TUTOR_IDENTITY_PAIR.fullmatch(question)
    return bool(_TUTOR_IDENTITY_ONLY.fullmatch(question) or pair and re.search(_TUTOR_PROVIDER_NAME, question, re.I))

MCP_SETTINGS_ITEM_ROUTE = re.compile(r"/api/settings/mcp/([a-f0-9]{32})(/tools)?\Z")
MEETING_SETTINGS_ROUTE = re.compile(r"/api/settings/meeting-connectors/(tiro|callabo|readray)(/sync)?\Z")
READRAY_CALLBACK = "/api/settings/meeting-connectors/readray/callback"
READRAY_OAUTH_ISSUER = "https://mcp.readray.ai"

JOBS_LOCK = threading.Lock()
JOBS: dict[str, dict[str, Any]] = {}
AUDIO_UPLOAD_SLOTS = threading.BoundedSemaphore(2)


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


_PREVIEW_LINE = "__NOTES_PREVIEW__:"


def _stream_container_call(command, payload, timeout, on_preview) -> subprocess.CompletedProcess:
    # Drain the child's stdout while it works. Stderr goes to an anonymous file,
    # so provider errors and debug output cannot fill an unread pipe.
    out = ""
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8", errors="replace") as err, subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
        encoding="utf-8", errors="replace",
    ) as proc:
        def receive():
            nonlocal out
            for line in proc.stdout:
                if line.startswith(_PREVIEW_LINE):
                    try:
                        preview = json.loads(line[len(_PREVIEW_LINE):])
                    except ValueError:
                        continue
                    if isinstance(preview, str):
                        on_preview(preview[:ne.DRAFT_PREVIEW_CHARS])
                elif line.strip():
                    out = line

        reader = threading.Thread(target=receive, daemon=True)
        reader.start()
        try:
            try:
                proc.stdin.write(payload)
                proc.stdin.close()
            except BrokenPipeError:
                pass
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        finally:
            reader.join()
        err.seek(0)
        return subprocess.CompletedProcess(command, proc.returncode, out, err.read())


def _call_engine(func, *args, _on_preview=None, **kwargs) -> Any:
    if not CONTAINER_NAME:
        if _on_preview:
            kwargs["_on_preview"] = _on_preview
        return func(*args, **kwargs)

    transcription = bool(TRANSCRIPTION_CONTAINER and (
        func in (doc_ingest.ingest_audio, live_captions.caption_chunk) or func.__module__ == "scripts.plaud_sync"
    ))
    container = TRANSCRIPTION_CONTAINER if transcription else CONTAINER_NAME
    user = TRANSCRIPTION_USER if transcription else "hermes"
    if not user:
        raise RuntimeError("Notes Desk transcription worker user is missing.")

    payload = json.dumps([args, kwargs], ensure_ascii=False)
    script = "\n".join((
        "import sys, json",
        f"sys.path.insert(0, {str(CONTAINER_APP_DIR)!r})",
        "import notes_engine as ne",
        f"from {func.__module__} import {func.__name__}",
        "args, kwargs = json.load(sys.stdin)",
        *((f"kwargs['_on_preview'] = lambda text: print({_PREVIEW_LINE!r} + json.dumps(text, ensure_ascii=False), flush=True)",) if _on_preview else ()),
        "try:",
        f"    print(json.dumps({func.__name__}(*args, **kwargs), ensure_ascii=False))",
        "except ValueError as e:",
        "    print('__NOTES_VALUE_ERROR__:' + str(e), file=sys.stderr)",
        "    sys.exit(2)",
        "except (ne.VisualImageError, ne.ModelBalanceError) as e:",
        "    print('__NOTES_RUNTIME_ERROR__:' + str(e), file=sys.stderr)",
        "    sys.exit(2)",
    ))
    env = {
        "NOTES_DESK_DATA_DIR": str(CONTAINER_DATA_DIR),
        "NOTES_DESK_APP_DIR": str(CONTAINER_APP_DIR),
    }
    for key in ("NOTES_DESK_STATE_DIR", "NOTES_DESK_INBOX_DIR", "NOTES_DESK_STUDY_DIR", "NOTES_DESK_AUDIO_DIR",
                "NOTES_DESK_ENV_PATH", "NOTES_DESK_CONFIG_DIR", "NOTES_DESK_PLAUD_TOKEN_FILE", "NOTES_DESK_PLAUD_STATE_DIR",
                "NOTES_DESK_VAULT_ROOT"):
        value = os.environ.get(key)
        if value:
            env[key] = str(_container_path(Path(value)))
    if func in (connection_settings.service_settings, ne.service_tutor_persona, ne.service_vault_imports) or func.__module__ in {
        "mcp_connections", "meeting_sync", "readray_sync", "scripts.plaud_sync", "notion_import",
    }:
        for key in ("NOTES_DESK_SETTINGS_ADMIN_LOGIN", "NOTES_DESK_HERMES_TUTOR_LOGIN"):
            if key in os.environ:
                env[key] = os.environ[key]
    # Forward the opt-in for caption retrieval, not credentials or the host environment.
    if func is doc_ingest.ingest_url and "NOTES_DESK_YOUTUBE_APIFY" in os.environ:
        env["NOTES_DESK_YOUTUBE_APIFY"] = "1" if os.environ["NOTES_DESK_YOUTUBE_APIFY"] == "1" else "0"
    env_args = [arg for name, value in env.items() for arg in ("-e", f"{name}={value}")]
    command = ["docker", "exec", "-i", "-u", user, *env_args, container, "python3", "-c", script]
    pdf_upload = func is doc_ingest.ingest_file and bool(args) and Path(args[0]).suffix.lower() == ".pdf"
    long_job = pdf_upload or func in (doc_ingest.ingest_audio, doc_ingest.ingest_video) or func.__name__ == "run_notes_desk_sync"
    timeout = 7200 if long_job else 600
    proc = (_stream_container_call(command, payload, timeout, _on_preview) if _on_preview else
            subprocess.run(command, input=payload, text=True, capture_output=True, timeout=timeout))
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"docker exec rc={proc.returncode}"
        for line in reversed(err.splitlines()):
            if line.startswith("__NOTES_VALUE_ERROR__:"):
                raise ValueError(line.partition(":")[2])
            if line.startswith("__NOTES_RUNTIME_ERROR__:"):
                raise RuntimeError(line.partition(":")[2])
        raise RuntimeError(err)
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


_BRIEF_JOBS = frozenset({"ingest_url", "ingest_notion", "ingest_file", "ingest_video", "ingest_audio", "rollup"})


def _with_import_brief(result, progress):
    """Add the existing brief template after a successful new import, even without optional views."""
    if (not isinstance(result, dict) or not result.get("ok") or result.get("error")
            or result.get("reused") or result.get("status") == "unchanged"):
        return result
    key = result.get("item_id")
    if not isinstance(key, str) or not SAFE_ID_RE.fullmatch(key):
        return result
    folder = ne.ITEMS_DIR / key
    try:
        if (folder.is_symlink() or (folder / "views" / "brief.md").exists()
                or "brief" in (result.get("views") or []) or "brief" in (result.get("pending_views") or [])
                or not ne.item_available(key) or ne.view_revision(key, "brief")):
            return result
        if ne.load_meta(key).get("source_type") == "google_meet":
            return result
        progress("요약 만드는 중")
        view = _call_engine(ne.generate_view, key, "brief", visual="none", expected_revision=0, _sync_primary=False)
        if not view.get("ok"):
            raise ValueError("summary unavailable")
        if not view.get("skipped") and isinstance(result.get("views"), list):
            return {**result, "views": [*result["views"], "brief"]}
    except Exception:
        # The material is already saved. Do not retry the import or expose provider details.
        if (folder / "views" / "brief.md").is_file():
            return result
        message = "원본은 저장했지만 요약은 만들지 못했어요. 노트에서 ‘요약’을 선택해 다시 시도하세요."
        return {**result, "pending_views": [*(result.get("pending_views") or []), "brief"],
                "warning": " ".join(filter(None, [result.get("warning"), message]))}
    return result


def start_job(label: str, fn, *, preview_owner: str | None = None) -> str:
    jid = secrets.token_hex(6)
    with JOBS_LOCK:
        job = JOBS[jid] = {"id": jid, "label": label, "status": "running", "created_at": time.time(), "result": None, "error": None}
        if preview_owner is not None:
            job.update(preview_owner=preview_owner, preview_text="")

    def publish_preview(preview: str) -> None:
        with JOBS_LOCK:
            job["preview_text"] = preview[:ne.DRAFT_PREVIEW_CHARS]

    def _worker():
        try:
            result = fn(publish_preview) if preview_owner is not None else fn()
            if label in _BRIEF_JOBS and os.environ.get("NOTES_DESK_AUTO_BRIEF") == "1":
                result = _with_import_brief(result, publish_preview)
            with JOBS_LOCK:
                job.update(status="done", result=result)
                job.pop("preview_text", None)
        except Exception as error:
            with JOBS_LOCK:
                job.update(status="error", error=str(error))
                job.pop("preview_text", None)
    threading.Thread(target=_worker, daemon=True).start()
    return jid


class NotesHandler(BaseHTTPRequestHandler):
    server_version = "notes-desk/2.5"

    def log_message(self, fmt, *args):
        who = self.headers.get("Tailscale-User-Login", "-")
        if fmt == '"%s" %s %s' and args and READRAY_CALLBACK in str(args[0]):
            message = str(args[0])
            args = (re.sub(r"(\S*" + re.escape(READRAY_CALLBACK) + r")\?\S+", r"\1", message), *args[1:])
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

    def receive_audio_upload(self, video: bool = False) -> None:
        noun = "영상" if video else "녹음"
        formats = doc_ingest.VIDEO_UPLOAD_FORMATS if video else doc_ingest.AUDIO_UPLOAD_FORMATS
        def fail(status: int, message: str) -> None:
            self.close_connection = True
            return self.send_json(status, {"ok": False, "error": message})

        if self.headers.get_content_type() != "application/octet-stream":
            return fail(415, f"{noun} 파일 업로드 형식을 확인해 주세요.")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,12}", lengths[0]) or self.headers.get("Transfer-Encoding"):
            return fail(411, f"{noun} 파일 크기를 확인할 수 없습니다.")
        remaining = int(lengths[0])
        if remaining > doc_ingest.AUDIO_UPLOAD_MAX_BYTES:
            return fail(413, "최대 256MB까지 업로드할 수 있습니다.")
        if remaining <= 0:
            return fail(400, f"빈 {noun} 파일입니다.")
        try:
            filename = unquote(self.headers.get("X-Notes-Filename", ""), errors="strict")
            title = unquote(self.headers.get("X-Notes-Title", ""), errors="strict").strip()
            series = unquote(self.headers.get("X-Notes-Series", ""), errors="strict").strip()[:120]
            difficulty = self.headers.get("X-Notes-Difficulty", "standard")
            difficulty = difficulty if difficulty in ("beginner", "standard", "deep") else "standard"
            generate = self.headers.get("X-Notes-Generate") != "0"
            language = self.headers.get("X-Notes-Audio-Language")
            if language and language not in live_captions.LANGUAGES:
                return fail(400, "녹음 언어를 확인해 주세요.")
        except UnicodeError:
            return fail(400, f"{noun} 파일 이름을 읽지 못했습니다.")
        if (not 1 <= len(filename) <= 255 or len(title) > 180
                or any(char in filename for char in "\\/") or not filename.isprintable()
                or title and not title.isprintable() or Path(filename).suffix.lower() not in formats
                or series and not series.isprintable()):
            return fail(400, f"{noun} 파일 이름, 제목 또는 확장자를 확인해 주세요.")
        if not AUDIO_UPLOAD_SLOTS.acquire(blocking=False):
            return fail(429, "다른 녹음이나 영상을 처리 중입니다. 잠시 후 다시 시도해 주세요.")

        upload_path = None
        job_started = False
        try:
            staging = ne.STATE_DIR / "audio-uploads"
            staging.mkdir(mode=0o700, parents=True, exist_ok=True)
            original_timeout = self.connection.gettimeout()
            deadline = time.monotonic() + 20 * 60
            try:
                with tempfile.NamedTemporaryFile(dir=staging, prefix="recording-", delete=False) as target:
                    upload_path = Path(target.name)
                    while remaining:
                        time_left = deadline - time.monotonic()
                        if time_left <= 0:
                            raise TimeoutError
                        self.connection.settimeout(min(120, time_left))
                        block = self.rfile.read1(min(1024 * 1024, remaining))
                        if not block:
                            return fail(400, "파일 업로드가 중간에 끊겼습니다. 다시 시도해 주세요.")
                        target.write(block)
                        remaining -= len(block)
            finally:
                self.connection.settimeout(original_timeout)
            worker_path = str(_container_path(upload_path))

            def process_video(publish):
                try:
                    payload = {"filename": filename, "title": title, "series": series, "difficulty": difficulty}
                    if not generate:
                        payload["templates"] = ()
                    return _call_engine(doc_ingest.ingest_video, worker_path, _on_preview=publish, **payload)
                finally:
                    try:
                        upload_path.unlink(missing_ok=True)
                    finally:
                        AUDIO_UPLOAD_SLOTS.release()

            def process():
                try:
                    try:
                        options = {"language": language} if language is not None else {}
                        result = _call_engine(doc_ingest.ingest_audio, worker_path, filename=filename, title=title, **options)
                    except (OSError, RuntimeError, subprocess.SubprocessError):
                        raise ValueError("녹음 처리를 완료하지 못했습니다. 파일을 다시 올려 주세요.") from None
                    if result.get("error"):
                        raise ValueError(result["error"])
                    return result
                finally:
                    try:
                        upload_path.unlink(missing_ok=True)
                    finally:
                        AUDIO_UPLOAD_SLOTS.release()

            jid = (start_job("ingest_video", process_video, preview_owner=self.tutor_owner()) if video
                   else start_job("ingest_audio", process))
            job_started = True
            return self.send_json(202, {"ok": True, "job_id": jid})
        except TimeoutError:
            return fail(408, f"{noun} 업로드 시간이 초과됐습니다.")
        except (OSError, ValueError):
            return fail(503, f"{noun} 파일을 저장하지 못했습니다. 다시 시도해 주세요.")
        finally:
            if not job_started:
                try:
                    if upload_path is not None:
                        upload_path.unlink(missing_ok=True)
                finally:
                    AUDIO_UPLOAD_SLOTS.release()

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

    def mcp_settings(self, operation: str, connection_id: str = "") -> None:
        from mcp_connections import service_mcp

        login = self.who()
        local_admin = not login and ALLOW_LOCALHOST and self.client_address[0] in ("127.0.0.1", "::1")
        payload = {}
        if operation in {"add", "update", "tools"}:
            if self.headers.get_content_type() != "application/json":
                return self.send_json(415, {"ok": False, "error": "JSON 요청 형식을 확인하세요."})
            try:
                payload = self.read_json_body(limit=128 * 1024)
                if not isinstance(payload, dict):
                    raise ValueError
            except (UnicodeError, ValueError):
                return self.send_json(400, {"ok": False, "error": "MCP 연결 요청을 확인해 주세요."})
        try:
            status, result = _call_engine(
                service_mcp, login=login, local_admin=local_admin, operation=operation,
                connection_id=connection_id, payload=payload,
            )
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            self.log_message("MCP settings unavailable (%s)", type(error).__name__)
            status, result = 503, {"ok": False, "error": "MCP 연결을 열지 못했습니다. 잠시 후 다시 시도해 주세요."}
        try:
            return self.send_json(status, result)
        except (BrokenPipeError, ConnectionResetError):
            if operation != "tools":
                raise

    def meeting_settings(self, operation: str, provider: str = "") -> None:
        import meeting_sync

        login = self.who()
        local_admin = not login and ALLOW_LOCALHOST and self.client_address[0] in ("127.0.0.1", "::1")
        payload = {}
        if operation in {"update", "sync"}:
            if self.headers.get_content_type() != "application/json":
                return self.send_json(415, {"ok": False, "error": "JSON 요청 형식을 확인하세요."})
            try:
                payload = self.read_json_body(limit=32 * 1024)
                if not isinstance(payload, dict) or operation == "sync" and payload:
                    raise ValueError
            except (UnicodeError, ValueError):
                return self.send_json(400, {"ok": False, "error": "회의 연결 요청을 확인해 주세요."})
        try:
            status, result = _call_engine(
                meeting_sync.service_settings, login, local_admin, operation=operation, provider=provider, payload=payload,
            )
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            self.log_message("Meeting settings unavailable (%s)", type(error).__name__)
            return self.send_json(503, {"ok": False, "error": "회의 연결 설정을 열지 못했습니다."})
        if operation == "sync" and status == 200:
            jid = start_job("meeting_sync", lambda: _call_engine(meeting_sync.run_sync, provider))
            return self.send_json(202, {"ok": True, "job_id": jid})
        return self.send_json(status, result)

    def plaud_settings(self, operation: str) -> None:
        from scripts import plaud_sync

        login = self.who()
        local_admin = not login and ALLOW_LOCALHOST and self.client_address[0] in ("127.0.0.1", "::1")
        payload = None
        if operation != "get":
            if self.headers.get_content_type() != "application/json":
                return self.send_json(415, {"ok": False, "error": "JSON 요청 형식을 확인하세요."})
            try:
                payload = self.read_json_body(limit=20000 if operation == "token" else 4096)
                if not isinstance(payload, dict) or (operation == "sync" and payload):
                    raise ValueError
            except (UnicodeError, ValueError):
                return self.send_json(400, {"ok": False, "error": "PLAUD 수집 요청을 확인해 주세요."})
        try:
            status, result = _call_engine(plaud_sync.sync_settings, login, local_admin,
                                          operation=operation, payload=payload)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            self.log_message("PLAUD settings unavailable (%s)", type(error).__name__)
            return self.send_json(503, {"ok": False, "error": "PLAUD 수집 설정을 열지 못했습니다."})
        if operation == "sync" and status == 200:
            jid = start_job("plaud_sync", lambda: _call_engine(plaud_sync.run_notes_desk_sync))
            return self.send_json(202, {"ok": True, "job_id": jid})
        return self.send_json(status, result)

    def readray_oauth(self, *, callback: dict[str, list[str]] | None = None) -> None:
        import readray_sync

        login = self.who()
        local_admin = not login and ALLOW_LOCALHOST and self.client_address[0] in ("127.0.0.1", "::1")
        try:
            if callback is None:
                origin = PUBLIC_ORIGIN or _http_origin(self.headers.get("Origin", ""))
                if origin is None or self.headers.get_content_type() != "application/json":
                    return self.send_json(400, {"ok": False, "error": "공개 Notes Desk 주소에서 다시 연결해 주세요."})
                if self.read_json_body(limit=1024) != {}:
                    return self.send_json(400, {"ok": False, "error": "Readray 연결 요청을 확인해 주세요."})
                scheme, host, port = origin
                authority = "[" + host + "]" if ":" in host else host
                if port != (443 if scheme == "https" else 80):
                    authority += f":{port}"
                redirect_uri = f"{scheme}://{authority}{BASE_PATH}{READRAY_CALLBACK}"
                status, result = _call_engine(readray_sync.start_oauth, login, redirect_uri, local_admin=local_admin)
                return self.send_json(status, result)
            code_values, state_values = callback.get("code", []), callback.get("state", [])
            if callback.get("iss") != [READRAY_OAUTH_ISSUER]:
                return self.send_json(400, {"ok": False, "error": "Readray 인증 응답의 발급자를 확인할 수 없습니다."})
            if (len(code_values) != 1 or len(state_values) != 1 or not 0 < len(code_values[0]) <= 4096
                    or not 0 < len(state_values[0]) <= 512):
                return self.send_json(400, {"ok": False, "error": "Readray 인증이 취소되었거나 요청이 만료되었습니다."})
            status, result = _call_engine(readray_sync.finish_oauth, login, code_values[0], state_values[0],
                                          local_admin=local_admin)
            if status != 200:
                return self.send_json(status, result)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            self.log_message("Readray OAuth unavailable (%s)", type(error).__name__)
            return self.send_json(503, {"ok": False, "error": "Readray 인증을 완료하지 못했습니다."})
        self.send_response(303)
        self.send_header("Location", f"{BASE_PATH}/?nav=settings&section=meetings")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def tutor_result(self, operation, *, status: int = 200) -> None:
        try:
            result = operation()
        except TutorSessionError as error:
            return self.send_json(error.status, {"ok": False, "error": str(error)})
        except (OSError, sqlite3.Error) as error:
            self.log_message("Tutor storage unavailable (%s)", type(error).__name__)
            return self.send_json(503, {"ok": False, "error": "대화를 저장소에서 열지 못했습니다. 잠시 후 다시 시도해 주세요."})
        return self.send_json(status, {"ok": True, **result})

    def note_edit_proposal(self, item_id: str, *, apply: bool, undo: bool = False) -> None:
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
            if undo:
                result = _call_engine(ne.undo_note_edit, item_id, data.get("view_key"), _defer_embeddings=True)
            elif apply:
                result = _call_engine(ne.apply_note_edit, item_id, data.get("view_key"),
                                      data.get("base_hash"), data.get("edits"), _defer_embeddings=True)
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
        if (apply or undo) and result.get("ok"):
            start_job("rag-index", lambda: _call_engine(ne.retry_note_embeddings, item_id))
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

    def tutor_profile(self, config: dict, *, check_connection: bool = False) -> dict:
        if self.hermes_login_matches(config):
            try:
                return _call_engine(ne.hermes_tutor_profile, check_connection=check_connection)
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
                self.log_message("Tutor profile unavailable (%s)", type(error).__name__)
        return {"available": False, "name": "Hermes"}

    def tutor_identity_answer(self, owner: str) -> str:
        config = ne.runtime_config()
        if self.tutor_backend(owner, config) == "model":
            return f"지금 이 대화의 튜터는 ‘{ne.load_tutor_persona()['tutor_name']}’입니다. 일반 모델 API를 사용합니다."
        if not self.hermes_login_matches(config):
            return "이 대화의 Hermes 연결을 사용하려면 계정 설정을 확인해 주세요."
        profile = self.tutor_profile(config)
        name = profile["name"]
        if profile["available"]:
            return f"지금 이 대화의 튜터는 ‘{name}’입니다. 개인 Hermes 연결을 사용합니다."
        return f"현재 튜터는 ‘{name}’으로 설정돼 있습니다. Hermes 연결 정보가 확인되지 않습니다."

    def tutor_preferences(self, body: dict | None = None) -> dict:
        owner = self.tutor_owner()
        config = ne.runtime_config()
        store = TutorSessions(ne.STATE_DIR / "private-tutor" / "sessions.db")
        want_backend = body.get("backend") if isinstance(body, dict) and "backend" in body else None
        want_mode = body.get("default_mode") if isinstance(body, dict) and "default_mode" in body else None
        profile = self.tutor_profile(config, check_connection=(want_backend == "hermes"))
        if body is not None:
            if not isinstance(body, dict) or (want_backend is None and want_mode is None):
                raise TutorSessionError(400, "튜터 설정 항목을 확인하세요.")
            if want_backend is not None:
                if want_backend not in ("hermes", "model", "inherit"):
                    raise TutorSessionError(400, "튜터 연결 방식을 선택하세요.")
                if want_backend == "hermes" and not self.hermes_login_matches(config):
                    raise TutorSessionError(403, "이 계정에 연결된 Hermes가 없습니다.")
                if want_backend == "hermes" and not profile["available"]:
                    raise TutorSessionError(503, "Hermes에 연결하지 못했습니다. 게이트웨이 주소와 API 키를 확인하세요.")
                store.set_backend(owner, want_backend)
            if want_mode is not None:
                if want_mode not in ("auto", "free"):
                    raise TutorSessionError(400, "기본 질문 모드를 선택하세요.")
                store.set_default_mode(owner, want_mode, fallback_backend=self.tutor_backend(owner, config))
        backend = self.tutor_backend(owner, config)
        mode = store.default_mode(owner, "auto")
        personal_backend = store.backend_preference(owner) or "inherit"
        return {
            "backend": backend,
            "backend_preference": personal_backend,
            "default_mode": mode,
            "hermes_available": profile["available"],
            "hermes_name": profile["name"],
            "display_name": profile["name"] if backend == "hermes" else ne.load_tutor_persona()["tutor_name"],
        }

    def vault_import_settings(self, *, write: bool = False) -> None:
        login = self.who()
        local_admin = not login and ALLOW_LOCALHOST and self.client_address[0] in ("127.0.0.1", "::1")
        payload = None
        if write:
            if self.headers.get_content_type() != "application/json":
                return self.send_json(415, {"ok": False, "error": "JSON 요청 형식을 확인하세요."})
            try:
                payload = self.read_json_body(limit=16 * 1024)
            except (UnicodeError, ValueError):
                self.close_connection = True
                return self.send_json(400, {"ok": False, "error": "Obsidian 폴더 요청을 확인하세요."})
        try:
            status, result = _call_engine(ne.service_vault_imports, login, local_admin, write=write, payload=payload)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            self.log_message("Vault folder settings unavailable (%s)", type(error).__name__)
            return self.send_json(503, {"ok": False, "error": "Obsidian 폴더 설정을 열지 못했습니다."})
        return self.send_json(status, result)

    def tutor_persona(self, *, write: bool = False) -> None:
        login = self.who()
        local_admin = not login and ALLOW_LOCALHOST and self.client_address[0] in ("127.0.0.1", "::1")
        payload = None
        if write:
            if self.headers.get_content_type() != "application/json":
                return self.send_json(415, {"ok": False, "error": "JSON 요청 형식을 확인하세요."})
            try:
                payload = self.read_json_body(limit=32 * 1024)
            except (UnicodeError, ValueError):
                return self.send_json(400, {"ok": False, "error": "페르소나 수정 요청을 확인하세요."})
        try:
            status, result = _call_engine(ne.service_tutor_persona, login, local_admin, write=write, payload=payload)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            self.log_message("Tutor persona unavailable (%s)", type(error).__name__)
            return self.send_json(503, {"ok": False, "error": "튜터 페르소나 설정을 열지 못했습니다."})
        return self.send_json(status, result)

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

    def tutor_delete(self, session_id: str) -> dict:
        store = TutorSessions(ne.STATE_DIR / "private-tutor" / "sessions.db")
        store.delete(self.tutor_owner(), session_id)
        return {}

    def tutor_create(self, body: dict) -> dict:
        kind = body.get("kind") or "tutor"
        if kind not in ("tutor", "search"):
            raise TutorSessionError(400, "대화 유형을 확인하세요.")
        scope, item_id, view_key = body.get("scope"), body.get("item_id"), body.get("view_key")
        quote, client_id = body.get("quote", ""), body.get("client_session_id")
        if client_id is not None and (not isinstance(client_id, str) or not TUTOR_REQUEST_ID.fullmatch(client_id)):
            raise TutorSessionError(400, "대화 요청 값을 확인하세요.")
        if kind == "search":
            scope, item_id, note_title, view_key, quote = "all", None, "노트 검색", None, ""
        else:
            if scope not in ("note", "all") or not isinstance(quote, str) or len(quote) > 12_000:
                raise TutorSessionError(400, "질문할 범위나 선택한 문장을 확인하세요.")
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
        result = store.create(self.tutor_owner(), scope, item_id, note_title, view_key or None, quote.strip(), client_id, kind=kind)
        result["session"]["note_available"] = True
        return result

    def tutor_message(self, session_id: str, body: dict) -> dict:
        question, request_id = body.get("question"), body.get("request_id")
        mode, quote = body.get("mode", "free"), body.get("quote")
        category = body.get("category", "")
        if (not isinstance(question, str) or not question.strip() or len(question) > 6_000
                or not isinstance(request_id, str) or not TUTOR_REQUEST_ID.fullmatch(request_id)
                or mode not in ("auto", "free", "analogy", "work", "evidence", "quiz", "search")
                or not isinstance(category, str) or len(category) > 40
                or (quote is not None and (not isinstance(quote, str) or len(quote) > 12_000))):
            raise TutorSessionError(400, "질문과 대화 요청 값을 확인하세요.")
        owner = self.tutor_owner()
        hermes = None
        store = TutorSessions(ne.STATE_DIR / "private-tutor" / "sessions.db")
        reserve_quote = category.strip() if mode == "search" else (quote.strip() if quote is not None else None)
        pending, lease = store.reserve(owner, session_id, request_id, question.strip(), mode, reserve_quote)
        session = pending["session"]
        if lease is None:
            session["note_available"] = not session["item_id"] or ne.item_available(session["item_id"])
            return pending
        history = pending["messages"]
        selected = pending["quote"]
        try:
            hidden = notes_projects.archived(ne.STATE_DIR, self.who())
            if session.get('item_id') in hidden:
                raise TutorSessionError(409, '보관함에서 노트를 선택한 후 질문하세요.')
            scope_ids = {}
            if hidden and (mode == 'search' or session.get('scope') != 'note'):
                try:
                    scope_ids = {'item_ids': notes_projects.question_ids(ne, self.who())}
                except notes_projects.Conflict as exc:
                    raise TutorSessionError(409,str(exc)) from exc
                history = []  # Earlier replies may quote a now archived source.
            session_kind = session.get("kind") or "tutor"
            if mode == "search":
                if session_kind != "search":
                    raise TutorSessionError(400, "검색 세션에서만 검색할 수 있습니다.")
                hits = _call_engine(ne.rag_search, question.strip(), category=category.strip(), top_k=8, **scope_ids)
                result = store.complete(owner, session_id, request_id, lease, "",
                                        hits if isinstance(hits, list) else [])
            else:
                if session_kind == "search":
                    raise TutorSessionError(400, "검색 기록에는 일반 질문을 보낼 수 없습니다.")
                if mode in ("auto", "free") and not selected and _is_tutor_identity_question(question):
                    answer = {"ok": True, "answer": self.tutor_identity_answer(owner), "citations": []}
                else:
                    hermes = self.tutor_hermes_context(owner=owner, session_id=session_id, request_id=request_id)
                    backend = {"hermes": hermes} if hermes is not None else {}
                    if session["scope"] == "note":
                        if not ne.item_available(session["item_id"]):
                            raise TutorSessionError(404, "이 대화에 연결된 노트를 찾을 수 없습니다.")
                        answer = _call_engine(ne.ask_tutor, session["item_id"], question.strip(), quote=selected,
                                              mode=mode, history=history, view_key=session["view_key"], cite=True, **backend)
                    else:
                        answer = _call_engine(ne.rag_ask, question.strip(), history=history, quote=selected,
                                              category=category.strip(), **scope_ids, **backend)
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
            if mode == "search":
                raise TutorSessionError(503, "검색 결과를 가져오지 못했습니다. 같은 검색어로 다시 시도해 주세요.") from error
            raise TutorSessionError(503, "답변을 받지 못했습니다. 같은 질문을 다시 보내 주세요.") from error
        result["session"]["note_available"] = not session["item_id"] or ne.item_available(session["item_id"])
        return result

    def send_bytes(self, code: int, data: bytes, ctype: str, *, cache: str = "no-store", csp: str = "") -> None:
        compressible = ctype.startswith(("text/", "application/javascript", "application/json"))
        gzipped = compressible and len(data) > 4096 and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if gzipped:
            # ponytail: compresses per request; mermaid (3MB) is immutable-cached by the browser, so this runs rarely.
            data = gzip.compress(data, 6)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        if compressible:
            self.send_header("Vary", "Accept-Encoding")
        if gzipped:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("X-Content-Type-Options", "nosniff")
        if csp:
            self.send_header("Content-Security-Policy", csp)
            self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def send_file_range(self, file_path: Path, ctype: str) -> None:
        size = file_path.stat().st_size
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng and rng.startswith("bytes="):
            spec = rng[6:].split(",")[0].strip()
            match = re.fullmatch(r"(\d{0,20})-(\d{0,20})", spec, re.ASCII)
            if match and match[1]:
                start = int(match[1])
                end = min(int(match[2]), end) if match[2] else end
            elif match and match[2]:
                start = max(0, size - int(match[2]))
            if not match or not any(match.groups()) or start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                return
            status = 206

        remaining = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(remaining))
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with file_path.open("rb") as fh:
            fh.seek(start)
            while remaining > 0:
                buf = fh.read(min(65536, remaining))
                if not buf:
                    break
                self.wfile.write(buf)
                remaining -= len(buf)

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

        # Fixed, authenticated PWA resources; the worker never caches note responses.
        pwa = {
            "/manifest.webmanifest": ("desk.webmanifest", "application/manifest+json"),
            "/share-worker.js": ("share-worker.js", "application/javascript"),
            "/assets/icon-192.png": ("icon-192.png", "image/png"),
            "/assets/icon-512.png": ("icon-512.png", "image/png"),
        }.get(path)
        if pwa:
            name, mime = pwa
            return self.send_bytes(200, (HERE / "assets" / name).read_bytes(), mime, cache="no-cache")

        if path == "/assets/meeting-apps.png":
            return self.send_bytes(200, (HERE / "assets" / "meeting-apps.png").read_bytes(), "image/png", cache="no-cache")

        if path in ("/assets/mermaid-10.9.8.min.js", "/assets/render-mermaid.js",
                    "/assets/recording.js", "/assets/recording-pcm.js", "/assets/annotations.js",
                    "/assets/notion-import.js", "/assets/library.js", "/assets/library.css",
                    "/assets/annotations.css", "/assets/recording.css"):
            asset = HERE / path.lstrip("/")
            if asset.is_file():
                cache = "private, max-age=31536000, immutable" if asset.name.endswith(".min.js") else "no-cache"
                mime = "text/css" if asset.suffix == ".css" else "application/javascript"
                return self.send_bytes(200, asset.read_bytes(), mime + "; charset=utf-8", cache=cache)
            return self.send_json(404, {"ok": False, "error": "App asset missing"})

        annotation = note_annotations.ROUTE.fullmatch(path)
        if annotation:
            return note_annotations.handle(self, annotation[1], write=False)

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
        if path == "/api/settings/tutor/persona":
            return self.tutor_persona()
        if path == "/api/settings/obsidian":
            return self.vault_import_settings()

        if path == "/api/settings/connections":
            return self.connection_settings()
        if path == "/api/settings/mcp":
            return self.mcp_settings("list")
        if path == "/api/settings/meeting-connectors":
            return self.meeting_settings("list")
        if path == "/api/settings/plaud":
            return self.plaud_settings("get")
        if path == READRAY_CALLBACK:
            return self.readray_oauth(callback=q)

        tutor_route = TUTOR_SESSION_ROUTE.fullmatch(path)
        if tutor_route and not tutor_route[2]:
            return self.tutor_result(lambda: self.tutor_get(tutor_route[1]))

        if path == "/api/organizer":
            return notes_projects.handle(self, ne)

        if path == "/api/items":
            query = (q.get("q") or [""])[0]
            kind = (q.get("kind") or [""])[0]
            cat = (q.get("category") or [""])[0]
            source_category = (q.get("source_category") or [""])[0]
            items = ne.search_items(query=query, kind=kind, category=cat, limit=-1, source_category=source_category)
            archived = notes_projects.archived(ne.STATE_DIR, self.who())
            show_archive = q.get('archive') == ['1']
            items = [it for it in items if (it.get('id') in archived) == show_archive]
            include_source = q.get("library") == ["1"]
            for item in items:
                _add_audio_availability(item, item)
                if include_source:
                    notes_projects.add_source(item, ne.ITEMS_DIR)
            return self.send_json(200, {"ok": True, "items": items})

        if path == "/api/poster-templates":
            return self.send_json(200, {"ok": True, "templates": poster_design.template_options()})

        if path == "/api/templates":
            return self.send_settings_result("템플릿 불러오기", lambda: {
                "templates": ne.load_templates(),
                "auto_brief": os.environ.get("NOTES_DESK_AUTO_BRIEF") == "1",
                "generation_options": _call_engine(ne.template_generation_options),
            })

        if path == "/api/glossary":
            return self.send_settings_result("사전 불러오기", lambda: {"glossary": ne.load_glossary()})

        if path == "/api/rag/status":
            return self.send_settings_result("검색 상태 확인", lambda: ne.rag_status(category=q.get("category", [""])[0]))

        if path == "/api/settings/preferences":
            return self.send_settings_result("작업공간 설정 불러오기", ne.get_workspace_preferences)

        if path == "/api/actions":
            return self.send_json(200, {"ok": True, "actions": ne.list_actions()})

        if path.startswith("/api/jobs/"):
            jid = path[len("/api/jobs/"):]
            with JOBS_LOCK:
                entry = JOBS.get(jid)
                owner = entry.get("preview_owner") if entry else None
                job = {key: value for key, value in entry.items() if key != "preview_owner"} if (
                    entry and (owner is None or owner == self.tutor_owner())
                ) else None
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
            with ap.open("rb") as fh:
                magic = fh.read(8)
            if magic.startswith(b"OggS"):
                ctype = 'audio/ogg; codecs="opus"'
            elif len(magic) >= 8 and magic[4:8] == b"ftyp":
                ctype = "audio/mp4"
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
                if sub == "exports":
                    target.unlink(missing_ok=True)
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
        if path == "/api/settings/tutor/persona":
            return self.tutor_persona(write=True)
        if path == "/api/settings/obsidian":
            return self.vault_import_settings(write=True)
        if path == "/api/settings/plaud":
            return self.plaud_settings("update")
        meeting = MEETING_SETTINGS_ROUTE.fullmatch(path)
        if meeting and not meeting[2]:
            return self.meeting_settings("update", meeting[1])
        mcp_item = MCP_SETTINGS_ITEM_ROUTE.fullmatch(path)
        if mcp_item and not mcp_item[2]:
            return self.mcp_settings("update", mcp_item[1])
        try:
            body = self.read_json_body()
        except Exception as e:
            return self.send_json(400, {"ok": False, "error": str(e)})

        if path == "/api/glossary":
            if not isinstance(body, dict):
                return self.send_json(400, {"ok": False, "error": "사전 입력 형식을 확인하세요."})
            terms = body.get("terms")
            corrections = body.get("corrections")
            include_example = body.get("include_example_glossary")
            if (
                (terms is not None and not isinstance(terms, list))
                or (corrections is not None and not isinstance(corrections, dict))
                or (include_example is not None and not isinstance(include_example, bool))
            ):
                return self.send_json(400, {"ok": False, "error": "사전 입력 형식을 확인하세요."})
            try:
                if include_example is not None:
                    ne.set_glossary_options(include_example_glossary=include_example)
                saved = ne.save_local_glossary(terms, corrections) if (terms is not None or corrections is not None) else {}
            except (ValueError, OSError, yaml.YAMLError):
                return self.send_json(500, {"ok": False, "error": "개인 사전 파일의 형식과 쓰기 권한을 확인하세요."})
            return self.send_json(200, {"ok": True, "glossary": ne.load_glossary(), "saved": saved})

        if path.startswith("/api/glossary/sections/"):
            section = path.rsplit("/", 1)[-1]
            if not isinstance(body, dict):
                return self.send_json(400, {"ok": False, "error": "사전 입력 형식을 확인하세요."})
            try:
                if "keys" in body:
                    result = ne.bulk_glossary_action(section, body.get("keys"), str(body.get("action") or ""))
                else:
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
            try:
                res = _call_engine(
                    ne.save_view_edit, item_id, str(body.get("view_key") or ""),
                    str(body.get("content") or ""), _defer_embeddings=True,
                )
            except (RuntimeError, OSError, sqlite3.Error, subprocess.SubprocessError) as error:
                self.log_message("Note save unavailable (%s)", type(error).__name__)
                return self.send_json(503, {"ok": False, "error": "노트를 저장하지 못했습니다. 다시 시도해 주세요."})
            if res.get("ok"):
                start_job("rag-index", lambda: _call_engine(ne.retry_note_embeddings, item_id))
            return self.send_json(200 if res.get("ok") else 409, res)

        return self.send_json(404, {"ok": False, "error": "Not found"})

    def do_DELETE(self) -> None:
        if not self.guard_write():
            return
        path, _ = self.norm_path()
        tutor_route = TUTOR_SESSION_ROUTE.fullmatch(path)
        if tutor_route and tutor_route[1] and not tutor_route[2]:
            return self.tutor_result(lambda: self.tutor_delete(tutor_route[1]))
        meeting = MEETING_SETTINGS_ROUTE.fullmatch(path)
        if meeting and not meeting[2]:
            return self.meeting_settings("delete", meeting[1])
        mcp_item = MCP_SETTINGS_ITEM_ROUTE.fullmatch(path)
        if mcp_item and not mcp_item[2]:
            return self.mcp_settings("delete", mcp_item[1])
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

    def convert_audio_download(self) -> None:
        def fail(status: int, message: str) -> None:
            self.close_connection = True
            return self.send_json(status, {"ok": False, "error": message})

        if self.headers.get_content_type() != "application/octet-stream":
            return fail(415, "변환할 녹음 파일 형식을 확인해 주세요.")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,12}", lengths[0]) or self.headers.get("Transfer-Encoding"):
            return fail(411, "변환할 파일 크기를 확인할 수 없습니다.")
        remaining = int(lengths[0])
        if remaining > doc_ingest.AUDIO_UPLOAD_MAX_BYTES:
            return fail(413, "최대 256MB까지 변환할 수 있습니다.")
        if remaining <= 0:
            return fail(400, "빈 녹음 파일입니다.")
        try:
            filename = unquote(self.headers.get("X-Notes-Filename", ""), errors="strict")
        except UnicodeError:
            return fail(400, "파일 이름을 읽지 못했습니다.")
        convertible = {".webm", ".ogg", ".opus", ".mp3", ".m4a", ".aac", ".wav", ".flac", ".mp4"}
        if (not 1 <= len(filename) <= 255 or any(char in filename for char in "\\/")
                or not filename.isprintable() or Path(filename).suffix.lower() not in convertible):
            return fail(400, "변환할 파일 이름이나 확장자를 확인해 주세요.")
        if not AUDIO_UPLOAD_SLOTS.acquire(blocking=False):
            return fail(429, "다른 녹음을 처리 중입니다. 잠시 후 다시 시도해 주세요.")
        src_path = dst_path = None
        try:
            staging = ne.STATE_DIR / "audio-uploads"
            staging.mkdir(mode=0o700, parents=True, exist_ok=True)
            original_timeout = self.connection.gettimeout()
            deadline = time.monotonic() + 10 * 60
            try:
                with tempfile.NamedTemporaryFile(dir=staging, prefix="convert-", suffix=Path(filename).suffix.lower(), delete=False) as target:
                    src_path = Path(target.name)
                    while remaining:
                        time_left = deadline - time.monotonic()
                        if time_left <= 0:
                            raise TimeoutError
                        self.connection.settimeout(min(120, time_left))
                        block = self.rfile.read1(min(1024 * 1024, remaining))
                        if not block:
                            return fail(400, "파일 전송이 중간에 끊겼습니다. 다시 시도해 주세요.")
                        target.write(block)
                        remaining -= len(block)
            finally:
                self.connection.settimeout(original_timeout)
            dst_path = src_path.with_suffix(".m4a")
            result = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(src_path), "-vn", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst_path)],
                capture_output=True, timeout=900)
            if result.returncode != 0 or not dst_path.is_file() or dst_path.stat().st_size == 0:
                return fail(400, "녹음을 변환하지 못했습니다. 다시 시도해 주세요.")
            data = dst_path.read_bytes()
        except (TimeoutError, subprocess.TimeoutExpired):
            return fail(408, "변환 시간이 초과됐습니다. 다시 시도해 주세요.")
        finally:
            AUDIO_UPLOAD_SLOTS.release()
            for path in (src_path, dst_path):
                if path is not None:
                    path.unlink(missing_ok=True)
        download_name = Path(filename).stem + ".m4a"
        self.send_response(200)
        self.send_header("Content-Type", "audio/mp4")
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(download_name)}")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        if not self.guard_write():
            return
        path, query = self.norm_path()
        annotation = note_annotations.ROUTE.fullmatch(path)
        if annotation:
            return note_annotations.handle(self, annotation[1], write=True)
        if path == "/api/organizer":
            return notes_projects.handle(self, ne, write=True)
        if path == "/api/live-caption":
            return live_captions.handle_caption(self, query, _call_engine)
        if path == "/api/live-caption/translation":
            return live_captions.handle_translation(self, _call_engine)
        if path == "/api/settings/plaud/sync":
            return self.plaud_settings("sync")
        if path == "/api/settings/plaud/token":
            return self.plaud_settings("token")
        if path == "/api/settings/meeting-connectors/readray/authorize":
            return self.readray_oauth()
        meeting = MEETING_SETTINGS_ROUTE.fullmatch(path)
        if meeting and meeting[2]:
            return self.meeting_settings("sync", meeting[1])
        if path == "/api/audio/convert":
            return self.convert_audio_download()
        if path == "/api/ingest/audio":
            return self.receive_audio_upload()
        if path == "/api/ingest/video":
            return self.receive_audio_upload(video=True)
        if path == "/api/settings/mcp":
            return self.mcp_settings("add")
        mcp_item = MCP_SETTINGS_ITEM_ROUTE.fullmatch(path)
        if mcp_item and mcp_item[2]:
            return self.mcp_settings("tools", mcp_item[1])
        if path == "/api/settings/connections/test":
            return self.connection_settings(probe=True)
        if path == "/api/settings/connections/models":
            return self.connection_settings(discover=True)
        if path == "/api/closest-passage":
            # A page badge whose note line shares no words with the page (a Korean note on an English
            # PDF): pick the page sentence closest in meaning.
            try:
                body = self.read_json_body(limit=256 * 1024)
                line = str(body.get("line") or "")[:1000]
                sentences = [str(s)[:600] for s in (body.get("sentences") or [])][:200]
            except (ValueError, AttributeError):
                return self.send_json(400, {"ok": False, "error": "잘못된 요청입니다."})
            return self.send_json(200, {"ok": True, "index": ne.closest_by_meaning(line, sentences)})
        edit_proposal = re.fullmatch(r"/api/items/([^/]+)/edit-proposals(?:/(apply|undo))?", path)
        if edit_proposal:
            return self.note_edit_proposal(unquote(edit_proposal[1]), apply=edit_proposal[2] == "apply",
                                           undo=edit_proposal[2] == "undo")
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
            if not isinstance(body, dict):
                return self.send_json(400, {"ok": False, "error": "작업공간 설정 값을 확인하세요."})
            kwargs: dict[str, Any] = {}
            if "recommend_recording_template" in body:
                if not isinstance(body["recommend_recording_template"], bool):
                    return self.send_json(400, {"ok": False, "error": "추천 템플릿 설정 값을 확인하세요."})
                kwargs["recommend_recording_template"] = body["recommend_recording_template"]
            if "recording_detailed_note" in body:
                if not isinstance(body["recording_detailed_note"], bool):
                    return self.send_json(400, {"ok": False, "error": "상세 노트 설정 값을 확인하세요."})
                kwargs["recording_detailed_note"] = body["recording_detailed_note"]
            for field in ("default_youtube_templates", "default_study_templates"):
                if field in body:
                    if not isinstance(body[field], list):
                        return self.send_json(400, {"ok": False, "error": "기본 템플릿 목록을 확인하세요."})
                    kwargs[field] = body[field]
            if not kwargs:
                return self.send_json(400, {"ok": False, "error": "저장할 작업공간 설정을 선택해 주세요."})
            return self.send_settings_result("작업공간 설정 저장", lambda: ne.set_workspace_preferences(**kwargs))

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

        if path in ('/api/rag/search', '/api/rag/ask'):
            try:
                allowed_ids = notes_projects.question_ids(ne,self.who(),body.get('item_ids'),
                    from_archive=body.get('archive_selection') is True and path == '/api/rag/ask')
            except ValueError as exc:
                return self.send_json(409, {'ok':False,'error':str(exc) or '질문할 자료를 다시 선택하세요.'})
        if path == "/api/rag/search":
            payload = {
                "query": str(body.get("query") or ""),
                "top_k": int(body.get("top_k") or 8),
                "kind": str(body.get("kind") or ""),
                "category": str(body.get("category") or ""),
                "item_ids": allowed_ids,
            }
            hits = _call_engine(ne.rag_search, **payload)
            return self.send_json(200, {"ok": True, "hits": hits})

        if path == "/api/rag/ask":
            payload = {
                "question": str(body.get("question") or ""),
                "top_k": int(body.get("top_k") or 8),
                "kind": str(body.get("kind") or ""),
                "category": str(body.get("category") or ""),
                "item_ids": allowed_ids,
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

        if path == "/api/research/search":
            query = str(body.get("query") or "").strip()
            if not query:
                return self.send_json(400, {"ok": False, "error": "검색어를 입력해 주세요."})
            try:
                page = int(body.get("page") or 0)
            except (TypeError, ValueError):
                page = 0
            jid = start_job("web_search", lambda publish: _call_engine(ne.web_search, query, page, _on_preview=publish),
                            preview_owner=self.tutor_owner())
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
            if "analyze_video" in body and body.get("analyze_video") is not None:
                if not isinstance(body.get("analyze_video"), bool):
                    return self.send_json(400, {"ok": False, "error": "analyze_video must be a boolean"})
                payload["analyze_video"] = body["analyze_video"]
            if notion_import.is_notion_url(url):
                login = self.who()
                local_admin = not login and ALLOW_LOCALHOST and self.client_address[0] in ("127.0.0.1", "::1")
                payload.pop("analyze_video", None)
                jid = start_job("ingest_notion", lambda publish: _call_engine(
                    notion_import.ingest_notion_url, login=login, local_admin=local_admin,
                    _on_preview=publish, **payload), preview_owner=self.tutor_owner())
            else:
                jid = start_job("ingest_url", lambda publish: _call_engine(
                    doc_ingest.ingest_url, _on_preview=publish, **payload), preview_owner=self.tutor_owner())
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

            def _ingest_upload(publish):
                try:
                    return _call_engine(doc_ingest.ingest_file, str(_container_path(saved_path)), _on_preview=publish, **payload)
                finally:
                    saved_path.unlink(missing_ok=True)

            jid = start_job("ingest_file", _ingest_upload, preview_owner=self.tutor_owner())
            return self.send_json(202, {"ok": True, "job_id": jid})

        m_item = re.match(r"^/api/items/([^/]+)/(meta|generate|refine|regenerate-watch-note|chat|pin-qa|unpin-qa|diagram|image|export-pdf|delete)$", path)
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
                try:
                    meta = ne.update_item_metadata(item_id, body)
                except ne.NoteEditError as error:
                    return self.send_json(error.status, {"ok": False, "error": str(error)})
                except (OSError, sqlite3.Error):
                    return self.send_json(503, {"ok": False, "error": "노트 정보를 저장하지 못했습니다. 다시 시도해 주세요."})
                return self.send_json(200, {"ok": True, "meta": meta})

            if action == "unpin-qa":
                qa_id = body.get("qa_id")
                if not isinstance(qa_id, str) or not re.fullmatch(r"[0-9a-f]{8}", qa_id):
                    return self.send_json(400, {"ok": False, "error": "삭제할 문답을 확인하세요."})
                try:
                    result = _call_engine(ne.unpin_qa, item_id, qa_id)
                except ValueError:
                    return self.send_json(409, {"ok": False, "error": "문답을 확인할 수 없어요. 노트를 다시 열어 주세요."})
                except (OSError, sqlite3.Error, RuntimeError):
                    return self.send_json(503, {"ok": False, "error": "문답을 삭제하지 못했어요. 잠시 뒤 다시 시도해 주세요."})
                return self.send_json(200, result)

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
                if item_id in notes_projects.archived(ne.STATE_DIR, self.who()):
                    return self.send_json(409, {'ok':False,'error':'보관함에서 노트를 선택한 후 질문하세요.'})
                res = _call_engine(ne.ask_tutor, **payload)
                return self.send_json(200, res)

            if action == "generate":
                template_key = str(body.get("template_key") or "detailed")
                difficulty = str(body.get("difficulty") or "standard")
                visual = body.get("visual", "auto")
                generation_model = body.get("generation_model", "default")
                custom_instruction = str(body.get("custom_instruction") or "").strip()
                if generation_model not in ("default", "flash_lite"):
                    return self.send_json(400, {"ok": False, "error": "지원하지 않는 작성 모델입니다."})
                if len(custom_instruction) > 400:
                    return self.send_json(400, {"ok": False, "error": "추가 강조 요청은 400자 이내로 입력해 주세요."})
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
                if generation_model == "flash_lite":
                    try:
                        available = _call_engine(ne.template_generation_options)["flash_lite"]
                    except (OSError, RuntimeError, subprocess.SubprocessError):
                        return self.send_json(503, {"ok": False, "error": "Flash-Lite 설정을 확인할 수 없습니다."})
                    if not available:
                        return self.send_json(409, {"ok": False, "error": "Flash-Lite를 쓰려면 설정에서 Gemini API 키를 연결하세요."})
                payload = {
                    "item_id": item_id,
                    "template_key": template_key,
                    "difficulty": difficulty,
                    "model": body.get("model") or None,
                    "generation_model": generation_model,
                    "restore_deleted": True,
                    "expected_revision": ne.view_revision(item_id, view_key),
                    "visual": visual,
                    "custom_instruction": custom_instruction,
                }
                def generate_view_job(publish):
                    result = _call_engine(ne.generate_view, _on_preview=publish, _defer_embeddings=True, **payload)
                    if result.get("ok") and not result.get("skipped"):
                        start_job("rag-index", lambda: _call_engine(
                            ne.index_item_embeddings, item_id, missing_only=True,
                        ))
                    return result

                jid = start_job("generate", generate_view_job, preview_owner=self.tutor_owner())
                return self.send_json(202, {"ok": True, "job_id": jid})

            if action == "regenerate-watch-note":
                quality = str(body.get("quality") or "fast")
                if quality not in ("fast", "hq"):
                    return self.send_json(400, {"ok": False, "error": "지원하지 않는 분석 정밀도입니다."})
                meta = ne.load_meta(item_id)
                if meta.get("kind") != "study" or meta.get("source_type") != "youtube" or not meta.get("source_ref"):
                    return self.send_json(400, {"ok": False, "error": "YouTube 학습 자료만 시청 노트를 다시 생성할 수 있습니다."})
                jid = start_job(
                    "regenerate_watch_note",
                    lambda: _call_engine(doc_ingest.regenerate_youtube_watch_note, item_id, quality=quality),
                )
                return self.send_json(202, {"ok": True, "job_id": jid})

            if action == "refine":
                meta = ne.load_meta(item_id)
                if ne.google_meet_managed_view(meta, "refined"):
                    return self.send_json(409, {"ok": False, "error": "Google Meet가 제공한 스크립트를 사용합니다."})
                if meta.get("kind") != "transcript":
                    return self.send_json(400, {"ok": False, "error": "녹음 스크립트만 다시 정제할 수 있습니다."})
                revision = ne.view_revision(item_id, "refined")
                jid = start_job("refine", lambda: _call_engine(ne.re_refine_item, item_id, expected_revision=revision))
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



class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Browsers abort job polls and media range reads mid-response; that is not a server fault.
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)

def main() -> int:
    try:
        _call_engine(ne.sync_index)
    except Exception as e:
        if CONTAINER_NAME and not ne.DB_PATH.is_file():
            raise SystemExit(f"Could not initialize notes index with the container engine: {e}") from e
        sys.stderr.write(f"initial sync_index warn: {e}\n")
    srv = _QuietServer((HOST, PORT), NotesHandler)
    mode = "docker" if CONTAINER_NAME else "local"
    sys.stderr.write(f"notes-desk listening on http://{HOST}:{PORT}{BASE_PATH or '/'} (engine={mode}, data={DATA_DIR})\n")
    if not CONTAINER_NAME:
        from meeting_schedule import watch
        from scripts.plaud_sync import watch_notes_desk_sync

        threading.Thread(target=watch, name="meeting-sync", daemon=True).start()
        threading.Thread(target=watch_notes_desk_sync, name="plaud-sync", daemon=True).start()
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
