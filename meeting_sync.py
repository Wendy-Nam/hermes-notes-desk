"""Read-only synchronization for explicitly enabled meeting connectors."""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import ssl
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import connection_settings
import doc_ingest
import notes_engine as engine
from meeting_schedule import DEFAULT_SCHEDULE, validate_schedule

PROVIDERS = ("tiro", "callabo", "readray")
_HOSTS = {"tiro": "api.tiro.ooo", "callabo": "api.callabo.ai"}
_CODE = re.compile(r"[A-Za-z0-9_-]{1,120}\Z")
_LOCKS = {name: threading.Lock() for name in PROVIDERS}
_MAX_BODY = 8 * 1024 * 1024


class SyncError(ValueError):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def _now():
    return datetime.now(timezone.utc)


def _datetime(value):
    if not isinstance(value, str):
        return None
    try:
        time_value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return time_value.astimezone(timezone.utc) if time_value.tzinfo else None


def _load(provider):
    defaults = {"enabled": False, "workspace": "", "token": "", "lookback_days": 30,
                "schedule": dict(DEFAULT_SCHEDULE), "last_sync": {}, "scan": {}}
    path = engine.STATE_DIR / f"meeting-{provider}.json"
    if path.is_file():
        defaults.update(json.loads(path.read_text(encoding="utf-8")))
    return defaults


def _save(provider, config):
    target = engine.STATE_DIR / f"meeting-{provider}.json"
    engine._write_note_file(target, json.dumps(config, ensure_ascii=False).encode(), mode=0o600)


@contextmanager
def _lock(provider):
    if not _LOCKS[provider].acquire(blocking=False):
        raise SyncError("이 연결의 동기화가 진행 중입니다.", 409)
    try:
        directory = engine.STATE_DIR / "meeting-locks"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (directory / provider).open("a") as handle:
            if engine.fcntl is not None:
                try:
                    engine.fcntl.flock(handle, engine.fcntl.LOCK_EX | engine.fcntl.LOCK_NB)
                except BlockingIOError:
                    raise SyncError("이 연결의 동기화가 진행 중입니다.", 409) from None
            yield
    finally:
        _LOCKS[provider].release()


def _connected(provider, config):
    if provider != "readray":
        return bool(config["token"])
    from readray_sync import is_connected
    return is_connected()


def _public(provider, config):
    last = config["last_sync"]
    if last.get("status") == "running":
        try:
            with _lock(provider):
                last = {**last, "status": "error", "more": True,
                        "error": "이전 동기화가 중단되었습니다. 다시 실행하면 이어서 확인합니다."}
        except SyncError:
            pass
    return {"provider": provider, "enabled": config["enabled"], "workspace": config["workspace"],
            "lookback_days": config["lookback_days"], "schedule": config["schedule"],
            "has_token": _connected(provider, config), "last_sync": last}


def scheduling_config():
    return [_public(provider, _load(provider)) for provider in PROVIDERS]


def _update(provider, config, body):
    if not isinstance(body, dict) or body.keys() - {"enabled", "workspace", "token", "clear_token", "lookback_days", "schedule"}:
        raise SyncError("회의 연결 설정을 확인해 주세요.", 400)
    for key in ("enabled", "clear_token"):
        if key in body and type(body[key]) is not bool:
            raise SyncError("연결 상태를 확인해 주세요.", 400)
    token = body.get("token", "")
    if not isinstance(token, str) or len(token) > 4096:
        raise SyncError("API 키 형식을 확인해 주세요.", 400)
    token = token.strip()
    clear = body.get("clear_token", False)
    if token and (clear or not token.isascii() or any(not 33 <= ord(char) <= 126 for char in token)):
        raise SyncError("API 키 형식을 확인해 주세요.", 400)
    workspace = body.get("workspace", config["workspace"])
    if not isinstance(workspace, str) or workspace and not _CODE.fullmatch(workspace):
        raise SyncError("워크스페이스 식별자를 확인해 주세요.", 400)
    if provider == "readray" and (token or clear):
        raise SyncError("Readray는 계정 연결로 인증해 주세요.", 400)
    days = body.get("lookback_days", config["lookback_days"])
    if type(days) is not int or not 1 <= days <= 365:
        raise SyncError("가져올 기간은 1~365일로 설정해 주세요.", 400)
    schedule = validate_schedule(body.get("schedule", config["schedule"]))
    enabled = body.get("enabled", config["enabled"])
    new_token = token or ("" if clear else config["token"])
    if enabled and not (new_token or provider == "readray" and _connected(provider, config)):
        raise SyncError("API 키를 저장하거나 계정을 연결한 뒤 켜 주세요.", 409)
    if enabled and provider == "callabo" and not workspace:
        raise SyncError("Callabo 워크스페이스 슬러그를 입력해 주세요.", 400)
    changed = (workspace, new_token, days) != (config["workspace"], config["token"], config["lookback_days"])
    config.update(enabled=enabled, token=new_token, workspace=workspace, lookback_days=days, schedule=schedule)
    if changed:
        config["scan"] = {}


