import io
import json
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import doc_ingest as ingest
import server


class YouTubeIngestTest(unittest.TestCase):
    video = "https://youtu.be/jNQXAC9IVRw?t=15"
    canonical = "https://www.youtube.com/watch?v=jNQXAC9IVRw"

    def test_canonical_video_reaches_gemini_after_caption_error(self):
        unavailable = subprocess.CalledProcessError(1, ["yt-dlp"])
        with (
            patch.object(ingest, "_youtube_command", return_value=["yt-dlp"]),
            patch.object(ingest, "_youtube_proxy"),
            patch.object(ingest.subprocess, "run", side_effect=unavailable),
            patch.object(ingest.ne, "runtime_config", return_value={"GEMINI_API_KEY": "fixture-key"}),
            patch.object(ingest, "_gemini_youtube", return_value=("영상", "시청 노트", "gemini-3.5-flash")) as gemini,
        ):
            title, body, meta = ingest.extract_youtube(self.video)
        self.assertEqual((title, body, meta["method"]), ("영상", "시청 노트", "gemini_video"))
        gemini.assert_called_once_with(self.canonical, "fixture-key", duration_seconds=0)

    def test_ingest_reports_stages_to_the_job(self):
        stages = []
        with (
            patch.object(ingest, "_youtube_command", return_value=None),
            patch.object(ingest.ne, "ensure_dirs"),
            patch.object(ingest, "_existing_youtube_item", return_value=None),
            patch.object(ingest, "_apify_transcript", return_value=""),
            patch.object(ingest.ne, "runtime_config", return_value={"GEMINI_API_KEY": "fixture-key"}),
            patch.object(ingest, "_gemini_youtube", return_value=("영상", "시청 노트", "gemini-3.5-flash")),
            patch.object(ingest, "_finalize_study_item", side_effect=lambda **kw: {"ok": True}),
        ):
            ingest.ingest_url(self.video, templates=("video_summary",), _on_preview=stages.append)
        self.assertEqual(stages, ["Apify로 자막 받는 중", "Gemini가 영상을 보는 중 (보통 1~3분)"])

    def test_local_video_goes_through_gemini_file_and_is_deleted(self):
        stages = []
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "clip.bin"
            video.write_bytes(b"fixture video bytes")
            with (
                patch.object(ingest.ne, "ensure_dirs"),
                patch.object(ingest.ne, "runtime_config", return_value={"GEMINI_API_KEY": "fixture-key"}),
                patch.object(ingest, "_gemini_upload_video",
                             return_value={"name": "files/abc", "uri": "https://g/files/abc", "state": "ACTIVE"}) as upload,
                patch.object(ingest, "_gemini_youtube", return_value=("수업 영상", "시청 노트", "gemini-3.5-flash")) as gemini,
                patch.object(ingest, "_gemini_delete_file") as delete,
                patch.object(ingest, "_finalize_study_item", side_effect=lambda **kw: kw) as finalize,
            ):
                result = ingest.ingest_video(str(video), filename="lecture.MOV", templates=(), _on_preview=stages.append)
        upload.assert_called_once()
        self.assertEqual(upload.call_args.args[1], "video/quicktime")
        gemini.assert_called_once_with("", "fixture-key", file_uri="https://g/files/abc", mime_type="video/quicktime")
        delete.assert_called_once_with("files/abc", "fixture-key")
        self.assertEqual((result["title"], result["extra"]["source_type"], result["source_ref"]),
                         ("수업 영상", "video", "upload:lecture.MOV"))
        self.assertEqual(stages[0], "영상을 Gemini에 올리는 중")
        with self.assertRaises(ValueError):
            ingest.ingest_video(str(video), filename="notes.pdf")

    def test_uploaded_video_chapters_have_plain_timestamps(self):
        reply = {"content": {"parts": [{"text": json.dumps({
            "title": "제목", "overview": "개요", "chapters": [{"timestamp": "01:05", "heading": "도입", "summary": "내용"}]})}]}}
        _title, body = ingest._render_youtube_analysis("", reply)
        self.assertIn("### [01:05] 도입", body)

    def test_short_exact_captions_are_used_without_any_model(self):
        def run(args, **kwargs):
            self.assertEqual(args[-2:], ["--", self.canonical])
            if "--dump-single-json" in args:
                return SimpleNamespace(stdout='{"title":"짧은 영상","duration":20}')
            out = Path(args[args.index("-o") + 1]).parent / "sub.ko.vtt"
            out.write_text(
                "WEBVTT\n\nNOTE 자막 참고\n무시해야 할 주석\n\n"
                "00:01.000 --> 00:03.000\n<b>토마토 &amp; 치즈</b>\n\n"
                "cue-two\n00:04.000 --> 00:05.000\n토마토 &amp; 치즈\n\n"
                "00:05.000 --> 00:06.000\n3\n",
                encoding="utf-8",
            )
            return SimpleNamespace(stdout="")

        with (
            patch.object(ingest, "_youtube_command", return_value=["yt-dlp"]),
            patch.object(ingest, "_youtube_proxy"),
            patch.object(ingest.subprocess, "run", side_effect=run),
            patch.object(ingest.ne, "runtime_config") as config,
            patch.object(ingest, "_gemini_youtube") as gemini,
        ):
            for use_ai in (False, True):
                _, body, meta = ingest.extract_youtube(self.video, transcribe_audio=use_ai)
                self.assertEqual(body, "[00:01] 토마토 & 치즈\n[00:04] 토마토 & 치즈\n[00:05] 3")
                self.assertEqual(meta["method"], "subtitles")
        config.assert_not_called()
        gemini.assert_not_called()

    def test_raw_only_missing_caption_or_extractor_never_reaches_google(self):
        for command in ([], ["yt-dlp"]):
            with (
                self.subTest(command=command),
                patch.object(ingest, "_youtube_command", return_value=command),
                patch.object(ingest, "_youtube_proxy"),
                patch.object(ingest.subprocess, "run", return_value=SimpleNamespace(stdout="{}")),
                patch.object(ingest.ne, "runtime_config", return_value={"APIFY_API_TOKEN": "apify-fixture"}),
                patch.object(ingest, "_apify_transcript", return_value="") as apify,
                patch.object(ingest, "_gemini_youtube") as gemini,
                patch.object(ingest, "_youtube_audio") as audio,
            ):
                with self.assertRaisesRegex(ValueError, "yt-dlp|공개 자막"):
                    ingest.extract_youtube(self.video, transcribe_audio=False)
                apify.assert_called_once_with(self.canonical, "apify-fixture")
                gemini.assert_not_called()
                audio.assert_not_called()

    def test_module_fallback_preserves_restricted_caption_arguments(self):
        with (
            patch.object(ingest.shutil, "which", return_value=None),
            patch.object(ingest.importlib.util, "find_spec", return_value=object()),
            patch.object(ingest, "_youtube_proxy"),
            patch.object(ingest.subprocess, "run", return_value=SimpleNamespace(stdout="{}")) as run,
        ):
            with self.assertRaisesRegex(ValueError, "공개 자막"):
                ingest.extract_youtube(self.video, transcribe_audio=False)
        args = run.call_args.args[0]
        self.assertEqual(args[:3], [ingest.sys.executable, "-m", "yt_dlp"])
        self.assertTrue({"--ignore-config", "--no-plugin-dirs", "--no-remote-components", "--proxy", "--no-playlist"} <= set(args))
        self.assertEqual(args[-2:], ["--", self.canonical])

    def test_failed_gemini_and_audio_fallback_report_both_stages(self):
        with (
            patch.object(ingest, "_youtube_command", return_value=["yt-dlp"]),
            patch.object(ingest, "_youtube_proxy"),
            patch.object(ingest.subprocess, "run", return_value=SimpleNamespace(stdout="{}")),
            patch.object(ingest.ne, "runtime_config", return_value={"GEMINI_API_KEY": "one", "GROQ_API_KEY": "two"}),
            patch.object(ingest, "_gemini_youtube", side_effect=ValueError("Gemini 한도를 확인해 주세요.")),
            patch.object(ingest, "_youtube_audio", side_effect=RuntimeError("fixture provider credential")),
        ):
            with self.assertRaisesRegex(ValueError, "Gemini 한도.*Groq 연결") as failure:
                ingest.extract_youtube(self.video)
        self.assertNotIn("fixture provider credential", str(failure.exception))

    def test_gemini_429_uses_each_fallback_once_and_keeps_key_off_url(self):
        def quota(request, **kwargs):
            raise HTTPError(request.full_url, 429, "quota", {}, io.BytesIO(b""))

        with patch.object(ingest.ne._DIRECT_OPENER, "open", side_effect=quota) as send:
            with self.assertRaisesRegex(ValueError, "한도를 초과"):
                ingest._gemini_youtube(self.canonical, "fixture-secret")
        self.assertEqual(send.call_count, 3)
        for (args, _), model in zip(send.call_args_list, ingest._YOUTUBE_MODELS):
            req = args[0]
            self.assertEqual(req.full_url, f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent")
            self.assertEqual(req.get_header("X-goog-api-key"), "fixture-secret")
            self.assertEqual(json.loads(req.data)["contents"][0]["parts"][0]["file_data"]["file_uri"], self.canonical)

    def test_invalid_gemini_key_uses_actionable_message_without_retries(self):
        response = io.BytesIO(b'{"error":{"details":[{"reason":"API_KEY_INVALID"}]}}')
        failure = HTTPError("https://generativelanguage.googleapis.com", 400, "bad request", {}, response)
        with patch.object(ingest.ne._DIRECT_OPENER, "open", side_effect=failure) as send:
            with self.assertRaisesRegex(ValueError, "Gemini API 키"):
                ingest._gemini_youtube(self.canonical, "fixture-secret")
        send.assert_called_once()

    def test_model_output_is_labeled_as_analysis_and_links_observed_times(self):
        payload = {"title": "동물원", "overview": "영상의 핵심입니다.", "chapters": [
            {"timestamp": "00:05", "heading": "장면", "summary": "확인한 내용입니다."},
            {"timestamp": "00:99", "heading": "잘못된 시각", "summary": "제외합니다."},
        ]}
        result = {"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]}
        with patch.object(ingest.ne._DIRECT_OPENER, "open", return_value=io.BytesIO(json.dumps(result).encode())):
            title, body, model = ingest._gemini_youtube(self.canonical, "fixture-secret")
        self.assertEqual((title, model), ("동물원", "gemini-3.5-flash-lite"))
        self.assertIn("자막 원문이 아닙니다.", body)
        self.assertIn(f"[00:05]({self.canonical}&t=5s)", body)
        self.assertNotIn("잘못된 시각", body)

    def test_invalid_video_addresses_reject_before_selecting_extractors(self):
        with patch.object(ingest, "_youtube_command") as command:
            for invalid in ("https://example.com/watch?v=jNQXAC9IVRw",
                            "https://www.youtube.com/playlist?list=abc",
                            "https://www.youtube.com:8443/watch?v=jNQXAC9IVRw",
                            "https://www.youtube.com/watch?v=jNQXAC9IVRw&v=abcdefghijk"):
                with self.subTest(url=invalid), self.assertRaises(ValueError):
                    ingest.extract_youtube(invalid)
            command.assert_not_called()

    def test_google_only_and_failed_optional_generation_keep_imported_source(self):
        for key in ("", "model-fixture"):
            with self.subTest(key_configured=bool(key)), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                item = root / "item"
                item.mkdir()
                with (
                    patch.object(ingest.ne, "STUDY_DIR", root),
                    patch.object(ingest.ne, "item_dir", return_value=item),
                    patch.object(ingest.ne, "load_meta", return_value={}),
                    patch.object(ingest.ne, "save_meta") as save,
                    patch.object(ingest.ne, "index_item"),
                    patch.object(ingest.ne, "index_item_embeddings"),
                    patch.object(ingest.ne, "runtime_config", return_value={"GEMINI_API_KEY": "fixture-key", "LLM_API_KEY": key}),
                    patch.object(ingest.ne, "generate_view", side_effect=RuntimeError("provider offline")) as generate,
                ):
                    imported = ingest._finalize_study_item(
                        item_id="study_fixture", title="동물원", raw_text="출처가 표시된 시청 노트", source_ref=self.canonical,
                        series="", difficulty="standard", templates=("study_guide", "executive"),
                        extra={"source_type": "youtube", "method": "gemini_video", "model": "gemini-3.5-flash"},
                    )
                self.assertTrue(imported["ok"])
                self.assertEqual(imported["pending_views"], ["study_guide", "executive"])
                self.assertIn("영상 자료를 저장했습니다", imported["warning"])
                self.assertTrue((item / "raw.txt").is_file())
                self.assertEqual(save.call_args.args[1]["source_method"], "gemini_video")
                self.assertEqual(generate.call_count, 2 if key else 0)

    def test_analyze_video_true_skips_caption_search_and_optional_views(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            item = root / "item"
            item.mkdir()
            with (
                patch.object(ingest.ne, "STUDY_DIR", root),
                patch.object(ingest.ne, "ensure_dirs"),
                patch.object(ingest, "_existing_youtube_item", return_value=None),
                patch.object(ingest.ne, "item_dir", return_value=item),
                patch.object(ingest.ne, "load_meta", return_value={}),
                patch.object(ingest.ne, "save_meta") as save,
                patch.object(ingest.ne, "index_item"),
                patch.object(ingest.ne, "index_item_embeddings"),
                patch.object(ingest.ne, "runtime_config", return_value={"GEMINI_API_KEY": "fixture-key"}),
                patch.object(ingest.ne, "generate_view") as generate,
                patch.object(ingest, "_youtube_command") as command,
                patch.object(ingest, "extract_youtube") as caption_extract,
                patch.object(ingest, "_gemini_youtube", return_value=("평택 분석", "영상 시청 노트", "gemini-3.5-flash-lite")) as gemini,
            ):
                imported = ingest.ingest_url(self.video, templates=(), analyze_video=True)
        self.assertTrue(imported["ok"])
        self.assertEqual((imported["method"], imported["model"], imported["views"]),
                         ("gemini_video", "gemini-3.5-flash-lite", []))
        self.assertNotIn("pending_views", imported)
        command.assert_not_called()
        caption_extract.assert_not_called()
        generate.assert_not_called()
        gemini.assert_called_once_with(self.canonical, "fixture-key")
        self.assertEqual(save.call_args.args[1]["source_method"], "gemini_video")

    def test_gemini_first_model_read_timeout_falls_back_to_next_model(self):
        class TimeoutReply:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read1(self, n=-1):
                raise TimeoutError("timed out reading stream")

        payload = {"title": "평택", "overview": "핵심 요지입니다.", "chapters": [
            {"timestamp": "00:12", "heading": "입지", "summary": "설명입니다."},
        ]}
        ok_bytes = json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]}).encode()
        seen_urls = []

        def open_url(request, **kwargs):
            seen_urls.append(request.full_url)
            if len(seen_urls) == 1:
                return TimeoutReply()
            return io.BytesIO(ok_bytes)

        with patch.object(ingest.ne._DIRECT_OPENER, "open", side_effect=open_url):
            title, body, model = ingest._gemini_youtube(self.canonical, "fixture-secret")
        self.assertEqual((title, model), ("평택", "gemini-3.5-flash"))
        self.assertEqual(len(seen_urls), 2)
        self.assertIn(f"models/{ingest._YOUTUBE_MODELS[0]}:generateContent", seen_urls[0])
        self.assertIn(f"models/{ingest._YOUTUBE_MODELS[1]}:generateContent", seen_urls[1])
        self.assertIn(f"[00:12]({self.canonical}&t=12s)", body)

    def test_ingest_url_route_validates_and_forwards_analyze_video(self):
        calls = []
        done = threading.Event()

        def fake_ingest(**kwargs):
            calls.append(kwargs)
            done.set()
            return {"ok": True, "item_id": "study_route_test"}

        listener = ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler)
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        origin = f"http://127.0.0.1:{listener.server_port}"

        def post(payload):
            req = Request(
                origin + "/notes/api/ingest/url",
                data=json.dumps(payload).encode(),
                headers={"Origin": origin, "Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urlopen(req, timeout=5) as resp:
                    return resp.status, json.load(resp)
            except HTTPError as err:
                with err:
                    return err.code, json.load(err)

        with (
            patch.multiple(server, ALLOW_LOCALHOST=True, CONTAINER_NAME="", PUBLIC_ORIGIN=None),
            patch.object(server.doc_ingest, "ingest_url", side_effect=fake_ingest),
        ):
            bad_status, bad_body = post({"url": self.canonical, "analyze_video": "yes"})
            self.assertEqual(bad_status, 400)
            self.assertFalse(bad_body["ok"])
            for invalid_flag in (1, []):
                code, err_body = post({"url": self.canonical, "analyze_video": invalid_flag})
                self.assertEqual(code, 400)
                self.assertFalse(err_body["ok"])

            done.clear()
            status, body = post({"url": self.canonical, "generate_notes": False, "analyze_video": True})
            self.assertEqual(status, 202)
            self.assertTrue(body["ok"])
            self.assertTrue(done.wait(timeout=3))

            done.clear()
            raw_status, raw_body = post({"url": self.canonical, "generate_notes": False})
            self.assertEqual(raw_status, 202)
            self.assertTrue(raw_body["ok"])
            self.assertTrue(done.wait(timeout=3))

            done.clear()
            false_status, false_body = post({"url": self.canonical, "generate_notes": True, "analyze_video": False})
            self.assertEqual(false_status, 202)
            self.assertTrue(false_body["ok"])
            self.assertTrue(done.wait(timeout=3))

        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0]["templates"], ())
        self.assertIs(calls[0]["analyze_video"], True)
        self.assertEqual(calls[1]["templates"], ())
        self.assertNotIn("analyze_video", calls[1])
        self.assertNotIn("templates", calls[2])
        self.assertIs(calls[2]["analyze_video"], False)

    def test_youtube_url_defaults_to_video_summary_template_and_web_keeps_study_defaults(self):
        templates = ingest.ne.load_templates()
        self.assertIn("video_summary", templates["study"])
        self.assertEqual(templates["study"]["video_summary"]["name"], "영상 요약")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            item = root / "item"
            item.mkdir()
            with (
                patch.object(ingest.ne, "STUDY_DIR", root),
                patch.object(ingest.ne, "ensure_dirs"),
                patch.object(ingest, "_existing_youtube_item", return_value=None),
                patch.object(ingest.ne, "item_dir", return_value=item),
                patch.object(ingest.ne, "load_meta", return_value={}),
                patch.object(ingest.ne, "save_meta"),
                patch.object(ingest.ne, "index_item"),
                patch.object(ingest.ne, "index_item_embeddings"),
                patch.object(ingest.ne, "runtime_config", return_value={"LLM_API_KEY": "fixture-key"}),
                patch.object(ingest.ne, "generate_view", side_effect=lambda _, tpl, **__: {"view_key": tpl}) as gen,
                patch.object(ingest, "extract_youtube", return_value=("영상 제목", "시청 노트 본문", {"source_type": "youtube", "method": "gemini_video"})),
                patch.object(ingest, "extract_web_article", return_value=("웹 제목", "웹 본문", {"source_type": "web"})),
            ):
                yt_res = ingest.ingest_url(self.video, analyze_video=False)
                web_res = ingest.ingest_url("https://example.com/article")
        self.assertEqual(yt_res["views"], ["video_summary"])
        self.assertEqual(web_res["views"], ["study_guide", "executive"])
        self.assertEqual([c.args[1] for c in gen.call_args_list], ["video_summary", "study_guide", "executive"])

    def test_apify_transcript_parses_segments_and_skips_without_token(self):
        import io
        payload = json.dumps([{"data": [{"start": "0.28", "dur": "4.4", "text": "첫 &amp; 문장"},
                                        {"start": "75.9", "dur": "2", "text": "  둘째\n문장 "},
                                        {"start": "x", "text": "버림"}]}]).encode()
        with patch.object(ingest, "urlopen", return_value=io.BytesIO(payload)) as opened:
            self.assertEqual(ingest._apify_transcript(self.canonical, ""), "")
            opened.assert_not_called()
            self.assertEqual(ingest._apify_transcript(self.canonical, "apify-fixture-token"),
                             "[00:00] 첫 & 문장\n[01:15] 둘째 문장")
            request = opened.call_args.args[0]
            self.assertEqual(json.loads(request.data)["videoUrl"], self.canonical)
            self.assertEqual(request.get_header("Authorization"), "Bearer apify-fixture-token")
        with patch.object(ingest, "urlopen", side_effect=OSError("down")):
            self.assertEqual(ingest._apify_transcript(self.canonical, "apify-fixture-token"), "")

    def test_same_video_under_another_address_reuses_the_item(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE items (id TEXT, kind TEXT, source_ref TEXT)")
        conn.executemany("INSERT INTO items VALUES (?, ?, ?)", [
            ("study_old", "study", "https://youtu.be/dQw4w9WgXcQ?si=tracking"),
            ("study_pdf", "study", "doc.pdf"),
        ])
        with patch.object(ingest.ne, "get_db", return_value=conn), patch.object(ingest, "closing", lambda c: __import__("contextlib").nullcontext(c)):
            self.assertEqual(ingest._existing_youtube_item("https://www.youtube.com/watch?v=dQw4w9WgXcQ"), "study_old")
            self.assertIsNone(ingest._existing_youtube_item("https://www.youtube.com/watch?v=aaaaaaaaaaa"))
        self.assertEqual(ingest._youtube_watch("https://www.youtube.com/shorts/dQw4w9WgXcQ"),
                         "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_call_engine_unwraps_container_value_error_without_traceback(self):
        fake_proc = SimpleNamespace(returncode=2, stdout="", stderr="__NOTES_VALUE_ERROR__:가져올 공개 자막이 없습니다.\n")
        with (
            patch.object(server, "CONTAINER_NAME", "hermes-agent-test"),
            patch.object(server.subprocess, "run", return_value=fake_proc),
            self.assertRaisesRegex(ValueError, "^가져올 공개 자막이 없습니다\\.$"),
        ):
            server._call_engine(ingest.ingest_url, self.canonical)

    @contextmanager
    def _watch_note_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            study = root / "study"
            with (
                patch.multiple(ingest.ne, STATE_DIR=root, ITEMS_DIR=root / "items", DB_PATH=root / "index.db",
                               STUDY_DIR=study, INBOX_DIR=root / "inbox"),
                patch.object(ingest.ne, "private_config_dir", return_value=root / "config"),
                patch.object(ingest.ne, "index_item_embeddings"),
                patch.object(ingest.ne, "runtime_config", return_value={"GEMINI_API_KEY": "fixture-key"}),
            ):
                item_id = "study_yt1"
                ingest.ne.ensure_dirs()
                raw = ingest.ne.item_dir(item_id) / "raw.txt"
                raw.write_text("이전 시청 노트\n", encoding="utf-8")
                archive = study / "2026-12-06_video_yt1.md"
                archive.write_text(
                    '---\nitem_id: "study_yt1"\nsource_type: "youtube"\n---\n\n'
                    '이전 시청 노트\n\n## 📌 영상 Q&A\n\n저장해 둔 질문과 답변\n',
                    encoding="utf-8",
                )
                ingest.ne.save_meta(item_id, {
                    "kind": "study", "category": "study", "title": "기존 영상 제목", "source_type": "youtube",
                    "source_ref": self.video, "duration": "12:00", "md_path": str(archive),
                })
                ingest.ne.index_item(item_id)
                yield item_id, raw, archive

    def test_regenerate_youtube_watch_note_updates_raw_meta_and_markdown(self):
        with self._watch_note_fixture() as (item_id, raw, archive), patch.object(
            ingest, "_gemini_youtube", return_value=("새 제목", "## 새 시청 노트\n본문", "gemini-3.5-flash"),
        ) as gemini:
            res = ingest.regenerate_youtube_watch_note(item_id, quality="hq")
            self.assertEqual((res["ok"], res["view_key"], res["quality"], res["model"]), (True, "raw", "hq", "gemini-3.5-flash"))
            gemini.assert_called_once_with(self.canonical, "fixture-key", duration_seconds=720, high_quality=True)
            self.assertEqual(raw.read_text(encoding="utf-8"), "## 새 시청 노트\n본문\n")
            meta = ingest.ne.load_meta(item_id)
            self.assertEqual(meta["title"], "기존 영상 제목")
            self.assertEqual(meta["source_model"], "gemini-3.5-flash")
            self.assertIn('item_id: "study_yt1"', archive.read_text(encoding="utf-8"))
            self.assertIn("## 새 시청 노트", archive.read_text(encoding="utf-8"))
            self.assertIn("저장해 둔 질문과 답변", archive.read_text(encoding="utf-8"))
            self.assertEqual(ingest.ne.view_revision(item_id, "raw"), 1)
            with closing(ingest.ne.get_db()) as conn:
                self.assertTrue(conn.execute("SELECT 1 FROM rag_dirty_items WHERE item_id=?", (item_id,)).fetchone())

    def test_regenerate_youtube_watch_note_preserves_edit_completed_during_analysis(self):
        with self._watch_note_fixture() as (item_id, raw, archive):
            def video(*_args, **_kw):
                self.assertTrue(ingest.ne.save_view_edit(item_id, "raw", "사이에 편집한 시청 노트")["ok"])
                return "새 제목", "Gemini 응답", "test-model"

            with patch.object(ingest, "_gemini_youtube", side_effect=video), self.assertRaisesRegex(ValueError, "시청 노트가 바뀌었습니다"):
                ingest.regenerate_youtube_watch_note(item_id)
            self.assertEqual(raw.read_text(encoding="utf-8"), "사이에 편집한 시청 노트\n")
            self.assertIn("사이에 편집한 시청 노트", archive.read_text(encoding="utf-8"))
            self.assertNotIn("source_model", ingest.ne.load_meta(item_id))

    def test_regenerate_youtube_watch_note_does_not_republish_deleted_note(self):
        with self._watch_note_fixture() as (item_id, raw, _archive):
            def video(*_args, **_kw):
                self.assertTrue(ingest.ne.delete_item(item_id))
                return "새 제목", "Gemini 응답", "test-model"

            with patch.object(ingest, "_gemini_youtube", side_effect=video), self.assertRaisesRegex(ValueError, "노트를 찾을 수 없습니다"):
                ingest.regenerate_youtube_watch_note(item_id)
            self.assertFalse(ingest.ne.item_available(item_id))
            self.assertEqual(raw.read_text(encoding="utf-8"), "이전 시청 노트\n")

    def test_regenerate_watch_note_route_validates_and_dispatches(self):
        listener = ThreadingHTTPServer(("127.0.0.1", 0), server.NotesHandler)
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        origin = f"http://127.0.0.1:{listener.server_port}"

        def post(item_id, payload):
            req = Request(
                f"{origin}/notes/api/items/{item_id}/regenerate-watch-note",
                data=json.dumps(payload).encode(),
                headers={"Origin": origin, "Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urlopen(req, timeout=5) as resp:
                    return resp.status, json.load(resp)
            except HTTPError as err:
                with err:
                    return err.code, json.load(err)

        done = threading.Event()
        calls = []

        def fake_regen(item_id, *, quality="fast"):
            calls.append((item_id, quality))
            done.set()
            return {"ok": True, "view_key": "raw", "quality": quality}

        with (
            patch.multiple(server, ALLOW_LOCALHOST=True, CONTAINER_NAME="", PUBLIC_ORIGIN=None),
            patch.object(server.ne, "item_available", return_value=True),
            patch.object(server.ne, "load_meta", side_effect=[
                {"kind": "study", "source_type": "pdf", "source_ref": "doc.pdf"},
                {"kind": "study", "source_type": "youtube", "source_ref": self.canonical},
            ]),
            patch.object(server.doc_ingest, "regenerate_youtube_watch_note", side_effect=fake_regen),
        ):
            self.assertEqual(post("yt_item", {"quality": "invalid"})[0], 400)
            self.assertEqual(post("pdf_item", {"quality": "fast"})[0], 400)
            st, body = post("yt_item", {"quality": "hq"})
            self.assertEqual(st, 202)
            self.assertTrue(body["ok"])
            self.assertTrue(done.wait(timeout=3))
        self.assertEqual(calls, [("yt_item", "hq")])
