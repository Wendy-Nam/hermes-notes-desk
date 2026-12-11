"""Import explicitly shared Notion content into Notes Desk by link."""
from __future__ import annotations

import http.client
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime
from urllib.parse import unquote, urlencode, urlsplit

import connection_settings
import notes_engine as ne

TOKEN_KEY = "NOTES_DESK_NOTION_API_KEY"
_API_VERSION = "2026-12-01"
_MAX_RESPONSE = 8 * 1024 * 1024
_NOTION_ID = r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
_PAGE_SUFFIX = re.compile(rf"(?:^|-)(?P<id>{_NOTION_ID})$", re.IGNORECASE)
_BLOCK_ID = re.compile(_NOTION_ID, re.IGNORECASE)
_NOTION_HOSTS = {"notion.so", "www.notion.so", "notion.com", "www.notion.com", "app.notion.com"}


class NotionError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _notion_host(host: str) -> bool:
    return host in _NOTION_HOSTS or host == "notion.site" or host.endswith(".notion.site")


def is_notion_url(value: str) -> bool:
    try:
        return _notion_host(urlsplit(value).hostname or "")
    except ValueError:
        return False


def _link_ids(url: str) -> tuple[str, str]:
    if len(url) > 4096 or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise ValueError("올바른 Notion 공유 링크를 입력해 주세요.")
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not _notion_host(parsed.hostname or "")
                or parsed.username is not None or parsed.password is not None or parsed.port not in (443, None)):
            raise ValueError()
        page = _PAGE_SUFFIX.search(unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1]))
        if not page:
            raise ValueError()
        fragment = parsed.fragment
        page_id = str(uuid.UUID(page["id"]))
        block_id = str(uuid.UUID(fragment)) if _BLOCK_ID.fullmatch(fragment) else page_id
        return page_id, block_id
    except (ValueError, IndexError):
        raise ValueError("페이지 ID가 포함된 Notion 공유 링크를 입력해 주세요.") from None


def _source_url(page_id: str, block_id: str) -> str:
    page = page_id.replace("-", "")
    anchor = "#" + block_id.replace("-", "") if block_id != page_id else ""
    return f"https://www.notion.so/{page}{anchor}"


def _request(token: str, path: str, *, deadline: float) -> dict:
    with closing(http.client.HTTPSConnection("api.notion.com", timeout=12)) as conn:
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            conn.timeout = min(remaining, 12)
            conn.request("GET", "/v1" + path, headers={
                "Authorization": f"Bearer {token}", "Notion-Version": _API_VERSION,
                "Accept": "application/json",
            })
            with conn.getresponse() as response:
                status = response.status
                if status != 200:
                    messages = {
                        401: "Notion 토큰이 유효하지 않습니다. 외부 연동에서 확인해 주세요.",
                        403: "Notion 연결에 이 콘텐츠의 읽기 권한이 없습니다.",
                        404: "Notion 페이지를 찾지 못했습니다. Notion에서 이 페이지를 연결에 추가해 주세요.",
                        429: "Notion 요청 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.",
                    }
                    raise NotionError(status, messages.get(status, "Notion에서 데이터를 가져오지 못했습니다."))
                body = bytearray()
                while len(body) <= _MAX_RESPONSE:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError()
                    if conn.sock is not None:
                        conn.sock.settimeout(min(remaining, 12))
                    chunk = response.read1(64 * 1024)
                    if not chunk:
                        break
                    body.extend(chunk)
                if len(body) > _MAX_RESPONSE:
                    raise NotionError(413, "가져올 Notion 페이지가 너무 큽니다.")
                data = json.loads(body)
        except (OSError, http.client.HTTPException, ValueError) as error:
            if isinstance(error, NotionError):
                raise
            raise NotionError(502, "Notion API 응답을 읽지 못했습니다. 잠시 후 다시 시도해 주세요.") from None
    if not isinstance(data, dict):
        raise NotionError(502, "Notion API 응답 형식을 읽지 못했습니다.")
    return data


