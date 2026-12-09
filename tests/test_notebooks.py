import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notes_engine as ne  # noqa: E402


class NotebookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(ne, "STATE_DIR", Path(self.tmp.name)),
                        patch.object(ne, "item_available", side_effect=lambda i: i in {"a", "b"}),
                        patch.object(ne, "load_meta", side_effect=lambda i: {"title": i.upper(), "category": "study"}),
                        patch.object(ne, "_rollup_source_text", side_effect=lambda i, c: (f"text of {i}", f"sum {i}"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_sources_add_remove_and_reject_unknown(self):
        nb = ne.notebook_create("T", ["a", "zzz", "../x"])
        self.assertEqual([s["id"] for s in nb["sources"]], ["a"])
        nb = ne.notebook_update(nb["id"], add_ids=["b", "a"])
        self.assertEqual([s["id"] for s in nb["sources"]], ["a", "b"])
        nb = ne.notebook_update(nb["id"], remove_ids=["a"])
        self.assertEqual([s["id"] for s in nb["sources"]], ["b"])
        self.assertEqual(ne.notebook_list()[0]["source_count"], 1)

    def test_ask_numbers_sources_and_saves_chat(self):
        nb = ne.notebook_create("T", ["a", "b"])
        with patch.object(ne, "llm_chat", return_value=("답 [S2]", "m")) as chat, \
             patch.object(ne, "_tutor_persona_prompt", return_value=""), patch.object(ne, "load_tutor_persona", return_value={}):
            res = ne.notebook_ask(nb["id"], "질문")
        prompt = chat.call_args[0][0][-1]["content"]
        self.assertIn("[S1] A\ntext of a", prompt)
        self.assertIn("[S2] B\ntext of b", prompt)
        self.assertEqual(res["message"]["citations"][1], {"n": 2, "id": "b", "title": "B"})
        self.assertEqual(len(ne.notebook_get(nb["id"])["chat"]), 2)

    def test_studio_needs_sources_and_valid_kind(self):
        nb = ne.notebook_create("T")
        with self.assertRaises(ValueError):
            ne.notebook_studio(nb["id"], "briefing")
        with self.assertRaises(ValueError):
            ne.notebook_studio(nb["id"], "bogus")

    def test_bad_id_rejected(self):
        with self.assertRaises(ValueError):
            ne.notebook_get("../../etc/passwd")


if __name__ == "__main__":
    unittest.main()
