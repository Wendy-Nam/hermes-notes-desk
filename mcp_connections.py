"""Opt-in discovery of tools advertised by an operator's remote MCP servers."""
import http.client
import ipaddress
import json
import os
import re
import ssl
import time
import uuid
from contextlib import closing, suppress
from urllib.parse import quote

import connection_settings
import doc_ingest
import notes_engine as engine


_SETTINGS = "mcp-connections.json"
_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
_RESPONSE_LIMIT = 1024 * 1024


class MCPError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _load():
    path = engine.STATE_DIR / _SETTINGS
    if path.is_symlink():
        raise OSError("Unsafe settings file")
    if not path.exists():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, dict):
        raise OSError("Invalid settings file")
    return rows


def _url(value):
    parsed, host, _ = doc_ingest._parse_public_url(value)
    if parsed.scheme != "https" or parsed.query or parsed.fragment or not host:
        raise ValueError("쿼리와 인증 정보가 없는 공개 HTTPS MCP 주소를 입력하세요.")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host or host.endswith((".local", ".localhost")):
            raise ValueError("공개 HTTPS MCP 주소를 입력하세요.") from None
    else:
        if not addr.is_global or addr.is_multicast:
            raise ValueError("공개 HTTPS MCP 주소를 입력하세요.")
    return value


def _public(rows):
    return {"connections": [{"id": key, "name": row["name"], "url": row["url"],
                             "enabled": row["enabled"], "has_token": bool(row["token"])}
                            for key, row in rows.items()]}


def _update(rows, operation, key, payload):
    if operation == "add":
        if len(rows) >= 40:
            raise ValueError("연결은 최대 40개까지 등록할 수 있습니다.")
        key = uuid.uuid4().hex
        row = {"name": "", "url": "", "token": "", "enabled": False}
    else:
        if key not in rows:
            raise MCPError(404, "등록된 연결을 찾지 못했습니다.")
        row = dict(rows[key])
    if operation == "delete":
        del rows[key]
        return
    if not isinstance(payload, dict) or set(payload) - {"name", "url", "token", "clear_token", "enabled"}:
        raise ValueError("연결 입력값을 확인하세요.")
    for field in ("enabled", "clear_token"):
        if field in payload and type(payload[field]) is not bool:
            raise ValueError("연결 상태를 확인하세요.")
    for field, limit in (("name", 100), ("url", 2000), ("token", 4096)):
        value = payload.get(field)
        if field in payload and (not isinstance(value, str) or len(value) > limit or (value and not value.isprintable())):
            raise ValueError("연결 이름, 주소 또는 토큰 형식을 확인하세요.")
    name = payload.get("name", row["name"]).strip()
    url = _url(payload.get("url", row["url"]).strip())
    if not name:
        raise ValueError("연결 이름을 입력하세요.")
    token = payload.get("token", "").strip()
    clear = payload.get("clear_token", False)
    if token and (clear or not token.isascii() or any(c.isspace() for c in token)):
        raise ValueError("토큰을 확인하세요.")
    if row["url"] and url != row["url"] and row["token"] and not (clear or token):
        raise MCPError(409, "주소를 변경할 때는 토큰을 교체하거나 제거하세요.")
    rows[key] = {"name": name, "url": url, "token": token or ("" if clear else row["token"]),
                 "enabled": False if operation == "add" else payload.get("enabled", row["enabled"])}


def _reply(response, request_id, deadline, sock):
    event = response.headers.get_content_type() == "text/event-stream"
    if not event and response.headers.get_content_type() != "application/json":
        raise MCPError(502, "MCP 응답 형식을 확인할 수 없습니다.")
    data = bytearray()
    received = 0
    # Await this request's JSON-RPC result, including SSE servers which keep the stream open.
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        if sock.fileno() >= 0:
            sock.settimeout(remaining)
        chunk = response.read1(65536)
        data.extend(chunk)
        received += len(chunk)
        if received > _RESPONSE_LIMIT:
            raise MCPError(502, "MCP 응답이 너무 큽니다.")
        if not event:
            if chunk:
                continue
            result = json.loads(data)
            break
        while (boundary := re.search(br"\r?\n\r?\n", data)) is not None:
            block = bytes(data[:boundary.start()])
            del data[:boundary.end()]
            payload = b"\n".join(line[5:].lstrip(b" ") for line in block.splitlines() if line.startswith(b"data:"))
            if payload:
                message = json.loads(payload)
                if isinstance(message, dict) and message.get("id") == request_id:
                    result = message
                    break
        else:
            if not chunk:
                raise MCPError(502, "MCP 서버가 응답을 완료하지 않았습니다.")
            continue
        break
    if (not isinstance(result, dict) or result.get("jsonrpc") != "2.0" or result.get("id") != request_id
            or not isinstance(result.get("result"), dict)):
        raise MCPError(502, "MCP 서버가 요청한 결과를 제공하지 않았습니다.")
    return result["result"]


