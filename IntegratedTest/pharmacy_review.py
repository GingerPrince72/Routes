"""Review pharmacy lookup results and save user-confirmed missing details."""
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlparse

DAYS = ('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday')


def missing_details(location):
    if location.get('is_home'):
        return False
    try:
        hours = json.loads(location.get('weekly_hours') or '{}')
        if not isinstance(hours, dict):
            return True
    except (ValueError, TypeError):
        return True
    return not (location.get('phone') or '').strip() or any(not hours.get(day) for day in DAYS)


def load_results(path):
    try:
        with Path(path).open(encoding='utf-8') as file:
            report = json.load(file)
        if report.get('version') != 1 or not isinstance(report.get('results'), list):
            return {}
        return {int(item['id']): item for item in report['results'] if isinstance(item, dict) and 'id' in item}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def saved_maps_links(db_path, location_id):
    """Find the original imported Google Maps links for a saved location."""
    with closing(sqlite3.connect(db_path, timeout=15)) as db:
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='txp_import_sources'").fetchone()
        if not table:
            return []
        rows = db.execute('SELECT source_url FROM txp_import_sources WHERE location_id=? ORDER BY rowid',
                          (location_id,)).fetchall()
    links = []
    for (value,) in rows:
        url = str(value or '').strip()
        parsed = urlparse(url)
        host = (parsed.hostname or '').casefold()
        allowed = (host in ('google.com', 'google.com.mt') or
                   host.endswith('.google.com') or host.endswith('.google.com.mt'))
        if parsed.scheme == 'https' and allowed and parsed.path.startswith('/maps/') and url not in links:
            links.append(url)
    return links


def validate_match(match):
    url = urlparse(str(match.get('url') or ''))
    if url.scheme != 'https' or url.hostname != 'www.pharmacy.mt':
        raise ValueError('Pharmacy website link is invalid.')
    phone = str(match.get('phone') or '').strip()
    if len(phone) > 50 or not re.fullmatch(r'[+()0-9 .-]*', phone):
        raise ValueError('Pharmacy phone number is invalid.')
    hours = match.get('hours') or {}
    if not isinstance(hours, dict):
        raise ValueError('Pharmacy hours are invalid.')
    for day, periods in hours.items():
        if day not in DAYS:
            raise ValueError('Pharmacy day is invalid.')
        if periods == 'CLOSED':
            continue
        if not isinstance(periods, list) or not periods:
            raise ValueError('Pharmacy hours are invalid.')
        last = -1
        for period in periods:
            if not isinstance(period, list) or len(period) != 2:
                raise ValueError('Pharmacy hours are invalid.')
            values = []
            for value in period:
                if not isinstance(value, str) or not re.fullmatch(r'\d{2}:\d{2}', value):
                    raise ValueError('Pharmacy time is invalid.')
                h,m = map(int, value.split(':'))
                if h > 23 or m > 59:
                    raise ValueError('Pharmacy time is invalid.')
                values.append(h*60+m)
            if values[0] < last or values[0] >= values[1]:
                raise ValueError('Pharmacy hours overlap or cross midnight.')
            last = values[1]
    return phone, hours


def apply_candidate(db_path, record):
    """Save only missing fields after the user confirms the listing."""
    match = record.get('match')
    if not isinstance(match, dict):
        raise ValueError('No pharmacy.mt details are available for this entry.')
    phone, proposed = validate_match(match)
    with closing(sqlite3.connect(db_path, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM locations WHERE id=?', (record['id'],)).fetchone()
        if row is None or row['is_home'] or any(row[k] != record[k] for k in ('name','address','latitude','longitude')):
            raise ValueError('This saved location has changed. Check the match again before saving.')
        try:
            old = json.loads(row['weekly_hours'] or '{}')
            if not isinstance(old, dict):
                raise ValueError()
        except (ValueError, TypeError):
            raise ValueError('Saved opening hours need attention before importing.')
        hours = dict(old)
        for day, periods in proposed.items():
            if not hours.get(day):
                hours[day] = periods
        new_phone = row['phone'] if (row['phone'] or '').strip() else phone
        db.execute('UPDATE locations SET weekly_hours=?, phone=? WHERE id=?',
                   (json.dumps(hours, ensure_ascii=False), new_phone, record['id']))
        db.commit()
