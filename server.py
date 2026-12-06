#!/usr/bin/env python3
"""notes-desk web server (Tailscale-ready Editorial Light Study & Transcript Desk).

Runs standalone (container or local) OR on the Docker host behind `tailscale serve --set-path /notes`.
When running on the host without local LLM/container Python deps, heavy engine actions delegate cleanly
to the Hermes container via `docker exec`.
"""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote

HOST = os.environ.get("NOTES_DESK_HOST", "127.0.0.1")
PORT = int(os.environ.get("NOTES_DESK_PORT", "8767"))
BASE_PATH = "/" + os.environ.get("NOTES_DESK_BASE_PATH", "/notes").strip("/")
if BASE_PATH == "/":
    BASE_PATH = ""

HERE = Path(__file__).resolve().parent

def _detect_data_dir() -> Path:
    if os.environ.get("NOTES_DESK_DATA_DIR"):
        return Path(os.environ["NOTES_DESK_DATA_DIR"])
    if Path("/opt/data/state/notes-desk").is_dir() or Path("/.dockerenv").exists():
        return Path("/opt/data")
    host_data = Path("/opt/hermes/data")
    if host_data.is_dir():
        return host_data
    return HERE.parents[1] if len(HERE.parents) >= 2 else HERE

DATA_DIR = _detect_data_dir()
IN_CONTAINER = Path("/opt/data").is_dir() and (str(DATA_DIR) == "/opt/data" or Path("/.dockerenv").exists())
CONTAINER_NAME = os.environ.get("NOTES_DESK_CONTAINER", "hermes-agent")
CONTAINER_APP_DIR = "/opt/data/apps/notes-desk"

os.environ.setdefault("NOTES_DESK_DATA_DIR", str(DATA_DIR))
os.environ.setdefault("NOTES_DESK_APP_DIR", str(HERE))

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import notes_engine as ne  # noqa: E402

ALLOWED_LOGINS_FILE = Path(os.environ.get("NOTES_DESK_ALLOWED_LOGINS_FILE", "/var/lib/notes-desk/allowed_logins.txt"))
ALLOW_LOCALHOST = os.environ.get("NOTES_DESK_ALLOW_LOCALHOST", "1" if IN_CONTAINER else "0") == "1"
SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9._가-힣-]{1,180}$")
SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9._-]{1,120}$")

JOBS_LOCK = threading.Lock()
JOBS: dict[str, dict[str, Any]] = {}


def _run_in_engine(py_code: str, payload: dict[str, Any]) -> Any:
    """Run an engine function locally (in container/standalone) or via docker exec on host."""
    raw_in = json.dumps(payload, ensure_ascii=False)
    if IN_CONTAINER:
        # Execute locally inside current process cleanly
        raise RuntimeError("_run_in_engine called locally")
    script = (
        f"import sys, json; sys.path.insert(0, {CONTAINER_APP_DIR!r}); "
        f"payload = json.loads(sys.stdin.read());\n{py_code}"
    )
    proc = subprocess.run(
        ["docker", "exec", "-i", "-u", "hermes", CONTAINER_NAME, "python3", "-c", script],
        input=raw_in, text=True, capture_output=True, timeout=600,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"docker exec rc={proc.returncode}")
    out = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "{}"
    return json.loads(out)