def _request(row, body, session, version, deadline):
    parsed, host, port = doc_ingest._parse_public_url(row["url"])
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if version:
        headers["MCP-Protocol-Version"] = version
    if session:
        headers["Mcp-Session-Id"] = session
    if row["token"]:
        headers["Authorization"] = "Bearer " + row["token"]
    with closing(http.client.HTTPConnection(host, port)) as client:
        client.auto_open = 0
        with doc_ingest._connect_public(host, port, deadline) as raw, ssl.create_default_context().wrap_socket(raw, server_hostname=host) as sock:
            client.sock = sock
            client.request("DELETE" if body is None else "POST", quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~"),
                           body=None if body is None else json.dumps(body).encode(), headers=headers)
            with client.getresponse() as response:
                if response.status in (401, 403):
                    raise MCPError(502, "MCP 서버의 읽기 권한과 토큰을 확인하세요. OAuth 전용 서버는 별도 인증 연동이 필요합니다.")
                if not 200 <= response.status < 300:
                    raise MCPError(502, f"MCP 서버가 요청을 거절했습니다 (HTTP {response.status}).")
                sid = response.getheader("Mcp-Session-Id", "")
                if sid and not re.fullmatch(r"[!-~]{1,512}", sid):
                    raise MCPError(502, "MCP 세션 응답이 올바르지 않습니다.")
                if body is None or "id" not in body:
                    return {}, sid
                return _reply(response, body["id"], deadline, sock), sid


def _discover(row, active):
    deadline = time.monotonic() + 25
    session, version = "", ""
    def send(body):
        if not active():
            raise MCPError(409, "연결 상태가 변경되었습니다. 다시 확인하세요.")
        return _request(row, body, session, version, deadline)
    try:
        init, session = send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": _VERSIONS[0], "capabilities": {},
                                         "clientInfo": {"name": "hermes-notes-desk", "version": "1"}}})
        version = init.get("protocolVersion")
        if version not in _VERSIONS:
            raise MCPError(502, "MCP 서버의 프로토콜 버전을 지원하지 않습니다.")
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        if "tools" not in init.get("capabilities", {}):
            return {"tools": [], "truncated": False}
        cursor = None
        tools = {}
        token = row["token"]
        for number in range(2, 7):
            result, _ = send({"jsonrpc": "2.0", "id": number, "method": "tools/list",
                              "params": {"cursor": cursor} if cursor else {}})
            items = result.get("tools")
            if not isinstance(items, list):
                raise MCPError(502, "MCP 도구 목록의 형식이 올바르지 않습니다.")
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = item.get("name")
                if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 128 or (token and token in name):
                    continue
                if len(tools) >= 200 and name not in tools:
                    return {"tools": list(tools.values()), "truncated": True}
                desc = item.get("description")
                desc = desc if isinstance(desc, str) else ""
                if token:
                    desc = desc.replace(token, "•••")
                tools[name] = {"name": name, "description": desc[:300]}
            cursor = result.get("nextCursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or len(cursor) > 1024:
                raise MCPError(502, "MCP 도구 목록의 다음 페이지가 올바르지 않습니다.")
        return {"tools": list(tools.values()), "truncated": bool(cursor)}
    finally:
        if session and version in _VERSIONS and active() and time.monotonic() < deadline:
            with suppress(MCPError, ValueError, OSError, http.client.HTTPException):
                _request(row, None, session, version, deadline)


def service_mcp(login: str, local_admin: bool, *, operation="list", connection_id="", payload=None):
    settings = connection_settings.installation_settings(engine.load_env_map(), os.environ)
    if not connection_settings.is_settings_admin(settings, login, local_admin):
        return 403, {"ok": False, "error": "연결 설정을 변경할 관리자 권한이 없습니다."}
    try:
        if operation == "tools":
            rows = _load()
            row = rows.get(connection_id)
            if not row:
                raise MCPError(404, "등록된 연결을 찾지 못했습니다.")
            if not row["enabled"]:
                raise MCPError(409, "연결을 먼저 켜세요.")
            def active():
                return _load().get(connection_id) == row
            result = _discover(row, active)
            if not active():
                raise MCPError(409, "연결 상태가 변경되었습니다. 다시 확인하세요.")
        elif operation == "list":
            result = _public(_load())
        elif operation in ("add", "update", "delete"):
            with connection_settings._write_lock(engine.STATE_DIR):
                rows = _load()
                _update(rows, operation, connection_id, payload)
                engine._write_note_file(engine.STATE_DIR / _SETTINGS, json.dumps(rows, ensure_ascii=False).encode(), mode=0o600)
                result = _public(rows)
        else:
            raise MCPError(400, "지원하지 않는 연결 작업입니다.")
        return 200, {"ok": True, **result}
    except MCPError as error:
        return error.status, {"ok": False, "error": str(error)}
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException) as error:
        if operation == "tools":
            return 502, {"ok": False, "error": "MCP 주소, 인증 방식 및 서버 응답을 확인하세요."}
        if isinstance(error, ValueError) and not isinstance(error, json.JSONDecodeError):
            return 400, {"ok": False, "error": str(error)}
        return 500, {"ok": False, "error": "MCP 연결 설정을 읽거나 저장하지 못했습니다."}
