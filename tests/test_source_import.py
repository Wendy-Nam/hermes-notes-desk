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

    def test_source_filter_follows_legacy_references_before_applying_search_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": os.defpath, "HOME": tmp, "NOTES_DESK_DATA_DIR": tmp}
            fixture = '''
import notes_engine as engine

engine.ensure_dirs()
(engine.STUDY_DIR / "legacy.md").write_text(
    "---\\nitem_id: study_legacy\\ntitle: Earlier document\\ncreated: 2026-01-01\\n"
    "source_ref: https://example.test/lesson.pdf?download=1\\n---\\nQuasar rehearsal.\\n",
    encoding="utf-8",
)
(engine.STUDY_DIR / "note.md").write_text(
    "---\\nitem_id: study_note\\ntitle: Recent note\\ncreated: 2026-02-01\\nsource_type: md\\n---\\n"
    "Quasar rehearsal.\\n",
    encoding="utf-8",
)
engine.sync_index()
assert [row["id"] for row in engine.search_items("Quasar", kind="study", limit=1)] == ["study_note"]
matched = engine.search_items("Quasar", kind="study", source_category="pdf", limit=1)
assert [(row["id"], row["source_category"]) for row in matched] == [("study_legacy", "pdf")]
assert "<mark>Quasar</mark>" in matched[0]["raw_snip"]
assert not engine.search_items("missing", kind="study", source_category="pdf")
'''
            subprocess.run([sys.executable, "-c", fixture], cwd=ROOT, env=env, check=True, timeout=10)
