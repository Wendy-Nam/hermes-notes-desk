import json
import os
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
                old = sync.Material(candidate, "Google Meet example", "## Transcript\n\nVerbatimChronology", ("summary", "transcript"))
                self.assertEqual(sync.save_material(ne, old), "imported")
                row, = ne.search_items("VerbatimChronology", kind="study")
                item = row["id"]
                self.assertEqual(ne.get_item_detail(item)["raw_text"], old.text)
                self.assertEqual(row["recorded_at"], "2026-12-06 19:45 KST")
                self.assertEqual(sync.saved_versions(ne.DB_PATH), {"example_doc": "1"})
                self.assertEqual(sync.save_material(ne, old), "unchanged")
                new = sync.Material(candidate, old.title, "## Transcript\n\nCorrectedChronology", old.kinds)
                self.assertEqual(sync.save_material(ne, new), "updated")
                self.assertFalse(ne.search_items("VerbatimChronology", kind="study"))
                self.assertEqual([r["id"] for r in ne.search_items("CorrectedChronology", kind="study")], [item])
                ne.sync_index()
                self.assertEqual(ne.get_item_detail(item)["raw_text"], new.text)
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
                self.assertEqual(fetch.call_args.args[1].version, "2")
                self.assertEqual(sync.saved_versions(ne.DB_PATH)["doc_0"], "2")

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
