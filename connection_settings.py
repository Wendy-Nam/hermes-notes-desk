"""Private workspace connection overrides and redacted settings API data."""
from __future__ import annotations

import http.client
import json
import os
import re
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlencode, urlsplit

try:
    import fcntl
except ImportError:  # Local Python on Windows uses the process lock.
    fcntl = None

SETTINGS_FILE = "connection-settings.json"
DEFAULT_HERMES_URL = "http://127.0.0.1:8642/v1"
COMPOSIO_ACCOUNTS = (
    "NOTES_DESK_COMPOSIO_DRIVE_ACCOUNT_ID",
    "NOTES_DESK_COMPOSIO_DOCS_ACCOUNT_ID",
    "NOTES_DESK_COMPOSIO_MEET_ACCOUNT_ID",
    "NOTES_DESK_COMPOSIO_USER_ID",
)
DEFAULTS = {
    "LLM_BASE_URL": "http://omniroute:20128/v1",
    "NOTES_DESK_FAST_MODEL": "role-chat",
    "NOTES_DESK_DETAIL_MODEL": "role-chat",
    "NOTES_DESK_DEEP_MODEL": "role-reason",
    "NOTES_DESK_VISION_MODEL": "role-chat",
    "NOTES_DESK_IMAGE_MODEL": "gpt-image-2",
    "NOTES_DESK_IMAGE_PROVIDER": "omniroute",
    "NOTES_DESK_IMAGE_BASE_URL": "",
    "NOTES_DESK_PDF_GEMINI_OCR": "0",
    "NOTES_DESK_MONID_ENABLED": "0",
    "NOTES_DESK_EMBED_PROVIDER": "auto",
    "NOTES_DESK_EMBED_MODEL": "gemini-embedding-001",
    "OPENAI_EMBEDDING_MODEL": "",
    "PLAUD_GROQ_MODEL": "whisper-large-v3",
    "PLAUD_GROQ_FALLBACK_MODEL": "whisper-large-v3-turbo",
    "PLAUD_LANG": "ko",
    "NOTES_DESK_TUTOR_BACKEND": "model",
    "NOTES_DESK_HERMES_BASE_URL": DEFAULT_HERMES_URL,
    "NOTES_DESK_HERMES_MODEL": "hermes-agent",
    "NOTES_DESK_HERMES_DISPLAY_NAME": "",
    "NOTES_DESK_JEV": "0",
    "NOTES_DESK_JEV_PRIVATE": "inherit",
    "NOTES_DESK_GOOGLE_MEET_PROVIDER": "auto",
    "NOTES_DESK_GOOGLE_MEET_SOURCE": "auto",
    "NOTES_DESK_GOOGLE_MEET_DAYS": "14",
    "NOTES_DESK_GOOGLE_MEET_LIMIT": "200",
    **dict.fromkeys(COMPOSIO_ACCOUNTS, ""),
}
SECRETS = ("LLM_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "NOTES_DESK_HERMES_API_KEY", "COMPOSIO_API_KEY", "JEV_API_KEY",
           "APIFY_API_TOKEN", "FIRECRAWL_API_KEY", "NOTES_DESK_NOTION_API_KEY", "NOTES_DESK_IMAGE_API_KEY", "MONID_API_KEY")
_LEGACY_KEYS = ("OMNIROUTE_API_KEY", "OPENAI_API_KEY", "API_SERVER_KEY", "APIFY_TOKEN")
ENDPOINTS = {"LLM_BASE_URL": "LLM_API_KEY", "NOTES_DESK_HERMES_BASE_URL": "NOTES_DESK_HERMES_API_KEY",
             "NOTES_DESK_IMAGE_BASE_URL": "NOTES_DESK_IMAGE_API_KEY"}
