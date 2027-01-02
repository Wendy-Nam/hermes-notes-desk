"""Per-login project links, independent of the rebuildable note index and vault."""
import hashlib
import json
import re
from functools import lru_cache
import secrets
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path


class Conflict(ValueError):
    pass


def _ids(values, *, empty=False):
    if not isinstance(values, list) or (not empty and not values) or len(values) > 2000:
        raise ValueError
    if any(not isinstance(i, str) or not 0 < len(i) <= 180 or not i.isprintable() for i in values):
        raise ValueError
    return list(dict.fromkeys(values))


def _name(value):
    if not isinstance(value, str):
        raise ValueError
    value = unicodedata.normalize('NFC', ' '.join(value.split()))
    if not 1 <= len(value) <= 80 or not value.isprintable():
        raise ValueError
    return value


def _apply(db, owner, body, index):
    action = body.get('action')
    def require(key):
        if not isinstance(key, str):
            raise ValueError
        row = db.execute('SELECT rev FROM projects WHERE owner=? AND key=?', (owner, key)).fetchone()
        if not row:
            raise Conflict('다른 기기에서 삭제한 프로젝트예요. 목록을 새로 불러오세요.')
        return row[0]

    def check_notes(ids):
        if not ids:
            return
        with closing(sqlite3.connect(index.resolve().as_uri()+'?mode=ro', uri=True)) as source:
            for start in range(0, len(ids), 400):
                block = ids[start:start+400]
                found = source.execute('SELECT count(*) FROM items WHERE id IN ('+','.join('?' for _ in block)+')', block).fetchone()[0]
                if found != len(block):
                    raise Conflict('목록에서 사라진 노트가 있어요. 새로고침 후 다시 선택하세요.')

    def link(key, ids, on):
        sql = ('INSERT OR IGNORE INTO links VALUES (?,?,?)' if on else
               'DELETE FROM links WHERE owner=? AND project=? AND note=?')
        before = db.total_changes
        db.executemany(sql, ((owner, key, note) for note in ids))
        if key and db.total_changes != before:
            db.execute('UPDATE projects SET rev=rev+1 WHERE owner=? AND key=?', (owner, key))

    def parent_of(key):
        return parents.get(key, '')

    def depth(key):
        seen = set()
        while key:
            if key in seen or len(seen) >= 24:
                raise Conflict('자기 자신이나 하위 폴더로 옮길 수 없어요. 최대 24단계까지 만들 수 있어요.')
            seen.add(key)
            key = parent_of(key)
        return len(seen)

    def label(parent, name):
        # Keep the original root namespace. User names cannot contain newlines.
        return ((parent + '\n') if parent else '') + name.casefold()

    def create(title, parent, ids):
        if not isinstance(parent, str):
            raise ValueError
        if parent:
            require(parent)
        key = secrets.token_hex(12)
        parents[key] = parent
        depth(key)
        db.execute('INSERT INTO projects VALUES (?,?,?,?,0)', (owner,key,title,label(parent,title)))
        db.execute('INSERT INTO folder_parents VALUES (?,?,?)',(owner,key,parent))
        link(key,ids,True)
        return key

    parents = dict(db.execute('SELECT project,parent FROM folder_parents WHERE owner=?',(owner,)))
    if action == 'create':
        ids = _ids(body.get('ids', []), empty=True)
        check_notes(ids)
        return create(_name(body.get('name')), body.get('parent',''), ids)
    if action in ('rename', 'delete', 'move-folder'):
        key = body.get('project')
        if require(key) != body.get('rev'):
            raise Conflict('다른 기기에서 바뀐 폴더예요. 새로고침 후 다시 시도하세요.')
        if action == 'delete':
            if key in parents.values():
                raise Conflict('하위 폴더를 먼저 다른 곳으로 옮겨 주세요.')
            db.execute('DELETE FROM links WHERE owner=? AND project=?', (owner,key))
            db.execute('DELETE FROM folder_parents WHERE owner=? AND project=?',(owner,key))
            db.execute('DELETE FROM projects WHERE owner=? AND key=?', (owner,key))
        else:
            if action == 'move-folder':
                parent = body.get('parent')
                if not isinstance(parent,str):
                    raise ValueError
                if parent:
                    require(parent)
                parents[key] = parent
                for child in parents:
                    depth(child)
                db.execute('INSERT OR REPLACE INTO folder_parents VALUES (?,?,?)',(owner,key,parent))
                title = db.execute('SELECT name FROM projects WHERE owner=? AND key=?',(owner,key)).fetchone()[0]
            else:
                title = _name(body.get('name'))
            db.execute('UPDATE projects SET name=?,folded=?,rev=rev+1 WHERE owner=? AND key=?',
                       (title,label(parent_of(key),title),owner,key))
    elif action == 'archive':
        ids = _ids(body.get('ids'))
        if type(body.get('on')) is not bool:
            raise ValueError
        if body['on']:
            check_notes(ids)
        link('@archive', ids, body['on'])
    elif action == 'favorite':
        ids = _ids(body.get('ids'))
        if type(body.get('on')) is not bool:
            raise ValueError
        if body['on']:
            check_notes(ids)
        link('', ids, body['on'])
    elif action == 'move-links':
        ids = _ids(body.get('ids'))
        add = _ids(body.get('add', []), empty=True)
        remove = _ids(body.get('remove', []), empty=True)
        if set(add) & set(remove) or not 0 < len(add)+len(remove) <= 200 or len(ids)*(len(add)+len(remove)) > 25000:
            raise ValueError
        for key in add + remove:
            require(key)
        if add:
            check_notes(ids)
        for key in add + remove:
            link(key, ids, key in add)
    else:
        raise ValueError


