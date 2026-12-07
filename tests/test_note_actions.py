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

    def test_manual_note_timing_survives_regenerated_metadata_and_controls_order(self):
        with self.assertRaises(engine.NoteEditError):
            engine.update_item_metadata("missing", {"recorded_at": "2025-02-30"})
        for item_id, day in (("draft", "2030-01-02 09:45 KST"), ("other", "2030-01-03T09:30:00+09:00")):
            folder = engine.item_dir(item_id)
            (folder / "raw.txt").write_text("검증용 회의 노트 텍스트입니다.", encoding="utf-8")
            engine.save_meta(item_id, {"title": item_id, "kind": "transcript", "category": "meeting",
                                      "recorded_at": day, "duration": "50분"})
            engine.index_item(item_id)
        updated = engine.update_item_metadata("draft", {"recorded_at": "2030-01-03T11:20", "duration": "1시간 20분 15초"})
        self.assertEqual((updated["recorded_at"], updated["duration"]), ("2030-01-03 11:20 KST", "01:20:15"))
        self.assertEqual([entry["id"] for entry in engine.search_items()], ["draft", "other"])
        edited = engine.update_item_metadata("draft", {"category": "lecture", "title": "날짜 보존 예시"})
        self.assertEqual((edited["recorded_at"], edited["duration"]), (updated["recorded_at"], updated["duration"]))
        engine.save_meta("draft", {"category": "lecture", "title": "Archive metadata", "kind": "transcript",
                                   "recorded_at": "2030-01-02 09:45 KST", "duration": "50분"})
        refreshed = engine.index_item("draft")
        self.assertEqual((refreshed["recorded_at"], refreshed["duration"]), (updated["recorded_at"], updated["duration"]))
        with self.assertRaises(engine.NoteEditError):
            engine.update_item_metadata("draft", {"duration": "1:90"})
        self.assertEqual(engine.load_meta("draft")["duration"], "01:20:15")
        cleared = engine.update_item_metadata("draft", {"recorded_at": "", "duration": ""})
        self.assertEqual((cleared["recorded_at"], cleared["duration"]), ("", ""))
        self.assertTrue(engine.delete_item("draft"))
        with self.assertRaises(engine.NoteEditError):
            engine.update_item_metadata("draft", {"recorded_at": "2030-01-02"})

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
