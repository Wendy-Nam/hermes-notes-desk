import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import connection_settings
import notes_engine as engine
import notion_import as notion


PAGE = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
MEETING = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
SUMMARY = "cccccccc-cccc-cccc-cccc-cccccccccccc"
NOTES = "dddddddd-dddd-dddd-dddd-dddddddddddd"
SCRIPT = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"


def markdown(block, transcript=False):
    return f"/pages/{block}/markdown?markdown_version=v2&include_transcript={str(transcript).lower()}"


class NotionImportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        paths = patch.multiple(
            engine, STATE_DIR=root, ITEMS_DIR=root / "items", DB_PATH=root / "index.db",
            INBOX_DIR=root / "inbox", STUDY_DIR=root / "study",
        )
        paths.start()
        self.addCleanup(paths.stop)
        self.responses = {}
        self.calls = []
        config = patch.object(engine, "runtime_config", return_value={
            "NOTES_DESK_SETTINGS_ADMIN_LOGIN": "owner@example.test",
            notion.TOKEN_KEY: "synthetic-key",
        })
        config.start()
        self.addCleanup(config.stop)
        request = patch.object(notion, "_request", side_effect=self.respond)
        request.start()
        self.addCleanup(request.stop)

    def respond(self, token, path, *, deadline):
        self.assertEqual(token, "synthetic-key")
        self.calls.append(path)
        response = self.responses[path]
        if isinstance(response, ValueError):
            raise response
        return response

    def ingest(self, url, **opts):
        return notion.ingest_notion_url(url, login="owner@example.test", local_admin=False, templates=(), **opts)

    def test_url_validation_only_accepts_notion_https_page_ids(self):
        self.assertEqual(notion._link_ids(
            f"https://team.notion.site/team/Some-Page-{PAGE.replace('-', '')}?pvs=4#{MEETING}"
        ), (PAGE, MEETING))
        self.assertEqual(notion._link_ids(f"https://www.notion.com/{PAGE}"), (PAGE, PAGE))
        for link in (
            f"https://www.notion.so.example.test/{PAGE}", f"https://notion.site@www.notion.so/{PAGE}",
            f"https://www.notion.so:81/{PAGE}", f"http://www.notion.so/{PAGE}", "https://www.notion.so/wiki",
        ):
            with self.subTest(link=link), self.assertRaises(ValueError):
                notion._link_ids(link)

    def test_only_settings_admin_can_use_workspace_token(self):
        with self.assertRaisesRegex(ValueError, "관리자만"):
            notion.ingest_notion_url(f"https://www.notion.so/{PAGE}", login="guest@example.test", local_admin=False)
        self.assertEqual(self.calls, [])

    def test_page_import_keeps_exact_source_and_local_edits(self):
        self.responses.update({
            f"/blocks/{PAGE}": {"type": "child_page"},
            f"/pages/{PAGE}": {"properties": {"이름": {
                "type": "title", "title": [{"plain_text": "프로젝트 기록"}],
            }}, "created_time": "2026-12-02T12:01:00Z"},
            markdown(PAGE): {"markdown": "## 준비\n\n읽기 및 실습을 진행합니다.", "truncated": True},
        })
        with patch.object(engine, "generate_view") as generate:
            result = self.ingest(f"https://example.notion.site/Project-{PAGE}", series="프로젝트")
        generate.assert_not_called()
        self.assertEqual(result["kind"], "study")
        self.assertEqual(result["title"], "프로젝트 기록")
        self.assertIn("일부", result["warning"])
        item_id = result["item_id"]
        meta = engine.load_meta(item_id)
        self.assertEqual(meta["recorded_at"], "2026-12-02T21:01:00+09:00")
        self.assertEqual(meta["source_ref"], f"https://www.notion.so/{PAGE.replace('-', '')}")
        self.assertEqual(meta["series"], "프로젝트")
        self.assertEqual(engine.search_items("실습을", kind="study")[0]["id"], item_id)
        path = engine.item_dir(item_id) / "raw.txt"
        self.assertIn("읽기 및 실습을", path.read_text())
        path.write_text("내가 편집한 본문", encoding="utf-8")
        again = self.ingest(f"https://www.notion.so/{PAGE.replace('-', '')}")
        self.assertEqual(again["item_id"], item_id)
        self.assertEqual(again["status"], "unchanged")
        self.assertEqual(path.read_text(), "내가 편집한 본문")

    def test_meeting_stores_separate_transcript_summary_and_notes(self):
        self.responses.update({
            f"/blocks/{MEETING}": {
                "type": "meeting_notes", "meeting_notes": {
                    "title": [{"plain_text": "프로젝트 회의"}], "status": "notes_ready",
                    "children": {"summary_block_id": SUMMARY, "notes_block_id": NOTES, "transcript_block_id": SCRIPT},
                    "recording": {"start_time": "2026-12-02T12:01:00Z", "end_time": "2026-12-02T12:32:02Z"},
                },
            },
            markdown(SUMMARY): {"markdown": "회의 요약 줄"},
            markdown(NOTES): {"markdown": "회의 상세 메모 줄"},
            markdown(SCRIPT, True): {"markdown": "홍길동 00:13 공개된 전사 줄"},
        })
        url = f"https://www.notion.so/{PAGE}#{MEETING}"
        result = self.ingest(url)
        self.assertEqual(result["kind"], "transcript")
        self.assertEqual(result["warning"], "")
        item_id = result["item_id"]
        detail = engine.get_item_detail(item_id)
        self.assertEqual(detail["views"], {"brief": "회의 요약 줄", "detailed": "회의 상세 메모 줄"})
        self.assertEqual(detail["refined_text"], "홍길동 00:13 공개된 전사 줄")
        self.assertEqual(detail["meta"]["duration"], "31:02")
        self.assertEqual(detail["meta"]["recorded_at"], "2026-12-02T21:01:00+09:00")
        self.assertEqual(detail["meta"]["source_ref"], notion._source_url(PAGE, MEETING))
        self.assertEqual(self.ingest(url)["status"], "unchanged")
        with closing(engine.get_db()) as conn:
            self.assertEqual(conn.execute("SELECT id FROM items").fetchone()["id"], item_id)
            self.assertIsNotNone(conn.execute("SELECT 1 FROM rag_dirty_items WHERE item_id=?", (item_id,)).fetchone())

    def test_legacy_block_uses_section_children_and_keeps_missing_transcript_explicit(self):
        self.responses.update({
            f"/blocks/{MEETING}": {"type": "transcription", "transcription": {
                "title": [{"plain_text": "요약 전용 회의"}], "children": {"summary_block_id": SUMMARY},
            }},
            markdown(SUMMARY): notion.NotionError(400, "no markdown"),
            f"/blocks/{SUMMARY}": {"type": "paragraph", "paragraph": {}, "has_children": True, "id": SUMMARY},
            f"/blocks/{SUMMARY}/children?page_size=100": {
                "results": [{"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "간단 요약"}]}}],
            },
            markdown(MEETING, True): {"markdown": """
<meeting-notes>
<meeting-notes-section-transcript>Transcript omitted</meeting-notes-section-transcript>
</meeting-notes>"""},
        })
        result = self.ingest(f"https://www.notion.so/{MEETING}")
        self.assertIn("스크립트를 찾지 못했습니다", result["warning"])
        detail = engine.get_item_detail(result["item_id"])
        self.assertEqual(detail["views"], {"brief": "간단 요약"})
        self.assertEqual(detail.get("refined_text"), "")

    def test_private_credential_redaction_and_clearing(self):
        payload = {"values": {notion.TOKEN_KEY: "example-credential"}}
        state_dir = engine.STATE_DIR
        result = connection_settings._patch_settings(state_dir, {}, payload)
        self.assertTrue(result["configured"][notion.TOKEN_KEY])
        self.assertNotIn("example-credential", json.dumps(result))
        self.assertEqual((state_dir / connection_settings.SETTINGS_FILE).stat().st_mode & 0o777, 0o600)
        cleared = connection_settings._patch_settings(state_dir, {}, {"clear": [notion.TOKEN_KEY]})
        self.assertFalse(cleared["configured"][notion.TOKEN_KEY])


if __name__ == "__main__":
    unittest.main()
