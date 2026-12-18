"""Save named route definitions in the existing Routes database."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
import database


def _connect():
    db = sqlite3.connect(database.DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    return db


def _ensure_table(db):
    db.execute('''CREATE TABLE IF NOT EXISTS saved_routes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL COLLATE NOCASE UNIQUE,
        stop_ids TEXT NOT NULL,
        return_to_txp INTEGER NOT NULL CHECK(return_to_txp IN (0, 1)),
        end_stop_id INTEGER,
        created_utc TEXT NOT NULL
    )''')
    columns = {row[1] for row in db.execute('PRAGMA table_info(saved_routes)')}
    if 'start_stop_id' not in columns:
        db.execute('ALTER TABLE saved_routes ADD COLUMN start_stop_id INTEGER')


def _validate_ids(values):
    if not isinstance(values, list) or not values:
        raise ValueError('Add at least one stop before saving a route.')
    if any(type(value) is not int or value <= 0 for value in values):
        raise ValueError('The route contains an invalid stop.')
    if len(set(values)) != len(values):
        raise ValueError('The route contains a duplicate stop.')
    return values


def _check_locations(db, ids):
    placeholders = ','.join('?' for _ in ids)
    found = {row[0] for row in db.execute(
        f'SELECT id FROM locations WHERE COALESCE(is_depot,0)=0 AND id IN ({placeholders})', ids
    )}
    if found != set(ids):
        raise ValueError('A stop from this route is no longer in your saved locations. '
                         'Your current route has not been changed.')


def route_order(ids, saved_result):
    """Use the most recent result for these inputs, otherwise the current order."""
    ids = _validate_ids(list(ids))
    if saved_result is None:
        return ids, False
    try:
        route = saved_result['payload']['route']
        wanted = set(ids)
        order = list(dict.fromkeys(point['id'] for point in route if point.get('id') in wanted))
    except (KeyError, TypeError):
        raise ValueError('The calculated route could not be saved. Calculate it again.')
    if len(order) != len(ids) or set(order) != wanted:
        raise ValueError('The calculated route no longer matches the selected stops.')
    return order, True


def list_routes():
    with closing(_connect()) as db, db:
        _ensure_table(db)
        return [dict(row) for row in db.execute(
            'SELECT id,name,stop_ids,return_to_txp,end_stop_id,start_stop_id FROM saved_routes ORDER BY name COLLATE NOCASE,id'
        )]


def save_route(name, ids, return_to_txp, end_stop_id, start_stop_id=None, *,
               expected_active=None, clear_active=False):
    name = str(name or '').strip()
    if not name or len(name) > 100:
        raise ValueError('Enter a route name of up to 100 characters.')
    ids = _validate_ids(list(ids))
    if not return_to_txp and end_stop_id not in ids:
        raise ValueError('Choose a temporary end stop before saving this route.')
    if start_stop_id is not None and start_stop_id not in ids:
        raise ValueError('Choose a start stop on the current route before saving.')
    with closing(_connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        _ensure_table(db)
        database.check_active_route(db, expected_active)
        _check_locations(db, ids)
        try:
            db.execute('INSERT INTO saved_routes(name,stop_ids,return_to_txp,end_stop_id,created_utc,start_stop_id) '
                       'VALUES (?,?,?,?,?,?)',
                       (name, json.dumps(ids), int(bool(return_to_txp)),
                        None if return_to_txp else end_stop_id,
                        datetime.now(timezone.utc).isoformat(timespec='seconds'), start_stop_id))
        except sqlite3.IntegrityError as exc:
            raise ValueError('A route with that name already exists. Choose a different name.') from exc
        if clear_active:
            if expected_active is None:
                raise ValueError('Review the current route before clearing it.')
            database.write_active_route(db, [], name='New delivery route')


def activate_route(route_id, *, expected_active=None, expected_saved=None):
    """Validate all stops and atomically replace the current route."""
    with closing(_connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        _ensure_table(db)
        row = db.execute('SELECT * FROM saved_routes WHERE id=?', (route_id,)).fetchone()
        if row is None:
            raise ValueError('This saved route is no longer available.')
        database.check_active_route(db, expected_active)
        if expected_saved is not None and any(row[key] != value for key, value in expected_saved.items()):
            raise ValueError('This saved route changed. Cancel and select it again.')
        try:
            ids = _validate_ids(json.loads(row['stop_ids']))
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError('This saved route could not be read.') from exc
        if not row['return_to_txp'] and row['end_stop_id'] not in ids:
            raise ValueError('The saved end stop is unavailable.')
        if row['start_stop_id'] is not None and row['start_stop_id'] not in ids:
            raise ValueError('The saved start stop is unavailable.')
        _check_locations(db, ids)
        database.write_active_route(db, ids, name=row['name'])
        return {'name': row['name'], 'ids': ids,
                'return_to_txp': bool(row['return_to_txp']),
                'end_stop_id': row['end_stop_id'], 'start_stop_id': row['start_stop_id']}


def active_optimised_order(snapshot):
    """Read metadata for this exact revision, never for a manually changed list."""
    try:
        meta = json.loads(database.get_setting('active_optimised_order') or '{}')
        source = _validate_ids(meta['source_ids'])
        if meta['revision'] == snapshot[0] and set(source) == set(snapshot[1]):
            return meta
    except (KeyError, TypeError, ValueError):
        pass
    return None


def apply_calculated_order(snapshot, saved_result, *, start_id=None, end_id=None, gps=False):
    """Persist the delivery order, retaining chosen endpoints as planner settings.

    The planner roster includes custom endpoints so they remain selectable. They
    are displayed separately and are not interleaved with numbered deliveries.
    """
    source_ids = _validate_ids(list(snapshot[1]))
    endpoints = {i for i in (start_id, end_id) if i is not None}
    if not endpoints.issubset(source_ids):
        raise ValueError('The calculated endpoints no longer match the selected stops.')
    result = saved_result['payload']['route']
    if (len(result) < 2 or result[0].get('id') != (start_id if start_id is not None else 'TXP')
            or result[-1].get('id') != (end_id if end_id is not None else 'TXP')):
        raise ValueError('The calculated start or finish no longer matches the route.')
    deliveries = [p.get('id') for p in result[1:-1]]
    wanted = set(source_ids) - endpoints
    if len(deliveries) != len(wanted) or set(deliveries) != wanted:
        raise ValueError('The calculation did not return every delivery exactly once.')
    order = ([start_id] if start_id is not None and start_id != end_id else [])
    order += deliveries + ([end_id] if end_id is not None else [])
    with closing(_connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        database.check_active_route(db, snapshot)
        _check_locations(db, source_ids)
        metadata_key = database.route_setting_key('active_optimised_order')
        existing = db.execute("SELECT value FROM settings WHERE key=?", (metadata_key,)).fetchone()
        previous_ids = source_ids
        prior = {}
        if existing:
            try:
                meta = json.loads(existing[0])
                if meta['revision'] == snapshot[0] and set(meta['source_ids']) == set(source_ids):
                    previous_ids = meta['source_ids']
                    prior = meta
            except (KeyError, TypeError, ValueError):
                pass
        if (order != source_ids or not prior or prior.get('manual') or
                (prior.get('start_id'), prior.get('end_id'), prior.get('gps', False))
                != (start_id, end_id, gps)):
            database.write_active_route(db, order)
        revision, _ = database.active_route_snapshot(db)
        meta = {'revision': revision, 'source_ids': previous_ids,
                'start_id': start_id, 'end_id': end_id, 'gps': gps}
        db.execute("INSERT INTO settings (key,value) VALUES (?,?) "
                   "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (metadata_key, json.dumps(meta)))
    return order

def apply_manual_order(snapshot, order, metadata):
    """Keep the plan endpoints when a driver adjusts the delivery order."""
    order = _validate_ids(list(order))
    if set(order) != set(snapshot[1]):
        raise ValueError('Reordering must keep every stop already on the route.')
    with closing(_connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        database.check_active_route(db, snapshot)
        database.write_active_route(db, order)
        revision, _ = database.active_route_snapshot(db)
        meta = {**metadata, 'revision': revision, 'manual': True}
        db.execute("UPDATE settings SET value=? WHERE key=?",
                   (json.dumps(meta), database.route_setting_key('active_optimised_order')))
