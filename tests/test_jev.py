import unittest
from unittest.mock import patch

import notes_jev


class JevTests(unittest.TestCase):
    def test_recommendation_is_constrained_and_optional(self):
        available = {"meeting": {"name": "미팅"}, "sales": {"picker_hint": "도입 상담"}}
        for answer, expected in [(None, "meeting"), ("other", "meeting"), ("sales", "sales")]:
            with self.subTest(answer=answer), patch.object(notes_jev, "_ask", return_value=answer):
                self.assertEqual(notes_jev.choose_recommended_template("meeting", "meeting", "recording", available), expected)

    def test_promotes_only_retrieved_passage(self):
        hits = [{"chunk_id": str(i), "text": f"passage {i}"} for i in range(10)]
        with patch.object(notes_jev, "_ask", return_value="p3"):
            self.assertEqual(notes_jev.rerank_passages("topic", hits, 2), [hits[3], hits[0]])
        for unusable in [None, "unchanged", "p300"]:
            with self.subTest(answer=unusable), patch.object(notes_jev, "_ask", return_value=unusable):
                self.assertEqual(notes_jev.rerank_passages("topic", hits, 2), hits[:2])

    def test_unconfigured_search_keeps_fusion_order(self):
        with patch.dict("os.environ", {"NOTES_DESK_JEV": "0"}), patch.object(notes_jev, "_load_client") as load:
            hits = [{"text": "a"}, {"text": "b"}]
            self.assertEqual(notes_jev.rerank_passages("query", hits, 1), hits[:1])
            load.assert_not_called()

    def test_choose_category_and_note_scale_respect_valid_choices_and_fall_back_safely(self):
        with patch.object(notes_jev, "_ask", return_value="sales"):
            self.assertEqual(notes_jev.choose_category("meeting", "고객 도입 미팅", "가격과 도입 일정을 논의"), "sales")
        for invalid in (None, "unknown_cat", ""):
            with self.subTest(invalid=invalid), patch.object(notes_jev, "_ask", return_value=invalid):
                self.assertEqual(notes_jev.choose_category("lecture", "LLM 강의", "본문 내용"), "lecture")

        with patch.object(notes_jev, "_ask", return_value="very_long"):
            self.assertEqual(
                notes_jev.choose_note_scale("detailed", "medium", "길고 밀도 높은 원문 " * 200, {"duration": "45:00"}),
                "very_long",
            )
        for invalid in (None, "huge"):
            with self.subTest(invalid=invalid), patch.object(notes_jev, "_ask", return_value=invalid):
                self.assertEqual(notes_jev.choose_note_scale("brief", "short", "짧은 메모", {}), "short")
