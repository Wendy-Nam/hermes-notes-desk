import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import notes_engine as engine


class GlossaryIdentityTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        config = folder / "config"
        config.mkdir()
        for context in (
            patch.dict(os.environ, {"NOTES_DESK_CONFIG_DIR": str(config)}),
            patch.multiple(engine, STATE_DIR=folder / "state", APP_DIR=folder,
                           LEARNED_GLOSSARY_PATH=config / "glossary.learned.yaml"),
        ):
            context.start()
            self.addCleanup(context.stop)

    def add_people(self, *rows):
        learned = engine.load_learned_glossary()
        learned["people"] = [{"name": name, "role": role} for name, role in rows]
        engine.save_learned_glossary(learned)

    def people(self):
        return {row["key"]: row for row in engine.load_glossary()["settings"]["people"]}

    def edit(self, key, action, **values):
        return engine.edit_glossary_entry("people", key, values, action)

    def test_deleted_names_can_be_reused_without_merging_the_two_people(self):
        self.add_people(("Fixture Name", "Old role"), ("Other Fixture", "Intended role"))
        self.edit("fixture name", "delete")
        self.edit("other fixture", "save", name="Fixture Name")

        people = self.people()
        self.assertTrue(people["fixture name"]["hidden"])
        self.assertEqual(people["fixture name"]["role"], "Old role")
        self.assertEqual(people["other fixture"]["name"], "Fixture Name")
        self.assertEqual(people["other fixture"]["role"], "Intended role")
        self.assertFalse(people["other fixture"]["hidden"])
        self.assertEqual([row["key"] for row in engine.load_glossary()["learned"]["people"]], ["other fixture"])
        with self.assertRaisesRegex(ValueError, "다른 이름으로 복원"):
            self.edit("fixture name", "restore")
        self.edit("fixture name", "restore", name="Restored Fixture")
        self.assertEqual(self.people()["fixture name"]["role"], "Old role")
        self.assertEqual(self.people()["other fixture"]["name"], "Fixture Name")

    def test_relearned_name_cannot_replace_explicit_entry_or_resurrect_old_one(self):
        self.add_people(("First Record", "Historical role"), ("Second Record", "Different role"))
        self.edit("first record", "delete")
        self.edit("second record", "save", name="First Record")
        learned = {"people": [{"name": "First Record", "role": "Newly learned from unrelated material"},
                              {"name": "Unrelated", "role": "Separate role"}]}
        with patch.object(engine, "_extract_entities_for_item", return_value=("2026-12-06", learned)):
            engine.learn_glossary_from_item("fixture_learning")
        people = self.people()
        self.assertTrue(people["first record"]["hidden"])
        self.assertEqual(people["first record"]["role"], "Historical role")
        self.assertEqual(people["second record"]["role"], "Different role")
        self.assertFalse(people["unrelated"].get("hidden"))
        self.assertNotIn("unrelated material", engine._dynamic_context_sheet())

    def test_new_manual_entry_gets_its_own_identity_and_hides_later_learning(self):
        self.add_people(("Reused Label", "Learned old details"))
        self.edit("reused label", "delete")
        created = self.edit("", "save", name="Reused Label", role="Manual details")["key"]
        self.assertNotEqual(created, "reused label")
        self.assertTrue(self.people()["reused label"]["hidden"])
        self.assertEqual(self.people()[created]["role"], "Manual details")

        new = self.edit("", "save", name="Later Learned", role="Manual lead")["key"]
        self.add_people(("Reused Label", "Old details"), ("Later Learned", "Unrelated evidence"))
        self.assertEqual(self.people()[new]["role"], "Manual lead")
        self.assertNotIn("later learned", self.people())
        self.edit(new, "delete")
        self.assertTrue(self.people()[new]["hidden"])
        self.assertNotIn("later learned", self.people())

    def test_active_name_collision_is_rejected_for_add_rename_and_reset(self):
        self.add_people(("Person One", "Lead"), ("Person Two", "Reviewer"))
        with self.assertRaisesRegex(ValueError, "같은 이름"):
            self.edit("person two", "save", name="  PERSON   ONE  ")
        with self.assertRaisesRegex(ValueError, "같은 이름"):
            self.edit("", "save", name="Person One")
        self.edit("person one", "save", name="Person Three")
        self.edit("person two", "save", name="Person One")
        with self.assertRaisesRegex(ValueError, "초기화"):
            self.edit("person one", "reset")
        self.assertEqual(self.people()["person one"]["name"], "Person Three")
        self.assertEqual(self.people()["person two"]["name"], "Person One")

    def test_legacy_hidden_overlay_keeps_original_snapshot_when_name_is_reused(self):
        self.add_people(("Archived Name", "Latest learned role"), ("Current Name", "Current role"))
        engine._write_local_glossary({"settings_entries": {"people": {"archived name": {
            "fallback": {"name": "Archived Name", "role": "Role at deletion"}, "hidden": True,
        }}}})
        self.edit("current name", "save", name="Archived Name")
        self.assertEqual(self.people()["archived name"]["role"], "Role at deletion")
        self.assertEqual(self.people()["current name"]["role"], "Current role")

    def test_yaml_scalar_names_survive_serialization_edit_and_reload(self):
        original = "people:\n  - {name: 500, role: Numeric label}\n  - {name: 2026-12-06, role: Date label}\n"
        engine.LEARNED_GLOSSARY_PATH.write_text(original, encoding="utf-8")
        local = engine.private_config_dir() / "glossary.local.yaml"
        local.write_text(
            'settings_entries:\n  people:\n    "2026-12-06":\n'
            '      fallback: {name: 2026-12-06, role: Date snapshot}\n      hidden: true\n',
            encoding="utf-8",
        )
        json.dumps(engine.load_glossary())
        self.assertEqual(self.people()["2026-12-06"]["name"], "2026-12-06")
        self.edit("500", "save", name="2026-12-06")
        self.assertEqual(self.people()["500"]["role"], "Numeric label")
        self.assertEqual(self.people()["2026-12-06"]["role"], "Date snapshot")
        self.assertEqual(engine.LEARNED_GLOSSARY_PATH.read_text(encoding="utf-8"), original)
        json.dumps(engine.load_glossary())
