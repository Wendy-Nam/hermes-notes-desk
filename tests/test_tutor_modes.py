import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import notes_engine as engine


class TutorEvidenceTest(unittest.TestCase):
    def test_detailed_explanation_has_an_addressable_passage_for_each_citation(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "views").mkdir()
            body = "## 검색\n\n청킹은 문서를 검색 단위로 나눈다.\n\n리랭킹은 검색 후보의 순서를 조정한다."
            (directory / "views" / "detailed.md").write_text(body)
            response = "검색 후보의 순서를 조정한다 [3]. 새 근거 [92]. 코드 `a[92]`."
            with (patch.object(engine, "item_dir", return_value=directory),
                  patch.object(engine, "load_meta", return_value={"title": "검색", "category": "meeting"}),
                  patch.object(engine, "llm_chat", return_value=(response, "test")) as model):
                result = engine.ask_tutor("sample", "리랭킹의 작동 원리는?", cite=True, view_key="detailed")
            self.assertEqual(model.call_args.kwargs["tier"], "detail")
            self.assertIn("작동 단계", model.call_args.args[0][0]["content"])
            self.assertEqual(result["answer"], "검색 후보의 순서를 조정한다 [1]. 새 근거 (근거 92 미확인). 코드 `a[92]`.")
            self.assertEqual(len(result["citations"]), 1)
            self.assertEqual(result["citations"][0]["snippet"], "리랭킹은 검색 후보의 순서를 조정한다.")
            self.assertEqual(result["citations"][0]["view_key"], "detailed")

    def test_markdown_code_links_and_subscripts_survive_number_check(self):
        markup = "참고[7]. a[8] `[8]` [8](https://example.org) [자료](https://example.org/?id=[7])\n```\n[8]\n```"
        text, sources = engine._grounded_citations(markup, [{"num": 7}])
        self.assertEqual(text, markup.replace("참고[7]", "참고[1]"))
        self.assertEqual(sources, [{"num": 1}])

    def test_workspace_legacy_timestamp_must_appear_in_the_excerpt(self):
        hit = {"item_id": "sample", "title": "회의", "category": "meeting", "recorded_at": "",
               "section_hint": "[09:59]", "source_kind": "transcript", "snippet": "회의 근거",
               "text": "회의 근거", "vec_score": 0.5, "match_type": "semantic"}
        with (patch.object(engine, "rag_search", return_value=[hit]),
              patch.object(engine, "llm_chat", return_value=("회의 근거 [1]", "test"))):
            out = engine.rag_ask("어떤 근거가 있어?")
        self.assertEqual(out["citations"][0]["timestamp"], "")
        self.assertEqual(out["citations"][0]["section_hint"], "스크립트")

    def test_auto_mode_uses_detail_model_and_natural_guidance(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "views").mkdir()
            (directory / "views" / "detailed.md").write_text("## 요약\n\n본문 설명입니다.")
            with (patch.object(engine, "item_dir", return_value=directory),
                  patch.object(engine, "load_meta", return_value={"title": "요약", "category": "meeting"}),
                  patch.object(engine, "llm_chat", return_value=("자연스러운 답변입니다.", "test")) as model):
                result = engine.ask_tutor("sample", "핵심만 쉽게 알려줘", mode="auto", cite=True, view_key="detailed")
            self.assertEqual(model.call_args.kwargs["tier"], "detail")
            self.assertIn("의도에 맞춰", model.call_args.args[0][0]["content"])
            self.assertEqual(result["answer"], "자연스러운 답변입니다.")
