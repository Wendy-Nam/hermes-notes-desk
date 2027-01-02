from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import notes_engine as engine


class MobileScopeTest(TestCase):
    def test_wide_named_query_cannot_expand_selection(self):
        chosen = ['first', 'second']
        with (patch.object(engine, 'rag_search', return_value=[]) as search,
              patch.object(engine, '_named_sessions') as library,
              patch.object(engine, '_session_digests', return_value=[]) as digests):
            result = engine.rag_ask('가람님이 언급한 주제를 모두 정리해 줘', item_ids=chosen)
        library.assert_not_called()
        self.assertEqual(2, search.call_count)
        for call in search.call_args_list:
            self.assertEqual(chosen, call.kwargs['item_ids'])
        self.assertEqual([], digests.call_args.args[1])
        self.assertEqual([], result['citations'])

    def test_library_queries_can_still_resolve_names(self):
        with (patch.object(engine, 'rag_search', return_value=[]),
              patch.object(engine, '_named_sessions', return_value=[{'item_id': 'whole'}]) as library,
              patch.object(engine, '_session_digests', return_value=[]) as digests):
            engine.rag_ask('가람님이 언급한 주제를 모두 정리해 줘')
        library.assert_called_once()
        self.assertEqual('whole', digests.call_args.args[1][0]['item_id'])

    def test_new_rollups_with_same_title_leave_previous_note_intact(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with (patch.object(engine, 'ensure_dirs'), patch.object(engine, 'get_db') as database,
                  patch.object(engine, 'STUDY_DIR', folder), patch.object(engine, 'ITEMS_DIR', folder),
                  patch.object(engine, '_rollup_source_text', return_value=('text', 'summary')),
                  patch.object(engine, 'llm_chat', side_effect=[('first', 'mock'), ('second', 'mock'), ('revised', 'mock')]),
                  patch.object(engine, 'save_meta'), patch.object(engine, 'index_item')):
                ids = ['alpha', 'beta']
                database.return_value.execute.return_value.fetchall.return_value = [
                    dict(id=k, title=k, category='study', recorded_at='2026-01-01') for k in ids
                ]
                a = engine.generate_series_rollup('제목', ids)
                b = engine.generate_series_rollup('제목', ids)
                self.assertNotEqual(a['item_id'], b['item_id'])
                self.assertNotEqual(a['md_path'], b['md_path'])
                updated = engine.generate_series_rollup('제목', ids, rollup_id=b['item_id'])
                self.assertEqual(b['item_id'], updated['item_id'])
                self.assertIn('first', Path(a['md_path']).read_text())
                self.assertIn('revised', Path(updated['md_path']).read_text())
