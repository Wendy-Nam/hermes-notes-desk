from contextlib import closing
import json
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch
import tempfile
import unittest

import notes_engine as ne
from scripts import google_meet_sync as sync


def paragraph(text):
    return {"paragraph": {"elements": [{"textRun": {"content": text}}]}}


def docs_tab(title, text, children=()):
    return {"tabProperties": {"title": title}, "documentTab": {"body": {"content": [paragraph(text)]}},
            "childTabs": list(children)}


class GoogleMeetSyncTest(unittest.TestCase):
    def test_connection_status_uses_successful_records_for_the_configured_route(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            database = home / "index.db"
            config = {"NOTES_DESK_GOOGLE_ACCESS_TOKEN": "fixture", "COMPOSIO_API_KEY": "fixture",
                      "NOTES_DESK_COMPOSIO_DRIVE_ACCOUNT_ID": "workspace"}
            with closing(sqlite3.connect(database)) as conn, conn:
                conn.execute("CREATE TABLE google_meet_poll (provider, document_id, outcome, checked_at)")
                conn.executemany("INSERT INTO google_meet_poll VALUES (?,?,?,?)", (
                    ("google", "workspace", "imported", 300),
                    ("composio", "old-proxy", "unchanged", 100),
                    ("composio", "restricted", "inaccessible", 400),
                ))
            self.assertEqual(sync.connection_status(database, config, home), {
                "configured": True, "provider": "google", "last_success_at": "1970-01-01T00:05:00+00:00",
            })
            config["NOTES_DESK_GOOGLE_MEET_PROVIDER"] = "composio"
            self.assertEqual(sync.connection_status(database, config, home)["provider"], "composio")
            config.pop("COMPOSIO_API_KEY")
            self.assertFalse(sync.connection_status(database, config, home)["configured"])

    def test_all_doc_tabs_are_walked_and_both_artifact_types_survive(self):
        original = "00:13 Speaker A: Original transcript continues.\n00:50 Speaker B: final line beyond recap."
        def reader(url, service):
            self.assertEqual(service, "docs")
            self.assertEqual(parse_qs(urlsplit(url).query), {"includeTabsContent": ["true"]})
            return {"title": "Tuesday — Notes by Gemini", "tabs": [
                docs_tab("Notes", "The concise summary."),
                docs_tab("Details", "Appendix context.", [docs_tab("Transcript", original)]),
            ]}
        material = sync.fetch_material(reader, sync.Candidate("google_doc", "", kind="summary"))
        self.assertEqual(material.kinds, ("summary", "transcript"))
        self.assertIn("The concise summary.", material.text)
        self.assertIn(original, material.text)
        self.assertIn("## Transcript", material.text)
        self.assertEqual(material.brief, "The concise summary.")
        self.assertEqual(material.script, original)

    def test_single_merged_tab_with_korean_headings_keeps_real_script_and_ignores_mentions(self):
        def heading(text):
            value = paragraph(text)
            value["paragraph"]["paragraphStyle"] = {"namedStyleType": "HEADING_2"}
            return value
        content = [heading("회의록\n"), paragraph("다음 이슈는 스크립트 접근권한입니다.\n"),
                   heading("📖 스크립트\n"), paragraph("00:01:04 민정: 안녕하세요.\n00:01:58 민수: 다음 안건입니다.\n")]
        source = {"title": "Sample meeting — Notes by Gemini", "tabs": [{
            "tabProperties": {"title": "Tab 1"}, "documentTab": {"body": {"content": content}},
        }]}
        item = sync.fetch_material(lambda *_: source, sync.Candidate("merged", ""))
        self.assertIn("00:01:58 민수:", item.script)
        self.assertNotIn("접근권한", item.script)
        self.assertIn("접근권한", item.brief)
        del content[2:]
        brief = sync.fetch_material(lambda *_: source, sync.Candidate("merged", ""))
        self.assertEqual(brief.kinds, ("summary",))
        self.assertFalse(brief.script)

    def test_verified_single_artifact_without_headings_has_recoverable_archive(self):
        def reader(*_):
            return {"title": "Original Google Docs title", "body": {"content": [paragraph("Original recorded conversation.\n")]}}
        material = sync.fetch_material(reader, sync.Candidate("solo", "", artifact="conferenceRecords/id/transcripts/id", kind="transcript"))
        self.assertEqual(sync.split_archived_material(material.text), ("", material.script))
        self.assertIn("## 스크립트", material.text)

    def test_meet_fallback_finds_official_drive_folders_and_de_duplicates_shortcuts(self):
        args = SimpleNamespace(source="auto", limit=5, drive_folder_id=[])
        calls = []
        def reader(url, service):
            calls.append(service)
            if service == "meet":
                raise sync.RemoteError("Google Meet", 403)
            if urlsplit(url).path.endswith("/files/notes"):
                return {"name": "Gemini notes", "modifiedTime": "2026-12-01T12:00:00Z", "version": "11"}
            params = parse_qs(urlsplit(url).query)
            query = params["q"][0]
            if "Google Meet" in query:
                return {"files": [{"id": "google_meet_folder"}], "nextPageToken": "second"} if "pageToken" not in params else {"files": [{"id": "legacy_meet_folder"}]}
            if "'google_meet_folder' in parents" in query:
                return {"files": [{"id": "meeting_subfolder", "mimeType": sync.GOOGLE_FOLDER}]}
            if "'legacy_meet_folder' in parents" in query:
                return {"files": [{"id": "shortcut", "name": "Gemini notes", "mimeType": sync.GOOGLE_SHORTCUT,
                                   "shortcutDetails": {"targetId": "notes", "targetMimeType": sync.GOOGLE_DOC}}]}
            if "'meeting_subfolder' in parents" in query:
                return {"files": [
                    {"id": "notes", "name": "Gemini notes", "mimeType": sync.GOOGLE_DOC},
                    {"id": "transcript", "name": "Transcript", "mimeType": sync.GOOGLE_DOC},
                    {"id": "video", "name": "Recording", "mimeType": "video/mp4"},
                ]}
            self.fail(f"Unexpected query shape: {query}")
        stats = sync.Counter()
        candidates = sync.discover(reader, args, "2026-11-25T00:00:00Z", stats)
        self.assertEqual({v.document: v.kind for v in candidates}, {"notes": "summary", "transcript": "transcript"})
        self.assertEqual(stats, {"meet_unavailable": 1, "drive_access": 1})
        self.assertEqual(calls.count("meet"), 1)

    def test_meet_uses_files_only_after_google_generates_them(self):
        def reader(url, service):
            self.assertEqual(service, "meet")
            path = urlsplit(url).path
            if path.endswith("conferenceRecords"):
                return {"conferenceRecords": [{"name": "conferenceRecords/123", "startTime": "2026-12-01T12:00:00Z",
                                                "endTime": "2026-12-01T12:30:00Z"}]}
            key = path.split("/")[-1]
            values = [{"name": "artifact", "state": "FILE_GENERATED", "docsDestination": {"document": key}},
                      {"name": "pending", "state": "ENDED", "docsDestination": {"document": "pending"}}]
            return {key: values}
        self.assertEqual([(row.document, row.kind) for row in sync.meet_documents(reader, "2026-11-01T00:00:00Z", allow_unavailable_smart_notes=False)],
                         [("transcripts", "transcript"), ("smartNotes", "summary")])

    def test_existing_hermes_mcp_helper_uses_bound_drive_proxy_for_docs_without_api_key(self):
        with tempfile.TemporaryDirectory() as temp:
            helper = Path(temp) / "work_mcp.py"
            helper.write_text('''
class LocalMcp:
    def call_raw(self, name, args, retries):
        assert name == "COMPOSIO_PROXY_EXECUTE" and args["toolkit_slug"] == "googledrive"
        assert args["method"] == "GET" and args["endpoint"].startswith("https://docs.googleapis.com/")
        return False, {"successful": True, "data": {"status": 200, "data": {"tabs": []}}}

def get_client(timeout):
    return LocalMcp()
''', encoding="utf-8")
            reader = sync.composio_reader({"NOTES_DESK_HERMES_MCP_HELPER": str(helper)}, Path(temp))
            self.assertEqual(reader("https://docs.googleapis.com/v1/documents/fixture?includeTabsContent=true", "docs"), {"tabs": []})
        with self.assertRaisesRegex(sync.RemoteError, "403"):
            sync.proxy_result({"successful": False, "error": "private provider response"})

    def test_oauth_refresh_uses_saved_workspace_credentials_without_mutating_token_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            auth = root / "google_token.json"
            saved = json.dumps({"refresh_token": "test-refresh", "client_id": "fixture", "client_secret": "test-secret"})
            auth.write_text(saved, encoding="utf-8")
            with patch.object(sync, "remote_json", side_effect=[{"access_token": "fixture-token"}, {"files": []}]) as remote:
                reader = sync.google_oauth_reader({}, root)
                self.assertEqual(reader("https://www.googleapis.com/drive/v3/files", "drive"), {"files": []})
            self.assertEqual(auth.read_text(encoding="utf-8"), saved)
            self.assertEqual(remote.call_args_list[0].args[0], sync.TOKEN_URL)
            self.assertTrue(remote.call_args_list[0].kwargs["body"].startswith(b"grant_type=refresh_token"))

    def test_automatic_provider_falls_back_only_on_unavailable_google_credentials(self):
        with patch.object(ne, "load_env_map", return_value={}), patch.dict(os.environ, {}, clear=True), \
             patch.object(sync, "google_oauth_reader", side_effect=sync.ConfigurationError("Google auth missing")), \
             patch.object(sync, "composio_reader", return_value=object()) as mcp, \
             patch.object(sync, "discover", return_value=[]), patch("builtins.print") as output:
            self.assertEqual(sync.main(["--check"]), 0)
            self.assertEqual(json.loads(output.call_args.args[0])["provider"], "composio")
            mcp.assert_called_once()
        with patch.object(ne, "load_env_map", return_value={}), patch.dict(os.environ, {}, clear=True), \
             patch.object(sync, "google_oauth_reader", return_value=object()), \
             patch.object(sync, "composio_reader", side_effect=AssertionError("successful empty Google must stay primary")), \
             patch.object(sync, "discover", return_value=[]), patch("builtins.print") as output:
            self.assertEqual(sync.main(["--check"]), 0)
            self.assertEqual(json.loads(output.call_args.args[0]), {"provider": "google", "candidates": 0})

    def test_unconfigured_or_explicit_missing_providers_fail(self):
        with patch.object(ne, "load_env_map", return_value={}), patch.dict(os.environ, {}, clear=True), \
             patch.object(sync, "google_oauth_reader", side_effect=sync.ConfigurationError("Google auth missing")), \
             patch.object(sync, "composio_reader", side_effect=sync.ConfigurationError("Composio auth missing")) as mcp, \
             patch("builtins.print") as output:
            self.assertEqual(sync.main(["--check"]), 1)
            self.assertEqual(json.loads(output.call_args.args[0])["provider"], "composio")
            mcp.assert_called_once()
            mcp.reset_mock()
            self.assertEqual(sync.main(["--provider", "google", "--check"]), 1)
            mcp.assert_not_called()

    def test_import_is_searchable_updates_stably_and_respects_delete_and_local_edits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.multiple(ne, STATE_DIR=root, ITEMS_DIR=root/"items", DB_PATH=root/"index.db",
                                STUDY_DIR=root/"study", INBOX_DIR=root/"inbox"):
                candidate = sync.Candidate("example_doc", "2026-12-06T10:45:00Z", "conferenceRecords/example/smartNotes/first", "summary", "1")
                old = sync.Material(candidate, "Google Meet example", "## Summary\n\nDecisions\n\n## Transcript\n\nVerbatimChronology",
                                    ("summary", "transcript"), "Decisions", "VerbatimChronology")
                self.assertEqual(sync.save_material(ne, old), "imported")
                row, = ne.search_items("VerbatimChronology", kind="transcript")
                item = row["id"]
                self.assertEqual(ne.get_item_detail(item)["raw_text"], old.script)
                self.assertEqual(row["recorded_at"], "2026-12-06 19:45 KST")
                self.assertEqual(sync.saved_versions(ne.DB_PATH), {"example_doc": "1"})
                self.assertEqual(sync.save_material(ne, old), "unchanged")
                new = sync.Material(candidate, old.title, "## Summary\n\nDecisions\n\n## Transcript\n\nCorrectedChronology",
                                    old.kinds, "Decisions", "CorrectedChronology")
                self.assertEqual(sync.save_material(ne, new), "updated")
                self.assertFalse(ne.search_items("VerbatimChronology", kind="transcript"))
                self.assertEqual([r["id"] for r in ne.search_items("CorrectedChronology", kind="transcript")], [item])
                ne.sync_index()
                self.assertEqual(ne.get_item_detail(item)["raw_text"], new.script)
                self.assertEqual(len(list(ne.STUDY_DIR.glob("*.md"))), 1)
                raw = ne.item_dir(item) / "raw.txt"
                self.assertEqual(raw.stat().st_mode & 0o777, 0o600)
                raw.write_text("Independent editorial change", encoding="utf-8")
                self.assertEqual(sync.save_material(ne, new), "conflict")
                self.assertEqual(raw.read_text(encoding="utf-8"), "Independent editorial change")
                self.assertTrue(ne.delete_item(item))
                self.assertEqual(sync.save_material(ne, new), "removed")
                self.assertFalse(ne.item_available(item))
                self.assertEqual(sync.saved_versions(ne.DB_PATH), {"example_doc": None})

    def test_meet_candidate_uses_start_time_and_end_minus_start_duration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.multiple(ne, STATE_DIR=root, ITEMS_DIR=root/"items", DB_PATH=root/"index.db",
                                STUDY_DIR=root/"study", INBOX_DIR=root/"inbox"):
                candidate = sync.Candidate("meet_doc", "2026-12-06T10:45:00Z",
                                           "conferenceRecords/example/smartNotes/first", "summary", "1",
                                           conference="conferenceRecords/example",
                                           ended_at="2026-12-06T11:45:00Z")
                material = sync.Material(candidate, "Google Meet example",
                                         "## Summary\n\nDecisions\n\n## Transcript\n\nMeetChronology",
                                         ("summary", "transcript"), "Decisions", "MeetChronology")
                self.assertEqual(sync.save_material(ne, material), "imported")
                row, = ne.search_items("MeetChronology", kind="transcript")
                self.assertEqual(row["recorded_at"], "2026-12-06 19:45 KST")
                self.assertEqual(row["duration"], "01:00:00")

    def test_drive_candidate_uses_title_datetime_not_file_created_time(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.multiple(ne, STATE_DIR=root, ITEMS_DIR=root/"items", DB_PATH=root/"index.db",
                                STUDY_DIR=root/"study", INBOX_DIR=root/"inbox"):
                candidate = sync.Candidate("drive_doc", "2026-12-06T13:45:00Z", "", "summary", "1")
                material = sync.Material(candidate, "회의 - 2026/12/06 19:45 KST - Gemini가 작성한 회의록",
                                         "## Summary\n\nDecisions\n\n## Transcript\n\nDriveChronology",
                                         ("summary", "transcript"), "Decisions", "DriveChronology")
                self.assertEqual(sync.save_material(ne, material), "imported")
                row, = ne.search_items("DriveChronology", kind="transcript")
                self.assertEqual(row["recorded_at"], "2026-12-06 19:45 KST")

                self.assertEqual(row['title'], '회의')
                self.assertEqual(ne.load_meta(row['id'])['orig_title'], material.title)

    def test_display_title_only_strips_generated_suffix(self):
        for suffix in (' - [12:45] Gemini가 작성한 노트', ' - 2027/03/19 10:22 KST - Gemini가 작성한 회의록'):
            self.assertEqual(sync.display_title('기획 1차 - 운영' + suffix), '기획 1차 - 운영')
            self.assertEqual(sync.display_title('기획'+suffix+' (수정)'), '기획'+suffix+' (수정)')
        for title in ('Gemini가 작성한 회의록', '2025년 - 10:00 KST', '비교 - Gemini가 작성한 노트'):
            self.assertEqual(sync.display_title(title), title)

    def test_offline_migration_keeps_legacy_id_and_preserves_edited_views(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.multiple(ne, STATE_DIR=root, ITEMS_DIR=root/"items", DB_PATH=root/"index.db",
                                STUDY_DIR=root/"study", INBOX_DIR=root/"inbox"):
                for num, complete in ((1, True), (2, False)):
                    item = f"legacy_{num}"
                    folder = ne.item_dir(item)
                    doc = f"example_{num}"
                    path = ne.STUDY_DIR / f"{item}.md"
                    ne.ensure_dirs()
                    reference = f"https://docs.google.com/document/d/{doc}/edit"
                    body = ("## 📓 회의록\n\nGeminiActualSummary\n\n## 📖 스크립트\n\n### 00:01:20\n\nVerbatimSpeaker: Actual audio text"
                            if complete else "Source archive without retained headings")
                    path.write_text(f"---\nitem_id: {item}\nsource_type: google_meet\nsource_ref: {reference}\nkind: study\n---\n\n{body}\n", encoding="utf-8")
                    (folder / "raw.txt").write_text(body, encoding="utf-8")
                    ne.save_meta(item, {"kind": "study", "title": "Retained title", "source_type": "google_meet", "source_ref": reference, "md_path": str(path)})
                    ne.index_item(item)
                    if complete:
                        (folder / "views/timeline.md").write_text("Existing extra view", encoding="utf-8")
                        (folder / "refined.md").write_text("Existing local refinement", encoding="utf-8")
                    with closing(ne.get_db()) as db, db:
                        db.execute("CREATE TABLE IF NOT EXISTS google_meet_artifacts (document_id TEXT PRIMARY KEY,item_id TEXT UNIQUE,content_hash TEXT,source_version TEXT)")
                        db.execute("INSERT INTO google_meet_artifacts VALUES(?,?,?,?)", (doc, item, sync.content_digest(body), "version"))
                self.assertEqual(sync.migrate_existing(ne), {"migrated": 1, "requires_remote": 1})
                self.assertEqual(sync.migrate_existing(ne), {"requires_remote": 1})
                self.assertEqual(sync.saved_versions(ne.DB_PATH), {"example_1": "version", "example_2": ""})
                result = ne.get_item_detail("legacy_1")
                self.assertEqual(result["meta"]["kind"], "transcript")
                self.assertEqual(result["meta"]["category"], "meeting")
                self.assertEqual(result["views"]["brief"], "GeminiActualSummary")
                self.assertEqual(result["views"]["timeline"], "Existing extra view")
                self.assertEqual(result["refined_text"], "Existing local refinement")
                original_script = (ne.item_dir("legacy_1") / "raw.txt").read_text(encoding="utf-8")
                self.assertIn("00:01:20", original_script)
                self.assertNotIn("GeminiActualSummary", original_script)
                self.assertIn('kind: "transcript"', (ne.STUDY_DIR / "legacy_1.md").read_text(encoding="utf8"))
                ne.sync_index()
                self.assertEqual(ne.get_item_detail("legacy_1")["meta"]["kind"], "transcript")

    def test_complete_revision_clears_removed_provider_views_but_preserves_local_edits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.multiple(ne, STATE_DIR=root, ITEMS_DIR=root/"items", DB_PATH=root/"index.db",
                                STUDY_DIR=root/"study", INBOX_DIR=root/"inbox"):
                for retained in ("summary", "transcript"):
                    for local_edit in (True, False):
                        doc = sync.Candidate(f"edit_{retained}_{local_edit}", "", version="1")
                        item = "meet_" + sync.content_digest(doc.document)[:32]
                        both = sync.Material(doc, "A meeting", "## 회의록\n\nBrief\n\n## 스크립트\n\nScript", ("summary", "transcript"), "Brief", "Script")
                        self.assertEqual(sync.save_material(ne, both), "imported")
                        folder = ne.item_dir(item)
                        path = folder / ("refined.md" if retained == "summary" else "views/brief.md")
                        if local_edit:
                            path.write_text("Preserve local editor text", encoding="utf-8")
                        current = sync.Material(sync.replace(doc, version="2"), both.title,
                                                "## 회의록\n\nBrief" if retained == "summary" else "## 스크립트\n\nScript", (retained,),
                                                "Brief" if retained == "summary" else "", "Script" if retained == "transcript" else "")
                        self.assertEqual(sync.save_material(ne, current), "updated")
                        self.assertEqual(path.is_file(), local_edit)
                        if local_edit:
                            self.assertEqual(path.read_text(encoding="utf-8"), "Preserve local editor text")
                        self.assertEqual((folder / "raw.txt").is_file(), retained == "transcript")

    def test_small_poll_limit_eventually_reaches_older_docs_without_reading_cached_bodies(self):
        candidates = [sync.Candidate(f"doc_{i}", "", version="1") for i in range(3)]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.multiple(ne, STATE_DIR=root, ITEMS_DIR=root/"items", DB_PATH=root/"index.db",
                                STUDY_DIR=root/"study", INBOX_DIR=root/"inbox"), \
                 patch.object(sync, "google_oauth_reader", return_value=object()), \
                 patch.object(sync, "discover", return_value=candidates), \
                 patch.object(sync, "fetch_material", side_effect=lambda reader, c: sync.Material(c, c.document, "summary", ("summary",))) as fetch, \
                 patch("builtins.print") as output:
                for remaining in (2, 1, 0, 0):
                    self.assertEqual(sync.main(["--limit", "1"]), 0)
                    self.assertEqual(json.loads(output.call_args.args[0])["deferred"], remaining)
                self.assertEqual([call.args[1].document for call in fetch.call_args_list], ["doc_0", "doc_1", "doc_2"])
                candidates[0] = sync.replace(candidates[0], version="2")
                self.assertEqual(sync.main(["--limit", "1"]), 0)
                self.assertEqual(fetch.call_count, 3)
                self.assertEqual(sync.saved_versions(ne.DB_PATH)["doc_0"], "1")

    def test_poll_rotates_unavailable_and_versionless_documents_at_a_small_limit(self):
        candidates = [sync.Candidate(doc, "", version=version) for doc, version in (
            ("forbidden", "1"), ("unrelated", "1"), ("versionless_new", ""), ("versionless_old", ""),
        )]
        fetched = []
        def fetch(reader, candidate):
            fetched.append(candidate.document)
            if candidate.document == "forbidden":
                raise sync.RemoteError("Fixture Docs", 403)
            if candidate.document == "unrelated":
                return None
            return sync.Material(candidate, "Captured meeting", "## 회의록\n\nActual summary", ("summary",), "Actual summary")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.multiple(ne, STATE_DIR=root, ITEMS_DIR=root/"items", DB_PATH=root/"index.db",
                                STUDY_DIR=root/"study", INBOX_DIR=root/"inbox"), \
                 patch.object(sync, "google_oauth_reader", return_value=object()), \
                 patch.object(sync, "discover", return_value=candidates), \
                 patch.object(sync, "fetch_material", side_effect=fetch), patch("builtins.print"):
                for expected in (1, 0, 0, 0, 1, 1):
                    self.assertEqual(sync.main(["--provider", "google", "--limit", "1"]), expected)
        self.assertEqual(fetched, ["forbidden", "unrelated", "versionless_new", "versionless_old", "forbidden", "forbidden"])

    def test_poll_groups_late_meet_artifacts_by_conference_without_recreating_deleted_meeting(self):
        conference = "conferenceRecords/session"
        summary = sync.Candidate("summary_doc", "", kind="summary", conference=conference)
        script = sync.Candidate("script_doc", "", kind="transcript", conference=conference)
        discovered = [summary]
        def material(_, candidate):
            if candidate.document == summary.document:
                return sync.Material(candidate, "Weekly meeting", "## 회의록\n\nSaved decision", ("summary",), "Saved decision")
            return sync.Material(candidate, "Script", "## 스크립트\n\nExact conversation", ("transcript",), script="Exact conversation")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with (patch.multiple(ne, STATE_DIR=root, ITEMS_DIR=root/"items", DB_PATH=root/"index.db",
                                 STUDY_DIR=root/"study", INBOX_DIR=root/"inbox"),
                  patch.object(sync, "discover", side_effect=lambda *_: discovered),
                  patch.object(sync, "fetch_material", side_effect=material) as fetch):
                def poll():
                    stats = sync.Counter()
                    sync.collect(ne, None, SimpleNamespace(check=False, dry_run=False, limit=5), "", stats, "google")
                    return stats
                self.assertEqual(poll()["imported"], 1)
                item, = ne.search_items(kind="transcript")
                item_id = item["id"]
                (ne.item_dir(item_id) / "views/brief.md").write_text("Local edit", encoding="utf-8")
                discovered[:] = [script, summary]
                self.assertEqual(poll()["updated"], 1)
                updated = ne.get_item_detail(item_id)
                self.assertEqual(updated["views"]["brief"], "Local edit")
                self.assertEqual(updated["refined_text"], "Exact conversation")
                self.assertEqual([row["id"] for row in ne.search_items(kind="transcript")], [item_id])
                self.assertEqual(poll()["cached"], 2)
                self.assertTrue(ne.delete_item(item_id))
                discovered[:] = [script, sync.replace(summary, document="new_alias")]
                self.assertEqual(poll()["cached"], 2)
                self.assertEqual(fetch.call_count, 2)
                self.assertEqual(ne.search_items(kind="transcript"), [])

    def test_discovered_conference_keeps_legacy_ids_and_uses_cached_complement(self):
        candidates = [
            sync.Candidate("legacy_summary", "", kind="summary", conference="conferenceRecords/session"),
            sync.Candidate("legacy_script", "", kind="transcript", conference="conferenceRecords/session"),
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with (patch.multiple(ne, STATE_DIR=root, ITEMS_DIR=root/"items", DB_PATH=root/"index.db",
                                 STUDY_DIR=root/"study", INBOX_DIR=root/"inbox"),
                  patch.object(sync, "discover", return_value=candidates),
                  patch.object(sync, "fetch_material", side_effect=AssertionError("legacy documents already imported"))):
                sync.save_material(ne, sync.Material(candidates[0], "Meeting", "## 회의록\n\nLegacy recap",
                                                     ("summary",), "Legacy recap"))
                sync.save_material(ne, sync.Material(candidates[1], "Meeting transcript", "## 스크립트\n\nLegacy speech",
                                                     ("transcript",), script="Legacy speech"))
                before = {row["id"] for row in ne.search_items(kind="transcript")}
                stats = sync.Counter()
                sync.collect(ne, None, SimpleNamespace(check=False, dry_run=False, limit=5), "", stats, "google")
                self.assertEqual(stats["updated"], 1)
                self.assertEqual({row["id"] for row in ne.search_items(kind="transcript")}, before)
                summary_id = "meet_" + sync.content_digest(candidates[0].document)[:32]
                self.assertEqual(ne.get_item_detail(summary_id)["refined_text"], "Legacy speech")

    def test_legacy_meet_identity_suppresses_new_artifact_after_original_was_deleted(self):
        old = sync.Candidate("old_doc", "", artifact="conferenceRecords/session/smartNotes/old", kind="summary")
        new = sync.Candidate("new_doc", "", kind="transcript", conference="conferenceRecords/session")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with (patch.multiple(ne, STATE_DIR=root, ITEMS_DIR=root/"items", DB_PATH=root/"index.db",
                                 STUDY_DIR=root/"study", INBOX_DIR=root/"inbox"),
                  patch.object(sync, "discover", return_value=[new]),
                  patch.object(sync, "fetch_material", side_effect=AssertionError("deleted conference"))):
                summary = sync.Material(old, "Meeting", "## 회의록\n\nLegacy recap", ("summary",), "Legacy recap")
                self.assertEqual(sync.save_material(ne, summary), "imported")
                item_id = "meet_" + sync.content_digest(old.document)[:32]
                self.assertTrue(ne.delete_item(item_id))
                stats = sync.Counter()
                sync.collect(ne, None, SimpleNamespace(check=False, dry_run=False, limit=5), "", stats, "google")
                self.assertEqual(stats["cached"], 1)
                self.assertFalse(ne.search_items(kind="transcript"))

    def test_dry_run_fetches_document_and_never_writes_to_notes_desk(self):
        with patch("scripts.google_meet_sync.google_oauth_reader", return_value=object()), \
             patch("scripts.google_meet_sync.discover", return_value=[sync.Candidate("fixture", "")]), \
             patch("scripts.google_meet_sync.fetch_material", return_value=sync.Material(sync.Candidate("fixture", ""), "Fixture", "Text", ("summary", "transcript"))), \
             patch("scripts.google_meet_sync.save_material", side_effect=AssertionError("dry run would write")), \
             patch.dict(os.environ), patch("builtins.print") as output:
            self.assertEqual(sync.main(["--dry-run"]), 0)
        result = json.loads(output.call_args.args[0])
        self.assertEqual(result["combined_summary_transcript"], 1)
        self.assertEqual(result["candidates"], 1)