_CLEARABLE = {*SECRETS, *COMPOSIO_ACCOUNTS, "OPENAI_EMBEDDING_MODEL", "NOTES_DESK_HERMES_DISPLAY_NAME", "PLAUD_LANG"}
_EDITABLE = set(DEFAULTS) | set(SECRETS)
_CHOICES = {
    "NOTES_DESK_TUTOR_BACKEND": ("model", "hermes"),
    "NOTES_DESK_JEV": ("0", "1"),
    "NOTES_DESK_JEV_PRIVATE": ("inherit", "0", "1"),
    "NOTES_DESK_PDF_GEMINI_OCR": ("0", "1"),
    "NOTES_DESK_MONID_ENABLED": ("0", "1"),
    "NOTES_DESK_EMBED_PROVIDER": ("auto", "gemini", "openai"),
    "NOTES_DESK_IMAGE_PROVIDER": ("omniroute", "custom"),
    "NOTES_DESK_GOOGLE_MEET_PROVIDER": ("auto", "google", "composio"),
    "NOTES_DESK_GOOGLE_MEET_SOURCE": ("auto", "meet", "drive"),
}
_RANGES = {"NOTES_DESK_GOOGLE_MEET_DAYS": 3650, "NOTES_DESK_GOOGLE_MEET_LIMIT": 2000}
_LOCK = threading.Lock()
_PROBE_MODELS = tuple(f"NOTES_DESK_{tier}_MODEL" for tier in ("FAST", "DETAIL", "DEEP", "VISION"))
_PROBE_TIMEOUT = 60
_HERMES_PROBE_TIMEOUT = 90
_PROBE_MAX_BYTES = 128 * 1024
_STREAM_DONE = re.compile(rb"(?m)^data:[ \t]*\[DONE\][ \t]*\r?$")
_MODELS_TIMEOUT = 20
_MODELS_MAX_BYTES = 8 * 1024 * 1024
_MODELS_MAX_PAGES = 5
_MODELS_MAX_RESULTS = 16_384
_MODELS_MAX_RESULT_BYTES = 2 * 1024 * 1024
_GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta"
_IMAGE_PROBE_TIMEOUT = 12
_IMAGE_PROBE_FIELDS = frozenset({
    "NOTES_DESK_IMAGE_PROVIDER", "NOTES_DESK_IMAGE_BASE_URL",
    "NOTES_DESK_IMAGE_API_KEY", "NOTES_DESK_IMAGE_MODEL",
})


class ConnectionConflict(ValueError):
    pass


class ProbeFailure(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _base_address(url: str) -> tuple[str, str, int, str]:
    if not url or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise ValueError("연결 주소에는 올바른 HTTP 또는 HTTPS 주소를 입력해 주세요.")
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or "?" in url or "#" in url or "%" in parsed.netloc):
            raise ValueError()
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    except ValueError:
        raise ValueError("연결 주소에는 사용자 정보나 쿼리가 없는 HTTP 또는 HTTPS 주소를 입력해 주세요.") from None
    return parsed.scheme, parsed.hostname, port, parsed.path.rstrip("/")


def _read_overrides(state_dir: Path) -> dict[str, str]:
    path = state_dir / SETTINGS_FILE
    if path.is_symlink():
        raise OSError("Invalid private connection settings path")
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(content, dict) or any(key not in _EDITABLE or not isinstance(value, str)
                                            for key, value in content.items()):
        raise ValueError("연결 설정 파일의 형식을 확인해 주세요.")
    return content


def installation_settings(env_file: Mapping[str, str], process: Mapping[str, str]) -> dict[str, str]:
    """Treat empty process credential placeholders as absent before workspace overrides."""
    baseline = {**env_file, **process}
    for key in (*SECRETS, *_LEGACY_KEYS):
        if not baseline.get(key) and env_file.get(key):
            baseline[key] = env_file[key]
    return baseline


def _resolve(baseline: Mapping[str, str], overrides: Mapping[str, str]) -> dict[str, str]:
    config = {**DEFAULTS, **baseline, **overrides}
    for name, default in DEFAULTS.items():
        if name not in overrides and not config[name]:
            config[name] = default
    if overrides.get("NOTES_DESK_FAST_MODEL", "").strip():
        for tier in ("NOTES_DESK_DETAIL_MODEL", "NOTES_DESK_DEEP_MODEL"):
            if not overrides.get(tier, "").strip() and not baseline.get(tier, "").strip():
                config[tier] = config["NOTES_DESK_FAST_MODEL"]
    if "LLM_API_KEY" not in overrides:
        config["LLM_API_KEY"] = next((config[name] for name in ("LLM_API_KEY", "OMNIROUTE_API_KEY", "OPENAI_API_KEY")
                                      if config.get(name)), "")
    if "APIFY_API_TOKEN" not in overrides:
        # APIFY_TOKEN is the name Apify's own tools use.
        config["APIFY_API_TOKEN"] = config.get("APIFY_API_TOKEN") or config.get("APIFY_TOKEN", "")
    if "NOTES_DESK_HERMES_API_KEY" not in overrides:
        if not config.get("NOTES_DESK_HERMES_API_KEY") and config["NOTES_DESK_HERMES_BASE_URL"].rstrip("/") == DEFAULT_HERMES_URL:
            config["NOTES_DESK_HERMES_API_KEY"] = config.get("API_SERVER_KEY", "")
    else:
        # The Hermes transport can otherwise fall back to its local profile key.
        config.pop("API_SERVER_KEY", None)
    if overrides.get("JEV_API_KEY") == "":
        config["NOTES_DESK_JEV_KEY_CLEARED"] = "1"
    if config.get("NOTES_DESK_JEV_PRIVATE") == "inherit":
        config["NOTES_DESK_JEV_PRIVATE"] = ""
    return config


