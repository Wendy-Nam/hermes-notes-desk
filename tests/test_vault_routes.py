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
