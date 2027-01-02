import concurrent.futures
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from notes_projects import Conflict, library


class ProjectTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.index = self.path / 'index.db'
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute('CREATE TABLE items(id TEXT PRIMARY KEY, series TEXT)')
            db.executemany('INSERT INTO items VALUES (?,"sample")', [(str(i),) for i in range(32)])
        self.original = self.index.read_bytes()

    def call(self, user='a', **body):
        return library(self.path, self.index, user, body or None)

    def test_folder_tree_moves_delete_and_cycles(self):
        p = self.call(action='create',name='수업')['created']
        q = self.call(action='create',name='수업',parent=p)['created']
        c = self.call(action='create',name='요약',parent=q,ids=['2'])['created']
        with self.assertRaises(Conflict):
            self.call(action='move-folder',project=p,rev=0,parent=c)
        with self.assertRaises(Conflict):
            self.call('other',action='create',name='복사',parent=c)
        with self.assertRaises(Conflict):
            self.call(action='delete',project=q,rev=0)
        with self.assertRaises(sqlite3.IntegrityError):
            self.call(action='move-folder',project=q,rev=0,parent='')
        self.call(action='move-folder',project=c,parent=p,rev=1)
        with self.assertRaises(Conflict):
            self.call(action='rename',project=c,name='수정',rev=1)
        self.call(action='rename',project=c,name='수정',rev=2)
        self.call(action='delete',project=q,rev=0)
        self.assertEqual(self.call()['projects'][-1]['parent'],p)
        self.assertEqual(self.call()['projects'][-1]['ids'],['2'])
        self.assertEqual(self.index.read_bytes(),self.original)

    def test_archives_preserve_links_and_limit_questions(self):
        from notes_projects import question_ids, archived
        from types import SimpleNamespace
        e=SimpleNamespace(STATE_DIR=self.path, DB_PATH=self.index)
        self.call(action='create',name='참조',ids=['0'])
        self.call(action='favorite',ids=['0'],on=True)
        self.call(action='archive',on=True,ids=['0'])
        self.assertEqual(archived(self.path,'A'),{'0'})
        self.assertEqual(archived(self.path,'B'),set())
        self.assertNotIn('0',question_ids(e,'a'))
        with self.assertRaises(Conflict): question_ids(e,'a',['0'])
        with self.assertRaises(Conflict): question_ids(e,'a',['0','1'],from_archive=True)
        with self.assertRaises(Conflict): question_ids(e,'a',None,from_archive=True)
        with self.assertRaises(ValueError): question_ids(e,'a',[])
        self.assertEqual(question_ids(e,'a',['0'],from_archive=True),['0'])
        all_ids=[str(i)for i in range(32)]
        self.call(action='archive',on=True,ids=all_ids)
        with self.assertRaises(Conflict): question_ids(e,'a')
        restored=self.call(action='archive',on=False,ids=all_ids)
        self.assertEqual(restored['favorites'],['0'])
        self.assertEqual(restored['projects'][0]['ids'],['0'])
        self.assertEqual(self.index.read_bytes(),self.original)

    def test_separate_login_and_idempotent_favorite(self):
        self.assertEqual(self.call()['favorites'], [])
        self.assertFalse((self.path / 'organizer.sqlite').exists())
        p = self.call(action='create', name='Alpha', ids=['0','0'])['created']
        for _ in range(2):
            self.call(action='favorite', ids=['0'], on=True)
            self.call(action='move-links', ids=['0'], add=[p])
        self.assertEqual(self.call()['favorites'], ['0'])
        self.assertEqual(self.call()['projects'][0]['ids'], ['0'])
        self.assertEqual(self.call('b')['favorites'], [])
        self.assertEqual(self.call('b')['projects'], [])
        with self.assertRaises(Conflict):
            self.call('b', action='move-links', ids=['0'], add=[p])
        self.assertEqual(self.call('A', action='favorite', ids=['0'], on=False)['favorites'], [])

    def test_no_copy_or_cascade_to_notes(self):
        p,q = [self.call(action='create', name=name)['created'] for name in ['Alpha','Beta']]
        result = self.call(action='move-links', ids=['2','1'], add=[p,q])
        self.assertEqual([r['ids'] for r in result['projects']], [['2','1']]*2)
        self.call(action='move-links', ids=['2'], remove=[q])
        self.call(action='delete', project=p, rev=1)
        self.assertEqual(self.call()['projects'][0]['ids'], ['1'])
        self.assertEqual(self.index.read_bytes(), self.original)

    def test_concurrent_clients_and_stale_delete(self):
        p = self.call(action='create', name='Alpha')['created']
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda i: self.call(action='move-links', add=[p], ids=[str(i)]), range(24)))
        with self.assertRaises(Conflict):
            self.call(action='delete', project=p, rev=0)
        r = self.call(action='rename', name='Alpha2', rev=24, project=p)['projects'][0]
        self.assertEqual(len(r['ids']),24)
        self.assertEqual(r['name'],'Alpha2')
        with self.assertRaises(Conflict):
            self.call(action='rename', name='Alpha3', rev=24, project=p)

    def test_no_partial_writes_and_validation(self):
        p = self.call(action='create', name='New')['created']
        with self.assertRaises(sqlite3.IntegrityError):
            self.call(action='create', name=' new ')
        with self.assertRaises(Conflict):
            self.call(action='move-links', add=[p], ids=['0','404'])
        with self.assertRaises(Conflict):
            self.call(action='move-links', add=[p,'gone'], ids=['0'])
        for invalid in [dict(action='create', name='  '),dict(action='favorite',ids=['2'],on='false'),
                        dict(action='move-links', ids=['0'],add=[p],remove=[p])]:
            with self.assertRaises(ValueError):
                self.call(**invalid)
        self.assertEqual(self.call()['projects'][0]['ids'],[])