def service_settings(login, local_admin, *, operation, provider="", payload=None):
    baseline = connection_settings.installation_settings(engine.load_env_map(), os.environ)
    if not connection_settings.is_settings_admin(baseline, login, local_admin):
        return 403, {"ok": False, "error": "회의 연결을 관리할 관리자 권한이 없습니다."}
    try:
        if operation == "list":
            from scripts.google_meet_sync import connection_status

            config = engine.runtime_config()
            home = Path(os.environ.get("HERMES_HOME") or engine.DATA_DIR)
            return 200, {"ok": True, "connectors": scheduling_config(),
                         "google_meet": connection_status(engine.DB_PATH, config, home)}
        if provider not in PROVIDERS:
            raise SyncError("지원하지 않는 회의 연결입니다.", 404)
        if operation == "sync":
            config = _load(provider)
            if not config["enabled"] or not _connected(provider, config):
                raise SyncError("회의 연결을 먼저 켜고 인증해 주세요.", 409)
            return 200, {"ok": True}
        with _lock(provider):
            if operation == "update":
                config = _load(provider)
                _update(provider, config, payload)
                _save(provider, config)
            elif operation == "delete":
                if provider == "readray":
                    from readray_sync import disconnect
                    disconnect()
                (engine.STATE_DIR / f"meeting-{provider}.json").unlink(missing_ok=True)
            else:
                raise SyncError("지원하지 않는 연결 작업입니다.", 400)
        return 200, {"ok": True, "connectors": scheduling_config()}
    except SyncError as error:
        return error.status, {"ok": False, "error": str(error)}
    except (OSError, ValueError, TypeError):
        return 400, {"ok": False, "error": "회의 연결 설정이나 동기화 일정을 확인해 주세요."}


