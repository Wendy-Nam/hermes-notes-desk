#!/usr/bin/env python3
"""Collect already-generated Google Meet summaries and scripts in Notes Desk."""

from __future__ import annotations

import argparse
from collections import Counter, deque
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


MEET_URL = "https://meet.googleapis.com/v2"
DRIVE_URL = "https://www.googleapis.com/drive/v3"
DOCS_URL = "https://docs.googleapis.com/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_FOLDER = "application/vnd.google-apps.folder"
GOOGLE_DOC = "application/vnd.google-apps.document"
GOOGLE_SHORTCUT = "application/vnd.google-apps.shortcut"
FOLDER_QUERY = "(name = 'Google Meet' or name = 'Meet Recordings' or name = 'Legacy Meet Recordings')"
DOCUMENT_ID = re.compile(r"[A-Za-z0-9_-]{1,200}\Z")
CONFERENCE_NAME = re.compile(r"conferenceRecords/[A-Za-z0-9_-]{1,200}\Z")
TRANSCRIPT_LABEL = re.compile(r"transcripts?|transcripci[oó]n|transcri[çc][aã]o|스크립트|전사|녹취|文字起こし|转录|轉錄", re.I)
SUMMARY_LABEL = re.compile(r"gemini|제미나이|\bnotes?\b|\bsummary\b|요약|회의록|회의\s*(?:노트|메모)|會議記錄|会議メモ", re.I)
SCRIPT_SECTION = re.compile(r"(?:스크립트|원본\s*스크립트|회의\s*스크립트|전사(?:록|본)?|녹취(?:록|본)?|(?:meeting\s+)?(?:transcripts?|script)|transcripci[oó]n|transcri[çc][aã]o|文字起こし|转录|轉錄)", re.I)
SUMMARY_SECTION = re.compile(r"(?:회의록|회의\s*(?:메모|노트|요약)|요약|(?:meeting\s+)?notes?|summary|notes?\s+by\s+gemini|gemini\s+notes?|제미나이\s*회의록|會議記錄|会議メモ)", re.I)
HEADINGS = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$", re.M)
PROJECTION_VERSION = 1


class SyncError(Exception):
    """A safe error message that can appear in scheduled job logs."""


class ConfigurationError(SyncError):
    pass


class RemoteError(SyncError):
    def __init__(self, service: str, status: int):
        self.service = service
        self.status = status
        super().__init__(f"{service} returned HTTP {status}.")


def remote_json(url, service, *, headers=None, body=None):
    headers = {"Accept": "application/json", **(headers or {})}
    if isinstance(body, dict):
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    try:
        with urlopen(Request(url, headers=headers, data=body), timeout=35) as response:
            value = json.load(response)
    except HTTPError as exc:
        raise RemoteError(service, exc.code) from None
    except (URLError, TimeoutError, ValueError, UnicodeError):
        raise SyncError(f"{service} could not return JSON.") from None
    if not isinstance(value, dict):
        raise SyncError(f"{service} returned an invalid response.")
    return value


def google_oauth_reader(config, home):
    token = config.get("NOTES_DESK_GOOGLE_ACCESS_TOKEN", "")
    if not token:
        path = Path(config.get("NOTES_DESK_GOOGLE_TOKEN_FILE") or home / "google_token.json").expanduser()
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            refresh = saved.get("refresh_token")
            oauth_client = saved
            if refresh and not (saved.get("client_id") and saved.get("client_secret")):
                client_path = Path(config.get("NOTES_DESK_GOOGLE_CLIENT_FILE") or home / "google_client_secret.json").expanduser()
                client = json.loads(client_path.read_text(encoding="utf-8"))
                oauth_client = client.get("installed") or client.get("web") or client
            if refresh:
                client_id = oauth_client.get("client_id")
                client_secret = oauth_client.get("client_secret")
                if not client_id or not client_secret:
                    raise ConfigurationError("Google OAuth client ID or client secret is missing.")
                form = urlencode({"grant_type": "refresh_token", "refresh_token": refresh,
                                  "client_id": client_id, "client_secret": client_secret}).encode()
                saved = remote_json(TOKEN_URL, "Google OAuth", headers={"Content-Type": "application/x-www-form-urlencoded"}, body=form)
            token = saved.get("access_token") or saved.get("token")
        except (AttributeError, OSError, ValueError):
            raise ConfigurationError("Set NOTES_DESK_GOOGLE_TOKEN_FILE to a Google Workspace OAuth token JSON file.") from None
    if not isinstance(token, str) or not token:
        raise ConfigurationError("Google OAuth did not return an access token.")

    def read(url, service):
        return remote_json(url, service, headers={"Authorization": f"Bearer {token}"})

    return read


def proxy_result(payload):
    if not isinstance(payload, dict):
        raise SyncError("Composio returned an invalid proxy response.")
    if payload.get("successful") is False:
        raise RemoteError("Composio workspace connection", 403)
    proxy = payload["data"] if "successful" in payload and isinstance(payload.get("data"), dict) else payload
    status = proxy.get("status") or proxy.get("status_code")
    if isinstance(status, str) and status.isdigit():
        status = int(status)
    if not isinstance(status, int):
        raise SyncError("Composio did not return an upstream status.")
    if not 200 <= status < 300:
        raise RemoteError("Google Workspace via Composio", status)
    data = proxy.get("data") or proxy.get("body") or {}
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise SyncError("Composio did not return the complete upstream JSON.") from None
    if not isinstance(data, dict):
        raise SyncError("Composio did not return the complete upstream JSON.")
    return data