def _call_action(local_fn, remote_code: str, payload: dict[str, Any]) -> Any:
    if IN_CONTAINER:
        return local_fn(payload)
    return _run_in_engine(remote_code, payload)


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
        return self.headers.get("Tailscale-User-Login", "")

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

    def send_bytes(self, code: int, data: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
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

        if path == "/api/health":
            return self.send_json(200, {
                "ok": True,
                "user": self.who() or "localhost",
                "in_container": IN_CONTAINER,
                "base_path": BASE_PATH or "/",
            })

        if path == "/api/items":
            query = (q.get("q") or [""])[0]
            kind = (q.get("kind") or [""])[0]
            cat = (q.get("category") or [""])[0]
            items = ne.search_items(query=query, kind=kind, category=cat)
            return self.send_json(200, {"ok": True, "items": items})

        if path == "/api/templates":
            return self.send_json(200, {"ok": True, "templates": ne.load_templates()})

        if path == "/api/glossary":
            return self.send_json(200, {"ok": True, "glossary": ne.load_glossary()})

        if path == "/api/rag/status":
            return self.send_json(200, {"ok": True, **ne.rag_status()})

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
            meta = ne.load_meta(item_id)
            ap = Path(meta.get("audio_path") or "")
            if not IN_CONTAINER and str(ap).startswith("/opt/data/"):
                ap = DATA_DIR / str(ap)[len("/opt/data/"):]
            if not ap.is_file():
                return self.send_json(404, {"ok": False, "error": "Audio file not found"})
            ctype = mimetypes.guess_type(ap.name)[0] or "audio/mpeg"
            return self.send_file_range(ap, ctype)

        for prefix, sub, default_ctype in (
            ("/api/pages/", "pages", "image/png"),
            ("/api/diagrams/", "diagrams", "text/html; charset=utf-8"),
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
                target = (ne.item_dir(item_id) / sub / fname).resolve()
                expected_dir = (ne.item_dir(item_id) / sub).resolve()
                if target.parent != expected_dir or not target.is_file():
                    return self.send_json(404, {"ok": False, "error": "Asset not found"})
                return self.send_bytes(200, target.read_bytes(), default_ctype)

        if path.startswith("/api/items/"):
            item_id = unquote(path[len("/api/items/"):])
            if not SAFE_ID_RE.match(item_id):
                return self.send_json(400, {"ok": False, "error": "Invalid id"})
            detail = ne.get_item_detail(item_id)
            if not (ne.item_dir(item_id) / "meta.json").is_file():
                return self.send_json(404, {"ok": False, "error": "Item not found"})
            return self.send_json(200, {"ok": True, **detail})

        return self.send_json(404, {"ok": False, "error": "Not found"})

    def do_PUT(self) -> None:
        if not self.guard():
            return
        path, _ = self.norm_path()
        try:
            body = self.read_json_body()
        except Exception as e:
            return self.send_json(400, {"ok": False, "error": str(e)})

        if path == "/api/glossary":
            terms = body.get("terms") or []
            corrections = body.get("corrections")
            saved = ne.save_local_glossary(terms, corrections)
            return self.send_json(200, {"ok": True, "glossary": ne.load_glossary(), "saved": saved})

        m_view = re.match(r"^/api/items/([^/]+)/view$", path)
        if m_view:
            item_id = unquote(m_view.group(1))
            if not SAFE_ID_RE.match(item_id):
                return self.send_json(400, {"ok": False, "error": "Invalid id"})
            res = ne.save_view_edit(item_id, str(body.get("view_key") or ""), str(body.get("content") or ""))
            return self.send_json(200, res)

        return self.send_json(404, {"ok": False, "error": "Not found"})

    def do_DELETE(self) -> None:
        if not self.guard():
            return
        path, _ = self.norm_path()
        if path.startswith("/api/templates/"):
            key = unquote(path[len("/api/templates/"):])
            ok = ne.delete_custom_template(key)
            return self.send_json(200 if ok else 404, {"ok": ok})
        return self.send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        if not self.guard():
            return
        path, _ = self.norm_path()
        try:
            body = self.read_json_body()
        except Exception as e:
            return self.send_json(400, {"ok": False, "error": str(e)})

        if path == "/api/sync-index":
            res = _call_action(
                lambda p: ne.sync_index(),
                "import notes_engine as ne; print(json.dumps(ne.sync_index(), ensure_ascii=False))",
                {},
            )
            return self.send_json(200, {"ok": True, **res})

        if path == "/api/glossary/learn":
            payload = {"limit": int(body.get("limit") or 25), "force": bool(body.get("force"))}
            jid = start_job("learn_glossary", lambda: _call_action(
                lambda p: ne.learn_glossary_from_corpus(limit=p["limit"], force=p["force"]),
                "import notes_engine as ne; print(json.dumps(ne.learn_glossary_from_corpus(limit=payload['limit'], force=payload['force']), ensure_ascii=False))",
                payload,
            ))
            return self.send_json(202, {"ok": True, "job_id": jid})

        if path == "/api/rag/reindex":
            payload = {"limit": int(body.get("limit") or 0), "force": bool(body.get("force"))}
            jid = start_job("rag_reindex", lambda: _call_action(
                lambda p: ne.build_rag_index(limit=p["limit"], force=p["force"]),
                "import notes_engine as ne; print(json.dumps(ne.build_rag_index(limit=payload['limit'], force=payload['force']), ensure_ascii=False))",
                payload,
            ))
            return self.send_json(202, {"ok": True, "job_id": jid})

        if path == "/api/rag/search":
            payload = {
                "query": str(body.get("query") or ""),
                "top_k": int(body.get("top_k") or 8),
                "kind": str(body.get("kind") or ""),
                "category": str(body.get("category") or ""),
                "item_ids": body.get("item_ids") or None,
            }
            hits = _call_action(
                lambda p: ne.rag_search(p["query"], top_k=p["top_k"], kind=p["kind"], category=p["category"], item_ids=p["item_ids"]),
                "import notes_engine as ne; print(json.dumps(ne.rag_search(payload['query'], top_k=payload['top_k'], kind=payload['kind'], category=payload['category'], item_ids=payload['item_ids']), ensure_ascii=False))",
                payload,
            )
            return self.send_json(200, {"ok": True, "hits": hits})

        if path == "/api/rag/ask":
            payload = {
                "question": str(body.get("question") or ""),
                "top_k": int(body.get("top_k") or 8),
                "kind": str(body.get("kind") or ""),
                "category": str(body.get("category") or ""),
                "item_ids": body.get("item_ids") or None,
            }
            res = _call_action(
                lambda p: ne.rag_ask(p["question"], top_k=p["top_k"], kind=p["kind"], category=p["category"], item_ids=p["item_ids"]),
                "import notes_engine as ne; print(json.dumps(ne.rag_ask(payload['question'], top_k=payload['top_k'], kind=payload['kind'], category=payload['category'], item_ids=payload['item_ids']), ensure_ascii=False))",
                payload,
            )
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

        if path == "/api/actions/toggle":
            ok = ne.toggle_action(
                str(body.get("item_id") or ""),
                str(body.get("view_key") or ""),
                str(body.get("text") or ""),
                bool(body.get("done")),
            )
            return self.send_json(200, {"ok": ok})

        if path == "/api/series/rollup":
            title = str(body.get("title") or "").strip() or "통합 노트"
            ids = body.get("item_ids") or None
            jid = start_job("rollup", lambda: _call_action(
                lambda p: ne.generate_series_rollup(p["title"], p.get("item_ids")),
                "import notes_engine as ne; print(json.dumps(ne.generate_series_rollup(payload['title'], payload.get('item_ids')), ensure_ascii=False))",
                {"title": title, "item_ids": ids},
            ))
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
            def _ingest_url_local(p):
                import doc_ingest
                return doc_ingest.ingest_url(p["url"], title=p["title"], series=p["series"], difficulty=p["difficulty"])
            jid = start_job("ingest_url", lambda: _call_action(
                _ingest_url_local,
                "import doc_ingest; print(json.dumps(doc_ingest.ingest_url(payload['url'], title=payload['title'], series=payload['series'], difficulty=payload['difficulty']), ensure_ascii=False))",
                payload,
            ))
            return self.send_json(202, {"ok": True, "job_id": jid})

        if path == "/api/ingest/upload":
            fname = os.path.basename(str(body.get("filename") or "upload.pdf"))
            b64 = str(body.get("content_b64") or "")
            if not b64:
                return self.send_json(400, {"ok": False, "error": "content_b64 required"})
            raw_bytes = base64.b64decode(b64)
            # Write inside shared STATE_DIR/uploads so container also sees it cleanly!
            up_dir = ne.STATE_DIR / "uploads"
            up_dir.mkdir(parents=True, exist_ok=True)
            safe_fn = f"{int(time.time())}_{re.sub(r'[^a-zA-Z0-9._가-힣-]', '_', fname)}"
            saved_path = up_dir / safe_fn
            saved_path.write_bytes(raw_bytes)
            container_path = f"/opt/data/state/notes-desk/uploads/{safe_fn}" if not IN_CONTAINER else str(saved_path)
            payload = {
                "path": container_path,
                "title": str(body.get("title") or Path(fname).stem),
                "series": str(body.get("series") or ""),
                "difficulty": str(body.get("difficulty") or "standard"),
            }
            def _ingest_file_local(p):
                import doc_ingest
                return doc_ingest.ingest_file(p["path"], title=p["title"], series=p["series"], difficulty=p["difficulty"])
            jid = start_job("ingest_file", lambda: _call_action(
                _ingest_file_local,
                "import doc_ingest; print(json.dumps(doc_ingest.ingest_file(payload['path'], title=payload['title'], series=payload['series'], difficulty=payload['difficulty']), ensure_ascii=False))",
                payload,
            ))
            return self.send_json(202, {"ok": True, "job_id": jid})

        m_item = re.match(r"^/api/items/([^/]+)/(meta|generate|refine|chat|pin-qa|diagram|image|export-pdf)$", path)
        if m_item:
            item_id = unquote(m_item.group(1))
            action = m_item.group(2)
            if not SAFE_ID_RE.match(item_id):
                return self.send_json(400, {"ok": False, "error": "Invalid id"})

            if action == "meta":
                meta = ne.load_meta(item_id)
                for k in ("title", "category", "series"):
                    if k in body and body[k] is not None:
                        meta[k] = str(body[k]).strip()
                ne.save_meta(item_id, meta)
                ne.index_item(item_id)
                return self.send_json(200, {"ok": True, "meta": meta})

            if action == "pin-qa":
                res = ne.pin_qa(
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
                res = _call_action(
                    lambda p: ne.ask_tutor(p["item_id"], p["question"], quote=p["quote"], mode=p["mode"], history=p["history"]),
                    "import notes_engine as ne; print(json.dumps(ne.ask_tutor(payload['item_id'], payload['question'], quote=payload['quote'], mode=payload['mode'], history=payload['history']), ensure_ascii=False))",
                    payload,
                )
                return self.send_json(200, res)

            if action == "generate":
                payload = {
                    "item_id": item_id,
                    "template_key": str(body.get("template_key") or "detailed"),
                    "difficulty": str(body.get("difficulty") or "standard"),
                    "model": body.get("model") or None,
                }
                jid = start_job("generate", lambda: _call_action(
                    lambda p: ne.generate_view(p["item_id"], p["template_key"], difficulty=p["difficulty"], model=p["model"]),
                    "import notes_engine as ne; print(json.dumps(ne.generate_view(payload['item_id'], payload['template_key'], difficulty=payload['difficulty'], model=payload['model']), ensure_ascii=False))",
                    payload,
                ))
                return self.send_json(202, {"ok": True, "job_id": jid})

            if action == "refine":
                jid = start_job("refine", lambda: _call_action(
                    lambda p: ne.re_refine_item(p["item_id"]),
                    "import notes_engine as ne; print(json.dumps(ne.re_refine_item(payload['item_id']), ensure_ascii=False))",
                    {"item_id": item_id},
                ))
                return self.send_json(202, {"ok": True, "job_id": jid})

            if action == "diagram":
                payload = {
                    "item_id": item_id,
                    "diagram_type": str(body.get("diagram_type") or "auto"),
                    "focus": str(body.get("focus") or ""),
                }
                jid = start_job("diagram", lambda: _call_action(
                    lambda p: ne.generate_diagram(p["item_id"], diagram_type=p["diagram_type"], focus=p["focus"]),
                    "import notes_engine as ne; print(json.dumps(ne.generate_diagram(payload['item_id'], diagram_type=payload['diagram_type'], focus=payload['focus']), ensure_ascii=False))",
                    payload,
                ))
                return self.send_json(202, {"ok": True, "job_id": jid})

            if action == "image":
                payload = {
                    "item_id": item_id,
                    "mode": str(body.get("mode") or "analogy"),
                    "focus": str(body.get("focus") or ""),
                }
                jid = start_job("image", lambda: _call_action(
                    lambda p: ne.generate_visual_image(p["item_id"], mode=p["mode"], focus=p["focus"]),
                    "import notes_engine as ne; print(json.dumps(ne.generate_visual_image(payload['item_id'], mode=payload['mode'], focus=payload['focus']), ensure_ascii=False))",
                    payload,
                ))
                return self.send_json(202, {"ok": True, "job_id": jid})

            if action == "export-pdf":
                payload = {"item_id": item_id, "view_key": body.get("view_key") or None}
                jid = start_job("export_pdf", lambda: _call_action(
                    lambda p: ne.export_editorial_pdf(p["item_id"], view_key=p["view_key"]),
                    "import notes_engine as ne; print(json.dumps(ne.export_editorial_pdf(payload['item_id'], view_key=payload['view_key']), ensure_ascii=False))",
                    payload,
                ))
                return self.send_json(202, {"ok": True, "job_id": jid})

        return self.send_json(404, {"ok": False, "error": "Not found"})


def main() -> int:
    ne.ensure_dirs()
    try:
        ne.sync_index()
    except Exception as e:
        sys.stderr.write(f"initial sync_index warn: {e}\n")
    srv = ThreadingHTTPServer((HOST, PORT), NotesHandler)
    sys.stderr.write(f"notes-desk listening on http://{HOST}:{PORT}{BASE_PATH or '/'} (in_container={IN_CONTAINER}, data={DATA_DIR})\n")
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
