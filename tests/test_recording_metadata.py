import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import notes_engine as engine


class RecordingClassificationTest(unittest.TestCase):
    def classify(self, body, model, title="0105 음성"):
        with (
            patch.object(engine, "llm_chat", return_value=(json.dumps(model), "fixture")),
            patch.object(engine, "choose_category", side_effect=lambda category, *_: category),
            patch.object(engine, "load_glossary_prompt", return_value=""),
            patch.object(engine, "_dynamic_context_sheet", return_value=""),
        ):
            return engine.classify_and_title(body, title)

    def test_sales_callback_uses_the_confirmed_counterpart_and_actual_activity(self):
        quote = "솔빛물류 오하늘님 맞으실까요?"
        transcript = (
            "**상담원** [00:10]\n안녕하세요, 단풍시스템입니다. 소개서를 열람해 주셔서 연락드렸습니다. "
            + quote + "\n\n**고객** [00:18]\n네, 제가 맞습니다. 견적서 보내주세요."
        )
        result = self.classify(transcript, {
            "category": "meeting", "title": "상담 도구 견적", "activity": "후속 통화",
            "organization": "단풍시스템", "organization_evidence": "안녕하세요, 단풍시스템입니다.",
            "counterpart": "오하늘님", "counterpart_organization": "솔빛물류", "counterpart_evidence": quote,
        })
        self.assertEqual(result["category"], "sales")
        self.assertEqual(result["title"], "단풍시스템 - 후속 통화 (솔빛물류 오하늘님 · 상담 도구 견적)")

    def test_mentions_unconfirmed_organizations_and_denied_contacts_do_not_become_participants(self):
        model = {
            "category": "conversation", "title": "일정 조율", "activity": "통화",
            "organization": "단풍시스템", "organization_evidence": "단풍시스템은 오하늘님께 문의해 보세요.",
            "counterpart": "오하늘님", "counterpart_evidence": "오하늘님 맞으실까요?",
        }
        for answer in ("아니요. 저는 오하늘님 동료입니다.", "네, 그분 동료예요."):
            transcript = f"[00:07] 오하늘님 맞으실까요?\n[00:09] {answer}\n단풍시스템은 오하늘님께 문의해 보세요."
            with self.subTest(answer=answer):
                result = self.classify(transcript, model)
                self.assertEqual((result["category"], result["title"]), ("conversation", "통화 - 일정 조율"))

    def test_internal_sales_practice_stays_in_its_own_category(self):
        transcript = "소개서를 열람해 주셔서 연락드렸습니다. 여기까지 연습했습니다."
        for title, category in (("영업팀 주간 회의", "meeting"), ("영업 콜 연습 워크숍", "lecture")):
            result = self.classify(transcript, {"category": "sales", "title": "통화 연습"}, title)
            self.assertEqual(result["category"], category)

    def test_sales_example_in_a_lecture_is_not_a_real_customer_call(self):
        sample = "안녕하세요. 지금부터 영업 전화 응대 역할극을 진행합니다. 소개서를 열람해 주셔서 연락드렸습니다."
        result = self.classify(sample, {"category": "lecture", "title": "전화 응대 역할극"}, "2026-11-20 10:20")
        self.assertEqual(result["category"], "lecture")
        result = self.classify(sample, {"category": "meeting", "title": "전화 응대 역할극"}, "2026-11-20 10:20")
        self.assertEqual(result["category"], "meeting")

    def test_long_recording_title_closes_counterpart_details(self):
        composite = "단풍시스템 - 후속 통화 (솔빛물류 오하늘님 · " + "도입 견적 후속 협상 일정 문의 " * 4 + ")"
        title = engine.format_dated_title(composite, "2026-12-10")
        self.assertLessEqual(len(title), 70)
        self.assertTrue(title.startswith("2026-12-10 단풍시스템 - 후속 통화 (솔빛물류 오하늘님"))
        self.assertTrue(title.endswith(")"))


class RecordingMetadataTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        patcher = patch.multiple(engine, STATE_DIR=root, ITEMS_DIR=root / "items",
                                 DB_PATH=root / "index.db", INBOX_DIR=root / "inbox",
                                 STUDY_DIR=root / "study")
        patcher.start()
        self.addCleanup(patcher.stop)
        engine.ensure_dirs()

    def process(self, item, classification, refinement=lambda *_a, **_kw: "새로운 스크립트"):
        with (
            patch.object(engine, "classify_and_title", side_effect=classification),
            patch.object(engine, "refine_transcript_text", side_effect=refinement),
            patch.object(engine, "get_workspace_preferences", return_value={"recommend_recording_template": False}),
            patch.object(engine, "generate_view", return_value={"skipped": True}),
            patch.object(engine, "learn_glossary_from_item"),
            patch.object(engine, "index_item_embeddings"),
        ):
            return engine.process_recording(
                item, "문의하신 자료의 견적을 전달드립니다.", None,
                orig_title="원본 녹음", recorded_at="2026-11-05 10:30 KST",
                duration="15분", audio_path="", source={"plaud_id": "f_synthetic"},
            )

    def test_reprocessing_preserves_older_titles_and_concurrent_manual_metadata(self):
        original = "단풍시스템 - 오하늘님 (견적 협의)"
        category = "meeting"
        item = "plaud_fixture"
        engine.save_meta(item, {"title": original, "category": category, "kind": "transcript"})
        engine.index_item(item)

        auto = {"title": "자동 이름", "series": "", "category": "sales"}
        self.assertEqual(self.process(item, lambda *_a, **_kw: auto)["title"], original)
        recent = "단풍시스템 - 오하늘님 / 가격 조율"

        def model_callback(*_a, **_kw):
            engine.update_item_metadata(item, {"title": recent, "category": "memo", "series": "고객 후속 연락"})
            return dict(auto)

        result = self.process(item, model_callback)
        self.assertEqual((result["title"], result["category"], result["series"]), (recent, "memo", "고객 후속 연락"))
        saved = engine.get_item_detail(item)["meta"]
        self.assertEqual((saved["title"], saved["title_source"], saved["category_source"]), (recent, "manual", "manual"))

    def test_plaud_reprocessing_and_forced_backfill_keep_a_script_edited_during_refine(self):
        item = "plaud_fixture"
        model = {"title": "고객 문의", "series": "", "category": "sales"}
        self.process(item, lambda *_a, **_kw: dict(model))
        script = "사용자가 원본 음성과 대조한 전사입니다."

        def slow_refine(*_a, **_kw):
            self.assertTrue(engine.save_view_edit(item, "refined", script, _defer_embeddings=True)["ok"])
            return "이미 오래된 백그라운드 전사입니다."

        self.process(item, lambda *_a, **_kw: dict(model), refinement=slow_refine)
        self.assertEqual(engine.get_item_detail(item)["refined_text"].strip(), script)
        with (
            patch.object(engine, "refine_transcript_text", return_value="덮어쓰면 안 되는 전사") as refine,
            patch.object(engine, "classify_and_title", return_value=dict(model)),
            patch.object(engine, "generate_view"),
            patch.object(engine, "learn_glossary_from_item"),
        ):
            engine.backfill_notes(force=True)
        refine.assert_not_called()
        self.assertEqual(engine.get_item_detail(item)["refined_text"].strip(), script)
