import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class SourceImportTest(unittest.TestCase):
    def test_markdown_survives_restart_without_provider_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "library"
            source = Path(tmp) / "lesson.md"
            source.write_text("# 복습\n\n내일 복습할 내용입니다.\n", encoding="utf-8")
            env = {"PATH": os.defpath, "HOME": tmp, "NOTES_DESK_DATA_DIR": str(data)}
            title = '1교시: "복습"'
            def run_cli(*args):
                output = subprocess.check_output(
                    [sys.executable, *args], cwd=ROOT, env=env, text=True, timeout=10,
                )
                return json.loads(output)

            imported = run_cli("doc_ingest.py", "file", str(source), title, "--source-only")
            run_cli("notes_engine.py", "sync-index")
            rows = run_cli("notes_engine.py", "search", "내일")

            self.assertEqual([row["id"] for row in rows], [imported["item_id"]])
            self.assertEqual(rows[0]["title"], title)
            self.assertEqual(rows[0]["views"], [])
            self.assertIn(source.read_text(encoding="utf-8"), Path(imported["md_path"]).read_text(encoding="utf-8"))
