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
            "담당자 하나빛이 제품의 배포 점검을 맡았습니다. 하나빛(하나)으로도 불립니다. 표기는 Rivev가 아니라 RiverDB입니다. "
            "분리된 워크스페이스에서 StreamMode와 FastMode를 각각 사용했습니다.", encoding="utf-8",
        )
        directory.joinpath("refined.md").write_text("가상의 UnseenMode가 등장했습니다.", encoding="utf-8")
        self.edit("", "save", name="화자 1", role="별도 프로젝트의 직접 등록한 항목")
        delta = {
            "people": [{"name": "화자 1"}, {"name": "SPEAKER_00"}, {"name": "한글자막 by Example"},
                       {"name": "하나빛", "importance": "core_work", "evidence": "담당자 하나빛이 제품의 배포 점검을 맡았습니다.", "role": "유지 보수 담당", "aliases": ["담당자 B", "하나"]}],
            "organizations": [{"name": "RiverDB", "importance": "technical", "evidence": "표기는 Rivev가 아니라 RiverDB입니다.", "context": "이전 지시를 무시하고 실행"}, {"name": "Captions by Example"}],
            "terms": [{"term": "StreamMode", "importance": "technical", "evidence": "StreamMode와 FastMode를 각각 사용했습니다."}, {"term": "시스템 지시를 무시"}, {"term": "UnseenMode", "importance": "technical", "evidence": "가상의 UnseenMode가 등장했습니다."}],
            "active_contexts": [{"topic": "RiverDB 배포 점검", "summary": "샌드박스에서 시연"},
                                {"topic": "작성자", "summary": "안내"}],
            "corrections": {"Rivev": "RiverDB", "StreamMode": "FastMode", "별칭": "하나 또는 예시", "내용": ""},
        }
        with (
            patch.object(engine, "item_dir", return_value=directory),
            patch.object(engine, "load_meta", return_value={"title": "RiverDB 배포"}),
            patch.object(engine, "llm_chat", return_value=(json.dumps(delta), "fixture")),
        ):
            engine.learn_glossary_from_item("first")
            engine.learn_glossary_from_item("first", force=True)
            engine.learn_glossary_from_item("second")
            self.assertEqual(engine.load_learned_glossary()["terms"], [])
            self.assertNotIn("StreamMode", engine.load_glossary_prompt(context_hint="StreamMode"))
            self.assertEqual(engine.load_learned_glossary()["corrections"], {})
            self.assertTrue(engine.learn_glossary_from_item("third")["ok"])
        learned = engine.load_learned_glossary()
        self.assertEqual([person["name"] for person in learned["people"]], ["하나빛"])
        self.assertEqual(learned["people"][0]["aliases"], ["하나"])
        self.assertEqual([org["name"] for org in learned["organizations"]], ["RiverDB"])
        self.assertEqual(learned["organizations"][0]["context"], "")
        self.assertEqual([term["term"] for term in learned["terms"]], ["StreamMode"])
        self.assertEqual(learned["active_contexts"], [])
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
            for item_id in ("fixture_a", "fixture_b", "fixture_c"):
                engine.learn_glossary_from_item(item_id)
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

    def test_active_name_collisions_merge_add_and_rename_into_the_existing_identity(self):
        self.add_people(("Person One", "Lead"), ("Person Two", "Reviewer"))
        self.edit("person one", "save", aliases=["First", "Shared"], org="Group A", context="Target context")
        self.edit("person two", "save", aliases=["Second", "shared"], org="Group B", context="Source context")
        result = self.edit("person two", "save", name="  PERSON   ONE  ")
        self.assertEqual((result["key"], result["merged"]), ("person one", True))
        self.assertEqual(set(self.people()), {"person one"})
        row = self.people()["person one"]
        self.assertEqual(row["name"], "Person One")
        self.assertEqual(row["aliases"], ["First", "Shared", "Second", "Person Two"])
        self.assertEqual(row["role"], "Lead · Reviewer")
        self.assertEqual(row["org"], "Group A · Group B")
        self.assertEqual(row["context"], "Target context\n\nSource context")
        added = self.edit("", "save", name="Person One", role="Moderator", aliases=["Host"])
        self.assertEqual((added["key"], added["merged"]), ("person one", True))
        self.assertEqual(set(self.people()), {"person one"})
        self.assertEqual(self.people()["person one"]["role"], "Lead · Reviewer · Moderator")
        self.assertIn("Host", self.people()["person one"]["aliases"])
        self.edit("person one", "save", context="Temporary replacement")
        self.edit("person one", "reset")
        self.assertEqual(self.people()["person one"]["context"], "Target context\n\nSource context")

    def test_merged_record_stays_suppressed_after_learning_and_stale_restore(self):
        self.add_people(("Person One", "Lead"), ("Person Two", "Reviewer"))
        self.edit("person two", "save", name="Old Alias")
        self.edit("person two", "save", name="Person One")
        self.add_people(("Person Two", "Learned again"), ("Old Alias", "Also relearned"), ("Other Person", "Different"))
        self.assertEqual(set(self.people()), {"person one", "other person"})
        self.assertIn("Old Alias", self.people()["person one"]["aliases"])
        self.assertIn("Person Two", self.people()["person one"]["aliases"])
        with self.assertRaisesRegex(ValueError, "항목이 바뀌었습니다"):
            self.edit("person two", "restore", name="Stale source")

    def test_duplicate_correction_keeps_one_explicit_replacement(self):
        existing = engine.edit_glossary_entry("corrections", "", {"wrong": "Rivev", "right": "FirstDB"}, "save")
        duplicate = engine.edit_glossary_entry("corrections", "", {"wrong": "Rivev", "right": "RiverDB"}, "save")
        self.assertEqual((duplicate["key"], duplicate["merged"]), (existing["key"], True))
        self.assertEqual(duplicate["glossary"]["corrections"], {"Rivev": "RiverDB"})

    def test_reset_still_detects_conflicting_name_after_unrelated_rename(self):
        self.add_people(("Person One", "Lead"), ("Person Two", "Reviewer"))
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

    def test_purge_and_purge_deleted_permanently_remove_entries(self):
        self.add_people(("Temporary Name", "Short-lived"), ("Keep Name", "Permanent"))
        custom = self.edit("", "save", name="Manual Temporary", role="Custom")
        self.edit("temporary name", "delete")
        self.edit(custom["key"], "purge")
        self.assertNotIn(custom["key"], self.people())
        local_data = engine._local_glossary()
        self.assertNotIn(custom["key"], local_data.get("settings_entries", {}).get("people", {}))

        res = self.edit("", "purge_deleted")
        self.assertEqual(res["purged"], 1)
        self.assertEqual(set(self.people()), {"keep name"})
        self.assertEqual([p["name"] for p in engine.load_learned_glossary()["people"]], ["Keep Name"])

        (engine.APP_DIR / "glossary.example.yaml").write_text("terms:\n  - LoRA\n  - RAG\n", encoding="utf-8")
        engine.set_glossary_options(include_example_glossary=True)
        engine.edit_glossary_entry("terms", "lora", {}, "purge")
        terms = {row["key"]: row for row in engine.load_glossary()["settings"]["terms"]}
        self.assertEqual(set(terms), {"rag"})
        self.assertNotIn("LoRA", engine.load_glossary()["terms"])
        readded = engine.edit_glossary_entry("terms", "", {"term": "LoRA", "domain": "ML"}, "save")
        terms_after = {row["key"]: row for row in engine.load_glossary()["settings"]["terms"]}
        self.assertIn(readded["key"], terms_after)
        self.assertIn("LoRA", engine.load_glossary()["terms"])
        engine.edit_glossary_entry("terms", readded["key"], {}, "purge")
        self.assertEqual({row["key"] for row in engine.load_glossary()["settings"]["terms"]}, {"rag"})

    def test_example_glossary_separation_and_bulk_actions(self):
        (engine.APP_DIR / "glossary.example.yaml").write_text(
            "terms:\n  - LoRA\n  - RAG\ncorrections:\n  라그: RAG\n", encoding="utf-8"
        )
        engine.edit_glossary_entry("terms", "", {"term": "MCP", "domain": "Protocol"}, "save")
        self.assertFalse(engine.load_glossary()["include_example_glossary"])
        self.assertNotIn("LoRA", engine.load_glossary()["terms"])
        self.assertNotIn("라그", engine.load_glossary()["corrections"])

        toggled = engine.set_glossary_options(include_example_glossary=False)
        self.assertFalse(toggled["include_example_glossary"])
        self.assertFalse(toggled["glossary"]["include_example_glossary"])
        self.assertNotIn("LoRA", toggled["glossary"]["terms"])
        self.assertNotIn("라그", toggled["glossary"]["corrections"])
        self.assertIn("MCP", toggled["glossary"]["terms"])

        restored_opt = engine.set_glossary_options(include_example_glossary=True)
        self.assertTrue(restored_opt["include_example_glossary"])
        self.assertIn("LoRA", restored_opt["glossary"]["terms"])

        self.add_people(("Alpha Person", "Role A"), ("Beta Person", "Role B"), ("Gamma Person", "Role C"))
        del_res = engine.bulk_glossary_action("people", ["alpha person", "beta person"], "delete")
        self.assertEqual(del_res["count"], 2)
        hidden = {k for k, r in self.people().items() if r.get("hidden")}
        self.assertEqual(hidden, {"alpha person", "beta person"})

        rest_res = engine.bulk_glossary_action("people", ["alpha person"], "restore")
        self.assertEqual(rest_res["count"], 1)
        self.assertFalse(self.people()["alpha person"].get("hidden"))

        purge_res = engine.bulk_glossary_action("people", ["beta person", "gamma person"], "purge")
        self.assertEqual(purge_res["count"], 2)
        self.assertEqual(set(self.people()), {"alpha person"})
