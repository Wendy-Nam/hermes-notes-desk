import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notes_engine as ne  # noqa: E402


class RollupSourcesTests(unittest.TestCase):
    def test_add_merges_without_duplicates_or_self(self):
        meta = {"source_type": "series_rollup", "series": "AI", "sources": [{"id": "a"}, {"id": "b"}]}
        with patch.object(ne, "load_meta", return_value=meta), \
             patch.object(ne, "generate_series_rollup", return_value={"ok": True}) as gen:
            ne.add_rollup_sources("series_x", ["b", "c", "series_x"])
        gen.assert_called_once_with("AI", ["a", "b", "c"], rollup_id="series_x")

    def test_add_refuses_non_rollup(self):
        with patch.object(ne, "load_meta", return_value={"source_type": "youtube"}):
            with self.assertRaises(ValueError):
                ne.add_rollup_sources("study_1", ["a"])

    def test_one_line_takes_first_sentence(self):
        self.assertEqual(ne._one_line("**결론은 A다.** 그리고 B."), "결론은 A다.")
        self.assertEqual(ne._one_line("> [!summary] 요약\n> 고객은 연동을 원함. 다음."), "고객은 연동을 원함.")

    def test_web_search_parses_organic_results(self):
        pages = [{"organicResults": [
            {"title": "T1", "url": "https://a.example/1", "description": "첫 문장. 둘째."},
            {"title": "bad", "url": "javascript:alert(1)"},
        ]}]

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
        self.assertEqual(results, [{"title": "T1", "url": "https://a.example/1", "summary": "첫 문장."}])


if __name__ == "__main__":
    unittest.main()
