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

    if action == 'create':
        title = _name(body.get('name'))
        ids = _ids(body.get('ids', []), empty=True)
        check_notes(ids)
        key = secrets.token_hex(12)
        db.execute('INSERT INTO projects VALUES (?,?,?,?,0)', (owner, key, title, title.casefold()))
        link(key, ids, True)
        return key
    if action in ('rename', 'delete'):
        key = body.get('project')
        if require(key) != body.get('rev'):
            raise Conflict('다른 기기에서 바뀐 프로젝트예요. 새 목록을 확인한 뒤 다시 시도하세요.')
        if action == 'rename':
            title = _name(body.get('name'))
            db.execute('UPDATE projects SET name=?,folded=?,rev=rev+1 WHERE owner=? AND key=?',
                       (title, title.casefold(), owner, key))
        else:
            db.execute('DELETE FROM links WHERE owner=? AND project=?', (owner, key))
            db.execute('DELETE FROM projects WHERE owner=? AND key=?', (owner, key))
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
        created = _apply(db, owner, body, index) if body is not None else None
        projects = {k: {'id':k, 'name':name, 'rev':rev, 'ids':[]} for k,name,rev in db.execute(
            'SELECT key,name,rev FROM projects WHERE owner=? ORDER BY rowid',(owner,))}
        favorites = []
        for k,note in db.execute('SELECT project,note FROM links WHERE owner=? ORDER BY rowid',(owner,)):
            if not k:
                favorites.append(note)
            elif k in projects:
                projects[k]['ids'].append(note)
        return {'ok': True, 'projects':list(projects.values()), 'favorites':favorites, 'created':created}


def handle(handler, engine, *, write=False):
    try:
        body = handler.read_json_body(limit=256*1024) if write else None
        if write and not isinstance(body, dict):
            raise ValueError
        result = library(engine.STATE_DIR, engine.DB_PATH, handler.who(), body)
    except Conflict as e:
        return handler.send_json(409, {'ok':False,'error':str(e)})
    except sqlite3.IntegrityError:
        return handler.send_json(409, {'ok':False,'error':'이미 같은 이름의 프로젝트가 있어요.'})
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