def _get(provider, path, token, deadline, **params):
    host = _HOSTS[provider]
    query = urlencode({key: value for key, value in params.items() if value is not None})
    until = min(deadline, time.monotonic() + 18)
    client = http.client.HTTPSConnection(host)
    try:
        sock = doc_ingest._connect_public(host, 443, until)
        client.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        client.sock.settimeout(max(0.01, until - time.monotonic()))
        client.request("GET", path + ("?" + query if query else ""),
                       headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        with client.getresponse() as response:
            if response.status == 429:
                retry_after = response.headers.get("Retry-After", "")
                hint = f" {retry_after}초 후 다시 시도해 주세요." if retry_after.isdigit() else " 다음 동기화에서 다시 시도합니다."
                raise SyncError("회의 앱의 API 호출 한도에 도달했습니다." + hint, 429)
            if response.status in (401, 403):
                raise SyncError("회의 앱의 키와 읽기 권한을 확인해 주세요.", response.status)
            if response.status == 404:
                raise SyncError("회의 앱에서 이 항목을 찾지 못했습니다.", 404)
            if response.status in (400, 422):
                raise SyncError("회의 앱에서 요청 형식을 처리하지 못했습니다.", 400)
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                raise SyncError("회의 앱이 올바른 응답을 반환하지 않았습니다.")
            data = bytearray()
            while True:
                remaining = until - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                if client.sock is not None:
                    client.sock.settimeout(remaining)
                block = response.read1(min(65536, _MAX_BODY + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
                if len(data) > _MAX_BODY:
                    raise SyncError("회의 앱 응답이 너무 큽니다.")
            result = json.loads(data)
            if not isinstance(result, dict):
                raise SyncError("회의 앱 응답 형식을 확인해 주세요.")
            return result
    except (OSError, ValueError, http.client.HTTPException) as error:
        if isinstance(error, SyncError):
            raise
        raise SyncError("회의 앱에서 데이터를 읽지 못했습니다. 잠시 후 다시 시도해 주세요.") from None
    finally:
        client.close()


def _cursor(value):
    if value is None or value == "":
        return None
    if isinstance(value, str) and len(value) <= 4096 and value.isprintable():
        return value
    raise SyncError("회의 앱의 페이지 응답을 읽지 못했습니다.")


def _rows(response, field):
    value = response.get(field)
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise SyncError("회의 앱 응답 형식을 확인해 주세요.")
    return value


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _object_text(value):
    return _text(value.get("content")) if isinstance(value, dict) else ""


def _vendor_link(value, host):
    value = _text(value)
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        if (parsed.scheme == "https" and parsed.hostname == host and parsed.port in (None, 443)
                and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment):
            return value
    except ValueError:
        pass
    return ""


def _record(external_id, *, title, recorded_at, transcript, summary, segments, source_url=""):
    content = {"external_id": external_id, "title": _text(title) or "제목 없는 회의",
               "recorded_at": _text(recorded_at), "transcript": transcript,
               "summary": summary, "segments": segments, "source_url": source_url}
    content["version"] = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return content


def _tiro_path(get, config):
    workspace = config["workspace"]
    if not workspace:
        workspaces = _rows(get("/v1/external/workspaces"), "workspaces")
        if len(workspaces) != 1:
            raise SyncError("Tiro 워크스페이스 GUID를 설정해 주세요. 생략하려면 키에 워크스페이스 하나만 연결되어야 합니다.", 409)
        workspace = _text(workspaces[0].get("guid"))
    if not _CODE.fullmatch(workspace):
        raise SyncError("Tiro 워크스페이스 GUID를 확인해 주세요.", 400)
    return f"/v1/external/workspaces/{workspace}/notes"


def _tiro_record(get, row):
    key = _text(row.get("guid"))
    if not _CODE.fullmatch(key):
        raise SyncError("Tiro 노트 식별자를 읽지 못했습니다.")
    source_type = row.get("sourceType")
    if source_type in ("onboarding", "webpage"):
        return None
    if source_type in ("live-voice", "recording", "offline-mode") and not _datetime(row.get("recordingEndAt")):
        return None
    path = f"/v1/external/notes/{key}"
    start = _datetime(row.get("recordingStartAt"))
    paragraphs = []
    cursor = None
    for _ in range(32):
        response = get(path + "/paragraphs", cursor=cursor, size=100)
        paragraphs.extend(_rows(response, "content"))
        next_cursor = _cursor(response.get("nextCursor"))
        if not next_cursor:
            break
        if next_cursor == cursor:
            raise SyncError("Tiro 전사 페이지가 반복되었습니다.")
        cursor = next_cursor
    else:
        raise SyncError("Tiro 전사 페이지 한도를 넘겼습니다.")
    script = []
    segments = []
    for paragraph in paragraphs:
        if paragraph.get("locked"):
            continue
        began = _datetime(paragraph.get("timeFrom"))
        ended = _datetime(paragraph.get("timeTo"))
        offset = max(0, (began - start).total_seconds()) if began and start else None
        end_offset = max(offset, (ended - start).total_seconds()) if offset is not None and ended else offset
        turns = []
        for turn in paragraph.get("diarizedSegments") or []:
            if not isinstance(turn, dict):
                continue
            text = _text(turn.get("content"))
            speaker = turn.get("speaker") or {}
            if text and isinstance(speaker, dict):
                turns.append((_text(speaker.get("personName")) or _text(speaker.get("label")), text))
        if not turns:
            text = _object_text(paragraph.get("transcript"))
            if text:
                turns.append(("", text))
        for speaker, text in turns:
            stamp = f"[{engine.format_mmss(offset)}] " if offset is not None else ""
            label = "**" + speaker.replace("*", "") + "** " if speaker else ""
            script.append(stamp + label + text)
            if offset is not None:
                segments.append({"start": offset, "end": end_offset, "text": text, "speaker": speaker})

    summaries = _rows(get(path + "/summaries"), "content")
    candidates = [entry for entry in summaries if type(entry.get("id")) is int and entry["id"] > 0]
    selected = max(candidates, key=lambda entry: _text(entry.get("createdAt")), default=None)
    summary = _object_text(get(f"{path}/summaries/{selected['id']}", format="text/markdown").get("content")) if selected else ""
    # Tiro delivers transcript turns and summaries asynchronously after a recording ends.
    last_change = _datetime(row.get("updatedAt")) or _datetime(row.get("recordingEndAt"))
    if last_change and not (script and summary) and _now() - last_change < timedelta(minutes=30):
        return None
    return _record(key, title=row.get("title"), recorded_at=row.get("recordingStartAt") or row.get("createdAt"),
                   transcript="\n\n".join(script), summary=summary, segments=segments,
                   source_url=_vendor_link(row.get("webUrl"), "tiro.ooo"))


def _callabo_summary(insights):
    insight = next((entry for entry in insights if isinstance(entry, dict) and entry.get("type") == "summary"
                    and entry.get("status") == "processed" and entry.get("value")), {})
    value = insight.get("value")
    if isinstance(value, str):
        return value.strip()
    sections = []
    for entry in value if isinstance(value, list) else ():
        if isinstance(entry, str) and entry.strip():
            sections.append(entry.strip())
        elif isinstance(entry, dict):
            heading = _text(entry.get("title"))
            lines = [_text(line) for line in entry.get("items") or [] if _text(line)]
            section = ([f"## {heading}"] if heading else []) + [f"- {line}" for line in lines]
            if section:
                sections.append("\n".join(section))
    return "\n\n".join(sections)


def _callabo_record(get, workspace, row):
    key = row.get("id")
    if type(key) is not int or not 0 < key < 2**63:
        raise SyncError("Callabo 회의 식별자를 읽지 못했습니다.")
    if row.get("status") != "processed" or row.get("is_ready") is False or row.get("is_draft"):
        return None
    result = get(f"/v2/workspaces/{workspace}/records/{key}", include="dialogs,insights")
    detail = result.get("record")
    if not isinstance(detail, dict) or detail.get("id") != key:
        raise SyncError("Callabo 회의 데이터를 읽지 못했습니다.")
    script = []
    segments = []
    for dialog in detail.get("dialogs") or []:
        if not isinstance(dialog, dict) or not (text := _text(dialog.get("text"))):
            continue
        start_ms, duration_ms = dialog.get("start_ms"), dialog.get("duration_ms")
        speaker = f"화자 {dialog['speaker_id']}" if type(dialog.get("speaker_id")) is int else ""
        label = f"**{speaker}** " if speaker else ""
        if type(start_ms) is int and start_ms >= 0:
            start = start_ms / 1000
            end = start + (max(0, duration_ms) / 1000 if type(duration_ms) is int else 0)
            segments.append({"start": start, "end": end, "text": text, "speaker": speaker})
            script.append(f"[{engine.format_mmss(start)}] {label}{text}")
        else:
            script.append(label + text)
    return _record(f"{workspace}:{key}", title=detail.get("title") or row.get("title"),
                   recorded_at=detail.get("started_at") or detail.get("recorded_at"),
                   transcript="\n\n".join(script), summary=_callabo_summary(detail.get("insights") or []), segments=segments)


def _rest_page(provider, config, cursor, since, deadline):
    def get(path, **params):
        return _get(provider, path, config["token"], deadline, **params)

    if provider == "tiro":
        response = get(_tiro_path(get, config), cursor=cursor, size=100, createdAtFrom=since.isoformat())
        return _rows(response, "content"), _cursor(response.get("nextCursor")), lambda row: _tiro_record(get, row)
    workspace = config["workspace"]
    # Callabo date filters have day precision. Retain a one-day overlap for the workspace time zone.
    response = get(f"/v2/workspaces/{workspace}/records", next_token=cursor, order="rec_date", limit=100,
                   start_date=(since - timedelta(days=1)).date().isoformat())
    return _rows(response, "items"), _cursor(response.get("next_token")), lambda row: _callabo_record(get, workspace, row)


def _sync(provider, config, limit):
    since = _datetime(config["scan"].get("since")) or (_now() - timedelta(days=config["lookback_days"]))
    cursor = config["scan"].get("cursor")
    done = set(config["scan"].get("done") or [])
    deadline = time.monotonic() + 240
    stats = {"status": "done", "at": _now().isoformat(), "imported": 0, "updated": 0, "unchanged": 0,
             "ignored": 0, "error": "", "more": False}
    config["last_sync"] = {**stats, "status": "running"}
    _save(provider, config)
    seen_cursors = set()
    processed = 0
    try:
        for _ in range(10):
            if provider == "readray":
                from readray_sync import fetch_page
                rows, next_cursor = fetch_page(config, cursor, since)
                normalize = lambda row: row
            else:
                try:
                    rows, next_cursor, normalize = _rest_page(provider, config, cursor, since, deadline)
                except SyncError as error:
                    if cursor and error.status == 400:
                        config["scan"] = {}
                        raise SyncError("동기화 페이지가 만료되었습니다. 다음 동기화에서 처음부터 확인합니다.") from None
                    raise
            for row in rows:
                identity = row.get({"tiro": "guid", "callabo": "id", "readray": "external_id"}[provider])
                if not isinstance(identity, (int, str)) or not (key := str(identity)):
                    raise SyncError("회의 앱 레코드 식별자를 읽지 못했습니다.")
                if key in done:
                    continue
                if processed >= limit or time.monotonic() >= deadline:
                    stats["more"] = True
                    return stats
                external_id = f"{config['workspace']}:{key}" if provider == "callabo" else key
                if engine.synced_recording_seen(provider, external_id):
                    outcome = "unchanged"
                else:
                    try:
                        record = normalize(row)
                    except SyncError as error:
                        if error.status != 404:
                            raise
                        record = None
                    if record and (record.get("transcript") or record.get("summary")):
                        result = engine.persist_synced_recording(provider, **record)
                        outcome = result["status"]
                        if outcome not in ("imported", "updated", "unchanged", "ignored"):
                            raise SyncError("회의 노트를 저장하지 못했습니다.")
                    else:
                        outcome = "ignored"
                stats[outcome] += 1
                processed += 1
                done.add(key)
                config["scan"] = {"since": since.isoformat(), "cursor": cursor, "done": sorted(done)}
                _save(provider, config)
            if not next_cursor:
                config["scan"] = {}
                return stats
            if next_cursor == cursor or next_cursor in seen_cursors:
                config["scan"] = {}
                raise SyncError("회의 앱 페이지가 반복되었습니다. 다음 동기화에서 처음부터 확인합니다.")
            seen_cursors.add(next_cursor)
            cursor, done = next_cursor, set()
            config["scan"] = {"since": since.isoformat(), "cursor": cursor, "done": []}
            _save(provider, config)
            if processed >= limit or time.monotonic() >= deadline:
                break
        stats["more"] = True
    except SyncError as error:
        stats.update(status="error", error=str(error), more=True)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        stats.update(status="error", error="회의 앱 내용 또는 동기화 상태를 확인해 주세요.", more=True)
    finally:
        config["last_sync"] = stats
        _save(provider, config)
    return stats


def run_sync(provider, limit=25):
    if provider not in PROVIDERS:
        return {"status": "error", "error": "지원하지 않는 회의 연결입니다."}
    try:
        with _lock(provider):
            config = _load(provider)
            if not config["enabled"] or not _connected(provider, config):
                return {"status": "disabled", "error": ""}
            return _sync(provider, config, min(100, max(1, int(limit))))
    except SyncError as error:
        return {"status": "busy" if error.status == 409 else "error", "error": str(error)}
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        return {"status": "error", "error": "회의 동기화 상태를 읽거나 저장하지 못했습니다."}
