import json
import io
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

    def test_flash_lite_uses_configured_gemini_only_and_streams(self):
        response = io.BytesIO(b'data: {"choices":[{"delta":{"content":"## Draft"}}]}\n\ndata: [DONE]\n')
        response.headers = Message()
        response.headers["Content-Type"] = "text/event-stream"
        previews = []
        cfg = {"LLM_BASE_URL": "https://gateway.example.test/v1", "LLM_API_KEY": "local-fixture",
               "GEMINI_API_KEY": "google-fixture"}
        with (
            patch.object(engine, "runtime_config", return_value=cfg),
            patch.object(engine._DIRECT_OPENER, "open", return_value=response) as request,
        ):
            options = engine.template_generation_options()
            self.assertTrue(options["flash_lite"])
            self.assertNotIn("google-fixture", json.dumps(options))
            draft, model = engine.llm_chat([{"role": "user", "content": "Example"}],
                                           generation_model="flash_lite", model="ignored-model",
                                           on_preview=previews.append)
            sent = request.call_args.args[0]
            self.assertEqual(sent.full_url, "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
            self.assertEqual(sent.get_header("Authorization"), "Bearer google-fixture")
            self.assertEqual(json.loads(sent.data)["model"], engine.GEMINI_FLASH_LITE_MODEL)
            self.assertEqual((draft, model, previews), ("## Draft", engine.GEMINI_FLASH_LITE_MODEL, ["## Draft"]))
            request.reset_mock()
            cfg.pop("GEMINI_API_KEY")
            self.assertFalse(engine.template_generation_options()["flash_lite"])
            with self.assertRaisesRegex(ValueError, "Gemini API 키"):
                engine.llm_chat([], generation_model="flash_lite")
            request.assert_not_called()

    @staticmethod
    def model_response(content, *, stream=False):
        if stream:
            data = [f'data: {json.dumps({"choices": [{"delta": {"content": chunk}}]})}\n\n' for chunk in content]
            response = io.BytesIO(("".join(data) + "data: [DONE]\n").encode())
        else:
            response = io.BytesIO(json.dumps({"choices": [{"message": {"content": content}}]}).encode())
        response.headers = Message()
        response.headers["Content-Type"] = "text/event-stream" if stream else "application/json"
        return response

    def test_forwarded_billing_notice_skips_same_model_without_leaking_to_draft(self):
        warning = ("This request needs about $0.0123 available. That is more than your balance. "
                   "[Top up](https://enter.pollinations.ai/top-up).")
        expected = "## 요약\n\n검증된 노트"
        config = {
            "LLM_BASE_URL": "https://models.example.test/v1",
            "NOTES_DESK_FAST_MODEL": "balance-model", "NOTES_DESK_DETAIL_MODEL": "working-model",
        }
        previews = []
        with (
            patch.object(engine, "runtime_config", return_value=config),
            patch.object(engine._DIRECT_OPENER, "open", side_effect=[
                self.model_response([warning[:8], warning[8:45], warning[45:]], stream=True),
                self.model_response(expected, stream=False),
            ]) as request,
            patch.object(engine.time, "sleep") as sleep,
        ):
            self.assertEqual(engine.llm_chat([], on_preview=previews.append), (expected, "working-model"))
            self.assertEqual([json.loads(call.args[0].data)["model"] for call in request.call_args_list],
                             ["balance-model", "working-model"])
            self.assertTrue(all(preview == "" for preview in previews))
            sleep.assert_not_called()

    def test_billing_notice_cannot_replace_saved_summary_but_quoted_notice_can(self):
        warning = ("This request needs about $0.0123 available. That is more than your balance. "
                   "[Top up](https://enter.pollinations.ai/top-up).")
        summary = self.view("brief", "## 요약\n\n기존 메모")
        options = {"visual": "none", "generation_model": "flash_lite", "_defer_embeddings": True}
        quoted = "## 요약\n\n원문에서 인용한 안내: " + warning
        with (
            patch.object(engine, "runtime_config", return_value={"GEMINI_API_KEY": "fixture"}),
            patch.object(engine._DIRECT_OPENER, "open", side_effect=[
                self.model_response(warning), self.model_response(quoted),
            ]) as request,
        ):
            with self.assertRaisesRegex(engine.ModelBalanceError, "잔액이 부족"):
                engine.generate_view(self.id, "brief", **options)
            self.assertEqual(summary.read_text(), "## 요약\n\n기존 메모")
            self.assertEqual(request.call_count, 1)
            result = engine.generate_view(self.id, "brief", **options)
            self.assertTrue(result["ok"])
            self.assertIn(quoted, summary.read_text())

    def test_billing_http_and_stream_error_are_redacted_without_retries(self):
        refused = HTTPError("https://models.example.test/v1/chat/completions", 402, "provider details", {},
                            io.BytesIO(b"private account details"))
        stream = io.BytesIO(b'data: {"error":{"code":"insufficient_credits","message":"private account details"}}\n\n')
        stream.headers = Message()
        stream.headers["Content-Type"] = "text/event-stream"
        for response in (refused, stream):
            with self.subTest(response=type(response)):
                open_options = {"side_effect": response} if isinstance(response, HTTPError) else {"return_value": response}
                with patch.object(engine._DIRECT_OPENER, "open", **open_options) as request:
                    with self.assertRaisesRegex(engine.ModelBalanceError, "잔액이 부족") as error:
                        engine.llm_chat([], model="fixture", allow_fallback=False)
                    self.assertNotIn("private account details", str(error.exception))
                    self.assertEqual(request.call_count, 1)

    def test_worker_bridge_shows_billing_message_without_a_traceback(self):
        stream_container_call = server._stream_container_call
        app = Path(engine.__file__).resolve().parent
        bootstrap = (
            f"import sys; sys.path.insert(0, {str(app)!r})\n"
            "import notes_engine\n"
            "def fail(*args, _on_preview, **kwargs):\n"
            "    _on_preview('')\n"
            "    raise notes_engine.ModelBalanceError(notes_engine._MODEL_BALANCE_MESSAGE)\n"
            "notes_engine.generate_view = fail\n"
        )

        def local_worker(command, payload, timeout, on_preview):
            return stream_container_call([sys.executable, "-c", bootstrap + command[-1]],
                                         payload, timeout, on_preview)

        previews = []
        with (
            patch.object(server, "CONTAINER_NAME", "worker-fixture"),
            patch.object(server, "_stream_container_call", side_effect=local_worker),
            self.assertRaises(RuntimeError) as error,
        ):
            server._call_engine(engine.generate_view, self.id, "brief", _on_preview=previews.append)
        self.assertEqual(str(error.exception), engine._MODEL_BALANCE_MESSAGE)
        self.assertEqual(previews, [""])

    def test_flash_lite_context_fallback_keeps_explicit_model(self):
        raw = "Unique source sentence about deployment prerequisites.\n" * 500
        (self.folder / "raw.txt").write_text(raw, encoding="utf-8")
        calls = []
        def chat(messages, **kwargs):
            calls.append(kwargs)
            if kwargs.get("detect_context_limit"):
                raise engine.ModelContextLimit()
            return "## 설명\n\n" + ("검증된 정보입니다. " * 500), engine.GEMINI_FLASH_LITE_MODEL
        with patch.object(engine, "llm_chat", side_effect=chat):
            generated = engine.generate_view(self.id, "detailed", visual="none", generation_model="flash_lite",
                                             _sync_primary=False, _defer_embeddings=True)
        self.assertTrue(generated["ok"])
        self.assertGreater(len(calls), 2)
        self.assertTrue(all(call["generation_model"] == "flash_lite" for call in calls))
        self.assertIn(engine.GEMINI_FLASH_LITE_MODEL, (self.folder / "views" / "detailed.md").read_text())

    def test_lecture_explains_every_section_in_source_order(self):
        topics = ("첫원리", "실습입력", "오류수정", "후반질문")
        spellings = ("Tavlek ", "", "", "Talvek ")
        raw = "\n\n".join(f"**강사** [{i * 12:02d}:00]\n{topic} " + spellings[i] + "원문 설명 " * 1050
                          for i, topic in enumerate(topics))
        (self.folder / "refined.md").write_text(raw, encoding="utf-8")
        engine.save_local_glossary(["PrivateUnrelatedFixture"], {"Tavlek": "Talvek"})
        later_finished = threading.Event()
        previews = []

        def chat(messages, **kwargs):
            source = messages[1]["content"].split("<source>\n", 1)[1].split("\n</source>", 1)[0]
            topic, = [topic for topic in topics if topic in source]
            body = f"## {topic}\n\n{topic}의 조건과 근거 [59:59]\n\n```text\n[59:59]\n```"
            if topic == topics[0]:
                self.assertTrue(later_finished.wait(2), "other sections should run independently")
                self.assertIn("Tavlek → Talvek", messages[1]["content"])
                kwargs["on_preview"](body)
            else:
                self.assertNotIn("on_preview", kwargs)
                if topic != topics[-1]:
                    self.assertNotIn("Tavlek → Talvek", messages[1]["content"])
                later_finished.set()
            self.assertIn("같은 대상을 이 구간에서도 실제로 언급한 경우에만 표기 통일에 참고한다.\nTalvek", messages[1]["content"])
            self.assertNotIn("PrivateUnrelatedFixture", messages[1]["content"])
            self.assertEqual(kwargs["generation_model"], "flash_lite")
            self.assertIn("강의 해설의 연속 구간", messages[1]["content"])
            return body, "fixture"

        with (patch.object(engine, "llm_chat", side_effect=chat) as calls,
              patch.object(engine, "_map_reduce_prepare", side_effect=AssertionError("source was condensed"))):
            result = engine.generate_view(self.id, "lecture", generation_model="flash_lite", visual="none",
                                          _on_preview=previews.append, _defer_embeddings=True)
        self.assertTrue(result["ok"])
        self.assertEqual(calls.call_count, len(topics))
        self.assertEqual(len(previews), 1)
        view = (self.folder / "views" / "lecture.md").read_text()
        offsets = [view.index(f"## {topic}") for topic in topics]
        self.assertEqual(offsets, sorted(offsets))
        self.assertEqual(view.count("[59:59]"), len(topics))  # Literal code is preserved.
        for i in range(len(topics)):
            self.assertIn(f"> 원문 시점 [{i * 12:02d}:00]", view)

    def test_short_detailed_note_of_long_recording_is_rewritten_by_section(self):
        topics = ("첫원리", "실습입력", "오류수정", "후반질문")
        raw = "\n\n".join(f"**강사** [{i * 12:02d}:00]\n{topic} " + "원문 설명 " * 1050 for i, topic in enumerate(topics))
        (self.folder / "refined.md").write_text(raw, encoding="utf-8")
        sections = []

        def chat(messages, **kwargs):
            prompt = messages[1]["content"]
            if "상세 노트의 연속 구간" not in prompt:
                return "## 개요\n\n" + topics[0] + "만 짧게 다룬 초안", "fixture"
            source = prompt.split("<source>\n", 1)[1].split("\n</source>", 1)[0]
            topic, = [topic for topic in topics if topic in source]
            sections.append(topic)
            return f"## {topic}\n\n{topic}의 절차와 근거", "fixture"

        with patch.object(engine, "llm_chat", side_effect=chat):
            result = engine.generate_view(self.id, "detailed", visual="none", _sync_primary=False, _defer_embeddings=True)
        self.assertTrue(result["ok"])
        self.assertEqual(sorted(sections), sorted(topics))
        view = (self.folder / "views" / "detailed.md").read_text()
        self.assertNotIn("짧게 다룬 초안", view)
        offsets = [view.index(f"## {topic}") for topic in topics]
        self.assertEqual(offsets, sorted(offsets))

    def test_lecture_small_context_retries_losslessly_and_empty_section_keeps_previous_view(self):
        raw = "### 00:06:20\n앞부분 " + "내용 " * 1000 + "\n\n[10:00] 뒷부분 " + "내용 " * 1000
        (self.folder / "refined.md").write_text(raw, encoding="utf-8")
        path = self.folder / "views" / "lecture.md"
        original = path.read_text()
        fail = True

        def chat(messages, **_kwargs):
            source = messages[1]["content"].split("<source>\n", 1)[1].split("\n</source>", 1)[0]
            if len(source) > 3500:
                raise engine.ModelContextLimit()
            if "앞부분" in source:
                return "## 첫 주제\n\n[00:06:20] 근거", "fixture"
            return ("" if fail else "## 끝 주제\n\n[10:00] 근거"), "fixture"

        with patch.object(engine, "llm_chat", side_effect=chat):
            with self.assertRaisesRegex(ValueError, "2/2 구간 응답이 비어"):
                engine.generate_view(self.id, "lecture", visual="none", _defer_embeddings=True)
            self.assertEqual(path.read_text(), original)
            fail = False
            engine.generate_view(self.id, "lecture", visual="none", _defer_embeddings=True)
        out = path.read_text()
        self.assertLess(out.index("## 첫 주제"), out.index("## 끝 주제"))
        self.assertIn("[00:06:20] 근거", out)
        self.assertIn("[10:00] 근거", out)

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
        engine.set_workspace_preferences(recording_detailed_note=True)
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

    def test_source_extraction_shared_across_templates_until_transcript_changes(self):
        source = "긴 원문입니다. " * 18001
        script = self.folder / "refined.md"
        script.write_text(source)
        with (
            patch.object(engine, "_map_reduce_prepare", return_value="긴 원문의 근거") as prepare,
            patch.object(engine, "llm_chat", return_value=("## 작성된 노트", "fixture")),
            patch.object(engine, "index_item_embeddings"),
        ):
            engine.generate_view(self.id, "timeline", visual="none")
            engine.generate_view(self.id, "interview", visual="none")
            prepare.assert_called_once()
            script.write_text(source + "새 발언")
            engine.generate_view(self.id, "interview", visual="none")
            self.assertEqual(prepare.call_count, 2)

    def test_medium_transcript_uses_full_source_and_falls_back_for_small_context_models(self):
        text = "첫 문장." + " 발언을 시간순으로 보존한다." * 1200 + "마지막 문장."
        (self.folder / "refined.md").write_text(text)
        with (
            patch.object(engine, "_map_reduce_prepare", return_value="압축한 근거") as prepare,
            patch.object(engine, "llm_chat", return_value=("## 시간순 요약", "fixture")) as model,
            patch.object(engine, "index_item_embeddings"),
        ):
            engine.generate_view(self.id, "timeline", visual="none")
            prepare.assert_not_called()
            self.assertIn(text, model.call_args.args[0][1]["content"])
            model.side_effect = [engine.ModelContextLimit("context length"), ("## 시간순 요약", "fixture")]
            engine.generate_view(self.id, "timeline", visual="none")
            prepare.assert_called_once()
            self.assertIn("압축한 근거", model.call_args.args[0][1]["content"])
            self.assertNotIn(text, model.call_args.args[0][1]["content"])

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

    def test_generation_exposes_actual_provider_draft_before_atomic_save(self):
        release_provider = threading.Event()
        first_chunk = "## 작성 중인 본문\n\n"
        real_body = "예시 내용 " * 450

        class Provider(BaseHTTPRequestHandler):
            def do_POST(provider):
                provider.rfile.read(int(provider.headers["Content-Length"]))
                provider.send_response(200)
                provider.send_header("Content-Type", "text/event-stream")
                provider.end_headers()

                def delta(text):
                    data = json.dumps({"choices": [{"delta": {"content": text}}]})
                    provider.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                    provider.wfile.flush()

                delta(first_chunk + real_body)
                release_provider.wait(8)
                delta("마지막 단락.")
                provider.wfile.write(b"data: [DONE]\n\n")

        def launch(handler):
            instance = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            self.addCleanup(instance.server_close)
            threading.Thread(target=instance.serve_forever, daemon=True).start()
            self.addCleanup(instance.shutdown)
            return f"http://127.0.0.1:{instance.server_port}"

        model = launch(Provider)
        base = launch(server.NotesHandler)
        generate = f"/api/items/{self.id}/generate"
        path = self.folder / "views" / "detailed.md"
        before = path.read_bytes()

        def request(route, payload=None, owner="owner@example.test"):
            req = Request(base + route, data=json.dumps(payload).encode() if payload is not None else None,
                          headers={"Content-Type": "application/json", "Tailscale-User-Login": owner})
            with urlopen(req, timeout=5) as response:
                return json.load(response)

        def get_job(until):
            deadline = time.monotonic() + 7
            while time.monotonic() < deadline:
                job = request(job_url)["job"]
                if until(job):
                    return job
                time.sleep(.02)
            self.fail("Generation job did not reach expected state")

        with (
            patch.multiple(server, ALLOW_LOCALHOST=True, CONTAINER_NAME=""),
            patch.object(engine, "runtime_config", return_value={"LLM_BASE_URL": model}),
            patch.object(engine, "embed_texts", return_value=([], "")),
        ):
            job_url = "/api/jobs/" + request(generate, {"template_key": "detailed", "visual": "none"})["job_id"]
            try:
                shown = get_job(lambda job: bool(job.get("preview_text")))
                self.assertEqual(shown["status"], "running")
                self.assertEqual(shown["preview_text"], (first_chunk + real_body)[:2000])
                self.assertNotIn("preview_owner", shown)
                self.assertEqual(path.read_bytes(), before)
                with self.assertRaises(HTTPError) as wrong_account:
                    request(job_url, owner="other@example.test")
                with wrong_account.exception:
                    self.assertEqual(wrong_account.exception.code, 404)
            finally:
                release_provider.set()
            complete = get_job(lambda job: job["status"] != "running")
            self.assertEqual(complete["status"], "done", complete)
            self.assertNotIn("preview_text", complete)
            self.assertIn("마지막 단락.", path.read_text(encoding="utf-8"))

    def test_host_container_pipe_delivers_preview_before_final_json(self):
        published = threading.Event()
        snapshots = []
        gate = self.state / "release-draft"
        child = (
            "import json, pathlib, sys, time\n"
            "payload = json.load(sys.stdin)\n"
            "print('__NOTES_PREVIEW__:' + json.dumps(payload['draft']), flush=True)\n"
            "deadline = time.monotonic() + 7\n"
            "while time.monotonic() < deadline and not pathlib.Path(sys.argv[1]).exists(): time.sleep(0.02)\n"
            "print(json.dumps({'ok': pathlib.Path(sys.argv[1]).exists()}), flush=True)\n"
        )

        def preview(text):
            snapshots.append(text)
            published.set()

        results = []
        worker = threading.Thread(target=lambda: results.append(server._stream_container_call(
            [sys.executable, "-c", child, str(gate)], json.dumps({"draft": "초안 A\nB"}), 10, preview,
        )), daemon=True)
        worker.start()
        try:
            self.assertTrue(published.wait(5))
            self.assertEqual(snapshots, ["초안 A\nB"])
            self.assertTrue(worker.is_alive())
        finally:
            gate.touch()
            worker.join(10)
        self.assertEqual(json.loads(results[0].stdout), {"ok": True})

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