def _markdown(get, item_id: str, *, transcript: bool = False) -> tuple[str, bool]:
    include = "true" if transcript else "false"
    data = get(f"/pages/{item_id}/markdown?markdown_version=v2&include_transcript={include}")
    value = data.get("markdown")
    if not isinstance(value, str):
        raise NotionError(502, "Notion 페이지 본문을 읽지 못했습니다.")
    return value.strip(), bool(data.get("truncated"))


def _rich_title(parts: object) -> str:
    if not isinstance(parts, list):
        return ""
    return "".join(part["plain_text"] for part in parts if isinstance(part, dict)
                   and isinstance(part.get("plain_text"), str)).strip()


def _page_title(page: dict) -> str:
    if title := _rich_title(page.get("title")):
        return title
    properties = page.get("properties", {})
    if isinstance(properties, dict):
        for field in properties.values():
            if isinstance(field, dict) and field.get("type") == "title":
                return _rich_title(field.get("title"))
    return ""


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(ne.KST) if stamp.tzinfo else None
    except ValueError:
        return None


def _clean_title(value: str, fallback: str) -> str:
    return " ".join(value.split())[:250] or fallback


def _existing(conn, item_id: str) -> dict | None:
    if ne._item_deleted(conn, item_id):
        raise ValueError("이미 가져온 항목이 휴지통에 있습니다. 휴지통에서 복원해 주세요.")
    row = conn.execute("SELECT title FROM items WHERE id = ?", (item_id,)).fetchone()
    return {"item_id": item_id, "status": "unchanged", "title": row["title"]} if row else None


