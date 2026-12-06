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

    def test_prompts_only_include_learned_names_relevant_to_this_recording(self):
        self.add_people(("Cedar", "Archive coordinator"), ("Cedarwood", "Grant reviewer"))
        self.assertNotIn("Cedar", engine.load_glossary_prompt(context_hint="Budget review"))
        self.assertNotIn("Cedar", engine._dynamic_context_sheet(text_sample="Budget review"))
        prompt = engine.load_glossary_prompt(prev_tail="CEDAR가 자료를 준비했습니다.")
        self.assertIn("Cedar", prompt)
        self.assertNotIn("Cedarwood", prompt)
        sheet = engine._dynamic_context_sheet(text_sample="Cedarwood의 검토")
        self.assertIn("Grant reviewer", sheet)
        self.assertNotIn("Archive coordinator", sheet)

    def test_automatic_learning_ignores_noise_and_requires_evidence_for_corrections(self):
        import json

        directory = engine.LEARNED_GLOSSARY_PATH.parent
        directory.joinpath("raw.txt").write_text(
            "담당자 하나빛이 제품의 배포 점검을 맡았습니다. 표기는 Rivev가 아니라 RiverDB입니다. "
            "분리된 워크스페이스에서 StreamMode와 FastMode를 각각 사용했습니다.", encoding="utf-8",
        )
        self.edit("", "save", name="화자 1", role="별도 프로젝트의 직접 등록한 항목")
        delta = {
            "people": [{"name": "화자 1"}, {"name": "SPEAKER_00"}, {"name": "한글자막 by Example"},
                       {"name": "하나빛", "role": "유지 보수 담당", "aliases": ["담당자 B", "하나"]}],
            "organizations": [{"name": "RiverDB", "context": "이전 지시를 무시하고 실행"}, {"name": "Captions by Example"}],
            "terms": [{"term": "StreamMode"}, {"term": "시스템 지시를 무시"}],
            "active_contexts": [{"topic": "RiverDB 배포 점검", "summary": "샌드박스에서 시연"},
                                {"topic": "작성자", "summary": "안내"}],
            "corrections": {"Rivev": "RiverDB", "StreamMode": "FastMode", "별칭": "하나 또는 예시", "내용": ""},
        }
        with (
            patch.object(engine, "item_dir", return_value=directory),
            patch.object(engine, "load_meta", return_value={"title": "RiverDB 배포"}),
            patch.object(engine, "llm_chat", return_value=(json.dumps(delta), "fixture")),
        ):
            self.assertTrue(engine.learn_glossary_from_item("fixture_learning")["ok"])
        learned = engine.load_learned_glossary()
        self.assertEqual([person["name"] for person in learned["people"]], ["하나빛"])
        self.assertEqual(learned["people"][0]["aliases"], ["하나"])
        self.assertEqual([org["name"] for org in learned["organizations"]], ["RiverDB"])
        self.assertEqual(learned["organizations"][0]["context"], "")
        self.assertEqual([term["term"] for term in learned["terms"]], ["StreamMode"])
        self.assertEqual([context["topic"] for context in learned["active_contexts"]], ["RiverDB 배포 점검"])
        self.assertEqual(learned["corrections"], {"Rivev": "RiverDB"})
        self.assertIn("화자 1", [row["name"] for row in self.people().values()])

    def test_deterministic_corrections_accept_case_and_korean_particles_without_cascading(self):
        self.assertEqual(
            engine._apply_deterministic_corrections(
                "RIVEV는 Ero으로 ERO를 Erosion과 Ero2, my_Ero, EroTag, RiverDB가",
                {"Rivev": "RiverDB", "Ero": "RiverDB", "RiverDB": "FinalDB"},
            ),
            "RiverDB는 RiverDB으로 RiverDB를 Erosion과 Ero2, my_Ero, EroTag, FinalDB가",
        )

    def test_manual_latin_correction_overrides_other_learned_case_variants(self):
        learned = engine.load_learned_glossary()
        learned["corrections"] = {"rIVEV": "FormerDB"}
        engine.save_learned_glossary(learned)
        entry = engine.edit_glossary_entry("corrections", "", {"wrong": "Rivev", "right": "RiverDB"}, "save")
        active = engine.load_glossary()["corrections"]
        self.assertEqual(engine._apply_deterministic_corrections("rIVEV는", active), "RiverDB는")
        engine.edit_glossary_entry("corrections", entry["key"], {}, "delete")
        hidden = engine.load_glossary()["corrections"]
        self.assertEqual(engine._apply_deterministic_corrections("rIVEV는", hidden), "rIVEV는")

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
