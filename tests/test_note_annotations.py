import stat
import tempfile
import unittest
from pathlib import Path

from note_annotations import AnnotationError, NoteAnnotations


class NoteAnnotationsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "private" / "annotations.db"
        self.store = NoteAnnotations(self.path)

    def test_private_memo_persists_and_can_be_edited_and_deleted(self):
        [memo] = self.store.write("alice", "note-a", {"action": "create", "kind": "memo", "text": "  확인할 내용  "})
        self.assertEqual(memo["text"], "확인할 내용")
        self.assertIsNone(memo["view_key"])
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(NoteAnnotations(self.path).list("alice", "note-a"), [memo])
        self.assertEqual(self.store.list("bob", "note-a"), [])
        self.assertEqual(self.store.list("alice", "note-b"), [])
        with self.assertRaises(AnnotationError) as caught:
            self.store.write("bob", "note-a", {"action": "delete", "id": memo["id"]})
        self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(AnnotationError):
            self.store.write("alice", "note-a", {"action": "update", "id": memo["id"], "text": " "})
        [changed] = self.store.write("alice", "note-a", {"action": "update", "id": memo["id"], "text": "수정"})
        self.assertEqual(changed["text"], "수정")
        self.assertEqual(self.store.write("alice", "note-a", {"action": "delete", "id": memo["id"]}), [])

    def test_underline_keeps_immutable_anchor_and_can_have_no_comment(self):
        anchor = {"quote": "강조", "prefix": "앞 구절 ", "suffix": " 다음 구절", "multiple": True}
        [underline] = self.store.write("alice", "note-a", {
            "action": "create", "kind": "underline", "view_key": "detailed", "anchor": anchor,
        })
        self.assertEqual(underline["text"], "")
        self.assertEqual(underline["view_key"], "detailed")
        self.assertEqual(underline["anchor"], anchor)
        [changed] = self.store.write("alice", "note-a", {
            "action": "update", "id": underline["id"], "view_key": "summary", "text": "주석",
        })
        self.assertEqual(changed["anchor"], anchor)
        self.assertEqual(changed["view_key"], "detailed")

    def test_recording_batch_is_atomic_and_idempotent(self):
        original = {"id": "a" * 32, "text": "첫 메모", "time_ms": 22000}
        second = {"id": "b" * 32, "text": "후속 메모", "time_ms": 25000}
        with self.assertRaises(AnnotationError):
            self.store.write("alice", "new-note", {"memos": [original, dict(second, time_ms=True)]})
        self.assertEqual(self.store.list("alice", "new-note"), [])
        payload = {"memos": [original, second]}
        records = self.store.write("alice", "new-note", payload)
        self.assertEqual({record["time_ms"] for record in records}, {22000, 25000})
        self.assertEqual(self.store.write("alice", "new-note", payload), records)


class SelectionMenuAnnotationSplitTests(unittest.TestCase):
    def test_selection_menu_splits_highlight_and_comment(self):
        root = Path(__file__).resolve().parent.parent
        index = (root / "index.html").read_text(encoding="utf-8")
        annotations = (root / "assets" / "annotations.js").read_text(encoding="utf-8")

        self.assertIn('data-selection-action="highlight">하이라이트</button>', index)
        self.assertIn('data-selection-action="comment">메모 추가</button>', index)
        self.assertNotIn('data-selection-action="annotate"', index)
        self.assertNotIn('action === "annotate"', index)
        question = index.index('data-selection-action="question"')
        highlight = index.index('data-selection-action="highlight"')
        comment = index.index('data-selection-action="comment"')
        # Edits go through 질문하기 now; the selection menu has no separate edit item.
        self.assertNotIn('data-selection-action="edit"', index)
        self.assertLess(question, highlight)
        self.assertLess(highlight, comment)

        self.assertIn('(action === "highlight" || action === "comment") ? !range || !window.NoteAnnotations', index)
        self.assertIn('action === "highlight") window.NoteAnnotations.createHighlight(target)', index)
        self.assertIn('action === "comment") window.NoteAnnotations.create(target)', index)
        self.assertIn("createHighlight", annotations)
        self.assertIn('kind: "underline", view_key: view.viewKey, anchor, text: ""', annotations)

    def test_selection_menu_has_no_mermaid_generation_and_diagram_picker_covers_skill_forms(self):
        root = Path(__file__).resolve().parent.parent
        index = (root / "index.html").read_text(encoding="utf-8")

        self.assertIn('data-selection-action="diagram">도식 추가</button>', index)
        self.assertIn('data-selection-action="image">포스터 생성</button>', index)
        self.assertNotIn('data-selection-action="mermaid"', index)
        self.assertNotIn('action === "mermaid"', index)
        self.assertNotIn("Mermaid 만들기", index)
        self.assertNotIn('new Option("Mermaid", "mermaid")', index)
        self.assertNotIn('payload.diagram_type === "mermaid"', index)
        self.assertIn('else if (action === "diagram") openDiagramPicker(target.text, target.placement);', index)
        # Diagram forms follow the diagram-design skill's visual-type guide (§3).
        for key in (
            "architecture", "flowchart", "layers", "timeline", "swimlane", "delta", "tree",
            "loop", "quadrant", "process", "sequence", "state", "nested", "orgchart",
            "dependency", "fishbone", "kanban", "pyramid", "comparison", "matrix", "venn", "gantt",
        ):
            self.assertIn(f'{key}: "', index)


if __name__ == "__main__":
    unittest.main()
