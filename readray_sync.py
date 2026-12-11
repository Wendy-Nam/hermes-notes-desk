"""Read-only Readray OAuth and MCP adapter for importing a user's recordings."""

import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import time
import threading
from contextlib import closing, contextmanager, suppress
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit

import connection_settings as settings
import mcp_connections as mcp
import notes_engine as engine

_HOST = "mcp.readray.ai"
_RESOURCE = "https://mcp.readray.ai/mcp"
_FILE = "readray-oauth.json"
_TOKEN_LOCK = threading.Lock()
_TOOLS = {"list_projects", "get_project", "get_note", "get_transcript"}


def _load():
    path = engine.STATE_DIR / _FILE
    if path.is_symlink():
        raise ValueError("Readray 연결 저장 경로를 확인하세요.")
    return json.loads(path.read_text()) if path.exists() else {}


def _save(config):
    engine._write_note_file(engine.STATE_DIR / _FILE, json.dumps(config).encode(), mode=0o600)


def disconnect():
    # Caller may already hold the shared settings lock. Use an independent credential lock.
    with _lock():
        (engine.STATE_DIR / _FILE).unlink(missing_ok=True)


@contextmanager
def _lock():
    engine.STATE_DIR.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    with (
        _TOKEN_LOCK,
        os.fdopen(os.open(engine.STATE_DIR / ".readray-oauth.lock", flags, 0o600), "r+b") as handle,
    ):
        if settings.fcntl is not None:
            settings.fcntl.flock(handle, settings.fcntl.LOCK_EX)
        yield


def is_connected():
    return bool(_load().get("access_token"))


def _admin(login, local_admin):
    baseline = settings.installation_settings(engine.load_env_map(), os.environ)
    return settings.is_settings_admin(baseline, login, local_admin)


def _oauth(path, data, form=True):
    body = urlencode(data).encode() if form else json.dumps(data).encode()
    with closing(http.client.HTTPSConnection(_HOST, timeout=15)) as conn:
        conn.request(
            "POST",
            path,
            body,
            {
                "Content-Type": "application/x-www-form-urlencoded" if form else "application/json",
                "Accept": "application/json",
            },
        )
        with conn.getresponse() as response:
            raw = response.read(128 * 1024 + 1)
            if response.status not in (200, 201) or len(raw) > 128 * 1024:
                raise ValueError(f"Readray 인증을 완료하지 못했습니다 (HTTP {response.status}).")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("Readray 인증 응답을 확인하세요.")
            return data