def resolved_image_connection(config: Mapping[str, str]) -> dict[str, str]:
    """Resolve the single image-provider config used by generation and probes.

    ``omniroute`` (the default) keeps the historical behaviour of going
    through the general model API (LLM_BASE_URL / LLM_API_KEY). ``custom``
    uses the dedicated image base URL and key, falling back to the model
    API address when no dedicated address was saved.
    """
    provider = str(config.get("NOTES_DESK_IMAGE_PROVIDER") or "omniroute").strip().casefold()
    if provider not in ("omniroute", "custom"):
        provider = "omniroute"
    model = str(config.get("NOTES_DESK_IMAGE_MODEL") or DEFAULTS["NOTES_DESK_IMAGE_MODEL"]).strip()
    if provider == "custom":
        base_url = str(config.get("NOTES_DESK_IMAGE_BASE_URL") or "").strip()
        if not base_url:
            base_url = str(config.get("LLM_BASE_URL") or DEFAULTS["LLM_BASE_URL"]).strip()
        api_key = str(config.get("NOTES_DESK_IMAGE_API_KEY") or "")
    else:
        base_url = str(config.get("LLM_BASE_URL") or DEFAULTS["LLM_BASE_URL"]).strip()
        api_key = str(config.get("LLM_API_KEY") or "")
    return {"provider": provider, "base_url": base_url.rstrip("/"), "api_key": api_key, "model": model}


def effective_settings(state_dir: Path, baseline: Mapping[str, str]) -> dict[str, str]:
    """Merge installation environment and current workspace overrides for each job."""
    return _resolve(baseline, _read_overrides(state_dir))


def _public_settings(config: Mapping[str, str]) -> dict:
    values = {key: config[key] for key in DEFAULTS}
    values["NOTES_DESK_JEV"] = "1" if config["NOTES_DESK_JEV"].lower() in ("1", "true", "yes") else "0"
    values["NOTES_DESK_MONID_ENABLED"] = "1" if str(config.get("NOTES_DESK_MONID_ENABLED") or "").lower() in ("1", "true", "yes") else "0"
    for endpoint in ENDPOINTS:
        try:
            _base_address(values[endpoint])
        except ValueError:
            values[endpoint] = ""
    from notes_jev import connection_status
    jev = connection_status(config)
    private = config.get("NOTES_DESK_JEV_PRIVATE", "").strip().lower()
    values["NOTES_DESK_JEV_PRIVATE"] = ("inherit" if private in ("", "inherit") else
                                        "1" if private in ("1", "true", "yes") else "0")
    configured = {key: bool(config.get(key)) for key in SECRETS}
    configured["JEV_API_KEY"] = jev["configured"]
    return {"values": values, "configured": configured, "jev": jev}


@contextmanager
def _write_lock(state_dir: Path):
    state_dir.mkdir(parents=True, exist_ok=True)
    lock = state_dir / ".connection-settings.lock"
    with _LOCK:
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(lock, flags, 0o600), "r+b") as stream:
            if fcntl is not None:
                fcntl.flock(stream, fcntl.LOCK_EX)
            yield


