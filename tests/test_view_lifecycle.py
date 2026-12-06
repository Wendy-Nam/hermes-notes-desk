import json
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import notes_engine as engine
import server


class ViewLifecycleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        app = self.state / "app"
        app.mkdir()
        shutil.copyfile(Path(engine.__file__).with_name("templates.yaml"), app / "templates.yaml")
        env = patch.multiple(
            engine, APP_DIR=app, STATE_DIR=self.state, ITEMS_DIR=self.state / "items",
            DB_PATH=self.state / "index.db", INBOX_DIR=self.state / "inbox", STUDY_DIR=self.state / "study",
            LEARNED_GLOSSARY_PATH=app / "glossary.learned.yaml",
        )
        env.start()
        self.addCleanup(env.stop)
        engine.ensure_dirs()
        self.id = "plaud_7eef00"
        self.folder = engine.item_dir(self.id)
        self.source = engine.INBOX_DIR / "meeting.md"
        self.source.write_text(
            "---\nplaud_id: 1237eef00\ntitle: Example\n---\n"
            "# Example\n\n## 요약\n\nOld mirrored summary\n\n## 전사본\n\n"
            "The source transcript is long enough to become a RAG passage.\n",
            encoding="utf-8",
        )
        self.original = self.source.read_bytes()
        (self.folder / "raw.txt").write_text("This original transcript is long enough for indexing.", encoding="utf-8")
        engine.save_meta(self.id, {
            "title": "2026-12-06 Example", "kind": "transcript", "category": "lecture",
            "recommended_template": "lecture", "plaud_id": "1237eef00", "md_path": str(self.source),
        })
        self.view("detailed", "## Detailed\n\n- [ ] Shared action phrase")
        self.view("lecture", "## Optional\n\nOnlyLectureTerm is a searchable entry.\n- [ ] Unique action phrase\n- [ ] Shared action phrase\n")
        self.view("timeline", "## Timeline remains")
        engine.index_item(self.id)

    def view(self, key, text):
        path = self.folder / "views" / (key + ".md")
        path.write_text(text, encoding="utf-8")
        return path

    @staticmethod
    def embeddings(texts, **_):
        return [[1.0] for _ in texts], "fixture"

    def test_removes_only_selected_view_from_all_current_indexes(self):
        (self.folder / "refined.md").write_text("Refined original unchanged.", encoding="utf-8")
        (self.folder / "qa.json").write_text('[{"question": "Keep Q&A", "answer": "Separate material"}]', encoding="utf-8")
        (self.folder / "exports" / "keep.pdf").write_bytes(b"%PDF-fixture")
        self.assertTrue(engine.save_action(self.id, "lecture", "Unique action phrase", True))
        self.assertTrue(engine.save_action(self.id, "lecture", "Shared action phrase", True))
        with patch.object(engine, "embed_texts", side_effect=self.embeddings):
            engine.index_item_embeddings(self.id)
            self.assertTrue(any(hit["source_kind"] == "view:lecture" for hit in engine.rag_search("OnlyLectureTerm")))
            self.assertTrue(engine.delete_view(self.id, "lecture"))
            self.assertTrue(engine.delete_view(self.id, "lecture"))
            hits = engine.rag_search("OnlyLectureTerm")
            self.assertFalse(any("OnlyLectureTerm" in hit["text"] or hit["source_kind"] == "view:lecture" for hit in hits))
        self.assertEqual(engine.search_items("OnlyLectureTerm"), [])
        self.assertEqual([row["view_key"] for row in engine.list_actions()], ["detailed"])
        self.assertTrue(engine.list_actions()[0]["saved"])
        with closing(engine.get_db()) as conn:
            self.assertEqual([row["task_text"] for row in conn.execute("SELECT task_text FROM saved_actions")], ["Shared action phrase"])
        detail = engine.get_item_detail(self.id)
        self.assertEqual(set(detail["views"]), {"detailed", "timeline"})
        self.assertEqual(detail["deletable_views"], ["timeline"])
        self.assertEqual(detail["exports"], ["keep.pdf"])
        self.assertEqual(detail["qas"][0]["question"], "Keep Q&A")
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_protects_defaults_and_rejects_invalid_paths(self):
        for key in ("raw", "refined", "brief", "Brief__deep", "detailed", "Detailed__deep", "legacy_summary", "../raw"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                engine.delete_view(self.id, key)
        self.assertFalse(engine.delete_view(self.id, "missing"))
        self.assertFalse(engine.delete_view("missing", "lecture"))

    def test_sync_and_auto_generation_cannot_reintroduce_removed_view(self):
        for key in ("detailed", "timeline"):
            (self.folder / "views" / (key + ".md")).unlink()
        self.assertTrue(engine.delete_view(self.id, "lecture"))
        engine.sync_index()
        self.assertEqual(engine.get_item_detail(self.id)["views"], {})
        with patch.object(engine, "llm_chat") as provider:
            self.assertTrue(engine.generate_view(self.id, "lecture")["skipped"])
            provider.assert_not_called()
        self.assertFalse(engine.save_view_edit(self.id, "lecture", "Stale editor draft")["ok"])
        self.assertEqual(self.source.read_bytes(), self.original)
        self.view("brief", "## Existing brief")

        with (
            patch.object(engine, "classify_and_title", return_value={
                "title": "Example", "category": "lecture", "recommended_template": "lecture", "speakers": ["강사"],
            }),
            patch.object(engine, "refine_transcript_text", return_value="**강사** Enough refined material."),
            patch.object(engine, "learn_glossary_from_item"),
            patch.object(engine, "llm_chat", return_value=("## Detailed again", "fixture")) as provider,
            patch.object(engine, "embed_texts", return_value=([], "")),
        ):
            engine.backfill_notes(min_chars=1)
        provider.assert_called_once()
        self.assertEqual(set(engine.get_item_detail(self.id)["views"]), {"detailed", "brief"})
        self.assertEqual((self.folder / "views" / "brief.md").read_text(encoding="utf-8"), "## Existing brief")

    def test_old_embedding_and_generation_cannot_publish_after_deletion(self):
        def delete_on_embed(texts, **kwargs):
            engine.delete_view(self.id, "lecture")
            return self.embeddings(texts, **kwargs)

        with patch.object(engine, "embed_texts", side_effect=delete_on_embed):
            self.assertTrue(engine.index_item_embeddings(self.id)["skipped"])
        self.assertEqual(engine.rag_status()["total_chunks"], 0)

        with patch.object(engine, "embed_texts", return_value=([], "")):
            def model(_messages, **_):
                engine.delete_view(self.id, "timeline")
                return "Would resurrect the deleted view", "fixture"

            with patch.object(engine, "llm_chat", side_effect=model), self.assertRaisesRegex(ValueError, "보기가 바뀌었습니다"):
                engine.generate_view(self.id, "timeline", restore_deleted=True)
            self.assertNotIn("timeline", engine.get_item_detail(self.id)["views"])

    def test_failure_preserves_old_view_and_explicit_regeneration_restores_exact_variant(self):
        path = self.view("study_guide__deep", "Old deep matrix")
        self.view("study_guide", "Keep standard")
        with patch.object(engine, "llm_chat", side_effect=RuntimeError("upstream failure")), self.assertRaises(RuntimeError):
            engine.generate_view(self.id, "study_guide", difficulty="deep", restore_deleted=True)
        self.assertEqual(path.read_text(encoding="utf-8"), "Old deep matrix")
        with patch.object(engine, "index_item", side_effect=sqlite3.Error("write failed")), self.assertRaises(sqlite3.Error):
            engine.delete_view(self.id, "study_guide__deep")
        self.assertEqual(path.read_text(encoding="utf-8"), "Old deep matrix")
        self.assertTrue(engine.delete_view(self.id, "study_guide__deep"))
        with patch.object(engine, "llm_chat", return_value=("## New deep matrix", "fixture")), patch.object(engine, "embed_texts", return_value=([], "")):
            result = engine.generate_view(self.id, "study_guide", difficulty="deep", restore_deleted=True)
        self.assertEqual(result["view_key"], "study_guide__deep")
        self.assertIn("New deep matrix", path.read_text(encoding="utf-8"))
        self.assertEqual((self.folder / "views" / "study_guide.md").read_text(encoding="utf-8"), "Keep standard")
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_queued_script_regeneration_preserves_the_newer_edit(self):
        path = self.folder / "refined.md"
        path.write_text("Old script", encoding="utf-8")
        revision = engine.view_revision(self.id, "refined")
        self.assertTrue(engine.save_view_edit(self.id, "refined", "Newer script")["ok"])
        with patch.object(engine, "refine_transcript_text") as refine:
            with self.assertRaisesRegex(ValueError, "스크립트가 바뀌었습니다"):
                engine.re_refine_item(self.id, expected_revision=revision)
            refine.assert_not_called()
        self.assertEqual(path.read_text(encoding="utf-8"), "Newer script\n")

    def test_http_deletes_orphan_instance_and_regenerates_existing_definition(self):
        self.view("old_custom", "Template definition removed separately")
        engine.index_item(self.id)
        with (
            patch.multiple(server, ALLOW_LOCALHOST=True, CONTAINER_NAME=""),
            patch.object(engine, "llm_chat", return_value=("## Updated summary", "fixture")),
            patch.object(engine, "refine_transcript_text", return_value="**화자 1** [00:01]: Updated script"),
            patch.object(engine, "embed_texts", return_value=([], "")),
            ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler) as httpd,
        ):
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{httpd.server_port}"

            def api(path, method="GET", body=None):
                request = Request(base + path, method=method, headers={"Content-Type": "application/json"},
                                  data=json.dumps(body).encode() if body is not None else None)
                try:
                    with urlopen(request, timeout=5) as response:
                        return response.status, json.load(response)
                except HTTPError as e:
                    with e:
                        return e.code, json.load(e)

            try:
                item = f"/api/items/{self.id}"
                self.assertIn("old_custom", api(item)[1]["deletable_views"])
                self.assertEqual(api(item + "/views/old_custom", "DELETE")[0], 200)
                for key in ("detailed", "brief", "refined"):
                    self.assertEqual(api(item + f"/views/{key}", "DELETE")[0], 400)
                self.assertEqual(api(item + "/generate", "POST", {"template_key": "old_custom"})[0], 400)
                self.assertEqual(api(item + "/views/lecture", "DELETE")[0], 200)
                for key in ("refined", "detailed", "brief", "lecture"):
                    path, body = ("/refine", {}) if key == "refined" else (
                        "/generate", {"template_key": key, "visual": "none"},
                    )
                    code, job = api(item + path, "POST", body)
                    self.assertEqual(code, 202)
                    for _ in range(100):
                        result = api(f"/api/jobs/{job['job_id']}")[1]["job"]
                        if result["status"] != "running":
                            break
                        time.sleep(0.01)
                    self.assertEqual(result["status"], "done", result)
                    self.assertEqual(result["result"]["view_key"], key)
                detail = api(item)[1]
                self.assertIn("Updated script", detail["refined_text"])
                for key in ("detailed", "brief", "lecture"):
                    self.assertIn("Updated summary", detail["views"][key])
                self.assertIsNotNone(engine.get_template_def("lecture"))
            finally:
                httpd.shutdown()
