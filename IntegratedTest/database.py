import os, sqlite3
from contextlib import contextmanager
from pathlib import Path
from contextvars import ContextVar
from malta_postcode import format_address_postcodes
DB_PATH=Path(os.getenv('ROUTES_DB_PATH','routes.db'))
# Route 1 retains the original keys so existing routes and saved results migrate
# without rewriting anything. Route selection is scoped to the current script.
_DRAFT = ContextVar('route_draft', default=1)
_DRAFT_KEYS = frozenset({'active_route_ids', 'active_route_revision', 'active_route_name',
                         'active_optimised_order', 'route_draft_options'})


def use_route_draft(slot):
    if slot not in (1, 2):
        raise ValueError('Unknown route draft.')
    return _DRAFT.set(slot)


def route_setting_key(key, slot=None):
    slot = _DRAFT.get() if slot is None else slot
    return f'draft2:{key}' if slot == 2 and key in _DRAFT_KEYS else key


def draft_exists(slot):
    if slot == 1:
        return True
    with connect() as db:
        return db.execute('SELECT 1 FROM settings WHERE key=?',
                          (route_setting_key('active_route_revision', slot),)).fetchone() is not None


def create_second_draft(*, copy_from=None, options=None):
    """Create the second slot once; never overwrite another browser's draft."""
    import json
    from uuid import uuid4
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM settings WHERE key=?',
                      (route_setting_key('active_route_revision', 2),)).fetchone():
            raise ActiveRouteChanged('Route 2 already exists. Open it instead.')
        ids = check_active_route(db, copy_from)[1] if copy_from is not None else ()
        values = {'active_route_ids': json.dumps(ids), 'active_route_revision': uuid4().hex,
                  'active_route_name': 'New delivery route'}
        if ids and options:
            values['route_draft_options'] = json.dumps(options)
        db.executemany('INSERT INTO settings (key,value) VALUES (?,?)',
                       [(route_setting_key(key, 2), value) for key,value in values.items()])


@contextmanager
def connect():
    conn=sqlite3.connect(DB_PATH,timeout=15); conn.row_factory=sqlite3.Row
    try: yield conn; conn.commit()
    except Exception: conn.rollback(); raise
    finally: conn.close()
def init_db():
    with connect() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS locations (id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,latitude REAL,longitude REAL,open_time TEXT,close_time TEXT,is_depot INTEGER DEFAULT 0)''')
        cols={r['name'] for r in db.execute('PRAGMA table_info(locations)')}
        additions={'service_minutes':'INTEGER NOT NULL DEFAULT 5','address':"TEXT DEFAULT ''",'notes':"TEXT DEFAULT ''",'weekly_hours':"TEXT NOT NULL DEFAULT '{}'",'place_id':"TEXT NOT NULL DEFAULT ''",'is_home':'INTEGER NOT NULL DEFAULT 0','is_imported_pin':'INTEGER NOT NULL DEFAULT 0','phone':"TEXT NOT NULL DEFAULT ''"}
        for name,definition in additions.items():
            if name not in cols: db.execute(f'ALTER TABLE locations ADD COLUMN {name} {definition}')
        db.execute('UPDATE locations SET service_minutes=5 WHERE service_minutes IS NULL')
        db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY,value TEXT NOT NULL)')
def all_locations():
    with connect() as db: return [dict(r) for r in db.execute('SELECT * FROM locations WHERE COALESCE(is_depot,0)=0 ORDER BY name COLLATE NOCASE,id')]
def upsert_location(data,loc_id=None):
    fields=('name','address','latitude','longitude','open_time','close_time','service_minutes','notes','weekly_hours','place_id','is_home','phone')
    if loc_id is not None and 'is_home' not in data:
        fields=tuple(field for field in fields if field != 'is_home')
    if loc_id is not None and 'phone' not in data:
        fields=tuple(field for field in fields if field != 'phone')
    vals=[int(bool(data.get(k))) if k == 'is_home' else
          str(data.get(k) or '').strip() if k == 'phone' else
          format_address_postcodes(data.get(k)) if k == 'address' else data.get(k) for k in fields]
    with connect() as db:
        if loc_id is None:
            cursor=db.execute(f"INSERT INTO locations ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",vals)
            return cursor.lastrowid
        else:
            db.execute('UPDATE locations SET '+','.join(f'{f}=?' for f in fields)+' WHERE id=?',vals+[loc_id])
            return loc_id
def delete_location(loc_id):
    with connect() as db: db.execute('DELETE FROM locations WHERE id=?',(loc_id,))
def get_setting(key):
    with connect() as db:
        row=db.execute('SELECT value FROM settings WHERE key=?',(route_setting_key(key),)).fetchone(); return row['value'] if row else None
def save_setting(key,value):
    with connect() as db: db.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(route_setting_key(key),value))

class ActiveRouteChanged(ValueError):
    """The driver must review a newer route before replacing its contents."""


def _route_ids(value):
    if not isinstance(value, (tuple, list)):
        raise ValueError('The current route could not be read. Nothing was changed.')
    try:
        ids = tuple(dict.fromkeys(int(item) for item in value))
    except (TypeError, ValueError) as exc:
        raise ValueError('The current route could not be read. Nothing was changed.') from exc
    if any(item <= 0 for item in ids):
        raise ValueError('The route contains an invalid stop. Nothing was changed.')
    return ids


def active_route_snapshot(db=None, *, slot=None):
    """Read the list and its version in one SQLite statement."""
    import json
    if db is None:
        with connect() as db:
            return active_route_snapshot(db, slot=slot)
    ids_key = route_setting_key('active_route_ids', slot)
    revision_key = route_setting_key('active_route_revision', slot)
    settings = dict(db.execute("SELECT key,value FROM settings WHERE key IN (?,?)",
                               (ids_key, revision_key)))
    try:
        ids = _route_ids(json.loads(settings.get(ids_key, '[]')))
    except json.JSONDecodeError as exc:
        raise ValueError('The current route could not be read. Nothing was changed.') from exc
    return settings.get(revision_key, ''), ids


def check_active_route(db, expected):
    current = active_route_snapshot(db)
    if expected is not None and current != expected:
        raise ActiveRouteChanged('The route changed in another tab. Review the current stops and try again.')
    return current


def write_active_route(db, ids, *, name=None, slot=None):
    """Call only inside a write transaction."""
    import json
    from uuid import uuid4
    ids = _route_ids(ids)
    values = [('active_route_ids', json.dumps(list(ids))), ('active_route_revision', uuid4().hex)]
    if name is not None:
        values.append(('active_route_name', name))
        db.execute('DELETE FROM settings WHERE key=?', (route_setting_key('route_draft_options', slot),))
    db.executemany("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) "
                   "DO UPDATE SET value=excluded.value",
                   [(route_setting_key(key, slot), value) for key, value in values])


def append_active_route(ids, *, db=None):
    """Merge additions into the current route under SQLite's write lock."""
    ids = _route_ids(ids)
    if db is None:
        with connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return append_active_route(ids, db=db)
    _, current = active_route_snapshot(db)
    new = tuple(i for i in ids if i not in current)
    for i in new:
        if db.execute('SELECT 1 FROM locations WHERE id=? AND COALESCE(is_depot,0)=0',
                      (i,)).fetchone() is None:
            raise ValueError('An outlet is no longer available. Review your selection and try again.')
    if new:
        write_active_route(db, current + new)
    return list(new)


def replace_active_route(ids, *, expected, name=None):
    if expected is None:
        raise ActiveRouteChanged('Review the current route before replacing it.')
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        check_active_route(db, expected)
        write_active_route(db, ids, name=name)