def _write_overrides(state_dir: Path, overrides: Mapping[str, str]) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=state_dir, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(overrides, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(state_dir / SETTINGS_FILE)
        finally:
            temporary.unlink(missing_ok=True)


def _validated_patch(payload: dict) -> dict[str, str]:
    if not isinstance(payload, dict) or payload.keys() - {"values", "clear"}:
        raise ValueError("연결 설정 요청 형식을 확인해 주세요.")
    values, clear = payload.get("values", {}), payload.get("clear", [])
    if not isinstance(values, dict) or not isinstance(clear, list) or any(
        not isinstance(name, str) or name not in _CLEARABLE for name in clear
    ):
        raise ValueError("변경할 연결 설정을 확인해 주세요.")
    updates = dict.fromkeys(clear, "")
    for key, value in values.items():
        if key not in _EDITABLE or not isinstance(value, str) or len(value) > (8192 if key in SECRETS else 500):
            raise ValueError("연결 설정의 항목과 입력값을 확인해 주세요.")
        value = value.strip()
        if not value:
            continue
        if key in updates or re.search(r"[\x00-\x1f\x7f]", value):
            raise ValueError("하나의 설정에 유효한 값 하나만 입력해 주세요.")
        if key in SECRETS and not re.fullmatch(r"[!-~]+", value):
            raise ValueError("API 키에 공백 또는 지원하지 않는 문자가 있습니다.")
        if key in ENDPOINTS:
            *_, path = _base_address(value)
            if key == "NOTES_DESK_HERMES_BASE_URL" and not path.endswith("/v1"):
                raise ValueError("Hermes 게이트웨이 주소는 /v1로 끝나야 합니다.")
            value = value.rstrip("/")
        if key in _CHOICES and value not in _CHOICES[key]:
            raise ValueError("지원하는 연결 옵션을 선택해 주세요.")
        if key in _RANGES and (not re.fullmatch(r"[0-9]+", value) or not 1 <= int(value) <= _RANGES[key]):
            raise ValueError(f"동기화 값에는 1부터 {_RANGES[key]}까지 입력해 주세요.")
        if key == "PLAUD_LANG" and not re.fullmatch(r"[a-z]{2}", value):
            raise ValueError("녹음 언어는 ko, en처럼 두 글자로 입력해 주세요.")
        updates[key] = value
    return updates


def _apply_patch(baseline: Mapping[str, str], overrides: dict[str, str], updates: dict[str, str]) -> dict[str, str]:
    current = _resolve(baseline, overrides)
    for endpoint, secret in ENDPOINTS.items():
        if endpoint in updates:
            try:
                changed = _base_address(updates[endpoint]) != _base_address(current[endpoint])
            except ValueError:
                changed = True
            if changed:
                if current.get(secret) and secret not in updates:
                    raise ConnectionConflict("주소를 바꾸려면 해당 API 키를 새로 입력하거나 기존 키 지우기를 선택해 주세요.")
                updates.setdefault(secret, "")
        if updates.get(secret):
            # Keep a manually saved key bound to this address even if the environment changes later.
            address = updates.setdefault(endpoint, current[endpoint])
            _base_address(address)
    return {**overrides, **updates}


def _patch_settings(state_dir: Path, baseline: Mapping[str, str], payload: dict) -> dict:
    updates = _validated_patch(payload)
    with _write_lock(state_dir):
        overrides = _apply_patch(baseline, _read_overrides(state_dir), updates)
        if updates:
            _write_overrides(state_dir, overrides)
        return _public_settings(_resolve(baseline, overrides))


def _provider_body(response, sock, deadline: float, *, stream: bool, max_bytes: int) -> bytes:
    raw = bytearray()
    while len(raw) <= max_bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        if sock is not None and sock.fileno() >= 0:
            sock.settimeout(remaining)
        chunk = response.read1(min(8192, max_bytes + 1 - len(raw)))
        if not chunk:
            return bytes(raw)
        raw.extend(chunk)
        if stream and len(raw) <= max_bytes and _STREAM_DONE.search(raw):
            return bytes(raw)
    raise ProbeFailure(502, "모델 API 응답이 너무 큽니다.")


def _probe_text(raw: bytes, provider: str, content_type: str) -> tuple[str, str]:
    response_model = ""
    pieces = []
    text = raw.decode("utf-8")
    stream = provider != "hermes" and content_type != "application/json"
    finished = not stream or bool(_STREAM_DONE.search(raw))
    if not stream:
        documents = [json.loads(text)]
    else:
        documents = [
            json.loads(line[5:].strip())
            for line in text.split("\n") if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]")
        ]
    for item in documents:
        if not isinstance(item, dict) or item.get("error"):
            raise ProbeFailure(502, "모델이 테스트 요청을 완료하지 못했습니다.")
        if isinstance(item.get("model"), str) and item["model"]:
            response_model = item["model"]
        choices = item.get("choices") or []
        if not choices:
            continue
        choice = next((entry for entry in choices if entry.get("index", 0) == 0), None)
        if choice is None:
            continue
        finish = choice.get("finish_reason")
        if finish in ("error", "cancelled", "tool_calls"):
            raise ProbeFailure(502, "모델이 테스트 답변을 완료하지 못했습니다.")
        finished = finished or bool(finish)
        content = (choice.get("delta") or choice.get("message") or {}).get("content")
        if isinstance(content, str):
            pieces.append(content)
    reply = "".join(pieces).strip()
    if not reply:
        raise ProbeFailure(502, "모델이 테스트에 텍스트로 응답하지 않았습니다.")
    if not finished:
        raise ProbeFailure(502, "모델의 스트리밍 답변이 중간에 끊겼습니다.")
    return reply, response_model


