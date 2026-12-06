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
from urllib.parse import urlsplit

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
    "NOTES_DESK_FAST_MODEL": "omh-gemini-4-argon",
    "NOTES_DESK_DETAIL_MODEL": "omh-gemini-4-argon",
    "NOTES_DESK_DEEP_MODEL": "role-reason",
    "NOTES_DESK_VISION_MODEL": "omh-gemini-4-argon",
    "NOTES_DESK_IMAGE_MODEL": "gpt-image-2",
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
    "NOTES_DESK_GOOGLE_MEET_PROVIDER": "auto",
    "NOTES_DESK_GOOGLE_MEET_SOURCE": "auto",
    "NOTES_DESK_GOOGLE_MEET_DAYS": "14",
    "NOTES_DESK_GOOGLE_MEET_LIMIT": "200",
    **dict.fromkeys(COMPOSIO_ACCOUNTS, ""),
}
SECRETS = ("LLM_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "NOTES_DESK_HERMES_API_KEY", "COMPOSIO_API_KEY")
_LEGACY_KEYS = ("OMNIROUTE_API_KEY", "OPENAI_API_KEY", "API_SERVER_KEY")
ENDPOINTS = {"LLM_BASE_URL": "LLM_API_KEY", "NOTES_DESK_HERMES_BASE_URL": "NOTES_DESK_HERMES_API_KEY"}
_CLEARABLE = {*SECRETS, *COMPOSIO_ACCOUNTS, "OPENAI_EMBEDDING_MODEL", "NOTES_DESK_HERMES_DISPLAY_NAME", "PLAUD_LANG"}
_EDITABLE = set(DEFAULTS) | set(SECRETS)
_CHOICES = {
    "NOTES_DESK_TUTOR_BACKEND": ("model", "hermes"),
    "NOTES_DESK_JEV": ("0", "1"),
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
    if "LLM_API_KEY" not in overrides:
        config["LLM_API_KEY"] = next((config[name] for name in ("LLM_API_KEY", "OMNIROUTE_API_KEY", "OPENAI_API_KEY")
                                      if config.get(name)), "")
    if "NOTES_DESK_HERMES_API_KEY" not in overrides:
        if not config.get("NOTES_DESK_HERMES_API_KEY") and config["NOTES_DESK_HERMES_BASE_URL"].rstrip("/") == DEFAULT_HERMES_URL:
            config["NOTES_DESK_HERMES_API_KEY"] = config.get("API_SERVER_KEY", "")
    else:
        # The Hermes transport can otherwise fall back to its local profile key.
        config.pop("API_SERVER_KEY", None)
    return config


def effective_settings(state_dir: Path, baseline: Mapping[str, str]) -> dict[str, str]:
    """Merge installation environment and current workspace overrides for each job."""
    return _resolve(baseline, _read_overrides(state_dir))


def _public_settings(config: Mapping[str, str]) -> dict:
    values = {key: config[key] for key in DEFAULTS}
    values["NOTES_DESK_JEV"] = "1" if config["NOTES_DESK_JEV"].lower() in ("1", "true", "yes") else "0"
    for endpoint in ENDPOINTS:
        try:
            _base_address(values[endpoint])
        except ValueError:
            values[endpoint] = ""
    return {"values": values, "configured": {key: bool(config.get(key)) for key in SECRETS}}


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


def _probe_chunks(response, sock, deadline: float) -> bytes:
    raw = bytearray()
    while len(raw) <= _PROBE_MAX_BYTES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        if sock is not None and sock.fileno() >= 0:
            sock.settimeout(remaining)
        chunk = response.read1(min(8192, _PROBE_MAX_BYTES + 1 - len(raw)))
        if not chunk:
            return bytes(raw)
        raw.extend(chunk)
        if len(raw) <= _PROBE_MAX_BYTES and _STREAM_DONE.search(raw):
            return bytes(raw)
    raise ProbeFailure(502, "모델의 테스트 응답이 너무 큽니다.")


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


def _request_probe(endpoint: str, key: str, model: str, provider: str) -> tuple[str, str]:
    scheme, host, port, path = _base_address(endpoint)
    if key and not re.fullmatch(r"[!-~]+", key):
        raise ValueError("테스트에 사용할 API 키 형식을 확인해 주세요.")
    connection = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    messages = [{"role": "user", "content": "Notes Desk 연결 테스트입니다. 연결 테스트에 응답했다는 짧은 한국어 문장 하나만 답해 주세요."}]
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream, application/json"}
    payload = {"model": model, "messages": messages, "stream": provider != "hermes"}
    if provider == "hermes":
        headers["X-Hermes-Session-Id"] = "notes-desk-probe-" + uuid.uuid4().hex
        messages.insert(0, {"role": "system", "content": "독립 연결 테스트입니다. 도구와 기억을 사용하지 않고 첫 질문에 짧게 답하세요."})
        payload.update(store=False, tool_choice="none")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    timeout = _HERMES_PROBE_TIMEOUT if provider == "hermes" else _PROBE_TIMEOUT
    deadline = time.monotonic() + timeout
    try:
        with closing(connection(host, port, timeout=timeout)) as client:
            client.request("POST", path + "/chat/completions", body=json.dumps(payload).encode("utf-8"), headers=headers)
            sock = client.sock
            if sock is not None:
                sock.settimeout(max(0.001, deadline - time.monotonic()))
            with client.getresponse() as response:
                if not 200 <= response.status < 300:
                    if response.status in (401, 403):
                        raise ProbeFailure(502, f"API 인증에 실패했습니다 (HTTP {response.status}).")
                    raise ProbeFailure(502, f"모델 연결 테스트에 실패했습니다 (HTTP {response.status}).")
                if (response.getheader("X-Hermes-Completed", "").casefold() == "false"
                        or response.getheader("X-Hermes-Error")):
                    raise ProbeFailure(502, "Hermes가 테스트 답변을 완료하지 못했습니다.")
                content_type = response.getheader("Content-Type", "").partition(";")[0].strip().casefold()
                raw = _probe_chunks(response, client.sock or getattr(getattr(response.fp, "raw", None), "_sock", None), deadline)
        return _probe_text(raw, provider, content_type)
    except TimeoutError:
        raise ProbeFailure(504, "모델 응답 시간이 초과되었습니다. 잠시 후 다시 시도해 주세요.") from None
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
        raise ProbeFailure(502, "모델 API에 연결하지 못했거나 유효한 응답을 받지 못했습니다.") from None


def _probe_settings(state_dir: Path, baseline: Mapping[str, str], payload: dict, *, login: str, local_admin: bool) -> dict:
    if not isinstance(payload, dict) or payload.keys() - {"provider", "values", "clear", "model_field"}:
        raise ValueError("연결 테스트 요청 형식을 확인해 주세요.")
    provider = payload.get("provider")
    model_field = payload.get("model_field")
    if provider == "model" and (model_field is None or model_field in _PROBE_MODELS):
        endpoint_field, model_field = "LLM_BASE_URL", model_field or _PROBE_MODELS[0]
    elif provider == "hermes" and model_field in (None, "NOTES_DESK_HERMES_MODEL"):
        endpoint_field, model_field = "NOTES_DESK_HERMES_BASE_URL", "NOTES_DESK_HERMES_MODEL"
    else:
        raise ValueError("테스트할 튜터 연결과 모델을 선택해 주세요.")
    key_field = ENDPOINTS[endpoint_field]
    updates = _validated_patch({"values": payload.get("values", {}), "clear": payload.get("clear", [])})
    if endpoint_field not in updates or updates.keys() - {endpoint_field, key_field, model_field}:
        raise ValueError("테스트할 연결 주소와 모델을 확인해 주세요.")
    hermes_owner = baseline.get("NOTES_DESK_HERMES_TUTOR_LOGIN", "").strip().casefold()
    if provider == "hermes" and hermes_owner and login.strip().casefold() != hermes_owner and not local_admin and not updates.get(key_field):
        raise ProbeFailure(403, "다른 계정의 Hermes 연결을 테스트하려면 API 키를 직접 입력해 주세요.")

    # Resolve the draft against one source snapshot. Never write or reuse a key on a different address.
    overrides = _read_overrides(state_dir)
    config = _resolve(baseline, _apply_patch(baseline, overrides, updates))
    key, model = config.get(key_field, ""), config[model_field]
    if provider == "hermes" and not key:
        raise ValueError("Hermes 연결을 테스트하려면 API 키를 입력해 주세요.")
    reply, response_model = _request_probe(config[endpoint_field], key, model, provider)
    credentials = {values[name] for values in (baseline, overrides, config, updates)
                   for name in (*SECRETS, *_LEGACY_KEYS) if values.get(name)}

    def safe_text(value: str, limit: int) -> str:
        for secret in sorted(credentials, key=len, reverse=True):
            value = value.replace(secret, "[가림]")
        return re.sub(r"[\x00-\x1f\x7f]+", " ", value).strip()[:limit]

    result = {"provider": provider, "model": safe_text(model, 240), "reply": safe_text(reply, 800)}
    if response_model:
        result["response_model"] = safe_text(response_model, 240)
    return result


def service_settings(login: str, local_admin: bool, *, payload: dict | None = None,
                     write: bool = False, probe: bool = False) -> tuple[int, dict]:
    """Run inside the worker environment so status reflects the same runtime configuration."""
    import notes_engine as engine

    baseline = installation_settings(engine.load_env_map(), os.environ)
    admin = (baseline.get("NOTES_DESK_SETTINGS_ADMIN_LOGIN", "").strip()
             or baseline.get("NOTES_DESK_HERMES_TUTOR_LOGIN", "").strip())
    if not local_admin and not (admin and login.strip().casefold() == admin.casefold()):
        return 403, {"ok": False, "error": "연결 설정을 변경할 관리자 권한이 없습니다."}
    try:
        if probe:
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