def start_oauth(login, redirect_uri, *, local_admin=False):
    if not _admin(login, local_admin):
        return 403, {"ok": False, "error": "관리자 권한이 필요합니다."}
    target = urlsplit(redirect_uri)
    if (
        not target.hostname
        or target.username
        or target.password
        or target.query
        or target.fragment
        or not target.path.endswith("/api/settings/meeting-connectors/readray/callback")
        or not (
            target.scheme == "https"
            or (target.scheme == "http" and target.hostname in ("127.0.0.1", "::1", "localhost"))
        )
    ):
        return 400, {"ok": False, "error": "HTTPS 또는 로컬 콜백 주소를 확인하세요."}
    try:
        with _lock():
            cfg = _load()
            client = cfg.get("client", {})
            if client.get("redirect_uri") != redirect_uri:
                reg = _oauth(
                    "/oauth/register",
                    {
                        "client_name": "Notes Desk",
                        "redirect_uris": [redirect_uri],
                        "scope": "read",
                        "response_types": ["code"],
                        "token_endpoint_auth_method": "none",
                        "grant_types": ["authorization_code", "refresh_token"],
                    },
                    form=False,
                )
                cid = reg.get("client_id")
                if not isinstance(cid, str) or not cid:
                    raise ValueError()
                client = {"client_id": cid, "redirect_uri": redirect_uri}
            verifier = secrets.token_urlsafe(48)
            state = secrets.token_urlsafe(32)
            cfg["pending"] = {
                "state": state,
                "verifier": verifier,
                "login": login.casefold(),
                "expires": time.time() + 600,
                "client": client,
            }
            _save(cfg)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {
            "response_type": "code",
            "client_id": client["client_id"],
            "state": state,
            "scope": "read",
            "redirect_uri": redirect_uri,
            "resource": _RESOURCE,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
        return 200, {"ok": True, "url": "https://" + _HOST + "/oauth/authorize?" + urlencode(params)}
    except (ValueError, OSError, http.client.HTTPException):
        return 502, {
            "ok": False,
            "error": "Readray 인증을 시작하지 못했습니다. 콜백 주소와 네트워크를 확인하세요.",
        }


def _credentials(response, fallback_refresh=""):
    access = response.get("access_token")
    if not isinstance(access, str) or not access or not access.isascii() or not access.isprintable():
        raise ValueError("Readray 읽기 토큰을 확인할 수 없습니다.")
    if str(response.get("token_type", "Bearer")).lower() != "bearer" or set(
        str(response.get("scope", "read")).split()
    ) - {"read"}:
        raise ValueError("Readray 읽기 전용 권한이 필요합니다.")
    return {
        "access_token": access,
        "refresh_token": response.get("refresh_token") or fallback_refresh,
        "expires": time.time() + int(response.get("expires_in") or 3600),
    }


def finish_oauth(login, code, state, *, local_admin=False):
    if not _admin(login, local_admin):
        return 403, {"ok": False, "error": "관리자 권한이 필요합니다."}
    try:
        with _lock():
            cfg = _load()
            pending = cfg.get("pending") or {}
            if (
                not isinstance(state, str)
                or not state
                or not code
                or not isinstance(code, str)
                or len(code) > 4096
                or pending.get("login") != login.casefold()
                or pending.get("expires", 0) < time.time()
                or not secrets.compare_digest(pending.get("state", ""), state)
            ):
                return 400, {"ok": False, "error": "만료되었거나 일치하지 않는 Readray 인증 요청입니다."}
            del cfg["pending"]
            _save(cfg)
            client = pending["client"]
            tokens = _credentials(
                _oauth(
                    "/oauth/token",
                    {
                        "grant_type": "authorization_code",
                        "code": code,
                        "client_id": client["client_id"],
                        "code_verifier": pending["verifier"],
                        "redirect_uri": client["redirect_uri"],
                        "resource": _RESOURCE,
                    },
                )
            )
            _save({**tokens, "client": client})
        return 200, {"ok": True}
    except (ValueError, TypeError, OSError, http.client.HTTPException):
        return 502, {"ok": False, "error": "Readray 인증을 완료하지 못했습니다. 다시 연결하세요."}


def _access():
    with _lock():
        cfg = _load()
        if cfg.get("access_token") and cfg["expires"] > time.time() + 60:
            return cfg["access_token"]
        if not cfg.get("refresh_token"):
            raise ValueError("Readray 계정을 다시 연결하세요.")
        tokens = _credentials(
            _oauth(
                "/oauth/token",
                {
                    "grant_type": "refresh_token",
                    "refresh_token": cfg["refresh_token"],
                    "client_id": cfg["client"]["client_id"],
                    "resource": _RESOURCE,
                },
            ),
            cfg["refresh_token"],
        )
        cfg.update(tokens)
        _save(cfg)
        return cfg["access_token"]


def _key(name):
    return re.sub("[^a-z0-9]", "", name.lower())


def _arguments(schema, available):
    args = {}
    for field in schema.get("properties", {}):
        value = available.get(_key(field))
        if value is not None:
            args[field] = value
    if set(schema.get("required", [])) - args.keys():
        raise ValueError("Readray 도구가 요구하는 입력 항목이 변경되었습니다.")
    return args


def _result(msg):
    if msg.get("isError"):
        raise ValueError("Readray에서 선택한 자료를 읽을 수 없습니다.")
    if msg.get("structuredContent") is not None:
        return msg["structuredContent"]
    text = "\n".join(
        str(x.get("text", ""))
        for x in msg.get("content", [])
        if isinstance(x, dict) and x.get("type") == "text"
    )
    try:
        return json.loads(text)
    except ValueError:
        return text


def _field(data, *keys):
    if not isinstance(data, dict):
        return None
    indexed = {_key(k): v for k, v in data.items()}
    return next((indexed[_key(k)] for k in keys if indexed.get(_key(k)) not in (None, "", [])), None)


def _content(data):
    if isinstance(data, str):
        return data.strip()
    if isinstance(data, list):
        return "\n".join(filter(None, (_content(x) for x in data)))
    if isinstance(data, dict):
        return _content(
            _field(
                data,
                "text",
                "markdown",
                "content",
                "transcript",
                "script",
                "segments",
                "paragraphs",
                "body",
                "summary",
                "result",
                "data",
            )
        )
    return ""


def _source_link(project):
    value = _field(project, "url", "sourceUrl")
    if not isinstance(value, str):
        return ""
    link = urlsplit(value)
    if (
        link.scheme == "https"
        and link.hostname in ("readray.ai", "www.readray.ai", "app.readray.ai", "lilys.ai")
        and not link.username
        and not link.password
        and not link.query
        and not link.fragment
    ):
        return value
    return ""


def fetch_page(row, cursor, since):
    remote = {"url": _RESOURCE, "token": _access()}
    deadline = time.monotonic() + 120
    session, version, seq = "", "", 0

    def rpc(method, params, *, notify=False):
        nonlocal seq
        seq += 1
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            body["id"] = seq
        return mcp._request(remote, body, session, version, deadline)

    try:
        init, session = rpc(
            "initialize",
            {
                "protocolVersion": mcp._VERSIONS[0],
                "capabilities": {},
                "clientInfo": {"name": "hermes-notes-desk", "version": "1"},
            },
        )
        version = init.get("protocolVersion")
        if version not in mcp._VERSIONS:
            raise ValueError("Readray MCP 프로토콜 버전을 확인하세요.")
        rpc("notifications/initialized", {}, notify=True)
        schemas = {}
        tool_cursor = None
        for _ in range(5):
            listing, _ = rpc("tools/list", {"cursor": tool_cursor} if tool_cursor else {})
            schemas.update(
                {
                    t["name"]: t.get("inputSchema", {})
                    for t in listing.get("tools", [])
                    if t.get("name") in _TOOLS
                }
            )
            tool_cursor = listing.get("nextCursor")
            if not tool_cursor:
                break

        def call(name, args):
            if name not in schemas:
                raise ValueError("Readray 읽기 도구를 확인하세요.")
            return _result(rpc("tools/call", {"name": name, "arguments": _arguments(schemas[name], args)})[0])

        folder = row.get("workspace") or None
        props = {_key(k) for k in schemas.get("list_projects", {}).get("properties", {})}
        if folder and not props.intersection({"folderid", "collectionid"}):
            raise ValueError("이 Readray 연결은 폴더 필터를 지원하지 않습니다.")
        params = {
            "limit": 10,
            "pagesize": 10,
            "collectionid": folder,
            "folderid": folder,
            "cursor": cursor,
            "pagecursor": cursor,
            "startdate": since.date().isoformat(),
            "since": since.isoformat(),
        }
        data = call("list_projects", params)
        page = _field(data, "data", "result") if isinstance(data, dict) else None
        page = data if page is None else page
        projects = page if isinstance(page, list) else _field(page, "projects", "items", "sources", "results")
        if isinstance(page, dict) and projects is None:
            projects = next(
                (
                    v
                    for k, v in page.items()
                    if _key(k) in ("projects", "items", "sources", "results") and isinstance(v, list)
                ),
                None,
            )
        if not isinstance(projects, list):
            raise ValueError("Readray 자료 목록 형식을 확인할 수 없어 수집을 중단했습니다.")
        records = []
        for project in projects:
            pid = _field(project, "projectId", "sourceId", "id", "guid")
            if not pid:
                raise ValueError("Readray 자료 식별자를 확인할 수 없습니다.")
            pid = str(pid)
            if engine.synced_recording_seen("readray", pid):
                records.append({"external_id": pid})
                continue
            stamp = str(_field(project, "recordedAt", "createdAt", "date") or "")
            if stamp:
                try:
                    created = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                    if (created if created.tzinfo else created.replace(tzinfo=timezone.utc)) < since:
                        continue
                except ValueError:
                    pass
            kind = str(
                _field(project, "sourceType", "projectType", "mediaType", "type", "kind") or ""
            ).lower()
            if not folder and not any(
                x in kind for x in ("audio", "record", "meet", "voice", "녹음", "회의")
            ):
                continue
            ids = {"id": pid, "projectid": pid, "sourceid": pid, "guid": pid}
            details = call("get_project", ids)
            if isinstance(details, dict):
                details = _field(details, "data", "project") or details
            title = str(
                _field(details, "title", "name") or _field(project, "title", "name") or "Readray 회의"
            )
            script = _content(call("get_transcript", ids)) if "get_transcript" in schemas else ""
            if len(script) >= 39500:
                script += "\n\n[전사본이 길어 일부가 잘렸을 수 있습니다. 원본을 확인해 주세요.]"
            summary = _content(_field(details, "summary", "report"))
            notes = _field(details, "notes", "documents", "reports")
            if not summary and isinstance(notes, list) and notes:
                nid = _field(notes[0], "noteId", "id", "guid")
                if nid and "get_note" in schemas:
                    summary = _content(
                        call("get_note", {**ids, "id": str(nid), "noteid": str(nid), "documentid": str(nid)})
                    )
            if script or summary:
                records.append(
                    dict(
                        external_id=pid,
                        title=title,
                        recorded_at=stamp,
                        transcript=script,
                        summary=summary,
                        source_url=_source_link(project),
                        version=str(_field(project, "updatedAt") or ""),
                    )
                )
        next_cursor = _field(data, "nextCursor", "nextPageToken") or _field(
            page, "nextCursor", "nextPageToken"
        )
        return records, str(next_cursor) if next_cursor else None
    finally:
        if session and version in mcp._VERSIONS:
            with suppress(Exception):
                mcp._request(remote, None, session, version, deadline)
