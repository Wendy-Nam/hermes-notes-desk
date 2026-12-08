import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import notes_engine as engine
import vault_routes


class VaultRoutesTest(unittest.TestCase):
    def test_route_table_wins_and_unsafe_values_fall_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            self.assertEqual(vault_routes.route(vault, *vault_routes.PLAUD_INBOX), vault / "02_work/plaud-inbox")
            (vault / "99_System").mkdir()
            routes = {"notes_desk.plaud_inbox": "90_Sources/Recordings/PLAUD",
                      "notes_desk.plaud_audio": "../outside", "notes_desk.study_library": "/etc"}
            (vault / vault_routes.ROUTES_FILE).write_text(json.dumps({"routes": routes}), encoding="utf-8")
            self.assertEqual(vault_routes.route(vault, *vault_routes.PLAUD_INBOX), vault / "90_Sources/Recordings/PLAUD")
            self.assertEqual(vault_routes.route(vault, *vault_routes.PLAUD_AUDIO), vault / "04_assets/plaud-audio")
            self.assertEqual(vault_routes.route(vault, *vault_routes.STUDY_LIBRARY), vault / "02_work/study-library")


class AudioPathTest(unittest.TestCase):
    def test_audio_link_into_the_vault_is_allowed_but_not_outside(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault, audio, outside = root / "vault", root / "vault/04_assets/plaud-audio", root / "outside"
            (vault / "90_Sources").mkdir(parents=True)
            audio.mkdir(parents=True)
            outside.mkdir()
            (vault / "90_Sources/a.mp3").write_bytes(b"a")
            (outside / "b.mp3").write_bytes(b"b")
            (audio / "a.mp3").symlink_to(vault / "90_Sources/a.mp3")
            (audio / "b.mp3").symlink_to(outside / "b.mp3")
            with patch.multiple(engine, WORK_VAULT=vault, AUDIO_DIR=audio, DEFAULT_AUDIO_DIR=audio, INBOX_DIR=vault / "inbox"):
                self.assertTrue(engine.is_allowed_audio_path(audio / "a.mp3"))
                self.assertFalse(engine.is_allowed_audio_path(audio / "b.mp3"))


class RelocatePathsTest(unittest.TestCase):
    def test_rewrites_only_paths_whose_file_exists_at_the_new_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.multiple(engine, STATE_DIR=root, ITEMS_DIR=root / "items", DB_PATH=root / "index.db",
                                INBOX_DIR=root / "inbox", STUDY_DIR=root / "study", AUDIO_DIR=root / "audio"):
                engine.ensure_dirs()
                old, new = root / "old", root / "new"
                new.mkdir()
                (new / "a.md").write_text("a", encoding="utf-8")
                for item_id, name in (("plaud_aaa111", "a.md"), ("plaud_bbb222", "gone.md")):
                    engine.save_meta(item_id, {"kind": "transcript", "title": item_id, "md_path": str(old / name),
                                               "audio_path": "/elsewhere/x.mp3"})
                    engine.index_item(item_id)
                stamp = engine.load_meta("plaud_aaa111")["updated_at"]

                dry = engine.relocate_paths([str(old)], str(new))
                self.assertEqual((dry["items"], dry["missing"]), (1, 1))
                self.assertEqual(engine.load_meta("plaud_aaa111")["md_path"], str(old / "a.md"))

                engine.relocate_paths([str(old)], str(new), apply=True)
                moved = engine.load_meta("plaud_aaa111")
                self.assertEqual(moved["md_path"], str(new / "a.md"))
                self.assertEqual(moved["audio_path"], "/elsewhere/x.mp3")
                self.assertEqual(moved["updated_at"], stamp)
                self.assertEqual(engine.load_meta("plaud_bbb222")["md_path"], str(old / "gone.md"))


if __name__ == "__main__":
    unittest.main()


class ApifyTokenNameTest(unittest.TestCase):
    def test_apify_token_env_name_is_accepted(self):
        import connection_settings as cs
        with tempfile.TemporaryDirectory() as tmp:
            config = cs.effective_settings(Path(tmp), cs.installation_settings({"APIFY_TOKEN": "fixture-apify"}, {}))
            self.assertEqual(config["APIFY_API_TOKEN"], "fixture-apify")
            config = cs.effective_settings(Path(tmp), cs.installation_settings(
                {"APIFY_TOKEN": "fixture-apify", "APIFY_API_TOKEN": "explicit"}, {}))
            self.assertEqual(config["APIFY_API_TOKEN"], "explicit")
