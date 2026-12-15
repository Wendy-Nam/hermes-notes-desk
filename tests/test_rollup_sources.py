import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notes_engine as ne  # noqa: E402


class RollupSourcesTests(unittest.TestCase):
    def test_one_line_takes_first_sentence(self):
        self.assertEqual(ne._one_line("**결론은 A다.** 그리고 B."), "결론은 A다.")
        self.assertEqual(ne._one_line("> [!summary] 요약\n> 고객은 연동을 원함. 다음."), "고객은 연동을 원함.")
        self.assertEqual(ne._one_line("2020. 9. 1. — 해피톡 업데이트 2.0 안내. 다음"), "해피톡 업데이트 2.0 안내.")

    def test_result_summary_skips_page_menus(self):
        page = ("본문 바로가기\n목차\n1. 2026.11 업데이트 (Hermes v0.23.1)\n"
                "인프런 강의 AI 봇 플랫폼 완전정복 Hermes Bot × OpenAI Dots 강의 보러 가기\n"
                "헤르메스 업데이트로 강의 영상과 화면이 달라진 곳과 임시 해결법을 정리했어요.")
        self.assertEqual(ne._snippet(page, "헤르메스 업데이트"),
                         "헤르메스 업데이트로 강의 영상과 화면이 달라진 곳과 임시 해결법을 정리했어요.")
        self.assertEqual(ne._snippet("<sup>1</sup><sup>21</sup> 현재 릴리스는 v0.23.6이며, 12월 2일에 공개된 헤르메스 업데이트입니다.", "헤르메스 업데이트"),
                         "현재 릴리스는 v0.23.6이며, 12월 2일에 공개된 헤르메스 업데이트입니다.")

    def test_redirect_link_reads_target_from_query(self):
        self.assertEqual(ne._unwrap_redirect("https://n.example/url.php?u=https%3A%2F%2Fa.example%2Fx"), "https://a.example/x")
        self.assertEqual(ne._unwrap_redirect("https://a.example/article/1"), "https://a.example/article/1")

    def test_web_search_parses_organic_results(self):
        pages = [{"organicResults": [
            {"title": "T1", "url": "https://a.example/1", "description": "첫 문장. 둘째."},
            {"title": "bad", "url": "javascript:alert(1)"},
        ], "relatedQueries": [{"title": "관련 A"}, {"title": "관련 A"}, {"title": ""}]}]

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                import json
                return json.dumps(pages).encode()

        with patch.object(ne, "runtime_config", return_value={"APIFY_API_TOKEN": "t"}), \
             patch.object(ne.urllib.request, "urlopen", return_value=Resp()):
            results = ne.web_search("q")
        self.assertEqual(results, {"results": [{"title": "T1", "url": "https://a.example/1", "summary": "첫 문장."}],
                                   "related": ["관련 A"]})

    def test_web_article_prefers_firecrawl_markdown(self):
        import json
        import doc_ingest

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                return json.dumps({"data": {"markdown": "본문 " * 100, "metadata": {"title": "T"}}}).encode()

        with patch.object(doc_ingest, "urlopen", return_value=Resp()), \
             patch.object(doc_ingest.ne, "runtime_config", return_value={"FIRECRAWL_API_KEY": "k"}):
            title, text, extra = doc_ingest.extract_web_article("https://x.example")
        self.assertEqual((title, extra["method"]), ("T", "firecrawl"))

    def test_web_rerank_orders_by_jev_score_and_keeps_order_without_jev(self):
        import notes_jev
        rows = [{"title": t, "summary": ""} for t in "abc"]
        with patch.object(notes_jev, "_ask_answers", return_value=None):
            self.assertEqual(notes_jev.rerank_web_results("q", rows), rows)
        scores = {"r0": {"noul": 0.1}, "r1": {"noul": 0.9}}
        with patch.object(notes_jev, "_ask_answers", return_value=scores):
            # "a" scored below the floor: unrelated, dropped. "c" was not scored, so it stays at the bottom.
            self.assertEqual([r["title"] for r in notes_jev.rerank_web_results("q", rows)], ["b", "c"])


if __name__ == "__main__":
    unittest.main()
