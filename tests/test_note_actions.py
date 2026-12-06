import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import notes_engine as engine


class WorkspaceLifecycleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        settings = patch.multiple(
            engine, STATE_DIR=root, ITEMS_DIR=root / "items", DB_PATH=root / "index.db",
            INBOX_DIR=root / "inbox", STUDY_DIR=root / "study", APP_DIR=root / "app",
            LEARNED_GLOSSARY_PATH=root / "app" / "glossary.learned.yaml",
        )
        settings.start()
        self.addCleanup(settings.stop)
        engine.ensure_dirs()
        engine.APP_DIR.mkdir(exist_ok=True)

    def test_saved_task_survives_sync_and_removed_source_stays_out_of_indexes(self):
        path = engine.STUDY_DIR / "review.md"
        path.write_text(
            "---\nitem_id: study_review\ntitle: Agenda\n---\n"
            "- [ ] Review the example tomorrow\n\n```md\n- [ ] Placeholder only\n```\n",
            encoding="utf-8",
        )
        original = path.read_bytes()
        engine.sync_index()
        action, = engine.list_actions()
        args = action["item_id"], action["view_key"], action["text"]
        self.assertTrue(engine.save_action(*args, True))
        self.assertTrue(engine.toggle_action(*args, True))
        engine.sync_index()
        self.assertTrue(engine.list_actions()[0]["done"])
        self.assertTrue(engine.list_actions()[0]["saved"])
        self.assertTrue(engine.toggle_action(*args, False))
        self.assertIn("- [ ] Review the example", path.read_text(encoding="utf-8"))
        self.assertEqual(path.read_bytes(), original)

        def delete_during_embedding(texts, **_):
            self.assertTrue(engine.delete_item(args[0]))
            return [[1.0] for _ in texts], "fixture"

        with patch.object(engine, "embed_texts", side_effect=delete_during_embedding):
            self.assertTrue(engine.index_item_embeddings(args[0])["skipped"])
        self.assertTrue(engine.delete_item(args[0]))
        self.assertFalse(engine.item_available(args[0]))
        engine.sync_index()
        engine.index_item(args[0])
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(engine.search_items("Review"), [])
        self.assertEqual(engine.list_actions(), [])
        self.assertEqual(engine.rag_status()["total_chunks"], 0)

    def test_learned_glossary_delete_remains_excluded_after_relearning(self):
        learned = engine.load_learned_glossary()
        learned["people"] = [{"name": "Example Person", "role": "Example Role"}]
        engine.save_learned_glossary(learned)
        row, = engine.load_glossary()["settings"]["people"]
        engine.edit_glossary_entry("people", row["key"], {}, "delete")
        engine.save_learned_glossary(learned)
        self.assertEqual(engine.load_glossary()["learned"]["people"], [])
        engine.edit_glossary_entry("people", row["key"], {}, "restore")
        self.assertIn("Example Person", engine.load_glossary_prompt(context_hint="Example Person"))