def _provider_request(endpoint: str, key: str, suffix: str, *, deadline: float, max_bytes: int,
                      body: dict | None = None, headers: dict | None = None) -> tuple[bytes, str]:
    scheme, host, port, path = _base_address(endpoint)
    if key and not re.fullmatch(r"[!-~]+", key):
        raise ValueError("연결에 사용할 API 키 형식을 확인해 주세요.")
    connection = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    headers = {"Accept": "application/json", **(headers or {})}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            raise TimeoutError
        with closing(connection(host, port, timeout=timeout)) as client:
            payload = json.dumps(body).encode("utf-8") if body is not None else None
            client.request("POST" if body is not None else "GET", path + suffix, body=payload, headers=headers)
            sock = client.sock
            if sock is not None:
                sock.settimeout(max(0.001, deadline - time.monotonic()))
            with client.getresponse() as response:
                if not 200 <= response.status < 300:
                    if response.status in (401, 403):
                        raise ProbeFailure(502, f"API 인증에 실패했습니다 (HTTP {response.status}).")
                    raise ProbeFailure(502, f"모델 API가 요청에 응답하지 못했습니다 (HTTP {response.status}).")
                if (response.getheader("X-Hermes-Completed", "").casefold() == "false"
                        or response.getheader("X-Hermes-Error")):
                    raise ProbeFailure(502, "Hermes가 테스트 답변을 완료하지 못했습니다.")
                content_type = response.getheader("Content-Type", "").partition(";")[0].strip().casefold()
                raw = _provider_body(response, client.sock or getattr(getattr(response.fp, "raw", None), "_sock", None),
                                     deadline, stream=bool(body and body.get("stream")), max_bytes=max_bytes)
        return raw, content_type
    except TimeoutError:
        raise ProbeFailure(504, "모델 응답 시간이 초과되었습니다. 잠시 후 다시 시도해 주세요.") from None
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
        raise ProbeFailure(502, "모델 API에 연결하지 못했거나 유효한 응답을 받지 못했습니다.") from None


def _request_probe(endpoint: str, key: str, model: str, provider: str) -> tuple[str, str]:
    messages = [{"role": "user", "content": "Notes Desk 연결 테스트입니다. 연결 테스트에 응답했다는 짧은 한국어 문장 하나만 답해 주세요."}]
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream, application/json"}
    payload = {"model": model, "messages": messages, "stream": provider != "hermes"}
    if provider == "hermes":
        headers["X-Hermes-Session-Id"] = "notes-desk-probe-" + uuid.uuid4().hex
        messages.insert(0, {"role": "system", "content": "독립 연결 테스트입니다. 도구와 기억을 사용하지 않고 첫 질문에 짧게 답하세요."})
        payload.update(store=False, tool_choice="none")
    timeout = _HERMES_PROBE_TIMEOUT if provider == "hermes" else _PROBE_TIMEOUT
    raw, content_type = _provider_request(endpoint, key, "/chat/completions", deadline=time.monotonic() + timeout,
                                         max_bytes=_PROBE_MAX_BYTES, body=payload, headers=headers)
    try:
        return _probe_text(raw, provider, content_type)
    except (ValueError, TypeError, AttributeError):
        raise ProbeFailure(502, "모델 API가 유효한 응답을 반환하지 않았습니다.") from None


