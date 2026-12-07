import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import notes_engine
import notes_jev


class JevTests(unittest.TestCase):
    def test_portable_automatic_ranking_requires_permission_and_honors_key_clear(self):
        inherited = SimpleNamespace(PRIVATE_JEV_ALLOWED=True, _get_api_key=lambda: "inherited-fixture",
                                    ask=Mock(return_value={"selection": {"choice": "p0"}}))
        config = {"NOTES_DESK_JEV": "1", "JEV_API_KEY": "managed-fixture"}
        prompt = {"type": "choice", "criteria": {"p0": "Test"}}
        with (
            patch.object(notes_engine, "runtime_config", return_value=config),
            patch.object(notes_jev, "_installed_client", return_value=None) as client,
            patch.object(notes_jev, "_typesafe_request", return_value={"selection": {"choice": "p0"}}) as direct,
        ):
            self.assertIsNone(notes_jev._ask({"text": "fixture"}, prompt, "notes.rag"))
            direct.assert_not_called()
            config["NOTES_DESK_JEV_PRIVATE"] = "1"
            self.assertEqual(notes_jev._ask({"text": "fixture"}, prompt, "notes.rag"), "p0")
            direct.assert_called_once()
            client.return_value = inherited
            inherited.PRIVATE_JEV_ALLOWED = False
            self.assertIsNone(notes_jev._ask({"text": "fixture"}, prompt, "notes.rag"))
            inherited.ask.assert_not_called()
            self.assertEqual(direct.call_count, 1)
            inherited.PRIVATE_JEV_ALLOWED = True
            config.update(JEV_API_KEY="", NOTES_DESK_JEV_PRIVATE="")
            self.assertEqual(notes_jev._ask({"text": "fixture"}, prompt, "notes.rag"), "p0")
            inherited.ask.assert_called_once()
            config["NOTES_DESK_JEV_KEY_CLEARED"] = "1"
            self.assertFalse(notes_jev.connection_status(config)["configured"])
            self.assertIsNone(notes_jev._ask({"text": "fixture"}, prompt, "notes.rag"))
            self.assertEqual(inherited.ask.call_count, 1)

    def test_probe_is_public_and_stays_on_the_fixed_endpoint(self):
        inherited = SimpleNamespace(PRIVATE_JEV_ALLOWED=False, _get_api_key=lambda: "inherited-fixture")
        config = {"NOTES_DESK_JEV_PRIVATE": "0", "NOTES_DESK_JEV_KEY_CLEARED": "1"}
        response = b'{"answers":{"connected":{"noul":0.8}}}'
        with (
            patch.object(notes_engine, "runtime_config", return_value=config),
            patch.object(notes_jev, "_installed_client", return_value=inherited),
            patch.object(notes_engine._DIRECT_OPENER, "open", return_value=io.BytesIO(response)) as request,
        ):
            with self.assertRaisesRegex(ValueError, "API 키"):
                notes_jev.probe_connection()
            request.assert_not_called()
            verified = notes_jev.probe_connection("replacement-fixture", allow_inherited=False)
            self.assertTrue(verified["ok"])
            sent = request.call_args.args[0]
            self.assertEqual(sent.full_url, "https://api.typesafe.ai/v1/systemone")
            self.assertEqual(sent.get_header("Authorization"), "Bearer replacement-fixture")
            payload = json.loads(sent.data)
            self.assertEqual(payload["state"], "A package arrived.")
            self.assertNotIn("replacement-fixture", str(verified))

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
