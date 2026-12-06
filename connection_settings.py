"""Private workspace connection overrides and redacted settings API data."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from collections.abc import Mapping
from contextlib import contextmanager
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


class ConnectionConflict(ValueError):
    pass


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


def _patch_settings(state_dir: Path, baseline: Mapping[str, str], payload: dict) -> dict:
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
    with _write_lock(state_dir):
        overrides = _read_overrides(state_dir)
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
        if updates:
            overrides.update(updates)
            _write_overrides(state_dir, overrides)
        return _public_settings(_resolve(baseline, overrides))


def service_settings(login: str, local_admin: bool, *, payload: dict | None = None, write: bool = False) -> tuple[int, dict]:
    """Run inside the worker environment so status reflects the same runtime configuration."""
    import notes_engine as engine

    baseline = installation_settings(engine.load_env_map(), os.environ)
    admin = (baseline.get("NOTES_DESK_SETTINGS_ADMIN_LOGIN", "").strip()
             or baseline.get("NOTES_DESK_HERMES_TUTOR_LOGIN", "").strip())
    if not local_admin and not (admin and login.strip().casefold() == admin.casefold()):
        return 403, {"ok": False, "error": "연결 설정을 변경할 관리자 권한이 없습니다."}
    try:
        result = (_patch_settings(engine.STATE_DIR, baseline, payload) if write
                  else _public_settings(effective_settings(engine.STATE_DIR, baseline)))
    except ConnectionConflict as error:
        return 409, {"ok": False, "error": str(error)}
    except ValueError as error:
        if isinstance(error, json.JSONDecodeError):
            return 503, {"ok": False, "error": "저장된 연결 설정을 읽지 못했습니다."}
        return 400, {"ok": False, "error": str(error)}
    except OSError:
        return 503, {"ok": False, "error": "연결 설정을 저장소에서 열지 못했습니다."}
    return 200, {"ok": True, **result}
