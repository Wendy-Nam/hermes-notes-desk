import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import notes_engine as engine


class SavedQuestionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        paths = patch.multiple(engine, STATE_DIR=root, ITEMS_DIR=root / 'items', DB_PATH=root / 'index.db',
                               STUDY_DIR=root / 'study', INBOX_DIR=root / 'inbox')
        paths.start()
        self.addCleanup(paths.stop)
        for name, value in [('load_persona', {}), ('index_item_embeddings', {}), ('embed_texts', None)]:
            p = patch.object(engine, name, return_value=value)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)
        engine.ensure_dirs()
        self.item = 'sample'
        self.folder = engine.item_dir(self.item)
        self.view = self.folder / 'views/detailed.md'
        self.view.write_text('## 제목\n\n수정한 본문\n')
        self.study = engine.STUDY_DIR / 'sample.md'
        self.study.write_text('학습 자료\n')
        engine.save_meta(self.item, {'kind': 'study', 'md_path': str(self.study), 'title': '자료'})
        engine.index_item(self.item)
        self.a = engine.pin_qa(self.item, '같은 질문', 'removeUnique', '인용 1')['qa']
        self.b = engine.pin_qa(self.item, '같은 질문', 'keepUnique', '인용 2')['qa']
        self.index_item_embeddings.reset_mock()

    def entries(self):
        return json.loads((self.folder / 'qa.json').read_text())

    def test_one_then_last_and_repin(self):
        with closing(engine.get_db()) as db, db:
            for source in ('qa', 'source'):
                db.execute("INSERT INTO rag_chunks VALUES (?, ?, ?, '', 0, ?, '', ?, 1, '', '')",
                           (source, self.item, source, 'example', engine._pack_vec([1])))
        self.assertEqual(engine.unpin_qa(self.item, self.a['id'])['qas'], [self.b])
        self.assertEqual(self.entries(), [self.b])
        self.assertEqual(self.view.read_text(), '## 제목\n\n수정한 본문\n')
        self.assertNotIn('removeUnique', self.study.read_text())
        self.assertIn('keepUnique', self.study.read_text())
        with closing(engine.get_db()) as db:
            self.assertEqual(db.execute('SELECT qa_count FROM items').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT qa_text FROM items_fts').fetchone()[0], '같은 질문 keepUnique')
            self.assertEqual([row[0] for row in db.execute('SELECT source_kind FROM rag_chunks')], ['source'])
        self.assertEqual(engine.unpin_qa(self.item, self.b['id'])['qa_count'], 0)
        self.assertEqual(self.entries(), [])
        self.assertEqual(self.study.read_text(), '학습 자료\n')
        self.index_item_embeddings.assert_not_called()
        self.embed_texts.assert_not_called()
        self.assertEqual(engine.pin_qa(self.item, '같은 질문', 'keepUnique')['qa_count'], 1)

    def test_stale_invalid_or_duplicate_target_and_manual_edits(self):
        self.study.write_text(self.study.read_text() + '직접 추가한 내용\n')
        original = self.study.read_bytes()
        for bad in ('', 'bad/path', None, {}, 'fffffffff'):
            with self.assertRaises(ValueError):
                engine.unpin_qa(self.item, bad)
        engine.unpin_qa(self.item, self.a['id'])
        with self.assertRaises(ValueError):
            engine.unpin_qa(self.item, self.a['id'])
        self.assertEqual(self.entries(), [self.b])
        self.assertEqual(self.study.read_bytes(), original)
        (self.folder / 'qa.json').write_text(json.dumps([self.b] * 2))
        with self.assertRaises(ValueError):
            engine.unpin_qa(self.item, self.b['id'])
        self.assertEqual(len(self.entries()), 2)

    def test_rollback_and_concurrent_pin(self):
        original = self.study.read_bytes()
        with patch.object(engine, 'index_item', side_effect=sqlite3.OperationalError()):
            with self.assertRaises(sqlite3.OperationalError):
                engine.unpin_qa(self.item, self.a['id'])
        self.assertEqual(self.entries(), [self.a, self.b])
        self.assertEqual(self.study.read_bytes(), original)
        with ThreadPoolExecutor(max_workers=2) as pool:
            add = pool.submit(engine.pin_qa, self.item, '새 질문', '새 답변')
            remove = pool.submit(engine.unpin_qa, self.item, self.a['id'])
            self.assertTrue(remove.result()['ok'])
            self.assertEqual(self.entries() if add.result()['ok'] else [], [self.b, add.result()['qa']])