def library(state: Path, index: Path, login: str, body=None):
    owner = hashlib.sha256(('login:'+login.casefold() if login else 'local').encode()).hexdigest()
    path = state / 'organizer.sqlite'
    if path.is_symlink():
        raise ValueError
    if not path.exists() and body is None:
        return {'ok': True, 'projects': [], 'favorites': []}
    if body is not None and not isinstance(body, dict):
        raise ValueError
    state.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        path.chmod(0o600)
        db.execute('BEGIN IMMEDIATE' if body is not None else 'BEGIN')
        db.execute('''CREATE TABLE IF NOT EXISTS projects(owner TEXT, key TEXT, name TEXT, folded TEXT,
                      rev INTEGER, PRIMARY KEY(owner,key), UNIQUE(owner,folded))''')
        db.execute('''CREATE TABLE IF NOT EXISTS links(owner TEXT, project TEXT, note TEXT,
                      PRIMARY KEY(owner,project,note))''')
        db.execute('CREATE TABLE IF NOT EXISTS folder_parents(owner TEXT,project TEXT,parent TEXT,PRIMARY KEY(owner,project))')
        created = _apply(db, owner, body, index) if body is not None else None
        projects = {k: {'id':k, 'name':name, 'rev':rev, 'ids':[]} for k,name,rev in db.execute(
            'SELECT key,name,rev FROM projects WHERE owner=? ORDER BY rowid',(owner,))}
        for key,parent in db.execute('SELECT project,parent FROM folder_parents WHERE owner=?',(owner,)):
            if key in projects and parent in projects:
                projects[key]['parent'] = parent
        favorites, archived_ids = [], []
        for k,note in db.execute('SELECT project,note FROM links WHERE owner=? ORDER BY rowid',(owner,)):
            if not k:
                favorites.append(note)
            elif k == '@archive':
                archived_ids.append(note)
            elif k in projects:
                projects[k]['ids'].append(note)
        return {'ok': True, 'projects':list(projects.values()), 'favorites':favorites, 'archived':archived_ids, 'created':created}


def handle(handler, engine, *, write=False):
    try:
        body = handler.read_json_body(limit=256*1024) if write else None
        if write and not isinstance(body, dict):
            raise ValueError
        result = library(engine.STATE_DIR, engine.DB_PATH, handler.who(), body)
    except Conflict as e:
        return handler.send_json(409, {'ok':False,'error':str(e)})
    except sqlite3.IntegrityError:
        return handler.send_json(409, {'ok':False,'error':'같은 위치에 같은 이름의 폴더가 있어요.'})
    except (ValueError, TypeError, RecursionError):
        return handler.send_json(400, {'ok':False,'error':'프로젝트 이름 또는 선택한 노트를 확인하세요.'})
    except (OSError, sqlite3.Error):
        return handler.send_json(503, {'ok':False,'error':'분류 저장소를 열 수 없어요. 잠시 뒤 다시 시도하세요.'})
    return handler.send_json(200, result)


@lru_cache(maxsize=2048)
def _source(path, mtime_ns, size):
    # Cache only the service name, never transcripts, URLs or external IDs.
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        return ''
    name = data.get('source_type')
    if name in ('google_meet', 'notion', 'tiro', 'callabo', 'readray', 'plaud'):
        return name
    return 'plaud' if data.get('plaud_id') else ''


def add_source(item, root):
    key = item.get('id')
    if (item.get('kind') != 'transcript' or not isinstance(key, str)
            or not re.fullmatch(r'[a-zA-Z0-9_-][a-zA-Z0-9._-]*', key)):
        return
    path = root / key / 'meta.json'
    try:
        info = path.stat()
        if path.parent.is_symlink() or path.is_symlink():
            return
        name = _source(path, info.st_mtime_ns, info.st_size)
    except (OSError, ValueError, RecursionError):
        return
    if name:
        item['source_type'] = name


def archived(state, login):
    path = state / 'organizer.sqlite'
    if path.is_symlink():
        raise ValueError('분류 저장소 경로를 확인하세요.')
    if not path.exists():
        return set()
    owner = hashlib.sha256(('login:'+login.casefold() if login else 'local').encode()).hexdigest()
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        return {row[0] for row in db.execute("SELECT note FROM links WHERE owner=? AND project='@archive'", (owner,))}


def question_ids(engine, login, ids=None, *, from_archive=False):
    hidden = archived(engine.STATE_DIR,login)
    if ids is not None:
        selected = _ids(ids)
        if any((key in hidden) != from_archive for key in selected):
            raise Conflict('보관 상태가 바뀌었어요. 목록에서 다시 선택해 주세요.')
        return selected
    if from_archive:
        raise Conflict('질문할 보관 노트를 선택하세요.')
    if not hidden:
        return None
    with closing(sqlite3.connect(engine.DB_PATH.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        visible = [key for key, in db.execute('SELECT id FROM items') if key not in hidden]
    if not visible:  # [] or None means the entire index to the retrieval engine.
        raise Conflict('보관함 밖에 검색할 자료가 없어요.')
    return visible
