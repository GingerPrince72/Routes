import database
import json
from contextlib import closing
from datetime import datetime, timezone
from saved_routes import _connect, _ensure_table, _validate_ids, _check_locations

def lookup_saved_route(name):
    with closing(_connect()) as db, db:
        _ensure_table(db)
        row = db.execute('SELECT * FROM saved_routes WHERE name=? COLLATE NOCASE', (name,)).fetchone()
        return dict(row) if row else None

def replace_saved_route(expected, ids, return_to_txp, end_stop_id, start_stop_id, *, clear_active=False, expected_active=None):
    ids = _validate_ids(list(ids))
    if (not return_to_txp and end_stop_id not in ids) or (start_stop_id is not None and start_stop_id not in ids):
        raise ValueError('The selected start or finish is no longer on this route.')
    with closing(_connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        found = db.execute('SELECT * FROM saved_routes WHERE id=?', (expected['id'],)).fetchone()
        if found is None or dict(found) != expected:
            raise ValueError('That saved route changed. Tap Save route to review it again.')
        if expected_active is not None or clear_active:
            _, current = database.check_active_route(db, expected_active)
            if clear_active and tuple(ids) != current:
                raise ValueError('The current stops changed. Cancel and review the route again.')
        _check_locations(db, ids)
        db.execute('UPDATE saved_routes SET stop_ids=?, return_to_txp=?, end_stop_id=?, start_stop_id=?, created_utc=? WHERE id=?',
                   (json.dumps(ids), int(return_to_txp), None if return_to_txp else end_stop_id,
                    start_stop_id, datetime.now(timezone.utc).isoformat(timespec='microseconds'), expected['id']))
        if clear_active:
            database.write_active_route(db, [], name='New delivery route')