def composio_reader(config, home):
    helper = Path(config.get("NOTES_DESK_HERMES_MCP_HELPER") or home / "scripts/work_mcp.py").expanduser()
    if helper.is_file():
        try:
            spec = importlib.util.spec_from_file_location("notes_desk_hermes_work_mcp", helper)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            client = module.get_client(timeout=30)
        except Exception:
            raise SyncError("The configured Hermes Composio MCP helper could not connect.") from None

        def read(url, service):
            toolkit = {"meet": "googlemeet", "drive": "googledrive", "docs": "googledocs"}[service]
            if service == "docs":
                toolkit = config.get("NOTES_DESK_COMPOSIO_DOCS_TOOLKIT", "googledrive")
            try:
                error, payload = client.call_raw("COMPOSIO_PROXY_EXECUTE", {
                    "toolkit_slug": toolkit, "endpoint": url, "method": "GET",
                }, retries=1)
            except Exception:
                raise SyncError("The Hermes Composio MCP proxy could not complete a Google Workspace read.") from None
            if error:
                raise RemoteError(f"Hermes Composio {toolkit} connection", 403)
            return proxy_result(payload)

        return read

    key = config.get("COMPOSIO_API_KEY", "")
    if not key:
        raise ConfigurationError("Configure the Hermes Composio MCP helper or COMPOSIO_API_KEY with connected account IDs.")

    def read(url, service):
        account = config.get(f"NOTES_DESK_COMPOSIO_{service.upper()}_ACCOUNT_ID")
        if service == "docs" and not account:
            account = config.get("NOTES_DESK_COMPOSIO_DRIVE_ACCOUNT_ID")
        if not account:
            raise RemoteError(f"Composio {service} connected account", 403)
        body = {"connected_account_id": account, "method": "GET", "endpoint": url}
        if config.get("NOTES_DESK_COMPOSIO_USER_ID"):
            body["user_id"] = config["NOTES_DESK_COMPOSIO_USER_ID"]
        return proxy_result(remote_json("https://backend.composio.dev/api/v3.1/tools/execute/proxy", "Composio",
                                        headers={"x-api-key": key}, body=body))

    return read


def pages(reader, base_url, service, field, **params):
    tokens = set()
    while True:
        url = f"{base_url}?{urlencode(params)}" if params else base_url
        result = reader(url, service)
        rows = result.get(field, [])
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise SyncError(f"Google {service} returned an invalid {field} list.")
        yield from rows
        token = result.get("nextPageToken")
        if not token:
            return
        if not isinstance(token, str) or token in tokens:
            raise SyncError(f"Google {service} returned an invalid page token.")
        tokens.add(token)
        params["pageToken"] = token


@dataclass(frozen=True)
class Candidate:
    document: str
    created_at: str
    artifact: str = ""
    kind: str = ""
    version: str = ""
    conference: str = ""
    ended_at: str = ""


def meet_documents(reader, since, *, allow_unavailable_smart_notes):
    checked_smart_notes = True
    conferences = pages(reader, f"{MEET_URL}/conferenceRecords", "meet", "conferenceRecords", pageSize=100,
                        filter=f'end_time >= "{since}"')
    for conference in conferences:
        name = conference.get("name", "")
        if not CONFERENCE_NAME.fullmatch(name) or not conference.get("endTime"):
            continue
        for key, kind in (("transcripts", "transcript"), ("smartNotes", "summary")):
            if key == "smartNotes" and not checked_smart_notes:
                continue
            try:
                items = list(pages(reader, f"{MEET_URL}/{name}/{key}", "meet", key, pageSize=100))
            except RemoteError as exc:
                if key != "smartNotes" or not allow_unavailable_smart_notes or exc.status not in (403, 404):
                    raise
                checked_smart_notes = False
                continue
            for item in items:
                doc = (item.get("docsDestination") or {}).get("document", "")
                if item.get("state") == "FILE_GENERATED" and DOCUMENT_ID.fullmatch(doc):
                    yield Candidate(doc, conference.get("startTime", ""), item.get("name", ""), kind, conference=name,
                                    ended_at=conference.get("endTime", ""))


def drive_documents(reader, since, folders):
    list_url = f"{DRIVE_URL}/files"
    if not folders:
        candidates = pages(reader, list_url, "drive", "files", pageSize=100, fields="nextPageToken,files(id)",
                           q=f"trashed=false and mimeType='{GOOGLE_FOLDER}' and {FOLDER_QUERY}")
        folders = [row["id"] for row in candidates if DOCUMENT_ID.fullmatch(row.get("id", ""))]
    queue = deque((ident, 0) for ident in folders)
    visited = set()
    while queue:
        folder, depth = queue.popleft()
        if folder in visited or depth > 3:
            continue
        visited.add(folder)
        mime_query = f"mimeType='{GOOGLE_FOLDER}' or mimeType='{GOOGLE_SHORTCUT}' or (mimeType='{GOOGLE_DOC}' and modifiedTime >= '{since}')"
        matches = pages(reader, list_url, "drive", "files", pageSize=100, orderBy="modifiedTime desc",
                        fields="nextPageToken,files(id,name,mimeType,createdTime,modifiedTime,version,shortcutDetails)",
                        q=f"trashed=false and '{folder}' in parents and ({mime_query})")
        for row in matches:
            ident = row.get("id", "")
            mime = row.get("mimeType")
            is_shortcut = mime == GOOGLE_SHORTCUT
            if is_shortcut:
                target = row.get("shortcutDetails") or {}
                ident = target.get("targetId", "")
                mime = target.get("targetMimeType")
            if not DOCUMENT_ID.fullmatch(ident):
                continue
            if mime == GOOGLE_FOLDER:
                queue.append((ident, depth + 1))
            elif mime == GOOGLE_DOC:
                if is_shortcut:
                    fields = urlencode({"fields": "name,createdTime,modifiedTime,version,trashed", "supportsAllDrives": "true"})
                    try:
                        row = reader(f"{list_url}/{ident}?{fields}", "drive")
                    except RemoteError as exc:
                        if exc.status in (403, 404):
                            continue
                        raise
                    if row.get("trashed") or row.get("modifiedTime", "") < since:
                        continue
                label = row.get("name", "")
                kind = "transcript" if TRANSCRIPT_LABEL.search(label) else "summary" if SUMMARY_LABEL.search(label) else ""
                version = str(row.get("version") or row.get("modifiedTime") or "")
                yield Candidate(ident, row.get("createdTime", ""), kind=kind, version=version)