def _draft_connection(state_dir: Path, baseline: Mapping[str, str], payload: dict, *, provider: str,
                      model_field: str | None, login: str, local_admin: bool) -> tuple[str, str, str, set[str]]:
    endpoint_field = "NOTES_DESK_HERMES_BASE_URL" if provider == "hermes" else "LLM_BASE_URL"
    key_field = ENDPOINTS[endpoint_field]
    updates = _validated_patch({"values": payload.get("values", {}), "clear": payload.get("clear", [])})
    if endpoint_field not in updates or updates.keys() - {endpoint_field, key_field, model_field}:
        raise ValueError("연결 주소와 키를 확인해 주세요.")
    hermes_owner = baseline.get("NOTES_DESK_HERMES_TUTOR_LOGIN", "").strip().casefold()
    if provider == "hermes" and hermes_owner and login.strip().casefold() != hermes_owner and not local_admin and not updates.get(key_field):
        raise ProbeFailure(403, "다른 계정의 Hermes 연결을 확인하려면 API 키를 직접 입력해 주세요.")

    # Resolve a single snapshot, so this draft never sends a stored key to a different endpoint.
    overrides = _read_overrides(state_dir)
    config = _resolve(baseline, _apply_patch(baseline, overrides, updates))
    key = config.get(key_field, "")
    if provider == "hermes" and not key:
        raise ValueError("Hermes 연결을 확인하려면 API 키를 입력해 주세요.")
    credentials = {values[name] for values in (baseline, overrides, config, updates)
                   for name in (*SECRETS, *_LEGACY_KEYS) if values.get(name)}
    return config[endpoint_field], key, config[model_field] if model_field else "", credentials


