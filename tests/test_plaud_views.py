import io
import json
import re
import shutil
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import notes_engine as engine
from scripts import plaud_sync


class PlaudFileListingTest(unittest.TestCase):
    def test_short_recordings_keep_their_duration_in_seconds(self):
        self.assertEqual(plaud_sync.fmt_dur(48260), "48초")
        self.assertEqual(plaud_sync.fmt_dur(60000), "1분")

    def test_download_keeps_previous_audio_when_provider_duration_disagrees(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "recording.mp3"
            path.write_bytes(b"original")
            response = io.BytesIO(b"shortened")
            response.headers = {"Content-Length": "9"}
            with (
                patch.object(plaud_sync.urllib.request, "urlopen", return_value=response),
                patch.object(plaud_sync, "_probe_duration", return_value=240),
                self.assertRaisesRegex(RuntimeError, "duration mismatch"),
            ):
                plaud_sync._download_recording("https://example.test/media", str(path), 1_200_000)
            self.assertEqual(path.read_bytes(), b"original")
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_download_publishes_playable_audio_with_small_duration_variance(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "recording.mp3"
            response = io.BytesIO(b"complete")
            response.headers = {"Content-Length": "8"}
            with (
                patch.object(plaud_sync.urllib.request, "urlopen", return_value=response),
                patch.object(plaud_sync, "_probe_duration", return_value=1198.5),
            ):
                plaud_sync._download_recording("https://example.test/media", str(path), 1_200_000)
            self.assertEqual(path.read_bytes(), b"complete")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_recording_start_controls_local_day_independently_of_title_and_upload(self):
        self.assertEqual(engine.format_dated_title("새 녹음", "", use_today=False), "새 녹음")
        for stamp in ("2030-01-01T16:30:00", "2030-01-01T16:30:00Z", "2030-01-02T01:30:00+09:00"):
            meta = {"start_at": stamp, "name": "2040-05-01 12:14", "created_at": "2040-05-01"}
            self.assertEqual(plaud_sync._resolve_kst_stamp(meta), ("2030-01-02 01:30", "2030-01-02"))
        self.assertEqual(plaud_sync._resolve_kst_stamp({"start_at": "invalid", "created_at": "2030-01-02"}), ("", ""))
        self.assertEqual(plaud_sync._resolve_kst_stamp({"start_at": "1700000000000"}),
                         plaud_sync._resolve_kst_stamp({"start_at": 1700000000}))

    def test_file_listing_follows_provider_pages_and_deduplicates(self):
        token = {}
        pages = [
            {"data": [{"id": f"recording-{i}"} for i in range(20)], "page_size": 20},
            {"data": [{"id": f"recording-{i}"} for i in range(19, 24)], "page_size": 20},
        ]
        with patch.object(plaud_sync, "api_get", side_effect=pages) as request:
            self.assertEqual([r["id"] for r in plaud_sync.list_files(token)],
                             [f"recording-{i}" for i in range(24)])
        self.assertEqual([call.args[1] for call in request.call_args_list],
                         ["files?page=1&page_size=50", "files?page=2&page_size=50"])

    def test_file_listing_stops_if_provider_repeats_a_full_page(self):
        page = {"files": [{"id": "recording"}], "page_size": 1}
        with patch.object(plaud_sync, "api_get", side_effect=[page, page]) as request:
            self.assertEqual(plaud_sync.list_files({}), [{"id": "recording"}])
        self.assertEqual(request.call_count, 2)

    def test_capture_paths_share_legacy_locks_and_honor_explicit_token_path(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            home = data / "home"
            legacy_state = data / "data/state"
            legacy_token = home / ".plaud/tokens-mcp.json"
            token, state = plaud_sync._capture_paths({}, data, home)
            self.assertEqual(token, data / "config/plaud/tokens-mcp.json")
            self.assertEqual(state, data / "state/notes-desk/plaud")
            legacy_token.parent.mkdir(parents=True)
            legacy_token.touch()
            legacy_state.mkdir(parents=True)
            (legacy_state / "plaud-seen.json").touch()
            self.assertEqual(plaud_sync._capture_paths({}, data, home), (legacy_token, legacy_state))
            new_token = data / "private/test-token.json"
            config = {"NOTES_DESK_PLAUD_TOKEN_FILE": str(new_token), "PLAUD_STATE_DIR": str(legacy_state)}
            self.assertEqual(plaud_sync._capture_paths(config, data, home), (new_token, legacy_state))

    def test_managed_sync_changes_scheduler_and_prevents_double_polling(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            token = folder / "token.json"
            token.write_text('{"access_token": "fixture-access", "refresh_token": "fixture-refresh"}', encoding="utf-8")
            with (
                patch.multiple(plaud_sync, STATE_DIR=str(folder), TOKEN_PATH=str(token),
                               LOCK_PATH=str(folder / "sync.lock")),
                patch.object(plaud_sync, "_sync_recordings", return_value=plaud_sync._sync_result("complete")) as poll,
            ):
                self.assertEqual(plaud_sync.sync_settings("other@example.test", False, operation="get")[0], 403)
                before = plaud_sync.sync_settings("", True, operation="get")[1]
                self.assertEqual((before["scheduler"], before["enabled"]), ("hermes", False))
                self.assertEqual(plaud_sync.run_notes_desk_sync(scheduled=True)["status"], "skipped")
                config = {"scheduler": "notes_desk", "enabled": True, "interval_minutes": 5}
                status, settings = plaud_sync.sync_settings("", True, operation="update", payload=config)
                self.assertEqual((status, settings["configured"], settings["enabled"]), (200, True, True))
                self.assertEqual(plaud_sync._sync_entry([], origin="hermes")["status"], "skipped")
                self.assertEqual(plaud_sync.run_notes_desk_sync(scheduled=True)["status"], "complete")
                self.assertEqual(plaud_sync.run_notes_desk_sync(scheduled=True)["status"], "skipped")
                poll.assert_called_once_with(check=False, dry=False, mark=False, retry_all=False, limit=4, notify=False)
                report = plaud_sync.sync_settings("", True, operation="get")[1]["last_run"]
                self.assertEqual(report["imported"], 0)
                self.assertIsNotNone(report["finished_at"])
                plaud_sync.update_sync_preferences({**config, "enabled": False})
                self.assertEqual(plaud_sync.run_notes_desk_sync(scheduled=True)["status"], "skipped")
                self.assertEqual(plaud_sync.run_notes_desk_sync()["status"], "complete")
                self.assertEqual(poll.call_count, 2)


    def test_token_upload_validates_with_plaud_and_keeps_previous_on_reject(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            token = folder / "token.json"
            old = {"access_token": "old-access-0001", "refresh_token": "old-refresh-0001"}
            token.write_text(json.dumps(old), encoding="utf-8")
            new = {"access_token": "new-access-0001", "refresh_token": "new-refresh-0001", "expires_at": 1, "extra": "x"}

            def accept(tok):
                tok = {**tok, "access_token": "renewed-access-01", "expires_at": 9_999_999_999_999}
                plaud_sync.save_token(tok)
                return tok

            with patch.multiple(plaud_sync, STATE_DIR=str(folder), TOKEN_PATH=str(token),
                                TOKEN_ERROR_PATH=str(folder / "err.json")):
                with patch.object(plaud_sync, "refresh_token", side_effect=RuntimeError("401")):
                    status, body = plaud_sync.sync_settings("", True, operation="token", payload={"token": json.dumps(new)})
                    self.assertEqual(status, 400)
                    self.assertEqual(json.loads(token.read_text()), old)
                    self.assertEqual(plaud_sync.token_status()["state"], "ok")
                    plaud_sync._store_sync_json(Path(plaud_sync.TOKEN_ERROR_PATH), {"at": 5, "error": "HTTPError"})
                    self.assertEqual(plaud_sync.token_status()["state"], "error")
                self.assertEqual(plaud_sync.sync_settings("", True, operation="token", payload={"token": "{}"})[0], 400)
                with patch.object(plaud_sync, "refresh_token", side_effect=accept):
                    status, body = plaud_sync.sync_settings("", True, operation="token", payload={"token": new})
                self.assertEqual((status, body["configured"]), (200, True))
                saved = json.loads(token.read_text())
                self.assertEqual(saved["refresh_token"], "new-refresh-0001")
                self.assertNotIn("extra", saved)
                self.assertEqual(token.stat().st_mode & 0o777, 0o600)
                self.assertNotIn("new-refresh-0001", json.dumps(body))
                self.assertEqual(body["auth"]["expires_at"], 9_999_999_999_999)
                Path(plaud_sync.TOKEN_ERROR_PATH).unlink()
                self.assertEqual(plaud_sync.token_status()["state"], "ok")


class PlaudCoreViewsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        app = path / "app"
        app.mkdir()
        shutil.copyfile(Path(engine.__file__).with_name("templates.yaml"), app / "templates.yaml")
        settings = patch.multiple(
            engine, APP_DIR=app, STATE_DIR=path, ITEMS_DIR=path / "items", DB_PATH=path / "index.db",
            INBOX_DIR=path / "inbox", STUDY_DIR=path / "study", LEARNED_GLOSSARY_PATH=app / "glossary.learned.yaml",
        )
        settings.start()
        self.addCleanup(settings.stop)
        engine.ensure_dirs()
        self.source = engine.INBOX_DIR / "recording.md"
        self.item_id = "plaud_123abc"
        self.raw = "Original raw transcript used for the Plaud core workflow."
        self.source.write_text(
            "---\nplaud_id: 123abc\ntitle: Recording\n---\n# Recording\n\n## 요약\n\n"
            "RetiredLegacyWord\n\n## 전사본\n\n" + self.raw,
            encoding="utf-8",
        )
        self.companion = engine.INBOX_DIR / "recording-summary.md"
        self.companion.write_text("Private legacy summary", encoding="utf-8")
        self.classify_and_title = engine.classify_and_title
        providers = patch.multiple(
            engine,
            classify_and_title=lambda *_args, **_kwargs: {
                "category": "lecture", "recommended_template": "timeline", "title": "Recording",
                "series": "", "speakers": ["강사"],
            },
            learn_glossary_from_item=lambda _: None,
            embed_texts=lambda _texts, **_kwargs: ([], ""),
            load_env_map=lambda: {},
        )
        providers.start()
        self.addCleanup(providers.stop)
        flags = patch.dict("os.environ", {"NOTES_DESK_AUTO_RECOMMENDED": "0"})
        flags.start()
        self.addCleanup(flags.stop)

    def note_dir(self):
        return engine.item_dir(self.item_id)

    def test_managed_sync_retries_saved_transcript_without_new_groq_work(self):
        folder = engine.STATE_DIR / "plaud"
        folder.mkdir()
        token = folder / "token.json"
        token.write_text('{"access_token": "fixture-access", "refresh_token": "fixture-refresh"}', encoding="utf-8")
        with (
            patch.multiple(plaud_sync, STATE_DIR=str(folder), TOKEN_PATH=str(token),
                           LOCK_PATH=str(folder / "sync.lock"), STATE_PATH=str(folder / "seen.json"),
                           AUDIO_DIR=str(folder)),
            patch.object(plaud_sync, "ensure_token", return_value={}),
            patch.object(plaud_sync, "list_files", return_value=[{"id": "123abc"}]),
            patch.object(plaud_sync, "groq_key", side_effect=AssertionError("No new Groq call")),
            patch.object(plaud_sync, "post_inbox", side_effect=AssertionError("No Hermes webhook")),
            patch.object(engine, "process_plaud_note", side_effect=[OSError, {"item_id": self.item_id}]) as index,
        ):
            pending = {"meta": {"id": "123abc"}, "audio": str(folder / "existing.mp3"),
                       "transcript": self.raw, "segments": []}
            plaud_sync.save_state({"done": {"123abc": {"note": str(self.source), "pending": pending}}})
            failed = plaud_sync.run_notes_desk_sync()
            self.assertEqual((failed["status"], failed["imported"]), ("error", 0))
            self.assertEqual(plaud_sync.load_state()["done"]["123abc"]["pending"], pending)
            retried = plaud_sync.run_notes_desk_sync()
            self.assertEqual((retried["status"], retried["imported"]), ("complete", 1))
            self.assertNotIn("pending", plaud_sync.load_state()["done"]["123abc"])
            self.assertEqual(index.call_count, 2)

    def test_one_semantic_index_per_recording_without_blocking_other_views(self):
        engine.set_workspace_preferences(recording_detailed_note=True)
        with (
            patch.object(engine, "refine_transcript_text", return_value=self.raw),
            patch.object(engine, "index_item_embeddings") as embed,
            patch.object(engine, "llm_chat", return_value=("Body", "fixture")),
        ):
            result = engine.process_plaud_note(self.source, {"id": "123abc"}, self.raw)
            self.assertEqual(result["views"], ["detailed", "brief"])
            embed.assert_called_once_with(self.item_id)

    def test_view_guard_blocks_duplicate_but_not_other_templates_or_items(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        engine.sync_index()
        entered, release = threading.Event(), threading.Event()

        def draft(*_a, **_kw):
            entered.set()
            if not release.wait(3):
                raise RuntimeError("test timeout")
            return "Generated view", "fixture"

        with (patch.object(engine, "llm_chat", side_effect=draft) as chat,
              ThreadPoolExecutor(max_workers=1) as pool):
            first = pool.submit(engine.generate_view, self.item_id, "brief")
            try:
                self.assertTrue(entered.wait(2))
                with self.assertRaisesRegex(ValueError, "이미"):
                    engine.generate_view(self.item_id, "brief")
                with engine._generation_slot(self.item_id, "detailed"), engine._generation_slot("other", "brief"):
                    self.assertEqual(chat.call_count, 1)
            finally:
                release.set()
            self.assertTrue(first.result()["ok"])
        with engine._generation_slot(self.item_id, "brief"):
            pass

    def test_corrupt_seen_state_never_reimports_the_archive(self):
        path = engine.STATE_DIR / "invalid.json"
        for broken in ('{"done":', '{"done": []}', '[]', '{}'):
            path.write_text(broken)
            with patch.object(plaud_sync, "STATE_PATH", str(path)), self.assertRaises(ValueError):
                plaud_sync.load_state()
            self.assertEqual(path.read_text(), broken)

    def test_managed_partial_import_resumes_missing_only_and_preserves_manual_text(self):
        folder = engine.STATE_DIR / "plaud"
        folder.mkdir()
        self.note_dir()
        engine.set_workspace_preferences(recording_detailed_note=True)
        with (
            patch.multiple(plaud_sync, STATE_DIR=str(folder), STATE_PATH=str(folder / "seen.json"), AUDIO_DIR=str(folder)),
            patch.object(plaud_sync, "ensure_token", return_value={}),
            patch.object(plaud_sync, "list_files", return_value=[{"id": "123abc"}]),
            patch.object(plaud_sync, "groq_key", side_effect=AssertionError("Unexpected transcription")),
            patch.object(plaud_sync, "log"),
            patch.object(engine, "refine_transcript_text", return_value=self.raw),
            patch.object(engine, "llm_chat", side_effect=[("Existing", "fixture"), RuntimeError, ("Restored brief", "fixture")]) as chat,
        ):
            pending = {"meta": {"id": "123abc"}, "audio": "", "transcript": self.raw, "segments": []}
            plaud_sync.save_state({"done": {"123abc": {"note": str(self.source), "pending": pending}}})
            def run():
                return plaud_sync._sync_recordings(check=False, dry=False, mark=False, retry_all=False, limit=4, notify=False)
            self.assertEqual(run()["failed"], 1)
            self.assertIn("pending", plaud_sync.load_state()["done"]["123abc"])
            detail = self.note_dir() / "views/detailed.md"
            detail.write_text("Manual detailed text")
            self.assertEqual(run()["imported"], 1)
            self.assertEqual(detail.read_text(), "Manual detailed text")
            self.assertIn("Restored brief", (self.note_dir() / "views/brief.md").read_text())
            self.assertEqual(chat.call_count, 3)
            self.assertNotIn("pending", plaud_sync.load_state()["done"]["123abc"])
            self.assertEqual(run()["discovered"], 0)

    def test_first_note_indexed_before_next_transcription(self):
        folder = engine.STATE_DIR / "queue"
        events = []
        def transcribe(path, *_a, **_kw):
            events.append("transcribe " + Path(path).stem)
            return self.raw, []
        def index(path, meta, *a, **kw):
            events.append("note " + meta["id"])
            return {"item_id": meta["id"]}
        with (
            patch.multiple(plaud_sync, STATE_DIR=str(folder), STATE_PATH=str(folder / "seen.json"), AUDIO_DIR=str(folder)),
            patch.object(plaud_sync, "ensure_token", return_value={}),
            patch.object(plaud_sync, "list_files", return_value=[{"id": "first"}, {"id": "second"}]),
            patch.object(plaud_sync, "api_get", side_effect=lambda *a: {"presigned_url": "https://example.test/file"}),
            patch.object(plaud_sync, "_download_recording"), patch.object(plaud_sync, "groq_key", return_value=""),
            patch.object(plaud_sync, "transcribe_file", side_effect=transcribe),
            patch.object(plaud_sync, "write_note", return_value=str(self.source)), patch.object(plaud_sync, "log"),
            patch.object(engine, "process_plaud_note", side_effect=index),
        ):
            self.assertEqual(plaud_sync._sync_recordings(check=False, dry=False, mark=False,
                             retry_all=False, limit=4, notify=False)["imported"], 2)
            self.assertEqual(events, ["transcribe first", "note first", "transcribe second", "note second"])

    def test_settings_treat_interrupted_sync_as_failed_without_touching_its_log(self):
        import fcntl
        guard = engine.STATE_DIR / "sync.guard"
        with patch.multiple(plaud_sync, STATE_DIR=str(engine.STATE_DIR), LOCK_PATH=str(engine.STATE_DIR / "sync")):
            plaud_sync._save_sync_run(plaud_sync._utc_timestamp(), plaud_sync._sync_result("running"))
            with guard.open("w") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                self.assertEqual(plaud_sync._run_for_settings()["status"], "running")
            self.assertEqual(plaud_sync._run_for_settings()["status"], "error")
            self.assertEqual(plaud_sync._last_sync_run()["status"], "running")

    def test_retries_share_capacity_with_new_recordings(self):
        pending = {str(i): {"pending": {"meta": {"id": str(i)}}, "attempted_at": i} for i in [3, 2, 1, 4]}
        files = [{"id": fid} for fid in [*pending, "new", "new2", "new3", "new4"]]
        with (
            patch.object(plaud_sync, "ensure_token", return_value={}),
            patch.object(plaud_sync, "list_files", return_value=files),
            patch.object(plaud_sync, "load_state", return_value={"done": pending}),
            patch.object(plaud_sync, "AUDIO_DIR", str(engine.STATE_DIR)),
            patch.object(plaud_sync, "_transcribed_recordings", return_value=[]) as stream,
        ):
            plaud_sync._sync_recordings(check=False, dry=False, mark=False, retry_all=False, limit=4, notify=False)
            self.assertEqual([f["id"] for f in stream.call_args.args[0]], ["new", "new2", "new3", "1"])

    def test_concurrent_transcript_edit_invalidates_unpublished_summary(self):
        engine.sync_index()
        def mutate(*args, **kwargs):
            with closing(engine.get_db()) as conn, conn:
                engine._record_view_change(conn, self.item_id, "refined", deleted=False)
            return "Stale", "fixture"
        with patch.object(engine, "llm_chat", side_effect=mutate), self.assertRaisesRegex(ValueError, "전사문"):
            engine.generate_view(self.item_id, "brief")
        self.assertFalse((self.note_dir() / "views/brief.md").exists())
        with engine._generation_slot(self.item_id, "brief"):
            pass

    def test_sync_and_old_db_migration_keep_files_and_exclude_legacy_content(self):
        source_before = self.source.read_bytes()
        companion_before = self.companion.read_bytes()
        engine.sync_index()
        directory = self.note_dir()
        legacy = directory / "views" / "legacy_summary.md"
        self.assertFalse(legacy.exists())
        legacy.write_text("RetiredLegacyWord\n- [ ] Archived action", encoding="utf-8")
        optional = directory / "views" / "timeline.md"
        optional.write_text("## OptionalTerm\n- [ ] Active action", encoding="utf-8")
        engine.index_item(self.item_id)
        with closing(engine.get_db()) as old, old:
            old.execute("DELETE FROM index_migrations WHERE name = 'exclude-legacy-summary'")
            old.execute("UPDATE items SET views_json = ? WHERE id = ?", ('["legacy_summary","timeline"]', self.item_id))
            old.execute("UPDATE items_fts SET views_text = ? WHERE id = ?", ("RetiredLegacyWord OptionalTerm", self.item_id))
            old.executemany(
                "INSERT INTO rag_chunks VALUES (?, ?, ?, '', 0, ?, '', ?, 1, ?, '')",
                [
                    ("legacy-only", self.item_id, "view:legacy_summary", "RetiredLegacyWord", engine._pack_vec([1.0]), "fixture"),
                    ("current-text", self.item_id, "view:timeline", "OptionalTerm", engine._pack_vec([1.0]), "fixture"),
                ],
            )
        self.assertFalse(engine.search_items("RetiredLegacyWord"))
        self.assertEqual(engine.search_items("OptionalTerm")[0]["views"], ["timeline"])
        self.assertEqual(engine.get_item_detail(self.item_id)["meta"]["views"], ["timeline"])
        self.assertEqual([action["text"] for action in engine.list_actions()], ["Active action"])
        self.assertEqual(engine.rag_status()["total_chunks"], 1)
        self.assertFalse(engine.rag_search("RetiredLegacyWord"))
        self.assertFalse(engine.save_view_edit(self.item_id, "legacy_summary", "edit")["ok"])
        with self.assertRaises(ValueError):
            engine.export_editorial_pdf(self.item_id, "legacy_summary")
        for _ in range(2):
            engine.sync_index()
        self.assertEqual(legacy.read_text(encoding="utf-8"), "RetiredLegacyWord\n- [ ] Archived action")
        self.assertEqual(self.source.read_bytes(), source_before)
        self.assertEqual(self.companion.read_bytes(), companion_before)
        self.assertEqual(optional.read_text(encoding="utf-8"), "## OptionalTerm\n- [ ] Active action")

    def test_detailed_note_is_off_by_default_and_brief_becomes_vault_note(self):
        with (
            patch.object(engine, "refine_transcript_text", return_value="**강사** Refined recording"),
            patch.object(engine, "llm_chat", return_value=("## Short brief", "fixture")),
        ):
            result = engine.process_plaud_note(self.source, {"id": "123abc"}, self.raw)
        self.assertEqual(result["views"], ["brief"])
        self.assertIn("## Short brief", self.source.read_text(encoding="utf-8"))

    def test_whisper_segments_drop_noise_and_get_llm_pass_with_fixed_times(self):
        segments = [
            {"start": 0.0, "end": 5.9, "text": "오늘의 링크는 염력", "avg_logprob": -2.5, "no_speech_prob": 0.45},
            {"start": 51.0, "end": 55.0, "text": "하루는 어떻게 보내세요", "avg_logprob": -0.3, "no_speech_prob": 0.01},
            {"start": 80.0, "end": 85.0, "text": "크레밋 제품을 봤어요", "avg_logprob": -0.4, "no_speech_prob": 0.02},
        ]
        good = "**면접관** [00:51]\n하루는 어떻게 보내세요?\n\n**지원자** [01:20]\n크레밋 제품을 봤어요."
        with patch.object(engine, "llm_chat", return_value=(good, "fixture")):
            self.assertEqual(engine.refine_transcript_text("", segments), good)
        clock = r"\d{1,2}:\d{2}(?::\d{2})?"
        self.assertEqual(engine._tidy_timed_reply("규칙대로 정리했습니다.\n\n[00:51] **질문자** [00:51] 안녕\n[01:20] [01:20] 네", clock),
                         "**질문자** [00:51] 안녕\n[01:20] 네")
        self.assertEqual(engine._tidy_timed_reply("**면접관** [00:51] 질문\n**지원자** [00:58] 답\n[00:51] 또", clock, ["00:51"]),
                         "**면접관** [00:51] 질문\n**지원자** 답\n또")
        self.assertTrue(engine._stamps_kept(["00:01", "00:05", "00:09", "00:12", "00:20"], ["00:01", "00:05", "00:09", "00:20"], strict=False))
        self.assertFalse(engine._stamps_kept(["00:01", "00:05"], ["00:05", "00:01"], strict=False))
        self.assertFalse(engine._stamps_kept(["00:01", "00:05"], ["00:01", "00:03"], strict=False))
        # A reply that drops too many time anchors is rejected; an error keeps the rendered script.
        with patch.object(engine, "llm_chat", return_value=("**면접관**\n하루는 어떻게 보내세요?", "fixture")):
            self.assertEqual(engine.refine_transcript_text("", segments), "[00:51] 하루는 어떻게 보내세요\n\n[01:20] 크레밋 제품을 봤어요")
        with patch.object(engine, "llm_chat", side_effect=RuntimeError("down")):
            self.assertNotIn("염력", engine.refine_transcript_text("", segments))

    def test_whisper_question_labels_are_removed_before_refining_and_in_timed_fallback(self):
        segments = [
            {"start": 0, "text": "Q. 일정을 잡았어요.", "avg_logprob": -0.6, "no_speech_prob": 0.07},
            {"start": 10, "text": "Q. AI로 정리해 주세요.", "avg_logprob": -0.6, "no_speech_prob": 0.07},
            {"start": 26, "text": "A. 그렇게 할게요. C.Q.는 코드 이름입니다.", "avg_logprob": -0.6, "no_speech_prob": 0.07},
        ]
        expected = "[00:00] 일정을 잡았어요. AI로 정리해 주세요.\n\n[00:26] 그렇게 할게요. C.Q.는 코드 이름입니다."
        original = json.dumps(segments)
        with patch.object(engine, "llm_chat", side_effect=RuntimeError("down")) as model:
            self.assertEqual(engine.refine_transcript_text("", segments), expected)
            self.assertEqual(model.call_args.args[0][-1]["content"], expected)
        self.assertEqual(json.dumps(segments), original)
        reply = "[00:00] Q. 일정을 잡았어요. Q. AI로 정리해 주세요.\n\n[00:26] A. 그렇게 할게요. C.Q.는 코드 이름입니다."
        with patch.object(engine, "llm_chat", return_value=(reply, "fixture")):
            self.assertEqual(engine.refine_transcript_text("", segments), expected)

    def test_intentional_qa_and_an_isolated_acoustic_initial_are_kept(self):
        content = "Q. 언제 시작하나요?\n\nA. 이번 주에 시작합니다."
        with patch.object(engine, "llm_chat", return_value=(content, "fixture")):
            self.assertEqual(engine.refine_transcript_text(content), content)
        labeled = [{"start": 3, "text": "Q. 첫 질문입니다.", "speaker": "진행자"},
                   {"start": 8, "text": "Q. 둘째 질문입니다.", "speaker": "진행자"}]
        self.assertIn("Q. 첫 질문입니다. Q. 둘째 질문입니다.", engine.refine_transcript_text("", labeled))
        initial = [{"start": 0, "text": "A. 카터가 발표합니다.", "avg_logprob": -0.6, "no_speech_prob": 0.07}]
        with patch.object(engine, "llm_chat", return_value=("[00:00] A. 카터가 발표합니다.", "fixture")):
            self.assertEqual(engine.refine_transcript_text("", initial), "[00:00] A. 카터가 발표합니다.")

    def test_new_and_repeat_processing_generate_core_only_and_keep_raw(self):
        engine.set_workspace_preferences(recording_detailed_note=True)
        directory = self.note_dir()
        with (
            patch.object(engine, "refine_transcript_text", return_value="**강사** Refined recording"),
            patch.object(engine, "llm_chat", return_value=("## Detailed content", "fixture")) as model,
        ):
            initial = engine.process_plaud_note(self.source, {"id": "123abc"}, self.raw)
            self.assertEqual(initial["views"], ["detailed", "brief"])
            self.assertEqual(initial["recommended_template"], "lecture")
            self.assertEqual(set(engine.get_item_detail(self.item_id)["views"]), {"detailed", "brief"})
            directory.joinpath("views/timeline.md").write_text("Manual optional view", encoding="utf-8")
            raw_bytes = directory.joinpath("raw.txt").read_bytes()
            engine.reprocess_existing_file(self.source, force_model="chosen-provider")
            self.assertEqual(model.call_count, 4)
            self.assertEqual(model.call_args.kwargs["model"], "chosen-provider")
            self.assertEqual(set(engine.get_item_detail(self.item_id)["views"]), {"detailed", "brief", "timeline"})
            self.assertEqual(directory.joinpath("views/timeline.md").read_text(encoding="utf-8"), "Manual optional view")
            self.assertEqual(directory.joinpath("raw.txt").read_bytes(), raw_bytes)

    def test_recommended_view_is_opt_in_on_fresh_ingest_only(self):
        engine.set_workspace_preferences(True, recording_detailed_note=True)
        with (
            patch.dict("os.environ", {"NOTES_DESK_AUTO_RECOMMENDED": "1"}),
            patch.object(engine, "refine_transcript_text", return_value="**강사** Refined recording"),
            patch.object(engine, "choose_recommended_template") as recommender,
            patch.object(engine, "llm_chat", side_effect=[("## Detailed notes", "fixture"), ("## Brief notes", "fixture"), ("## Extra lecture", "fixture")]),
        ):
            result = engine.process_plaud_note(self.source, {"id": "123abc"}, self.raw)
        self.assertEqual(result["views"], ["detailed", "brief", "lecture"])
        self.assertEqual(result["recommended_template"], "lecture")
        recommender.assert_not_called()
        self.assertIn("## Detailed notes", self.source.read_text(encoding="utf-8"))
        self.assertNotIn("## Extra lecture", self.source.read_text(encoding="utf-8"))
        engine.delete_view(self.item_id, "lecture")
        self.note_dir().joinpath("views/brief.md").unlink()
        with (
            patch.dict("os.environ", {"NOTES_DESK_AUTO_RECOMMENDED": "1"}),
            patch.object(engine, "choose_recommended_template") as recommender,
            patch.object(engine, "llm_chat", return_value=("## Brief restored", "fixture")),
        ):
            self.assertEqual(engine.backfill_notes()["processed"], 1)
            recommender.assert_not_called()
        self.assertEqual(set(engine.get_item_detail(self.item_id)["views"]), {"detailed", "brief"})
        with self.assertRaises(ValueError):
            engine.delete_view(self.item_id, "brief")

    def test_existing_recording_recommends_its_category_without_replacing_optional_views(self):
        engine.sync_index()
        engine.save_meta(self.item_id, {"kind": "transcript", "category": "sales", "recommended_template": "lecture"})
        optional = self.note_dir() / "views" / "lecture.md"
        optional.write_text("기존 보기", encoding="utf-8")
        detail = engine.get_item_detail(self.item_id)
        self.assertEqual(detail["meta"]["recommended_template"], "sales")
        self.assertEqual(detail["views"]["lecture"], "기존 보기")
        self.assertEqual(engine.load_meta(self.item_id)["recommended_template"], "lecture")

    def test_saved_workspace_preference_overrides_default_and_rejects_non_boolean(self):
        self.assertEqual(
            engine.get_workspace_preferences(),
            {
                "recommend_recording_template": False,
                "recording_detailed_note": False,
                "default_youtube_templates": ["video_summary"],
                "default_study_templates": ["study_guide", "executive"],
            },
        )
        with patch.dict("os.environ", {"NOTES_DESK_AUTO_RECOMMENDED": "1"}):
            self.assertTrue(engine.get_workspace_preferences()["recommend_recording_template"])
            self.assertFalse(engine.set_workspace_preferences(False)["recommend_recording_template"])
            self.assertFalse(engine.get_workspace_preferences()["recommend_recording_template"])
        self.assertTrue(engine.set_workspace_preferences(True)["recommend_recording_template"])
        updated = engine.set_workspace_preferences(
            default_youtube_templates=["video_summary", "executive"],
            default_study_templates=["executive"],
        )
        self.assertEqual(updated["default_youtube_templates"], ["video_summary", "executive"])
        self.assertEqual(updated["default_study_templates"], ["executive"])
        self.assertTrue(updated["recommend_recording_template"])
        with self.assertRaises(ValueError):
            engine.set_workspace_preferences("false")
        with self.assertRaises(ValueError):
            engine.set_workspace_preferences(default_youtube_templates=["nonexistent_tpl"])

    def test_offline_brief_backfill_reuses_only_short_explicit_summary(self):
        engine.sync_index()
        detail = self.note_dir() / "views/detailed.md"
        detail.write_text("## 도입\n배경 내용\n\n## 📝 **한눈에 보는 핵심 요약**\n- 최종 결정 하나.\n- 명시한 조건만.\n\n### 다음 단계\n본문.\n", encoding="utf-8")
        second = engine.item_dir("no_summary")
        engine.save_meta("no_summary", {"kind": "transcript"})
        second.joinpath("raw.txt").write_text("Present raw source", encoding="utf-8")
        second.joinpath("views/detailed.md").write_text("## 일반 본문\n혼자 자를 수 없는 본문", encoding="utf-8")
        engine.index_item("no_summary")
        original = detail.read_bytes()
        with patch.object(engine, "llm_chat") as model:
            self.assertEqual(engine.backfill_briefs()["seeded"], 1)
            self.assertEqual(engine.backfill_briefs()["seeded"], 0)
            model.assert_not_called()
        self.assertEqual(self.note_dir().joinpath("views/brief.md").read_text(encoding="utf-8"), "## 요약\n\n- 최종 결정 하나.\n- 명시한 조건만.\n")
        self.assertEqual(detail.read_bytes(), original)
        self.assertFalse(second.joinpath("views/brief.md").exists())

    def test_easy_note_covers_the_entire_source_in_one_request(self):
        templates = engine.load_templates()
        self.assertEqual(templates['transcript']['easy'], templates['study']['easy'])
        self.assertIn('전체 해설', templates['study']['easy']['prompt'])
        guidance, tokens, _ = engine._length_guidance('easy', '가' * 150000)
        self.assertNotIn('최대 4,000자', guidance)
        self.assertIn('처음부터 끝까지', guidance)
        self.assertGreater(tokens, 5600)
        self.assertIn('짧은 자료', engine._length_guidance('easy', '메모')[0])
        source = ''.join(f'[{i // 60:02}:{i % 60:02}] 연습용 발화 {i}입니다.\n' for i in range(2500))
        parts = engine._easy_sections(source)
        self.assertGreaterEqual(len(parts), 3)
        self.assertEqual(''.join(parts), source)
        essay = '\n\n'.join(f'## {i}. 이야기\n\n' + f'{i}번째 내용을 풀어 보는 중이야. ' * 18 + f'[S{i}-1]'
                            for i in range(1, len(parts) + 1))
        folder = self.note_dir()
        (folder / 'raw.txt').write_text(source, encoding='utf-8')
        engine.save_meta(self.item_id, {'kind': 'study', 'title': '연습 영상'})
        engine.index_item(self.item_id)
        previews = []

        def completion(messages, **kwargs):
            kwargs['on_preview']('미리 보기 [S1-1] 중간 [S2-')
            return essay, 'fixture'

        with patch.object(engine, 'llm_chat', side_effect=completion) as chat:
            engine.generate_view(self.item_id, 'easy', visual='none', _on_preview=previews.append)
        self.assertEqual(previews, ['미리 보기 중간'])
        chat.assert_called_once()
        self.assertEqual(chat.call_args.kwargs['tier'], 'detail')
        prompt = chat.call_args.args[0][1]['content']
        self.assertIn('작성 예시', prompt.rsplit('</source>', 1)[1])
        saved = (folder / 'views/easy.md').read_text(encoding='utf-8')
        for i, part in enumerate(parts, 1):
            self.assertIn(f'<<<원문 구간 {i}/{len(parts)}>>>\n[S{i}-1]', prompt)
            self.assertIn(part[:7], saved)
            self.assertIn(f'## {i}. 이야기', saved)
        self.assertNotIn('[S', saved)
        self.assertEqual(re.findall(r'연습용 발화 (\d+)', prompt), [str(i) for i in range(2500)])
        self.assertEqual((folder / 'raw.txt').read_text(encoding='utf-8'), source)

    def test_partial_easy_regeneration_cannot_overwrite_existing_note(self):
        folder = self.note_dir()
        source = '중요한 원문입니다. ' * 3100
        (folder / 'raw.txt').write_text(source, encoding='utf-8')
        old = folder / 'views/easy.md'
        old.write_text('보존할 전체 해설', encoding='utf-8')
        engine.save_meta(self.item_id, {'kind': 'study', 'title': '문서'})
        engine.index_item(self.item_id)
        revision = engine.view_revision(self.item_id, 'easy')
        parts = engine._easy_sections(source)
        single = '## 1. 한 장면\n\n' + '한 장면만 자세히 이야기했어. ' * 50
        duplicate = '\n'.join(single.replace('1.', f'{i}.') for i in range(1, len(parts) + 1))
        for answer in (single, duplicate, '\n'.join(f'## {i}. 제목뿐' for i in range(1, len(parts)+1))):
            with patch.object(engine, 'llm_chat', return_value=(answer, 'fixture')) as chat:
                with self.assertRaisesRegex(ValueError, '전체 해설'):
                    engine.generate_view(self.item_id, 'easy', expected_revision=revision, visual='none')
            chat.assert_called_once()
            self.assertEqual(old.read_text(encoding='utf-8'), '보존할 전체 해설')
            self.assertEqual(engine.view_revision(self.item_id, 'easy'), revision)

    def test_easy_sections_keep_only_references_in_the_right_time_window(self):
        parts = [''.join(f'[{n:02}:{i:02}] 수업\n' for i in range(25)) for n in range(2)]
        essay = '## 1. 앞\n\n[0:01] [01:01]' + '앞 내용 ' * 100 + '\n## 2. 뒤\n\n[01: 03]' + '뒤 내용 ' * 100
        result = engine._check_easy_coverage(essay, parts)
        self.assertIn('[00:01]', result)
        self.assertNotIn('[01:01]', result)
        self.assertIn('[01:03]', result)
        for bad in (essay.replace('2.', '3.'), essay.replace('[01: 03]', '[00:01]')):
            with self.assertRaisesRegex(ValueError, '전체 해설'):
                engine._check_easy_coverage(bad, parts)

    def test_easy_caption_ids_keep_the_original_hour_and_cannot_cross_sections(self):
        sections = [''.join(f'[{h:02}:00:{m:02}] 자막 {h}-{m}\n' for m in range(40)) for h in (1, 2)]
        marked, rules, anchors = engine._easy_request_parts(sections)
        self.assertEqual(anchors['S1-1'], '01:00:00')
        self.assertEqual(anchors['S2-2'], '02:00:12')
        self.assertIn('[S2-2] 자막 2-12', marked)
        self.assertNotIn('[02:00:12]', marked)
        self.assertIn('직접 시간을 쓰거나 번호를 계산하지 마', rules)
        draft = ('## 1. 일어난 일\n\n' + '앞 설명 ' * 100 + '[S1-1] [S2-1] [S1-999] [71:76].'
                 + '\n## 2. 다음 장면\n\n' + '뒤 설명 ' * 100 + '[S2-2]')
        saved = engine._check_easy_coverage(draft, sections, anchors)
        self.assertIn('[01:00:00].', saved)
        self.assertIn('[02:00:12]', saved)
        self.assertNotIn('[02:00:00]', saved)
        self.assertNotIn('[71:76]', saved)
        self.assertNotIn('[S', saved)
        for ref in ('[S1-2]', '[S2-999]', '[02:00:12]', '[S2-]', ''):
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, '2번 구간'):
                engine._check_easy_coverage(draft.replace('[S2-2]', ref), sections, anchors)

    def test_easy_caption_packing_skips_mixed_text_and_existing_markers(self):
        timed = ''.join(f'[00:{i:02}] 발화 {i}\n' for i in range(30))
        for extra in ('## 원문 제목', '**발언자** [00:40]', '[00:45] [S1-3]', '[00:01] 순서 바뀜'):
            mixed = timed + extra
            marked, rules, anchors = engine._easy_request_parts([timed, mixed])
            self.assertFalse(anchors)
            self.assertIn(mixed, marked)
            self.assertIn('구간별 시각 범위', rules)

    def test_easy_style_sample_is_instruction_only_not_evidence(self):
        source = '빗물이 한 곳에 고여서 작은 배수구를 새로 냈다. ' * 1400
        parts = engine._easy_sections(source)
        marked, guidance, anchors = engine._easy_request_parts(parts)
        self.assertFalse(anchors)
        self.assertNotIn('반납함', marked)
        self.assertIn('반납함', guidance)
        self.assertIn('입으로 할 법한', guidance)
        self.assertIn('각각 뭘 걱정하는지', guidance)
        self.assertIn('한 문장에 낯선 개념', guidance)
        self.assertNotIn('구간별 시각 범위', guidance)
        self.assertNotIn('450~850자', guidance)
        short, guidance, anchors = engine._easy_request_parts(['메모'])
        self.assertEqual(short, '메모')
        self.assertIn('작성 예시', guidance)
        self.assertNotIn('번호를 빠뜨리지', guidance)

    def test_easy_bad_clocks_do_not_leave_gaps_before_punctuation(self):
        parts = ['[00:01] 첫 장면', '[01:02] 다음 장면']
        essay = ('## 1. 앞\n\n여기 있어 [00:25]. 이렇게 [01:02], 그런데 [00:01] ' + '앞 내용 ' * 100
                 + '\n\n```\n예시 [03:03].\n```\n\n## 2. 뒤\n\n[01:02] [04:01](#link) ' + '뒤 내용 ' * 100)
        result = engine._check_easy_coverage(essay, parts)
        self.assertIn('여기 있어. 이렇게, 그런데 [00:01]', result)
        self.assertIn('[04:01](#link)', result)
        self.assertIn('예시 [03:03].', result)

    def test_easy_inline_art_instructions_cannot_trigger_extra_art(self):
        marker = '[[VISUAL: diagram | 흐름]]'
        content = f'## 1. 주제 [01:00] {marker}\n\n원문이야.\n\n`{marker}`\n```\n표시 {marker}\n```'
        with patch.object(engine, 'generate_diagram') as draw:
            result, artifact, warning = engine._template_visual(self.item_id, 'easy', content, 'auto')
            draw.assert_not_called()
            self.assertEqual(result.splitlines()[0], '## 1. 주제 [01:00]')
            self.assertIn('원문이야.', result)
            self.assertIn(f'`{marker}`', result)
            self.assertIn(f'표시 {marker}', result)
            self.assertIsNone(artifact)
            self.assertFalse(warning)
            self.assertEqual(engine._template_visual(self.item_id, 'lecture', content, 'none')[0], content)
            draw.return_value = {'ok': True, 'filename': engine._view_visual_prefix('easy') + 'example.svg', 'alt': '도식'}
            result, artifact, _ = engine._template_visual(self.item_id, 'easy', content + '\n* ' + marker, 'auto')
            draw.assert_called_once()
            self.assertEqual(artifact['kind'], 'diagram')
            self.assertIn('![도식]', result)

    def test_easy_note_uses_examples_without_scripted_analogies(self):
        templates = engine.load_templates()
        self.assertEqual(templates["study"]["easy"], templates["transcript"]["easy"])
        source = "주문 내역에서 주문번호 중복을 제거했다. 12행 중 두 행이 중복이라 10행이 남았다."
        for kind in ("study", "transcript"):
            with self.subTest(kind=kind):
                item = "easy_" + kind
                engine.save_meta(item, {"kind": kind, "title": "중복 제거"})
                engine.item_dir(item).joinpath("raw.txt").write_text(source, encoding="utf-8")
                engine.index_item(item)
                with patch.object(engine, "llm_chat", return_value=("## 주문번호 중복 제거\n\n중복된 두 행을 뺐더니 10행이 남았어.", "fixture")) as chat:
                    engine.generate_view(item, "easy", visual="none")
                system, user = chat.call_args.args[0]
                self.assertIn(source, user["content"])
                self.assertIn("원문에 나온 사례를 우선", system["content"])
                self.assertIn("자막이 뭉개진", system["content"])
                self.assertIn("개인 경험 하나로", system["content"])
                self.assertIn("비유는 기본적으로 쓰지", system["content"])
                self.assertIn("썰 풀듯이 편한 반말", system["content"])
                self.assertIn("한 사건으로 전체를 대신하지 말고", system["content"])
                self.assertIn("같은 장면은 한 문단", system["content"])
                self.assertIn("한 번만 담아", system["content"])
                self.assertIn("사실·수치·인용은 현재 원문에 있는 것만", system["content"])
                for old_rule in ("비유로 시작", "그러니까 이게 뭐냐면", "<details>", "해요체로",
                                 "첫 문장에 핵심", "첫 단락에서 이 자료가 답하는 질문과 답", "한 문장에 한 가지씩",
                                 "ASD-STE100", "평서체", "명사형 개조식"):
                    self.assertNotIn(old_rule, system["content"])

    def test_easy_keeps_beginner_voice_after_a_long_source_and_context_retry(self):
        item = "easy_video"
        source = "[00:02] 주문 내역과 상품 내역을 대조했다.\n" * 3000
        engine.save_meta(item, {"kind": "study", "source_type": "youtube", "title": "주문 내역"})
        engine.item_dir(item).joinpath("raw.txt").write_text(source, encoding="utf-8")
        engine.index_item(item)
        result = "## 주문 수가 왜 안 맞았을까?\n\n주문 내역을 상품 내역과 나란히 놓고 봤어."
        with (
            patch.object(engine, "llm_chat", side_effect=[engine.ModelContextLimit(), (result, "fixture")]) as chat,
            patch.object(engine, "_cached_source_facts", return_value="주문 내역과 상품 내역을 대조했다."),
        ):
            engine.generate_view(item, "easy", visual="none", custom_instruction="실습 과정 위주")
        self.assertEqual(chat.call_count, 2)
        for call in chat.call_args_list:
            system, user = call.args[0]
            self.assertNotIn("에디토리얼 문서 톤", system["content"])
            self.assertNotIn("실무 연결 맥락", system["content"])
            tail = user["content"].rsplit("</source>", 1)[1]
            self.assertIn("진지한 사연", system["content"])
            self.assertIn("전해 들은 일과 미래 전망", system["content"])
            for rule in ("실습 과정 위주", "실제 상황부터", "용어는 뜻이 이해된 뒤", "실험 결과와 가설",
                         "자연스러운 반말", "모든 주요 주제", "억지로 웃기진 마", "작성 예시", "발언을 중계하는 문장"):
                self.assertIn(rule, tail)

    def test_tutoring_title_beats_lecture_keyword(self):
        for title in ("[수업] AI 자동화 과외 - 예시님", "[수업] 설치 지원", "파이썬 과외 3회차"):
            with self.subTest(title=title):
                self.assertEqual(engine._guess_category_from_text("강의 내용 설명", title), "tutoring_out")
        self.assertEqual(engine._guess_category_from_text("", "AI 수업 세미나 특강"), "lecture")

    def test_sales_title_tiebreak_keeps_training_and_internal_sessions_out(self):
        self.assertEqual(engine.CATEGORY_LABELS["meeting"], "회의")
        for title in ("신규 고객 영업 미팅", "영업콜: 견적 설명", "세일즈-콜", "ACME SALES CALL WITH THE CLIENT TEAM"):
            with self.subTest(title=title):
                self.assertTrue(engine._explicit_customer_sales_title(title))
                self.assertEqual(engine._guess_category_from_text("", title), "sales")
        for title in ("영업팀 주간 영업 회의", "사내 영업 미팅 실적 회고", "영업 콜 롤 플레이", "영업 미팅 연습 워크숍", "Weekly sales meeting", "Mock sales call training"):
            with self.subTest(title=title):
                self.assertFalse(engine._explicit_customer_sales_title(title))
                self.assertNotEqual(engine._guess_category_from_text("", title), "sales")
        ambiguous = '{"category":"meeting","recommended_template":"meeting","title":"견적 논의","speakers":[]}'
        with patch.object(engine, "llm_chat", return_value=(ambiguous, "fixture")):
            external = self.classify_and_title("도입과 가격을 논의", "고객 영업 미팅")
            internal = self.classify_and_title("영업 실적을 공유", "사내 영업 미팅")
        self.assertEqual((external["category"], external["recommended_template"]), ("sales", "sales"))
        self.assertEqual(internal["category"], "meeting")
        with patch.object(engine, "llm_chat", side_effect=RuntimeError("provider unavailable")):
            self.assertEqual(self.classify_and_title("고객 도입 상담", "세일즈콜")["category"], "sales")

    def test_interview_routing_requires_an_interview_and_files_it_as_interview(self):
        actual = ("**면접관** [00:02]\n지원 동기와 본인이 맡았던 일을 설명해 주세요.\n\n"
                  "**지원자** [00:15]\n프로젝트에서 노트 검색의 품질을 개선했습니다.")
        with patch.object(engine, "llm_chat", side_effect=RuntimeError("unavailable")):
            explicit = self.classify_and_title(actual, "백엔드 1차 면접")
            mock = self.classify_and_title(actual, "모의 면접")
            neutral = self.classify_and_title(actual, "녹음 33")
            tutorial = self.classify_and_title("면접 질문을 준비해 보겠습니다.", "채용 면접 준비 강의")
            customer = self.classify_and_title("사용자가 겪는 화면 문제를 조사합니다.", "고객 조사 인터뷰 회의")
        for result in (explicit, mock, neutral):
            self.assertEqual((result["category"], result["recommended_template"]), ("interview", "interview"))
        self.assertEqual((tutorial["category"], tutorial["recommended_template"]), ("lecture", "lecture"))
        self.assertEqual((customer["category"], customer["recommended_template"]), ("meeting", "meeting"))
        folder = engine.item_dir("older_interview")
        (folder / "raw.txt").write_text(actual, encoding="utf-8")
        engine.save_meta("older_interview", {"kind": "transcript", "category": "memo", "title": "백엔드 1차 면접"})
        self.assertEqual(engine.index_item("older_interview")["recommended_template"], "interview")
        self.assertEqual(engine.load_meta("older_interview")["category"], "interview")

    def test_reclassify_sales_is_dry_run_by_default_and_preserves_views(self):
        fixtures = {
            "external_sale": ("고객 영업 미팅", "meeting", {}),
            "internal_review": ("주간 영업 미팅", "meeting", {}),
            "manual_review": ("영업 콜", "meeting", {"category_source": "manual"}),
            "lecturer": ("영업 콜 강의", "lecture", {}),
            "already_sale": ("Sales call", "sales", {}),
        }
        for key, (title, category, metadata) in fixtures.items():
            engine.save_meta(key, {"kind": "transcript", "title": title, "category": category, **metadata})
            engine.index_item(key)
        directory = engine.item_dir("external_sale")
        keep = {"raw.txt": b"unaltered original", "views/meeting.md": b"keep meeting note"}
        for path, contents in keep.items():
            (directory / path).write_bytes(contents)
        self.assertEqual(engine.reclassify_sales(), {"ok": True, "candidates": 1, "changed": 0})
        self.assertEqual(engine.load_meta("external_sale")["category"], "meeting")
        self.assertEqual(engine.reclassify_sales(apply=True), {"ok": True, "candidates": 1, "changed": 1})
        self.assertEqual(engine.reclassify_sales(apply=True)["changed"], 0)
        self.assertEqual({item["id"] for item in engine.search_items(category="sales")}, {"external_sale", "already_sale"})
        self.assertEqual({item["id"] for item in engine.search_items(category="meeting")}, {"internal_review", "manual_review"})
        for path, contents in keep.items():
            self.assertEqual((directory / path).read_bytes(), contents)

    def test_backfill_retries_failed_core_and_bounds_empty_or_embedding_only_notes(self):
        engine.set_workspace_preferences(recording_detailed_note=True)
        original_md = self.source.read_bytes()
        with (
            patch.object(engine, "refine_transcript_text", side_effect=RuntimeError("temporary failure")),
            patch.object(engine, "llm_chat", side_effect=RuntimeError("temporary failure")),
        ):
            result = engine.process_plaud_note(self.source, {"id": "123abc"}, self.raw)
        directory = self.note_dir()
        self.assertEqual(result["views"], [])
        self.assertTrue(engine.load_meta(self.item_id)["refinement_pending"])
        self.assertEqual(self.source.read_bytes(), original_md)
        self.assertEqual(directory.joinpath("raw.txt").read_text(encoding="utf-8"), self.raw)
        complete = engine.item_dir("already_complete")
        engine.save_meta("already_complete", {"kind": "transcript"})
        complete.joinpath("raw.txt").write_text("Has original", encoding="utf-8")
        complete.joinpath("refined.md").write_text("Has refinement", encoding="utf-8")
        complete.joinpath("views/detailed.md").write_text("Has custom-edited detailed summary", encoding="utf-8")
        complete.joinpath("views/brief.md").write_text("Has custom-edited brief summary", encoding="utf-8")
        engine.index_item("already_complete")
        engine.save_meta("empty_note", {"kind": "transcript"})
        engine.index_item("empty_note")
        with (
            patch.object(engine, "refine_transcript_text", return_value="**강사** Recovered refinement"),
            patch.object(engine, "llm_chat", return_value=("## Recovered detail", "fixture")) as model,
        ):
            backfill = engine.backfill_notes(limit=1)
            self.assertEqual(backfill["upgraded_ids"], [self.item_id])
            self.assertEqual(engine.backfill_notes(limit=1)["attempted"], 0)
            self.assertEqual(model.call_count, 2)
        self.assertNotIn("refinement_pending", engine.load_meta(self.item_id))
        self.assertEqual(set(engine.get_item_detail(self.item_id)["views"]), {"detailed", "brief"})
        self.assertEqual(directory.joinpath("raw.txt").read_text(encoding="utf-8"), self.raw)

    def test_backfill_can_restore_missing_original_without_importing_summary_only(self):
        engine.sync_index()
        self.note_dir().joinpath("raw.txt").unlink()
        self.source.write_text(self.source.read_text(encoding="utf-8").replace(self.raw, "짧은 원문"), encoding="utf-8")
        archive = engine.INBOX_DIR / "archive.md"
        archive.write_text("---\nplaud_id: old001\n---\n## 요약\n\nArchiveSummaryOnly", encoding="utf-8")
        engine.sync_index()
        self.note_dir().joinpath("raw.txt").unlink()
        with (
            patch.object(engine, "refine_transcript_text", return_value="정제 원문"),
            patch.object(engine, "llm_chat", return_value=("## Recovered detail", "fixture")),
        ):
            self.assertEqual(engine.backfill_notes()["upgraded_ids"], [self.item_id])
        self.assertEqual(self.note_dir().joinpath("raw.txt").read_text(encoding="utf-8"), "짧은 원문")
        self.assertFalse(engine.item_dir("plaud_old001").joinpath("raw.txt").exists())
        self.assertFalse(engine.search_items("ArchiveSummaryOnly"))

    def test_proportional_length_scaling_custom_instruction_and_study_classification(self):
        self.assertAlmostEqual(engine._duration_minutes("01:15:30"), 75.5)
        self.assertAlmostEqual(engine._duration_minutes("12:00"), 12.0)
        self.assertAlmostEqual(engine._duration_minutes("45분"), 45.0)
        self.assertEqual(engine._heuristic_source_scale("짧은 글", {"duration": "02:00"}), "short")
        self.assertEqual(engine._heuristic_source_scale("a" * 3000, {}), "medium")
        self.assertEqual(engine._heuristic_source_scale("a" * 9000, {}), "long")
        self.assertEqual(engine._heuristic_source_scale("a" * 200, {"duration": "65:00"}), "very_long")

        short_note, short_tokens, short_scale = engine._length_guidance("detailed", "짧은 메모입니다.", {"duration": "01:30"})
        mid_short_note, mid_short_tokens, mid_short_scale = engine._length_guidance("detailed", "가" * 900, {"duration": "03:00"})
        long_note, long_tokens, long_scale = engine._length_guidance("detailed", "긴 본문 " * 5000, {"duration": "55:00"})
        self.assertEqual((short_scale, mid_short_scale, long_scale), ("short", "short", "very_long"))
        self.assertEqual((short_tokens, mid_short_tokens), (1200, 2000))
        self.assertLess(short_tokens, long_tokens)
        self.assertIn("150~400자", short_note)
        self.assertIn("350~800자", mid_short_note)
        self.assertIn("5,500~9,500자", long_note)
        mid_note, mid_tokens, mid_scale = engine._length_guidance("study_guide", "중간 원문 " * 600, {"duration": "12:00"})
        self.assertEqual((mid_scale, mid_tokens), ("medium", 6000))
        self.assertIn("1,800~3,500자", mid_note)

        engine.save_meta("scale_item", {"kind": "study", "title": "RAG 특강", "recorded_at": "2026-12-07 10:00 KST", "duration": "03:00"})
        engine.item_dir("scale_item").joinpath("raw.txt").write_text("짧은 RAG 설명 원문입니다.", encoding="utf-8")
        engine.index_item("scale_item")
        with patch.object(engine, "llm_chat", return_value=("## 영상 요약\n\n짧은 핵심 요약", "role-chat")) as llm:
            res = engine.generate_view("scale_item", "video_summary", visual="none", custom_instruction="실습 명령어 위주로 강조")
        self.assertEqual(res["ok"], True)
        self.assertEqual(llm.call_args.kwargs["max_tokens"], 1200)
        self.assertEqual(llm.call_args.kwargs["tier"], "fast")
        user_msg = llm.call_args.args[0][1]["content"]
        self.assertIn("[원문 분량 비례 가이드]", user_msg)
        self.assertIn("실습 명령어 위주로 강조", user_msg)

        engine.save_meta("short_sales_item", {"kind": "transcript", "title": "짧은 확인 통화", "recorded_at": "2026-12-07 10:05 KST", "duration": "01:00"})
        engine.item_dir("short_sales_item").joinpath("raw.txt").write_text("고객과 내일 오후 2시 데모 일정만 간단히 확정함.", encoding="utf-8")
        engine.index_item("short_sales_item")
        with patch.object(engine, "llm_chat", return_value=("## 상담 결과\n\n- 내일 오후 2시 데모 확정", "role-chat")) as llm:
            res_sales = engine.generate_view("short_sales_item", "sales", visual="auto")
        self.assertEqual(res_sales["ok"], True)
        self.assertEqual(llm.call_args.kwargs["tier"], "fast")
        self.assertEqual(llm.call_args.kwargs["max_tokens"], 1200)
        self.assertNotIn("[[VISUAL:", llm.call_args.args[0][0]["content"])
        self.assertIn("첫 단락에서 이 자료가 답하는 질문과 답", llm.call_args.args[0][0]["content"])
        self.assertIn("ASD-STE100", llm.call_args.args[0][0]["content"])
        self.assertIn("평서체", llm.call_args.args[0][0]["content"])

        clamped_note, clamped_tokens, clamped_scale = engine._length_guidance(
            "sales", "짧은 요약 400자 미만.", {"duration": "40:00"}
        )
        self.assertEqual((clamped_scale, clamped_tokens), ("short", 1200))
        self.assertIn("원문 분량 약", clamped_note)

        # Non-lecture templates inject matched person/org aliases & apply markdown-safe post-corrections.
        engine.save_learned_glossary({
            "people": [{"name": "김지수", "aliases": ["Jisu Kim"]}],
            "organizations": [{"name": "노바AI", "aliases": ["누바 AI"]}],
            "terms": [],
            "active_contexts": [],
            "corrections": {},
        })
        engine.save_local_glossary([], {"누바 AI": "노바AI"})
        engine.save_meta("meet_gloss", {"kind": "transcript", "category": "meeting", "title": "Google Meet 세션", "recorded_at": "2026-12-07 11:00 KST", "duration": "03:00"})
        engine.item_dir("meet_gloss").joinpath("raw.txt").write_text("Jisu Kim이 누바 AI 설정을 공유했습니다.", encoding="utf-8")
        engine.index_item("meet_gloss")
        fake_md = "## 회의 요약\n\n누바 AI와 `누바 AI` 및 https://example.com/누바%20AI 를 확인함.\n\n```text\n누바 AI\n```"
        with patch.object(engine, "llm_chat", return_value=(fake_md, "role-chat")) as llm:
            mg = engine.generate_view("meet_gloss", "meeting", visual="none")
        self.assertTrue(mg["ok"])
        prompt_sent = llm.call_args.args[0][1]["content"]
        self.assertIn("Jisu Kim → 김지수", prompt_sent)
        saved_md = engine.item_dir("meet_gloss").joinpath("views/meeting.md").read_text(encoding="utf-8")
        self.assertIn("노바AI와 `누바 AI` 및 https://example.com/누바%20AI", saved_md)
        self.assertIn("```text\n누바 AI\n```", saved_md)

        self.assertEqual(engine.recommend_study_template("Abstract\nMethodology\nBaseline ablation results", source_type="pdf"), "paper_report")
        self.assertEqual(engine.recommend_study_template("Redis vs Kafka 트레이드오프 비교", title="Redis vs Kafka", source_type="web"), "comparison")
        self.assertEqual(engine.recommend_study_template("간단한 메모", title="Short note", source_type="web"), "executive")

    def test_recognizer_timeline_sorts_stably_and_preserves_acoustic_speakers(self):
        directory = self.note_dir()
        rows = [
            {"start": 52.9, "text": "마지막 발언입니다.", "speaker": "화자 2"},
            {"start": 8.4, "text": "첫 Jego 설명입니다.", "speaker": "화자 1"},
            {"start": 8.4, "text": "동일 시각 질문입니다.", "speaker": "화자 2"},
            {"start": "unknown", "text": "시각을 모르는 발언입니다.", "speaker": "화자 미확인"},
            {"start": 29.7, "text": "답변입니다.", "speaker": "화자 1"},
        ]
        source = engine.format_segments_transcript(rows)
        expected = (
            "**화자 1** [00:08]\n첫 Jego 설명입니다.\n\n"
            "**화자 2** [00:08]\n동일 시각 질문입니다.\n\n"
            "**화자 1** [00:29]\n답변입니다.\n\n"
            "**화자 미확인**\n시각을 모르는 발언입니다.\n\n"
            "**화자 2** [00:52]\n마지막 발언입니다."
        )
        self.assertEqual(source, expected)
        directory.joinpath("raw.txt").write_text(source, encoding="utf-8")
        directory.joinpath("segments.json").write_text(json.dumps(rows), encoding="utf-8")
        engine.save_meta(self.item_id, {"kind": "transcript", "category": "lecture", "speakers": ["강사", "학생"]})
        engine.index_item(self.item_id)
        with (
            patch.object(engine, "load_glossary", return_value={"corrections": {"Jego": "Jev"}}),
            patch.object(engine, "llm_chat") as model,
            patch("notes_jev.rerank_passages") as rerank,
            patch.object(engine, "index_item_embeddings"),
        ):
            self.assertTrue(engine.re_refine_item(self.item_id)["ok"])
        model.assert_not_called()
        rerank.assert_not_called()
        self.assertEqual(directory.joinpath("refined.md").read_text(encoding="utf-8"), expected.replace("Jego", "Jev"))

    def test_legacy_refinement_rejects_reordered_and_invented_time_anchors(self):
        timed = "[00:15] 첫 발언입니다.\n\n[01:24] 둘째 발언입니다."
        reordered = "[01:24] 둘째 발언입니다.\n\n[00:15] 첫 발언입니다."
        untimed = "텍스트로 저장한 구형 녹음의 발언입니다."
        with patch.object(engine, "llm_chat", return_value=(reordered, "fake")) as model:
            self.assertEqual(engine.refine_transcript_text(timed), timed)
            self.assertEqual(model.call_count, 2)
        invented = "**화자**\n" + untimed + " [01:24]"
        with patch.object(engine, "llm_chat", return_value=(invented, "fake")):
            self.assertEqual(engine.refine_transcript_text(untimed), untimed)
        self.assertEqual(engine.format_segments_transcript(
            [{"start": float("nan"), "text": "시간 정보 없는 구간", "speaker": "화자 미확인"}]),
            "**화자 미확인**\n시간 정보 없는 구간")

    def test_title_cleanup_timeless_refine_and_plaud_sync_dedupe(self):
        from scripts import plaud_sync

        self.assertEqual(
            engine.format_dated_title("2026-12-06 _사용자A_사용자B_1on1_정제전사록_cleaned_transcript.md", "2026-12-06 10:00 KST"),
            "2026-12-06 사용자A 사용자B 1on1 정제전사록",
        )
        self.assertEqual(
            engine.format_dated_title("참가자A and 참가자B - 2030/01/02 09:00 KST - Gemini가 작성한 회의록", "2030-01-02 09:00 KST"),
            "2030-01-02 참가자A and 참가자B",
        )
        timeless_raw = "이것은 타임스탬프가 없는 일반 원문입니다. " * 20
        hallucinated = "**강사** [00:00]\n" + timeless_raw
        with patch.object(engine, "llm_chat", return_value=(hallucinated, "fast")):
            refined = engine.refine_transcript_text(timeless_raw, category_hint="lecture")
        self.assertNotIn("[00:00]", refined)
        self.assertIn("**강사**", refined)

        segs = [
            {"start": 0.0, "end": 1.0, "text": "정상 발화입니다.", "no_speech_prob": 0.1, "avg_logprob": -0.2, "compression_ratio": 1.1},
            {"start": 1.0, "end": 2.0, "text": "감사합니다.", "no_speech_prob": 0.7, "avg_logprob": -0.5, "compression_ratio": 1.0},
            {"start": 2.0, "end": 3.0, "text": "반복 구간", "no_speech_prob": 0.1, "avg_logprob": -0.2, "compression_ratio": 1.0},
            {"start": 3.0, "end": 4.0, "text": "반복 구간", "no_speech_prob": 0.1, "avg_logprob": -0.2, "compression_ratio": 1.0},
            {"start": 4.0, "end": 5.0, "text": "반복 구간", "no_speech_prob": 0.1, "avg_logprob": -0.2, "compression_ratio": 1.0},
        ]
        filtered = [s for s in segs if plaud_sync._filter_segment(s)]
        self.assertEqual(len(filtered), 4)
        self.assertEqual([s["text"] for s in plaud_sync._dedupe_repeated_segments(filtered)], ["정상 발화입니다.", "반복 구간"])