def read_text(elements):
    """Walk Google Docs paragraphs, tables and table-of-contents text in order."""
    out = []
    for element in elements:
        if "paragraph" in element:
            paragraph = element["paragraph"]
            text = "".join(
                piece.get("textRun", {}).get("content", "")
                or piece.get("person", {}).get("personProperties", {}).get("name", "")
                or piece.get("richLink", {}).get("richLinkProperties", {}).get("title", "")
                for piece in paragraph.get("elements", [])
            )
            style = paragraph.get("paragraphStyle", {}).get("namedStyleType", "")
            heading = re.fullmatch(r"HEADING_([1-6])", style)
            if heading and text.strip():
                text = f"{'#' * int(heading[1])} {text.lstrip()}"
            out.append(text)
        elif "table" in element:
            for row in element["table"].get("tableRows", []):
                cells = [read_text(cell.get("content", [])).strip() for cell in row.get("tableCells", [])]
                out.append("\t".join(cells) + "\n")
        elif "tableOfContents" in element:
            out.append(read_text(element["tableOfContents"].get("content", [])))
    return "".join(out)


def document_tabs(tabs):
    for tab in tabs:
        label = tab.get("tabProperties", {}).get("title", "")
        body = tab.get("documentTab", {}).get("body", {})
        content = read_text(body.get("content", [])).strip()
        if content:
            yield label, content
        yield from document_tabs(tab.get("childTabs", []))


@dataclass(frozen=True)
class Material:
    candidate: Candidate
    title: str
    text: str
    kinds: tuple[str, ...]
    brief: str = ""
    script: str = ""


def section_kind(label):
    label = re.sub(r"^[^\w]+|[*_`]+", "", label).strip()
    if SCRIPT_SECTION.fullmatch(label):
        return "transcript"
    if SUMMARY_SECTION.fullmatch(label):
        return "summary"
    return ""


def split_archived_material(text, kind_hint=""):
    """Find real section boundaries. Child headings such as time markers stay intact."""
    boundaries = []
    for heading in HEADINGS.finditer(text):
        role = section_kind(heading[2])
        if not role:
            continue
        if boundaries and (boundaries[-1][0] == role or (
            boundaries[-1][0] == "transcript" and len(heading[1]) > len(boundaries[-1][1][1])
        )):
            continue
        boundaries.append((role, heading))
    sections = {"summary": [], "transcript": []}
    for idx, (role, heading) in enumerate(boundaries):
        end = boundaries[idx + 1][1].start() if idx + 1 < len(boundaries) else len(text)
        content = text[heading.end():end].strip()
        if not content:
            continue
        # Meet sometimes generates an empty tab with an availability explanation.
        if role == "transcript" and re.search(r"(?i)^(?:스크립트가 생성되지 않았습니다|전사록이 없습니다|transcript (?:is unavailable|was not generated))\b", content.lstrip("# ")):
            continue
        sections[role].append(content)
    if not boundaries and kind_hint in sections and text.strip():
        sections[kind_hint].append(text.strip())
    return "\n\n".join(sections["summary"]), "\n\n".join(sections["transcript"])


def fetch_material(reader, candidate):
    url = f"{DOCS_URL}/documents/{candidate.document}?includeTabsContent=true"
    source = reader(url, "docs")
    title = " ".join(source.get("title", "").split()) or "Google Meet"
    sections = list(document_tabs(source.get("tabs", [])))
    if not sections:
        body = read_text(source.get("body", {}).get("content", [])).strip()
        if body:
            sections = [("", body)]
    if not sections:
        return None
    captured_sections = [f"## {' '.join(label.split())}\n\n{content}" if label else content for label, content in sections]
    text = "\n\n".join(captured_sections)
    title_role = section_kind(re.split(r"\s+[-—–]\s+", title)[-1])
    document_hint = title_role or (candidate.kind if candidate.artifact else "")
    projection = [split_archived_material(section, document_hint if len(sections) == 1 else "")
                  for section in captured_sections]
    brief = "\n\n".join(summary for summary, _ in projection if summary)
    script = "\n\n".join(transcript for _, transcript in projection if transcript)
    if len(sections) == 1 and document_hint and not any(section_kind(heading[2]) for heading in HEADINGS.finditer(text)):
        role_label = "회의록" if document_hint == "summary" else "스크립트"
        text = f"## {role_label}\n\n{text}"
    kinds = tuple(kind for kind, value in (("summary", brief), ("transcript", script)) if value)
    return Material(candidate, title, text, kinds, brief, script) if kinds else None


def content_digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def saved_versions(db_path):
    if not db_path.is_file():
        return {}
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(google_meet_artifacts)")}
        if "projection_version" not in columns:
            return {}
        return dict(conn.execute("""
            SELECT a.document_id, CASE WHEN EXISTS (SELECT 1 FROM deleted_items d WHERE d.id=a.item_id)
                THEN NULL WHEN a.projection_version >= ? THEN a.source_version ELSE '' END
            FROM google_meet_artifacts a
            WHERE EXISTS (SELECT 1 FROM items i WHERE i.id=a.item_id)
               OR EXISTS (SELECT 1 FROM deleted_items d WHERE d.id=a.item_id)
        """, (PROJECTION_VERSION,)))


