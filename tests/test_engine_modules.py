"""The host release and container must both include the compatibility facade's dependencies."""
import ast
from pathlib import Path
import unittest

import notes_engine


class ModulePackagingTest(unittest.TestCase):
    def test_reexports_and_installers(self):
        root = Path(notes_engine.__file__).parent
        ignored = (root / ".dockerignore").read_text().splitlines()
        container = (root / "Dockerfile").read_text().split()
        host = (root / "install-host-service.sh").read_text().split("RELEASE_FILES=(")[1].split("\n)")[0].split()
        modules = set()
        for stmt in ast.parse((root / "notes_engine.py").read_text()).body:
            if isinstance(stmt, ast.ImportFrom) and stmt.module and stmt.module.startswith("notes_"):
                modules.add(stmt.module)
                for alias in stmt.names:
                    self.assertIs(getattr(notes_engine, alias.asname or alias.name), getattr(__import__(stmt.module), alias.name))
        self.assertTrue({"notes_study", "notes_tasks", "notes_glossary", "notes_editing", "notes_transcript",
                         "notes_tutor", "notes_retrieval"}.issubset(modules))
        for module in modules:
            file = module + ".py"
            self.assertIn(file, container)
            self.assertIn("!" + file, ignored)
            self.assertIn(file, host)
