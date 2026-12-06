"""Server-side transport for the authenticated Hermes Agent API."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
import urllib.error
import urllib.request
from collections.abc import Mapping
from urllib.parse import urlsplit


DEFAULT_BASE_URL = "http://127.0.0.1:8642/v1"
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_TIMEOUT_SECONDS = 540


class HermesTutorError(RuntimeError):
    """A safe error for the Notes Desk interface."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The API credential is scoped to a single configured origin.
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _endpoint(config: Mapping[str, str]) -> tuple[str, str, str]:
    base_url = (config.get("NOTES_DESK_HERMES_BASE_URL") or DEFAULT_BASE_URL).strip().rstrip("/")
    try:
        parsed = urlsplit(base_url)
        valid = (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                 and parsed.password is None and not parsed.query and not parsed.fragment
                 and parsed.path.endswith("/v1"))
        # Accessing port validates the configured authority.
        parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise HermesTutorError("Hermes 주소는 /v1로 끝나는 HTTP 또는 HTTPS 주소를 사용하세요.")
    key = config.get("NOTES_DESK_HERMES_API_KEY") or (
        config.get("API_SERVER_KEY", "") if base_url == DEFAULT_BASE_URL else ""
    )
    key = key.strip()
    if not key or any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise HermesTutorError("Hermes 튜터 API 키를 설정해 주세요.")
    model = (config.get("NOTES_DESK_HERMES_MODEL") or "hermes-agent").strip() or "hermes-agent"
    return base_url + "/chat/completions", key, model


def profile_info(config: Mapping[str, str], *, check_connection: bool = False) -> dict:
    display = " ".join((config.get("NOTES_DESK_HERMES_DISPLAY_NAME") or "").split())[:64]
    try:
        endpoint, key, _ = _endpoint(config)
    except HermesTutorError:
        return {"available": False, "name": display or "Hermes"}
    if not display or check_connection:
        # The gateway advertises the active profile as its primary Hermes-owned
        # model. Secondary entries are model routes, not the agent's identity.
        request = urllib.request.Request(endpoint.removesuffix("/chat/completions") + "/models",
                                         headers={"Authorization": f"Bearer {key}"})
        try:
            with _OPENER.open(request, timeout=3) as response:
                models = json.loads(response.read(65536)).get("data", [])
            if not isinstance(models, list) or not models:
                raise ValueError("No gateway profiles")
            for model in models:
                if not isinstance(model, dict) or model.get("owned_by") != "hermes" or model.get("parent"):
                    continue
                name = model.get("id")
                if not display and isinstance(name, str) and name.casefold() not in {"default", "hermes-agent"}:
                    display = " ".join(name.split())[:64]
                break
        except (ValueError, OSError, TypeError, AttributeError):
            return {"available": False, "name": display or "Hermes"}
    home = config.get("HERMES_HOME")
    if not display and home and endpoint == DEFAULT_BASE_URL + "/chat/completions":
        # Read only a declared name. Never expose free-form persona instructions.
        try:
            with (Path(home) / "SOUL.md").open(encoding="utf-8") as stream:
                header = stream.read(3000)
            name = re.search(r"(?im)^[-* ]*\**(?:name|이름|표시 이름)\**[：:]\**[ \t]*([^\r\n*]{1,64})\**[ \t]*$", header)
            if not name:
                name = re.search(r"(?im)^# +SOUL\.md +[-–—] +([\w][\w ().-]{0,49})[ \t]*$", header)
            if name and name[1].strip().casefold() not in {"who you are", "agent identity", "personality"}:
                display = name[1].strip()
        except (OSError, UnicodeError):
            pass
    return {"available": True, "name": display or "Hermes"}


def _digest(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def answer(
    messages: list[dict[str, str]], *, session_id: str, request_id: str, config: Mapping[str, str],
    account_scope: str | None = None,
) -> str:
    """Continue a Hermes transcript and retain its profile's identity and memory."""
    endpoint, key, model = _endpoint(config)
    native_session_id = "notes-desk-" + _digest(session_id)
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "X-Hermes-Session-Id": native_session_id,
        "Idempotency-Key": "notes-desk-" + _digest(session_id, request_id),
    }
    if account_scope:
        headers["X-Hermes-Session-Key"] = "agent:notes-desk:web:dm:" + _digest(account_scope)

    # Sending the native session header makes Hermes load its own prior turns.
    # Keep the per-turn reference material in the system message.
    request = urllib.request.Request(
        endpoint, headers=headers,
        data=json.dumps({"model": model, "messages": messages, "stream": False}, ensure_ascii=False).encode("utf-8"),
        method="POST",
    )
    try:
        with _OPENER.open(request, timeout=_TIMEOUT_SECONDS) as response:
            native_header = response.headers.get("X-Hermes-Session-Id")
            if native_header != native_session_id:
                raise HermesTutorError("Hermes가 대화 세션을 확인하지 못했습니다.")
            if response.headers.get("X-Hermes-Completed", "").lower() == "false" or response.headers.get("X-Hermes-Error"):
                raise HermesTutorError("Hermes가 답변을 완료하지 못했습니다. 잠시 후 다시 시도해 주세요.")
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            message = "Hermes API 인증에 실패했습니다. 서버의 주소와 API 키를 확인하세요."
        elif error.code in (409, 429):
            message = "Hermes가 이전 요청을 처리 중입니다. 잠시 후 다시 시도해 주세요."
        else:
            message = f"Hermes가 답변을 완료하지 못했습니다 (HTTP {error.code})."
        raise HermesTutorError(message) from None
    except (OSError, ValueError):
        raise HermesTutorError("Hermes에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요.") from None

    if len(raw) > _MAX_RESPONSE_BYTES:
        raise HermesTutorError("Hermes가 지원 범위를 넘는 응답을 보냈습니다.")
    try:
        result = json.loads(raw)
        choice = result["choices"][0]
        content = choice["message"]["content"]
        if result.get("error") or choice.get("finish_reason") in ("error", "cancelled", "tool_calls"):
            content = None
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        content = None
    if not isinstance(content, str) or not content.strip():
        raise HermesTutorError("Hermes에서 답변을 받지 못했습니다. 잠시 후 다시 시도해 주세요.")
    return content.strip()