def ensure_artifact_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS google_meet_artifacts (
        document_id TEXT PRIMARY KEY, item_id TEXT NOT NULL UNIQUE, content_hash TEXT NOT NULL,
        source_version TEXT NOT NULL DEFAULT '', projection_version INTEGER NOT NULL DEFAULT 0,
        brief_hash TEXT NOT NULL DEFAULT '', script_hash TEXT NOT NULL DEFAULT ''
    )""")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(google_meet_artifacts)")}
    for name, definition in (
        ("source_version", "TEXT NOT NULL DEFAULT ''"), ("projection_version", "INTEGER NOT NULL DEFAULT 0"),
        ("brief_hash", "TEXT NOT NULL DEFAULT ''"), ("script_hash", "TEXT NOT NULL DEFAULT ''"),
    ):
        if name not in columns:
            conn.execute(f"ALTER TABLE google_meet_artifacts ADD COLUMN {name} {definition}")


def conference_targets(ne, candidates):
    """Bind authoritative Meet identities to one original document without replacing legacy notes."""
    groups = {}
    for candidate in candidates:
        if CONFERENCE_NAME.fullmatch(candidate.conference):
            groups.setdefault(candidate.conference, []).append(candidate)
    if not groups and not ne.DB_PATH.is_file():
        return {}
    with closing(ne.get_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if groups:
            ensure_artifact_table(conn)
            conn.execute("""CREATE TABLE IF NOT EXISTS google_meet_conferences (
                conference_id TEXT PRIMARY KEY, primary_document TEXT NOT NULL
            )""")
            conn.execute("""CREATE TABLE IF NOT EXISTS google_meet_conference_docs (
                document_id TEXT PRIMARY KEY, conference_id TEXT NOT NULL
            )""")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='google_meet_conference_docs'").fetchone():
            return {}
        stored = {}
        legacy = {}
        if groups:
            for doc, item, complete, linked in conn.execute("""
                SELECT a.document_id, a.item_id, a.brief_hash != '' AND a.script_hash != '', d.conference_id
                FROM google_meet_artifacts a LEFT JOIN google_meet_conference_docs d ON a.document_id=d.document_id
                WHERE a.item_id IN (SELECT id FROM items) OR a.item_id IN (SELECT id FROM deleted_items)
            """):
                stored[doc] = complete
                if linked or not DOCUMENT_ID.fullmatch(doc) or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", item):
                    continue
                try:
                    path = ne.ITEMS_DIR / item / "meta.json"
                    meta = json.loads(path.read_text(encoding="utf-8"))
                    conference = "/".join(meta.get("google_meet_artifact", "").split("/")[:2])
                except (OSError, ValueError, AttributeError):
                    continue
                if conference in groups and meta.get("source_type") == "google_meet":
                    legacy.setdefault(conference, []).append(doc)
        for conference, members in groups.items():
            ordered = sorted(members, key=lambda row: (row.kind != "summary", row.document))
            documents = list(dict.fromkeys([*(row.document for row in ordered), *sorted(legacy.get(conference, []))]))
            existing = [doc for doc in documents if doc in stored]
            primary = max(existing, key=stored.__getitem__) if existing else documents[0]
            conn.execute("INSERT OR IGNORE INTO google_meet_conferences VALUES (?, ?)", (conference, primary))
            conn.executemany("INSERT OR IGNORE INTO google_meet_conference_docs VALUES (?, ?)",
                             ((doc, conference) for doc in documents))
        return dict(conn.execute("""
            SELECT d.document_id, c.primary_document FROM google_meet_conference_docs d
            JOIN google_meet_conferences c ON d.conference_id=c.conference_id
        """))


def polling_state(db_path):
    """Return completed imports, their available sections, and all suppressed document aliases."""
    if not db_path.is_file():
        return {}, set()
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(google_meet_artifacts)")}
        if "projection_version" not in columns:
            return {}, set()
        complete = {document: {kind for kind, exists in (("summary", brief), ("transcript", script)) if exists}
                    for document, brief, script in conn.execute("""
                        SELECT a.document_id, a.brief_hash != '', a.script_hash != '' FROM google_meet_artifacts a
                        JOIN items i ON i.id=a.item_id WHERE a.projection_version >= ?
                    """, (PROJECTION_VERSION,))}
        removed = {doc for doc, in conn.execute("""
            SELECT a.document_id FROM google_meet_artifacts a JOIN deleted_items d ON a.item_id=d.id
        """)}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='google_meet_conference_docs'").fetchone():
            removed.update(doc for doc, in conn.execute("""
                SELECT alias.document_id FROM google_meet_conference_docs alias
                JOIN google_meet_conference_docs member ON member.conference_id=alias.conference_id
                JOIN google_meet_artifacts a ON a.document_id=member.document_id
                JOIN deleted_items d ON d.id=a.item_id
            """))
        return complete, removed


def file_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


_MEET_TITLE_SUFFIX = re.compile(
    r'\s+[-–—]\s*\[?(?:\d{4}[./-]\d{1,2}[./-]\d{1,2}\s+)?\d{1,2}:\d{2}(?::\d{2})?'
    r'(?:\s*(?:KST|UTC|GMT)(?:[+-]\d{1,2}(?::?\d{2})?)?)?\]?\s*(?:[-–—]\s*)?'
    r'Gemini가\s*작성한\s*(?:회의록|노트)\s*$', re.I)


def display_title(source: str) -> str:
    """Do not normalize the raw Drive title used for timestamps and sync identity."""
    return _MEET_TITLE_SUFFIX.sub('', source).strip() or source


def save_material(ne, material, *, first_import_only=False, source_document=""):
    doc = material.candidate.document
    fill_missing_only = bool(source_document)
    doc_item_id = "meet_" + content_digest(doc)[:32]
    text, title = material.text, material.title
    source_ref = f"https://docs.google.com/document/d/{source_document or doc}/edit"
    hash_value = content_digest(text)
    brief, script = material.brief, material.script
    recorded_at = ""
    duration = ""
    try:
        start_moment = datetime.fromisoformat(material.candidate.created_at.replace("Z", "+00:00"))
        recorded_at = start_moment.astimezone(ne.KST).strftime("%Y-%m-%d %H:%M KST")
        if material.candidate.ended_at:
            end_moment = datetime.fromisoformat(material.candidate.ended_at.replace("Z", "+00:00"))
            secs = int((end_moment - start_moment).total_seconds())
            if secs > 0:
                duration = ne.format_mmss(secs)
    except ValueError:
        recorded_at = ""
    if not material.candidate.conference:
        title_match = re.search(r"(\d{4})[/-](\d{2})[/-](\d{2})\s+(\d{2}):(\d{2})", title or "")
        if title_match:
            recorded_at = (f"{title_match.group(1)}-{title_match.group(2)}-{title_match.group(3)} "
                           f"{title_match.group(4)}:{title_match.group(5)} KST")
    with closing(ne.get_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_artifact_table(conn)
        previous = conn.execute("SELECT * FROM google_meet_artifacts WHERE document_id=?", (doc,)).fetchone()
        item_id = previous["item_id"] if previous else doc_item_id
        if ne._item_deleted(conn, item_id):
            return "removed"
        if fill_missing_only and conn.execute("""
            SELECT 1 FROM google_meet_conferences c
            JOIN google_meet_conference_docs alias ON c.conference_id=alias.conference_id
            JOIN google_meet_artifacts a ON a.document_id=alias.document_id
            JOIN deleted_items d ON d.id=a.item_id WHERE c.primary_document=?
        """, (doc,)).fetchone():
            return "removed"
        indexed = conn.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone()
        if first_import_only and previous and indexed and previous["projection_version"] >= PROJECTION_VERSION:
            no_new_sections = (previous["brief_hash"] or not brief) and (previous["script_hash"] or not script)
            if not fill_missing_only or no_new_sections:
                return "unchanged"
        directory = ne.item_dir(item_id)
        meta = ne.load_meta(item_id)
        raw_path = directory / "raw.txt"
        brief_path = directory / "views/brief.md"
        refined_path = directory / "refined.md"
        md_path = ne.STUDY_DIR / f"{item_id}.md"
        meta_path = directory / "meta.json"
        previous_ref = meta.get("source_ref")
        if fill_missing_only and previous_ref:
            linked = re.fullmatch(r"https://docs\.google\.com/document/d/([A-Za-z0-9_-]+)/edit", previous_ref)
            if not linked or not conn.execute("""
                SELECT 1 FROM google_meet_conferences c JOIN google_meet_conference_docs alias
                ON c.conference_id=alias.conference_id WHERE c.primary_document=? AND alias.document_id=?
            """, (doc, linked[1])).fetchone():
                return "conflict"
            source_ref = previous_ref
        if previous_ref not in (None, "", source_ref):
            return "conflict"
        if any(path.is_symlink() for path in (raw_path, brief_path, refined_path, md_path, meta_path)):
            return "conflict"
        md_hash = ""
        existing_text = ""
        if md_path.is_file():
            _, existing_text = ne._parse_frontmatter(md_path.read_text(encoding="utf-8"))
            md_hash = content_digest(existing_text.strip())
        expected_hashes = {"", hash_value, previous["content_hash"] if previous else ""}
        if md_hash not in expected_hashes:
            return "conflict"
        old_brief_hash = previous["brief_hash"] if previous else ""
        old_script_hash = previous["script_hash"] if previous else ""
        old_projection = previous["projection_version"] if previous else 0
        if fill_missing_only and indexed and old_projection >= PROJECTION_VERSION:
            archived_brief, archived_script = split_archived_material(existing_text)
            if (old_brief_hash and not archived_brief) or (old_script_hash and not archived_script):
                return "conflict"
            new_content = [existing_text.strip()]
            if brief and not old_brief_hash:
                new_content.append("## 회의록\n\n" + brief)
            if script and not old_script_hash:
                new_content.append("## 스크립트\n\n" + script)
            brief = archived_brief if old_brief_hash else brief
            script = archived_script if old_script_hash else script
            text = "\n\n".join(filter(None, new_content))
            hash_value = content_digest(text)
            title = meta.get("orig_title") or title
        raw_hash = file_digest(raw_path)
        if old_projection and raw_hash not in {"", old_script_hash, content_digest(script) if script else ""}:
            return "conflict"
        if not old_projection and raw_hash not in expected_hashes:
            return "conflict"
        projection_present = (not brief or brief_path.is_file()) and (not script or (raw_path.is_file() and refined_path.is_file()))
        if previous and indexed and old_projection >= PROJECTION_VERSION and md_hash == hash_value and meta.get("orig_title") == title and projection_present:
            if material.candidate.version:
                conn.execute("UPDATE google_meet_artifacts SET source_version=? WHERE document_id=?",
                             (material.candidate.version, doc))
            return "unchanged"
        recorded_at = recorded_at or meta.get("recorded_at") or datetime.now(ne.KST).strftime("%Y-%m-%d %H:%M KST")
        prior_title = meta.get("title")
        renamed = previous and prior_title and prior_title not in (
            meta.get("orig_title"), display_title(meta.get("orig_title") or ""))
        note_title = prior_title if renamed else display_title(title)
        category = meta.get("category") if meta.get("kind") == "transcript" else ""
        interview = ne._interview_recording(note_title, script)
        if interview and not (meta.get("category_locked") or meta.get("category_source") == "manual"):
            category = "memo"
        category = category or ("sales" if ne._explicit_customer_sales_title(note_title) else "meeting")
        saved_brief_hash = old_brief_hash
        saved_script_hash = old_script_hash
        raw_content = script
        meta.update({
            "kind": "transcript", "category": category, "title": note_title,
            "orig_title": title, "recorded_at": recorded_at, "chars": len(raw_content), "md_path": str(md_path),
            "source_ref": source_ref, "source_type": "google_meet", "google_meet_artifact": material.candidate.artifact or meta.get("google_meet_artifact", ""),
            "google_meet_kinds": [kind for kind, value in (("summary", brief), ("transcript", script)) if value],
        })
        if duration:
            meta["duration"] = duration
        header = {"item_id": item_id, "title": meta["title"], "kind": "transcript", "category": category,
                  "source_type": "google_meet", "source_ref": source_ref, "created": recorded_at}
        if meta.get("series"):
            header["series"] = meta["series"]
        frontmatter = "\n".join(f"{name}: {json.dumps(value, ensure_ascii=False)}" for name, value in header.items())
        files = [(md_path, f"---\n{frontmatter}\n---\n\n{text}\n".encode("utf-8"))]
        if raw_content:
            files.append((raw_path, raw_content.encode("utf-8")))
            saved_script_hash = content_digest(raw_content)
        else:
            if raw_path.is_file():
                files.append((raw_path, None))
            saved_script_hash = ""
        current_brief = file_digest(brief_path)
        if brief and current_brief in {"", old_brief_hash}:
            files.append((brief_path, brief.encode("utf-8")))
            saved_brief_hash = content_digest(brief)
        elif fill_missing_only and brief and not old_brief_hash:
            # The archive has the provider summary even when a local brief is already there.
            saved_brief_hash = content_digest(brief)
        elif not brief and current_brief and current_brief == old_brief_hash:
            files.append((brief_path, None))
            saved_brief_hash = ""
        current_refined = file_digest(refined_path)
        if script and current_refined in {"", old_script_hash}:
            files.append((refined_path, script.encode("utf-8")))
        elif not script and current_refined and current_refined == old_script_hash:
            files.append((refined_path, None))
        backups = {path: (path.read_bytes(), path.stat().st_mode & 0o777) if path.is_file() else None
                   for path in [meta_path, *(path for path, _ in files)]}
        try:
            for path, data in files:
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    ne._write_note_file(path, data, mode=0o600)
            ne.save_meta(item_id, meta)
            ne.index_item(item_id, conn=conn)
            if previous and (previous["content_hash"] != hash_value or old_projection < PROJECTION_VERSION):
                conn.execute("DELETE FROM rag_chunks WHERE item_id=?", (item_id,))
            conn.execute("""INSERT INTO google_meet_artifacts VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(document_id) DO UPDATE SET content_hash=excluded.content_hash,
                source_version=CASE WHEN excluded.source_version='' THEN google_meet_artifacts.source_version ELSE excluded.source_version END,
                projection_version=excluded.projection_version, brief_hash=excluded.brief_hash, script_hash=excluded.script_hash""",
                         (doc, item_id, hash_value, material.candidate.version, PROJECTION_VERSION,
                          saved_brief_hash, saved_script_hash))
            conn.commit()
        except Exception:
            try:
                for path, previous_file in backups.items():
                    if previous_file is None:
                        path.unlink(missing_ok=True)
                    else:
                        old_data, old_mode = previous_file
                        ne._write_note_file(path, old_data, mode=old_mode)
            finally:
                conn.rollback()
            raise
        return "migrated" if previous and old_projection < PROJECTION_VERSION else "updated" if previous else "imported"


def migrate_existing(ne):
    """Project existing private captures offline; uncached rows are retried remotely."""
    stats = Counter()
    if not ne.DB_PATH.is_file():
        return stats
    with closing(sqlite3.connect(ne.DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(google_meet_artifacts)")}
        if not columns:
            return stats
        version = "a.source_version" if "source_version" in columns else "''"
        pending = "AND a.projection_version < ?" if "projection_version" in columns else ""
        rows = conn.execute(f"""
            SELECT a.document_id, a.item_id, i.md_path, i.title, {version} FROM google_meet_artifacts a
            JOIN items i ON i.id=a.item_id WHERE i.kind='study' {pending}
        """, (PROJECTION_VERSION,) if pending else ()).fetchall()
    for doc, item_id, path, title, src_version in rows:
        archive = Path(path or "")
        if not archive.is_file() or not archive.resolve().is_relative_to(ne.STUDY_DIR.resolve()):
            stats["requires_remote"] += 1
            continue
        _, body = ne._parse_frontmatter(archive.read_text(encoding="utf-8"))
        body = body.strip()
        brief, script = split_archived_material(body)
        if not (brief and script):
            stats["requires_remote"] += 1
            continue
        title = ne.load_meta(item_id).get("orig_title") or title
        candidate = Candidate(doc, "", version=src_version)
        stats[save_material(ne, Material(candidate, title, body, ("summary", "transcript"), brief, script))] += 1
    return stats

def discover(reader, args, since, stats):
    documents = {}
    if args.source != "drive":
        try:
            for candidate in meet_documents(reader, since, allow_unavailable_smart_notes=args.source == "auto"):
                documents.setdefault(candidate.document, candidate)
            stats["meet_access"] = 1
        except RemoteError as exc:
            if args.source != "auto" or exc.status not in (401, 403, 404):
                raise
            stats["meet_unavailable"] = 1
    if args.source != "meet":
        try:
            for candidate in drive_documents(reader, since, args.drive_folder_id):
                current = documents.get(candidate.document)
                documents[candidate.document] = replace(current, version=candidate.version) if current else candidate
            stats["drive_access"] = 1
        except RemoteError as exc:
            if args.source != "auto" or not stats["meet_access"] or exc.status not in (401, 403, 404):
                raise
            stats["drive_unavailable"] = 1
    return list(documents.values())


def connection_status(db_path, config, home):
    """Summarize configured routes and the last locally confirmed import or fetch."""
    selected = config.get("NOTES_DESK_GOOGLE_MEET_PROVIDER") or "auto"
    google_token = Path(config.get("NOTES_DESK_GOOGLE_TOKEN_FILE") or home / "google_token.json").expanduser()
    composio_helper = Path(config.get("NOTES_DESK_HERMES_MCP_HELPER") or home / "scripts/work_mcp.py").expanduser()
    wired = {
        "google": bool(config.get("NOTES_DESK_GOOGLE_ACCESS_TOKEN") or google_token.is_file()),
        "composio": composio_helper.is_file() or bool(config.get("COMPOSIO_API_KEY") and (
            config.get("NOTES_DESK_COMPOSIO_MEET_ACCOUNT_ID") or config.get("NOTES_DESK_COMPOSIO_DRIVE_ACCOUNT_ID")
        )),
    }
    routes = [route for route, ready in wired.items() if ready and selected in ("auto", route)]
    result = {"configured": bool(routes), "provider": "", "last_success_at": ""}
    if not routes or not db_path.is_file():
        return result
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='google_meet_poll'").fetchone():
            return result
        slots = ",".join("?" for _ in routes)
        row = conn.execute(
            f"""SELECT provider, checked_at FROM google_meet_poll
                WHERE provider IN ({slots}) AND outcome IN ('imported', 'updated', 'unchanged', 'migrated')
                ORDER BY checked_at DESC, provider LIMIT 1""", routes,
        ).fetchone()
    if row:
        result.update(provider=row[0], last_success_at=datetime.fromtimestamp(row[1], timezone.utc).isoformat())
    return result


def poll_history(db_path, provider):
    if not db_path.is_file():
        return {}
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='google_meet_poll'").fetchone():
            return {}
        return {row[0]: row[1:] for row in conn.execute("""
            SELECT document_id, source_version, outcome, checked_at FROM google_meet_poll WHERE provider=?
        """, (provider,))}


def record_poll(ne, provider, candidate, outcome):
    with closing(ne.get_db()) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS google_meet_poll (
            provider TEXT NOT NULL, document_id TEXT NOT NULL, source_version TEXT NOT NULL,
            outcome TEXT NOT NULL, checked_at REAL NOT NULL, PRIMARY KEY(provider, document_id)
        )""")
        conn.execute("INSERT OR REPLACE INTO google_meet_poll VALUES (?, ?, ?, ?, ?)", (
            provider, candidate.document, candidate.version, outcome, datetime.now(timezone.utc).timestamp(),
        ))


