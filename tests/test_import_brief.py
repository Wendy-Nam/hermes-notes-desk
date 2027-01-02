import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import server


class DefaultBrief(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.views = self.directory / 'sample/views'
        self.views.mkdir(parents=True)
        self.record = {'item_id': 'sample', 'ok': True, 'views': ['easy']}
        engine = patch.multiple(server.ne, ITEMS_DIR=self.directory, item_available=Mock(return_value=True),
                                load_meta=Mock(return_value={}), view_revision=Mock(return_value=0))
        engine.start()
        self.addCleanup(engine.stop)
        self.dispatch = server._call_engine
        call = patch.object(server, '_call_engine', return_value={'ok': True, 'view_key': 'brief'})
        self.call = call.start()
        self.addCleanup(call.stop)

    def job(self, label='ingest_file', **extra):
        jid = server.start_job(label, lambda publish: {**self.record, **extra}, preview_owner='demo')
        try:
            for _ in range(200):
                j = server.JOBS[jid]
                if j['status'] != 'running':
                    self.assertEqual(j['status'], 'done')
                    return j['result']
                time.sleep(.005)
            self.fail('job timeout')
        finally:
            server.JOBS.pop(jid, None)

    @patch.dict(os.environ, {'NOTES_DESK_AUTO_BRIEF': '1'})
    def test_import_only_including_raw(self):
        for label in ('ingest_file','ingest_url','ingest_notion','ingest_video','ingest_audio','rollup'):
            self.call.reset_mock()
            self.assertEqual(self.job(label, views=[])['views'], ['brief'])
            self.call.assert_called_once_with(server.ne.generate_view, 'sample', 'brief', visual='none',
                                              expected_revision=0, _sync_primary=False)
        self.call.reset_mock()
        self.assertEqual(self.job()['views'], ['easy', 'brief'])
        self.call.reset_mock()
        for label in ('generate','plaud_sync','meeting_sync','sync_index'):
            self.assertEqual(self.job(label), self.record)
        self.call.assert_not_called()

    @patch.dict(os.environ, {'NOTES_DESK_AUTO_BRIEF': '1'})
    def test_no_duplicate_or_backfill(self):
        for extra in ({'reused':True}, {'status':'unchanged'}, {'views':['brief']}, {'pending_views':['brief']},
                      {'ok':False}, {'item_id':'../bad'}):
            self.job(**extra)
        server.ne.load_meta.return_value = {'source_type':'google_meet'}
        self.job()
        server.ne.load_meta.return_value = {}
        server.ne.view_revision.return_value = 2
        self.job()
        server.ne.view_revision.return_value = 0
        (self.views/'brief.md').write_text('직접 편집한 요약')
        self.job()
        self.assertEqual((self.views/'brief.md').read_text(), '직접 편집한 요약')
        self.call.assert_not_called()

    @patch.dict(os.environ, {'NOTES_DESK_AUTO_BRIEF': '0'})
    def test_switch_off(self):
        self.assertEqual(self.job(), self.record)
        self.call.assert_not_called()

    @patch.dict(os.environ, {'NOTES_DESK_AUTO_BRIEF': '1'})
    def test_failed_summary_preserves_result(self):
        self.call.side_effect = RuntimeError('internal detail')
        result = self.job(warning='다른 안내')
        self.assertTrue(result['ok'])
        self.assertEqual(result['views'], ['easy'])
        self.assertEqual(result['pending_views'], ['brief'])
        self.assertIn('다른 안내', result['warning'])
        self.assertNotIn('internal detail', result['warning'])

    def test_caption_switch_forwarded_only_to_url_worker(self):
        with patch.dict(os.environ, {'NOTES_DESK_YOUTUBE_APIFY':'1'}), patch.object(server, 'CONTAINER_NAME','test'), \
                patch.object(server.subprocess,'run',return_value=Mock(returncode=0,stdout='{}')) as run:
            self.dispatch(server.doc_ingest.ingest_url, 'https://example.invalid')
            self.assertIn('NOTES_DESK_YOUTUBE_APIFY=1',run.call_args.args[0])
            self.dispatch(server.ne.generate_view,'test','brief')
            self.assertNotIn('NOTES_DESK_YOUTUBE_APIFY=1',run.call_args.args[0])
