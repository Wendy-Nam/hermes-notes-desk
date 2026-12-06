import json
import shutil
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import notes_engine as engine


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

    def test_new_and_repeat_processing_generate_core_only_and_keep_raw(self):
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
        long_note, long_tokens, long_scale = engine._length_guidance("detailed", "긴 본문 " * 5000, {"duration": "55:00"})
        self.assertEqual((short_scale, long_scale), ("short", "very_long"))
        self.assertLess(short_tokens, long_tokens)
        self.assertIn("500~1,200자", short_note)
        self.assertIn("5,000~9,000자", long_note)

        engine.save_meta("scale_item", {"kind": "study", "title": "RAG 특강", "recorded_at": "2026-12-07 10:00 KST", "duration": "03:00"})
        engine.item_dir("scale_item").joinpath("raw.txt").write_text("짧은 RAG 설명 원문입니다.", encoding="utf-8")
        engine.index_item("scale_item")
        with patch.object(engine, "llm_chat", return_value=("## 영상 요약\n\n짧은 핵심 요약", "role-chat")) as llm:
            res = engine.generate_view("scale_item", "video_summary", visual="none", custom_instruction="실습 명령어 위주로 강조")
        self.assertEqual(res["ok"], True)
        self.assertEqual(llm.call_args.kwargs["max_tokens"], 3200)
        user_msg = llm.call_args.args[0][1]["content"]
        self.assertIn("[원문 분량 비례 가이드]", user_msg)
        self.assertIn("실습 명령어 위주로 강조", user_msg)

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