def _persist_page(page_id: str, title: str, text: str, series: str, created: datetime | None) -> dict:
    if not text or not re.search(r"\S", re.sub(r"<unknown\b[^>]*>", "", text)):
        raise ValueError("이 Notion 페이지에 가져올 본문이 없습니다.")
    item_id = "notion_page_" + page_id.replace("-", "")
    recorded_at = created or datetime.now(ne.KST)
    md_path = ne.STUDY_DIR / f"{recorded_at:%Y-%m-%d}_{item_id}.md"
    with closing(ne.get_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if existing := _existing(conn, item_id):
            return existing
        folder = ne.item_dir(item_id)
        meta = {
            "id": item_id, "kind": "study", "category": "study", "title": title,
            "series": series, "recorded_at": recorded_at.isoformat(timespec="seconds"),
            "chars": len(text), "source_type": "notion", "external_id": page_id,
            "source_ref": _source_url(page_id, page_id), "md_path": str(md_path),
            "recommended_template": ne.recommend_study_template(text, title=title, source_type="notion"),
        }
        fields = {key: meta[key] for key in ("title", "kind", "category", "series", "source_type", "source_ref")}
        fields.update(item_id=item_id, created=meta["recorded_at"])
        front = "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items() if value)
        writes = {
            folder / "meta.json": json.dumps(meta, ensure_ascii=False),
            folder / "raw.txt": text + "\n",
            md_path: f"---\n{front}\n---\n\n{text}\n",
        }
        previous = []
        try:
            for path, content in writes.items():
                old = path.read_bytes() if path.is_file() else None
                ne._write_note_file(path, content.encode(), mode=0o600)
                previous.append((path, old))
            ne.index_item(item_id, conn=conn)
            ne._mark_rag_dirty(conn, item_id)
            conn.commit()
        except Exception:
            for path, data in reversed(previous):
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    ne._write_note_file(path, data, mode=0o600)
            raise
    return {"item_id": item_id, "status": "imported", "title": title}


def _meeting_section(markdown: str, section: str) -> str:
    name = f"meeting-notes-section-{section}"
    match = re.search(rf"<{name}\b[^>]*>\s*(.*?)\s*</{name}>", markdown, re.DOTALL)
    return match[1].strip() if match else ""


def _section_blocks(get, block_id: str) -> str:
    """Use the documented block children endpoint when a section has no Markdown projection."""
    remaining = 30

    def render(block: dict, depth: int) -> list[str]:
        kind = block.get("type", "")
        data = block.get(kind) or {}
        if not isinstance(data, dict):
            return []
        text = _rich_title(data.get("rich_text"))
        prefix = {"heading_1": "# ", "heading_2": "## ", "heading_3": "### ", "quote": "> ",
                  "bulleted_list_item": "- ", "numbered_list_item": "1. "}.get(kind, "")
        lines = [prefix + text] if text else []
        key = block.get("id")
        if block.get("has_children") and isinstance(key, str) and _BLOCK_ID.fullmatch(key) and depth < 5:
            lines.extend(children(str(uuid.UUID(key)), depth + 1))
        return lines

    def children(key: str, depth: int) -> list[str]:
        nonlocal remaining
        lines, cursor = [], ""
        while remaining:
            remaining -= 1
            query = urlencode({"page_size": 100, **({"start_cursor": cursor} if cursor else {})})
            page = get(f"/blocks/{key}/children?{query}")
            results = page.get("results", [])
            if not isinstance(results, list):
                break
            for block in results:
                if isinstance(block, dict):
                    lines.extend(render(block, depth))
            next_cursor = page.get("next_cursor", "")
            if not page.get("has_more") or not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return lines

    block = get(f"/blocks/{block_id}")
    return "\n\n".join(render(block, 0)).strip()


def _meeting_content(get, block_id: str, data: dict) -> tuple[dict, bool]:
    children = data.get("children")
    children = children if isinstance(children, dict) else {}
    content = {}
    incomplete = False
    for section in ("summary", "notes", "transcript"):
        key = children.get(f"{section}_block_id")
        if isinstance(key, str) and _BLOCK_ID.fullmatch(key):
            key = str(uuid.UUID(key))
            try:
                markdown, truncated = _markdown(get, key, transcript=section == "transcript")
                content[section] = _meeting_section(markdown, section) or markdown
                incomplete |= truncated
            except NotionError as error:
                if error.status not in (400, 403, 404):
                    raise
                try:
                    content[section] = _section_blocks(get, key)
                except NotionError as fallback_error:
                    if fallback_error.status not in (403, 404):
                        raise
    if not content.get("summary") or not content.get("transcript"):
        try:
            markdown, truncated = _markdown(get, block_id, transcript=True)
        except NotionError as error:
            if error.status not in (400, 403, 404):
                raise
        else:
            incomplete |= truncated
            for section in ("summary", "notes", "transcript"):
                if not content.get(section):
                    content[section] = _meeting_section(markdown, section)
    transcript = content.get("transcript", "")
    if re.match(r"^\s*(?:>\s*)?[\x60*]*Transcript omitted\b", transcript, flags=re.IGNORECASE):
        content["transcript"] = ""
    return content, incomplete


def _import_meeting(get, page_id: str, block_id: str, block: dict, title: str) -> dict:
    data = block.get("meeting_notes") or block.get("transcription")
    if not isinstance(data, dict):
        raise ValueError("Notion AI 회의록을 읽지 못했습니다.")
    item_id = ne._external_recording_id("notion", block_id)
    with closing(ne.get_db()) as conn:
        if existing := _existing(conn, item_id):
            return existing
    if data.get("status") in {
        "transcription_not_started", "transcription_paused", "transcription_in_progress", "summary_in_progress",
    }:
        raise ValueError("Notion에서 아직 전사 또는 요약을 만드는 중입니다. 완료 후 다시 가져와 주세요.")
    content, incomplete = _meeting_content(get, block_id, data)
    if not any(content.values()):
        raise ValueError("가져올 회의록이 없습니다. Notion에서 요약과 스크립트의 읽기 권한을 확인해 주세요.")
    title = _clean_title(title or _rich_title(data.get("title")), "Notion AI 회의록")
    recording = data.get("recording") or {}
    event = data.get("calendar_event") or {}
    recorded = _time(recording.get("start_time"))
    ended = _time(recording.get("end_time"))
    stamp = recorded or _time(event.get("start_time")) or _time(block.get("created_time"))
    duration = ""
    if recorded and ended and ended > recorded:
        seconds = int((ended - recorded).total_seconds())
        duration = f"{seconds // 60}:{seconds % 60:02d}"
    result = ne.persist_synced_recording(
        "notion", external_id=block_id, title=title,
        recorded_at=stamp.isoformat(timespec="seconds") if stamp else "", duration=duration,
        transcript=content.get("transcript", ""), summary=content.get("summary", ""),
        details=content.get("notes", ""), source_url=_source_url(page_id, block_id),
        version=str(block.get("last_edited_time") or ""),
    )
    if result["status"] == "ignored":
        raise ValueError("이미 가져온 항목이 휴지통에 있습니다. 휴지통에서 복원해 주세요.")
    warning = ""
    if not content.get("transcript"):
        warning = "회의록을 저장했습니다. Notion에서 읽을 수 있는 스크립트를 찾지 못했습니다."
    elif incomplete:
        warning = "회의록을 저장했습니다. Notion 응답에서 일부 구간이 잘렸거나 읽기 권한이 없습니다."
    return {**result, "title": title, "warning": warning}


def ingest_notion_url(
    url: str, *, login: str, local_admin: bool, title: str = "", series: str = "", difficulty: str = "standard",
    templates: tuple[str, ...] | None = None, _on_preview=None,
) -> dict:
    """Import a page or specific AI meeting note without overwriting workspace edits."""
    config = ne.runtime_config()
    if not connection_settings.is_settings_admin(config, login, local_admin):
        raise ValueError("Notion 가져오기는 Notes Desk 관리자만 사용할 수 있습니다.")
    token = config.get(TOKEN_KEY, "").strip()
    if not token:
        raise ValueError("설정의 외부 연동에서 Notion을 먼저 연결해 주세요.")
    page_id, block_id = _link_ids(url)
    ne.ensure_dirs()
    deadline = time.monotonic() + 90

    def get(path):
        return _request(token, path, deadline=deadline)

    if _on_preview:
        _on_preview("Notion 페이지 읽는 중")
    try:
        block = get(f"/blocks/{block_id}")
    except NotionError as error:
        if error.status != 404 or page_id != block_id:
            raise
        block = {}
    if block.get("type") in ("meeting_notes", "transcription"):
        return {"ok": True, "source_type": "notion", "kind": "transcript",
                **_import_meeting(get, page_id, block_id, block, title)}

    # A non-meeting section link still refers to the containing page.
    with closing(ne.get_db()) as conn:
        result = _existing(conn, "notion_page_" + page_id.replace("-", ""))
    response = {"ok": True, "source_type": "notion", "kind": "study"}
    if result:
        return {**response, **result}
    page = get(f"/pages/{page_id}")
    raw, truncated = _markdown(get, page_id)
    title = _clean_title(title or _page_title(page), "Notion 페이지")
    result = _persist_page(page_id, title, raw, series, _time(page.get("created_time")))
    if result["status"] == "unchanged":
        return {**response, **result}
    warnings = []
    if truncated:
        warnings.append("Notion 응답이 잘렸거나 일부 하위 블록에 읽기 권한이 없습니다.")
    if templates is None:
        prefs = ne.get_workspace_preferences().get("default_study_templates")
        templates = tuple(prefs) if isinstance(prefs, list) else ("study_guide", "executive")
    if templates:
        if _on_preview:
            _on_preview("Notion 자료로 AI 노트 만드는 중")
        for template in templates:
            try:
                ne.generate_view(result["item_id"], template, difficulty=difficulty)
            except (OSError, RuntimeError, ValueError, KeyError, sqlite3.Error):
                warnings.append("원문을 저장했습니다. 생성하지 못한 AI 노트는 자료에서 다시 만들 수 있습니다.")
                break
    return {**response, **result, "warning": " ".join(warnings)}