def _probe_settings(state_dir: Path, baseline: Mapping[str, str], payload: dict, *, login: str, local_admin: bool) -> dict:
    if not isinstance(payload, dict) or payload.keys() - {"provider", "values", "clear", "model_field"}:
        raise ValueError("연결 테스트 요청 형식을 확인해 주세요.")
    provider = payload.get("provider")
    model_field = payload.get("model_field")
    if provider == "image":
        updates = _validated_patch({k: payload[k] for k in ("values", "clear") if k in payload})
        if updates.keys() - _IMAGE_PROBE_FIELDS or model_field is not None:
            raise ValueError("이미지 연결 설정만 입력해 주세요.")
        overrides = _apply_patch(baseline, _read_overrides(state_dir), dict(updates))
        config = _resolve(baseline, overrides)
        resolved = resolved_image_connection(config)
        if resolved["provider"] == "omniroute":
            try:
                _base_address(resolved["base_url"])
            except ValueError:
                raise ValueError("이미지 연결을 확인할 모델 API 주소를 입력해 주세요.") from None
            return {"provider": "image", "image_provider": "omniroute"}
        base_url, api_key = resolved["base_url"], resolved["api_key"]
        if not base_url:
            raise ValueError("사용자 지정 이미지 API 주소를 입력해 주세요.")
        if api_key and not re.fullmatch(r"[!-~]+", api_key):
            raise ValueError("유효한 이미지 API 키를 입력해 주세요.")
        try:
            raw, _ = _provider_request(base_url, api_key, "/models",
                                       deadline=time.monotonic() + _IMAGE_PROBE_TIMEOUT,
                                       max_bytes=_PROBE_MAX_BYTES)
            response = json.loads(raw)
            listed = response if isinstance(response, list) else (
                response.get("data") if isinstance(response, dict) else None)
            if listed is None and isinstance(response, dict):
                listed = response.get("models")
            if not isinstance(listed, list):
                raise ValueError
        except ProbeFailure as error:
            message = ("이미지 API 연결 확인 시간이 초과됐습니다." if error.status == 504
                       else "이미지 API에 연결하지 못했습니다. 주소와 이미지 API 키를 확인해 주세요.")
            raise ProbeFailure(error.status, message) from None
        except (ValueError, UnicodeError):
            raise ProbeFailure(502, "이미지 API에서 사용 가능한 모델 목록을 받지 못했습니다.") from None
        return {"provider": "image", "image_provider": "custom"}
    if provider == "gemini":
        updates = _validated_patch({k: payload[k] for k in ("values", "clear") if k in payload})
        if updates.keys() - {"GEMINI_API_KEY"} or model_field is not None:
            raise ValueError("Gemini 키만 입력해 주세요.")
        config = _resolve(baseline, {**_read_overrides(state_dir), **updates})
        key = config.get("GEMINI_API_KEY", "").strip()
        if not key or not re.fullmatch(r"[!-~]+", key):
            raise ValueError("유효한 Gemini API 키를 입력해 주세요.")
        try:
            raw, _ = _provider_request(_GEMINI_API_URL, "", "/models?pageSize=1",
                                       deadline=time.monotonic() + 12, max_bytes=_PROBE_MAX_BYTES,
                                       headers={"x-goog-api-key": key})
            response = json.loads(raw)
            if not isinstance(response, dict) or not isinstance(response.get("models"), list) or not response["models"]:
                raise ValueError
        except ProbeFailure as error:
            message = ("Gemini 연결 확인 시간이 초과됐습니다." if error.status == 504
                       else "Gemini API에 연결하지 못했습니다. 키와 Google AI Studio의 프로젝트 설정을 확인해 주세요.")
            raise ProbeFailure(error.status, message) from None
        except (ValueError, UnicodeError):
            raise ProbeFailure(502, "Gemini API에서 사용 가능한 모델 목록을 받지 못했습니다.") from None
        return {"provider": "gemini"}
    if provider == "monid":
        updates = _validated_patch({k: payload[k] for k in ("values", "clear") if k in payload})
        if updates.keys() - {"MONID_API_KEY", "NOTES_DESK_MONID_ENABLED"} or model_field is not None:
            raise ValueError("Monid 키만 입력해 주세요.")
        config = _resolve(baseline, {**_read_overrides(state_dir), **updates})
        key = config.get("MONID_API_KEY", "").strip()
        if not key or not re.fullmatch(r"[!-~]+", key):
            raise ValueError("유효한 Monid API 키를 입력해 주세요.")
        try:
            import monid_client
            connected = monid_client.probe(key)
        except Exception:
            raise ProbeFailure(502, "Monid API에 연결하지 못했습니다. 키를 확인해 주세요.") from None
        if not connected:
            raise ProbeFailure(502, "Monid API에 연결하지 못했습니다. 키를 확인해 주세요.")
        return {"provider": "monid"}
    if provider == "jev":
        from notes_jev import probe_connection
        updates = _validated_patch({k: payload[k] for k in ("values", "clear") if k in payload})
        if updates.keys() - {"JEV_API_KEY"} or model_field is not None:
            raise ValueError("JEV 키만 입력해 주세요.")
        config = _resolve(baseline, {**_read_overrides(state_dir), **updates})
        if config.get("NOTES_DESK_JEV_KEY_CLEARED") == "1" and not config.get("JEV_API_KEY"):
            raise ValueError("연결을 확인할 JEV API 키를 입력해 주세요.")
        try:
            return probe_connection(config.get("JEV_API_KEY", ""))
        except RuntimeError:
            raise ProbeFailure(502, "JEV 연결에 실패했습니다. 키와 서비스 상태를 확인해 주세요.") from None
    if provider == "model" and (model_field is None or model_field in _PROBE_MODELS):
        model_field = model_field or _PROBE_MODELS[0]
    elif provider == "hermes" and model_field in (None, "NOTES_DESK_HERMES_MODEL"):
        model_field = "NOTES_DESK_HERMES_MODEL"
    else:
        raise ValueError("테스트할 튜터 연결과 모델을 선택해 주세요.")
    endpoint, key, model, credentials = _draft_connection(state_dir, baseline, payload, provider=provider,
                                                           model_field=model_field, login=login, local_admin=local_admin)
    reply, response_model = _request_probe(endpoint, key, model, provider)

    def safe_text(value: str, limit: int) -> str:
        for secret in sorted(credentials, key=len, reverse=True):
            value = value.replace(secret, "[가림]")
        return re.sub(r"[\x00-\x1f\x7f]+", " ", value).strip()[:limit]

    result = {"provider": provider, "model": safe_text(model, 240), "reply": safe_text(reply, 800)}
    if response_model:
        result["response_model"] = safe_text(response_model, 240)
    return result


