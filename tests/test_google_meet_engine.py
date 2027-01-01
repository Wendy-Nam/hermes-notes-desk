import json
import shutil
import tempfile
import threading
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import notes_engine as engine
import server


class GoogleMeetCanonicalEngineTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        app = root / "app"
        app.mkdir()
        shutil.copyfile(Path(engine.__file__).with_name("templates.yaml"), app / "templates.yaml")
        paths = patch.multiple(
            engine, APP_DIR=app, STATE_DIR=root, ITEMS_DIR=root / "items", DB_PATH=root / "index.db",
            INBOX_DIR=root / "inbox", STUDY_DIR=root / "study",
        )
        paths.start()
        self.addCleanup(paths.stop)
        engine.ensure_dirs()
        self.item = "meet_fixture"
        self.source_ref = "https://docs.google.com/document/d/synthetic/edit"
        self.archive = engine.STUDY_DIR / f"{self.item}.md"
        self.item_dir = engine.item_dir(self.item)
        self.script = "[00:45] 홍길동: ActualScript 내용은 고객 논의 중 실제로 나온 내용입니다."
        self.brief = "## 요약\n\nActualSummary 기록은 실제 Google 문서의 공식 회의 요약입니다."

    def write_archive(self, kind):
        props = {
            "item_id": self.item, "kind": kind, "source_ref": self.source_ref,
            "source_type": "google_meet", "category": "meeting", "title": "고객 온보딩 준비",
            "created": "2026-12-06 10:00 KST",
        }
        frontmatter = "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in props.items())
        self.archive.write_text(f"---\n{frontmatter}\n---\n\nArchivedCombinedFixture\n", encoding="utf-8")

    def test_sync_keeps_one_transcript_and_indexes_actual_sources(self):
        self.write_archive("study")
        self.assertEqual(engine.sync_index(), {"imported": 0, "skipped": 1})
        self.assertFalse((self.item_dir / "raw.txt").exists())
        engine.save_meta(self.item, {"kind": "study", "source_type": "google_meet", "source_ref": self.source_ref})
        (self.item_dir / "raw.txt").write_text("ArchivedCombinedFixture", encoding="utf-8")
        engine.index_item(self.item)
        with closing(engine.get_db()) as conn, conn:
            conn.execute("INSERT INTO rag_chunks VALUES (?, ?, ?, '', 0, ?, '', ?, 1, '', '')", (
                "old-combined", self.item, "source", "ArchivedCombinedFixture", engine._pack_vec([1]),
            ))
        self.write_archive("transcript")
        (self.item_dir / "refined.md").write_text(self.script, encoding="utf-8")
        (self.item_dir / "views/brief.md").write_text(self.brief, encoding="utf-8")
        source_before = self.archive.read_bytes()
        for _ in range(2):
            self.assertEqual(engine.sync_index()["imported"], 1)
        self.assertEqual(engine.search_items(kind="study"), [])
        self.assertEqual([row["id"] for row in engine.search_items(kind="transcript")], [self.item])
        detail = engine.get_item_detail(self.item)
        self.assertEqual(detail["meta"]["category"], "meeting")
        self.assertEqual(detail["meta"]["source_ref"], self.source_ref)
        self.assertEqual(detail["raw_text"], self.script)
        self.assertEqual(detail["refined_text"], self.script)
        self.assertEqual(detail["views"], {"brief": self.brief})
        self.assertEqual(self.archive.read_bytes(), source_before)
        self.assertFalse(engine.search_items("ArchivedCombinedFixture"))
        self.assertEqual(engine.rag_status()["total_chunks"], 0)
        chunks = engine._chunk_document_for_rag(self.item)
        self.assertEqual([(chunk["source_kind"], chunk["text"]) for chunk in chunks], [
            ("view:brief", self.brief), ("transcript", self.script),
        ])

    def test_summary_only_does_not_invent_script_and_supports_native_pdf_and_optional_views(self):
        self.write_archive("transcript")
        (self.item_dir / "raw.txt").write_text("ArchivedCombinedFixture", encoding="utf-8")
        (self.item_dir / "views/brief.md").write_text(self.brief, encoding="utf-8")
        engine.sync_index()
        content_before = self.archive.read_bytes()
        detail = engine.get_item_detail(self.item)
        self.assertFalse(detail["raw_text"])
        self.assertFalse(detail["refined_text"])
        self.assertTrue(detail["views"]["brief"])
        self.assertEqual(engine.backfill_notes(force=True)["attempted"], 0)
        self.assertEqual(engine.backfill_briefs()["seeded"], 0)
        with self.assertRaises(ValueError):
            engine.re_refine_item(self.item)
        with self.assertRaises(ValueError):
            engine.reprocess_existing_file(self.archive)
        with self.assertRaises(ValueError):
            engine.generate_view(self.item, "brief")
        with self.assertRaises(ValueError):
            engine.export_editorial_pdf(self.item, "refined")
        # Only the Google source is immutable. A missing transcript must not be invented.
        for key in ("raw", "refined"):
            self.assertFalse(engine.save_view_edit(self.item, key, "rewrite")["ok"])

        def fake_pdf(path, **document):
            self.assertIn("ActualSummary", document["content"])
            self.assertNotIn("ArchivedCombinedFixture", document["content"])
            path.write_bytes(b"%PDF-1.7\nsynthetic")
            return 0

        with patch("pdf_export.write_pdf", side_effect=fake_pdf):
            self.assertTrue(engine.export_editorial_pdf(self.item)["ok"])
        with (
            patch.object(engine, "llm_chat", return_value=("## 상세 노트", "fixture")) as model,
            patch.object(engine, "index_item_embeddings"),
        ):
            self.assertTrue(engine.generate_view(self.item, "detailed", visual="none")["ok"])
            self.assertIn("ActualSummary", model.call_args.args[0][1]["content"])
            self.assertNotIn("ArchivedCombinedFixture", model.call_args.args[0][1]["content"])
            self.assertTrue(engine.pin_qa(self.item, "질문", "상세 노트에 대한 답")["ok"])
        self.assertEqual(self.archive.read_bytes(), content_before)
        self.assertFalse((self.item_dir / "refined.md").exists())
        self.assertEqual((self.item_dir / "views/brief.md").read_text(encoding="utf-8"), self.brief)

    def test_local_meet_edits_do_not_modify_the_google_archive(self):
        self.write_archive("transcript")
        brief = self.item_dir / "views/brief.md"
        brief.write_text(self.brief, encoding="utf-8")
        engine.sync_index()
        archive = self.archive.read_bytes()
        with patch.object(engine, "index_item_embeddings"):
            result = engine.save_view_edit(self.item, "brief", "updated summary")
        self.assertTrue(result["ok"])
        self.assertEqual(brief.read_text(encoding="utf-8"), "updated summary\n")
        self.assertEqual(self.archive.read_bytes(), archive)

    def test_canonical_archive_restores_only_explicit_google_sections(self):
        self.write_archive("transcript")
        with self.archive.open("a", encoding="utf-8") as archive:
            archive.write("\n## 요약\n\n" + self.brief.removeprefix("## 요약\n\n"))
            archive.write("\n\n## 스크립트\n\n" + self.script + "\n")
        self.assertEqual(engine.sync_index()["imported"], 1)
        detail = engine.get_item_detail(self.item)
        self.assertEqual(detail["refined_text"], self.script)
        self.assertIn("ActualSummary", detail["views"]["brief"])
        self.assertFalse(engine.search_items("ArchivedCombinedFixture"))

    def test_http_keeps_native_google_source_views_readable_and_read_only(self):
        self.write_archive("transcript")
        (self.item_dir / "views/brief.md").write_text(self.brief, encoding="utf-8")
        engine.sync_index()
        with patch.object(server, "ALLOW_LOCALHOST", True), server.ThreadingHTTPServer(
            ("127.0.0.1", 0), server.NotesHandler,
        ) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                with closing(HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)) as client:
                    endpoint = f"/api/items/{self.item}"
                    client.request("GET", endpoint)
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    detail = json.loads(response.read())
                    self.assertEqual(detail["meta"]["source_type"], "google_meet")
                    self.assertEqual(detail["views"]["brief"], self.brief)
                    for action, payload in (("generate", {"template_key": "brief"}), ("refine", {})):
                        client.request("POST", f"{endpoint}/{action}", json.dumps(payload), {"Content-Type": "application/json"})
                        response = client.getresponse()
                        self.assertEqual(response.status, 409)
                        response.read()
            finally:
                httpd.shutdown()
                thread.join(timeout=3)