def archived_candidate(ne, candidate):
    """Use a previously imported provider archive when a legacy sibling joins a conference."""
    with closing(ne.get_db()) as conn:
        row = conn.execute("""
            SELECT i.md_path, i.title, a.content_hash FROM google_meet_artifacts a
            JOIN items i ON a.item_id=i.id WHERE a.document_id=?
        """, (candidate.document,)).fetchone()
    if not row or not row["md_path"]:
        return None
    path = Path(row["md_path"])
    if not path.is_file() or not path.resolve().is_relative_to(ne.STUDY_DIR.resolve()):
        return None
    _, text = ne._parse_frontmatter(path.read_text(encoding="utf-8"))
    if content_digest(text.strip()) != row["content_hash"]:
        return None
    brief, script = split_archived_material(text)
    kinds = tuple(kind for kind, value in (("summary", brief), ("transcript", script)) if value)
    return Material(candidate, row["title"], text.strip(), kinds, brief, script) if kinds else None


def collect(ne, reader, args, since, stats, provider):
    candidates = discover(reader, args, since, stats)
    stats["candidates"] = len(candidates)
    if args.check:
        return
    targets = {} if args.dry_run else conference_targets(ne, candidates)
    complete, removed = ({}, set()) if args.dry_run else polling_state(ne.DB_PATH)
    history = {} if args.dry_run else poll_history(ne.DB_PATH, provider)

    def needs(candidate):
        doc = candidate.document
        if doc in removed:
            return False
        target = targets.get(doc)
        if not target:
            return doc not in complete
        available = complete.get(target, set())
        if available == {"summary", "transcript"}:
            return False
        if doc in complete:
            return doc != target and bool(complete[doc] - available)
        return not candidate.kind or candidate.kind not in available

    pending = [candidate for candidate in candidates if needs(candidate)]
    today = datetime.now(timezone.utc).timestamp() - 86400
    pending = [candidate for candidate in pending if not (candidate.version
               and candidate.document in history and history[candidate.document][:2] == (candidate.version, "unclassified")
               and history[candidate.document][2] > today)]
    pending.sort(key=lambda candidate: history.get(candidate.document, ("", "", 0))[2])
    stats["cached"] = len(candidates) - len(pending)
    stats["deferred"] = max(0, len(pending) - args.limit)
    attempted = pending[:args.limit]
    unauthorized = 0
    for candidate in attempted:
        if not needs(candidate):
            stats["cached"] += 1
            continue
        try:
            material = (archived_candidate(ne, candidate) if candidate.document in complete
                        else fetch_material(reader, candidate))
        except RemoteError as exc:
            if exc.status not in (401, 403, 404):
                raise
            stats["inaccessible_documents"] += 1
            unauthorized += exc.status in (401, 403)
            if not args.dry_run:
                record_poll(ne, provider, candidate, "inaccessible")
            continue
        if not material:
            stats["unclassified_or_empty"] += 1
            if not args.dry_run:
                record_poll(ne, provider, candidate, "unclassified")
            continue
        stats["documents"] += 1
        for kind in material.kinds:
            stats[kind] += 1
        stats["combined_summary_transcript"] += len(material.kinds) == 2
        if not args.dry_run:
            target = targets.get(candidate.document)
            if target:
                material = replace(material, candidate=replace(candidate, document=target))
            outcome = save_material(ne, material, first_import_only=True,
                                    source_document=candidate.document if target else "")
            if outcome in ("imported", "updated", "unchanged", "migrated"):
                available = complete.setdefault(target or candidate.document, set())
                available.update(kind for kind, value in (("summary", material.brief), ("transcript", material.script)) if value)
            stats[outcome] += 1
            record_poll(ne, provider, candidate, outcome)
    if attempted and unauthorized == len(attempted) and not stats["cached"]:
        raise RemoteError("Google Docs authorization", 403)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("auto", "google", "composio"), help="Default: try Google first, then the Hermes Composio connection if authorization is unavailable.")
    parser.add_argument("--source", choices=("auto", "meet", "drive"), help="Default: discover with Meet and Drive.")
    parser.add_argument("--days", type=int, help="Lookback window in days (default: 14).")
    parser.add_argument("--limit", type=int, help="Maximum new documents fetched per invocation (default: 200).")
    parser.add_argument("--drive-folder-id", action="append", default=[], help="Explicit Drive folder ID (repeatable).")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check discovery without fetching Google Docs text or writing data.")
    mode.add_argument("--dry-run", action="store_true", help="Count complete Google Docs artifacts without writing data.")
    mode.add_argument("--migrate-existing", action="store_true", help="Split previously captured Meet notes offline, preserving IDs and source files.")
    args = parser.parse_args(argv)
    if any(not DOCUMENT_ID.fullmatch(folder) for folder in args.drive_folder_id):
        parser.error("--drive-folder-id must be a valid Google Drive file ID")
    app = Path(os.environ.get("NOTES_DESK_APP_DIR") or Path(__file__).resolve().parents[1])
    sys.path.insert(0, str(app))
    import notes_engine as ne

    if args.migrate_existing:
        try:
            stats = migrate_existing(ne)
        except (OSError, sqlite3.Error, UnicodeError):
            print("Could not migrate saved Google Meet originals.", file=sys.stderr)
            return 1
        print(json.dumps({"mode": "migrate-existing", **stats}, sort_keys=True))
        return int(bool(stats["conflict"]))

    home = Path(os.environ.get("HERMES_HOME") or ne.DATA_DIR)
    config = ne.runtime_config()
    args.provider = args.provider or config.get("NOTES_DESK_GOOGLE_MEET_PROVIDER") or "auto"
    args.source = args.source or config.get("NOTES_DESK_GOOGLE_MEET_SOURCE") or "auto"
    if args.provider not in ("auto", "google", "composio") or args.source not in ("auto", "meet", "drive"):
        parser.error("Invalid NOTES_DESK_GOOGLE_MEET_PROVIDER or NOTES_DESK_GOOGLE_MEET_SOURCE.")
    try:
        args.days = args.days if args.days is not None else int(config.get("NOTES_DESK_GOOGLE_MEET_DAYS") or 14)
        args.limit = args.limit if args.limit is not None else int(config.get("NOTES_DESK_GOOGLE_MEET_LIMIT") or 200)
    except ValueError:
        parser.error("NOTES_DESK_GOOGLE_MEET_DAYS and NOTES_DESK_GOOGLE_MEET_LIMIT must be integers.")
    if not 1 <= args.days <= 3650 or not 1 <= args.limit <= 2000:
        parser.error("--days must be 1–3650 and --limit must be 1–2000")
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).isoformat(timespec="seconds").replace("+00:00", "Z")
    providers = ("google", "composio") if args.provider == "auto" else (args.provider,)
    for provider in providers:
        stats = Counter()
        try:
            factory = google_oauth_reader if provider == "google" else composio_reader
            reader = factory(config, home)
            collect(ne, reader, args, since, stats, provider)
        except SyncError as exc:
            unauthorized = isinstance(exc, ConfigurationError) or (isinstance(exc, RemoteError) and (
                exc.status in (401, 403) or (exc.service == "Google OAuth" and exc.status == 400)
            ))
            if args.provider == "auto" and provider == "google" and unauthorized and not (stats["documents"] or stats["cached"]):
                print("Google OAuth access is unavailable; trying Hermes Composio.", file=sys.stderr)
                continue
            print(str(exc), file=sys.stderr)
            status = 1
        except (OSError, sqlite3.Error, UnicodeError):
            print("Could not read or update Notes Desk material storage.", file=sys.stderr)
            status = 1
        else:
            status = int(bool(stats["conflict"] or stats["inaccessible_documents"]))
        print(json.dumps({"provider": provider, **stats}, sort_keys=True))
        return status


if __name__ == "__main__":
    raise SystemExit(main())