def _discover_models(state_dir: Path, baseline: Mapping[str, str], payload: dict, *, login: str, local_admin: bool) -> dict:
    if not isinstance(payload, dict) or payload.keys() - {"provider", "values", "clear"}:
        raise ValueError("모델 목록 요청 형식을 확인해 주세요.")
    provider = payload.get("provider")
    if provider not in ("model", "hermes"):
        raise ValueError("모델 목록을 불러올 연결을 선택해 주세요.")
    endpoint, key, _, credentials = _draft_connection(
        state_dir, baseline, payload, provider=provider, model_field=None, login=login, local_admin=local_admin,
    )

    def model_id(value) -> str:
        value = value.strip() if isinstance(value, str) else ""
        return value if (0 < len(value) <= 500 and value.isprintable()
                         and not any(secret in value for secret in credentials)) else ""

    models: dict[str, None] = {}
    output_bytes = 0
    truncated = False
    cursors = set()
    suffix = "/models"
    has_more = False
    deadline = time.monotonic() + _MODELS_TIMEOUT
    for _ in range(_MODELS_MAX_PAGES):
        try:
            raw, _ = _provider_request(endpoint, key, suffix, deadline=deadline, max_bytes=_MODELS_MAX_BYTES)
            page = json.loads(raw)
            rows = page.get("data") if isinstance(page, dict) else None
            if not isinstance(rows, list) or page.get("error"):
                raise ValueError()
        except ProbeFailure as error:
            raise ProbeFailure(error.status, f"{error} 모델 이름을 직접 입력할 수 있습니다.") from None
        except ValueError:
            raise ProbeFailure(502, "모델 API가 목록을 제공하지 않습니다. 모델 이름을 직접 입력할 수 있습니다.") from None
        ids = [value for row in rows if isinstance(row, dict) and (value := model_id(row.get("id")))]
        for value in ids:
            if value in models:
                continue
            size = len(json.dumps(value, ensure_ascii=False).encode("utf-8")) + 2
            if len(models) >= _MODELS_MAX_RESULTS or output_bytes + size > _MODELS_MAX_RESULT_BYTES:
                truncated = True
                break
            models[value] = None
            output_bytes += size
        has_more = page.get("has_more") is True
        if truncated or not has_more or len(models) >= _MODELS_MAX_RESULTS:
            break
        # Only an opaque cursor becomes a query parameter on the same /models endpoint.
        cursor = model_id(page.get("last_id") or page.get("next_cursor") or (ids[-1] if ids else ""))
        if not cursor or cursor in cursors or cursor.casefold().startswith(("//", "http://", "https://")):
            break
        cursors.add(cursor)
        suffix = "/models?" + urlencode({"after": cursor})
    result = {"provider": provider, "models": list(models)}
    if truncated or has_more:
        result["truncated"] = True
    return result


def is_settings_admin(baseline: Mapping[str, str], login: str, local_admin: bool) -> bool:
    admin = (baseline.get("NOTES_DESK_SETTINGS_ADMIN_LOGIN", "").strip()
             or baseline.get("NOTES_DESK_HERMES_TUTOR_LOGIN", "").strip())
    return local_admin or bool(admin and login.strip().casefold() == admin.casefold())


def service_settings(login: str, local_admin: bool, *, payload: dict | None = None,
                     write: bool = False, probe: bool = False, discover: bool = False) -> tuple[int, dict]:
    """Run inside the worker environment so status reflects the same runtime configuration."""
    import notes_engine as engine

    baseline = installation_settings(engine.load_env_map(), os.environ)
    if not is_settings_admin(baseline, login, local_admin):
        return 403, {"ok": False, "error": "연결 설정을 변경할 관리자 권한이 없습니다."}
    try:
        if discover:
            result = _discover_models(engine.STATE_DIR, baseline, payload, login=login, local_admin=local_admin)
        elif probe:
            result = _probe_settings(engine.STATE_DIR, baseline, payload, login=login, local_admin=local_admin)
        elif write:
            result = _patch_settings(engine.STATE_DIR, baseline, payload)
        else:
            result = _public_settings(effective_settings(engine.STATE_DIR, baseline))
    except ProbeFailure as error:
        return error.status, {"ok": False, "error": str(error)}
    except ConnectionConflict as error:
        return 409, {"ok": False, "error": str(error)}
    except ValueError as error:
        if isinstance(error, json.JSONDecodeError):
            return 503, {"ok": False, "error": "저장된 연결 설정을 읽지 못했습니다."}
        return 400, {"ok": False, "error": str(error)}
    except OSError:
        return 503, {"ok": False, "error": "연결 설정을 저장소에서 열지 못했습니다."}
    return 200, {"ok": True, **result}
