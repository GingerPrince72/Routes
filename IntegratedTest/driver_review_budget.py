"""Persistent per-run caps for the isolated driver review only."""
import os
import sqlite3
from contextlib import closing

LIMITS = {'places': 2, 'matrix': 1}
MAX_REVIEW_ELEMENTS = 25

class ReviewBudgetExhausted(RuntimeError):
    pass

def _path():
    return os.environ.get('ROUTES_DRIVER_REVIEW_BUDGET')

def enabled():
    return bool(_path())

def _counts(db):
    db.execute("CREATE TABLE IF NOT EXISTS usage (kind TEXT PRIMARY KEY, attempts INTEGER NOT NULL)")
    return dict(db.execute("SELECT kind, attempts FROM usage"))

def remaining():
    if not enabled():
        return None
    with closing(sqlite3.connect(_path(), timeout=10)) as db, db:
        counts = _counts(db)
    return {k: limit - counts.get(k, 0) for k, limit in LIMITS.items()}

def reserve(kind, *, elements=0, traffic=False):
    if not enabled():
        return
    if kind not in LIMITS or traffic or elements > MAX_REVIEW_ELEMENTS:
        raise ReviewBudgetExhausted('Driver review permits only a standard matrix of up to 25 elements.')
    with closing(sqlite3.connect(_path(), timeout=10)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        counts = _counts(db)
        if counts.get(kind, 0) >= LIMITS[kind]:
            label = 'verification' if kind == 'places' else 'optimisation'
            raise ReviewBudgetExhausted(f'This run has used its Google {label} allowance.')
        db.execute("INSERT INTO usage VALUES (?,1) ON CONFLICT(kind) "
                   "DO UPDATE SET attempts=attempts+1", (kind,))
