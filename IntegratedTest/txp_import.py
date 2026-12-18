"""Read a Takeout TXP list and import it transactionally, without network access."""
import base64
import csv
import hashlib
import json
import math
import re
import sqlite3
import struct
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

NUMBER = r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)'


def parse_location(url):
    parsed = urlparse(url)
    host = (parsed.hostname or '').casefold()
    if parsed.scheme != 'https' or not (
        host in ('google.com', 'google.com.mt') or
        host.endswith('.google.com') or host.endswith('.google.com.mt')
    ):
        raise ValueError('Unexpected Maps URL.')
    decoded = unquote(url)
    pairs = re.findall(r'!3d(' + NUMBER + r')!4d(' + NUMBER + r')', decoded)
    for key in ('q', 'query', 'll'):
        for value in parse_qs(parsed.query).get(key, []):
            match = re.fullmatch(r'\s*(' + NUMBER + r')\s*,\s*(' + NUMBER + r')\s*', value)
            if match:
                pairs.append(match.groups())
    match = re.search(r'/maps/search/(' + NUMBER + r'),(' + NUMBER + r')(?:/|\?|$)', decoded)
    if match:
        pairs.append(match.groups())
    coordinates = set()
    for raw_lat, raw_lon in pairs:
        lat, lon = float(raw_lat), float(raw_lon)
        if math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
            coordinates.add((lat, lon))
    if len(coordinates) > 1:
        raise ValueError('Multiple different pin coordinates.')
    coordinates = next(iter(coordinates), None)
    feature = re.search(r'!1s(0x[0-9a-fA-F]{1,16}):(0x[0-9a-fA-F]{1,16})(?:!|$)', decoded)
    place_id = ''
    if feature:
        data = (b'\x0a\x12\x09' + struct.pack('<Q', int(feature[1], 16))
                + b'\x11' + struct.pack('<Q', int(feature[2], 16)))
        place_id = base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')
    if not place_id and not coordinates:
        raise ValueError('No identifiable place or explicit pin coordinates.')
    return place_id, coordinates


def read_entries(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as source:
        reader = csv.DictReader(source)
        if not {'Title', 'URL', 'Note'}.issubset(reader.fieldnames or ()):
            raise ValueError('Unexpected TXP list format.')
        entries = []
        for number, row in enumerate(reader, 2):
            title = (row.get('Title') or '').strip()
            url = (row.get('URL') or '').strip()
            note = (row.get('Note') or '').strip()
            if not any((title, url, note)):
                continue
            if not title or not url:
                raise ValueError(f'Incomplete TXP entry on row {number}.')
            place_id, coordinates = parse_location(url)
            identity = hashlib.sha256(
                json.dumps([title, url, note], ensure_ascii=False).encode('utf-8')
            ).hexdigest()
            entries.append(dict(title=title, url=url, note=note, place_id=place_id,
                                coordinates=coordinates, identity=identity))
    return entries


def import_entries(connection, entries):
    """Preserve existing rows, notes and current route; all changes are atomic."""
    counts = {'added': 0, 'matched': 0, 'already_imported': 0}
    connection.row_factory = sqlite3.Row
    connection.execute('BEGIN IMMEDIATE')
    try:
        columns = {row['name'] for row in connection.execute('PRAGMA table_info(locations)')}
        if 'is_imported_pin' not in columns:
            connection.execute('ALTER TABLE locations ADD COLUMN is_imported_pin INTEGER NOT NULL DEFAULT 0')
        connection.execute('''CREATE TABLE IF NOT EXISTS txp_import_sources (
            source_hash TEXT PRIMARY KEY, location_id INTEGER NOT NULL,
            source_title TEXT NOT NULL, source_url TEXT NOT NULL, source_note TEXT NOT NULL)''')
        for index, entry in enumerate(entries, 1):
            if connection.execute('SELECT 1 FROM txp_import_sources WHERE source_hash=?',
                                  (entry['identity'],)).fetchone():
                counts['already_imported'] += 1
                continue
            match = None
            # A shared building can contain several homes. Notes can distinguish
            # them, so only reuse an unambiguous non-home without a source note.
            if entry['place_id'] and not entry['note']:
                candidates = connection.execute(
                    'SELECT id FROM locations WHERE COALESCE(is_depot,0)=0 '
                    'AND COALESCE(is_home,0)=0 AND place_id=?', (entry['place_id'],)
                ).fetchall()
                if len(candidates) == 1:
                    match = candidates[0]['id']
            if match is None:
                lat, lon = entry['coordinates'] or (None, None)
                name = entry['title']
                if not entry['place_id'] and name.casefold() in ('dropped pin', 'pin'):
                    detail = entry['note'].splitlines()[0].strip()[:60] if entry['note'] else str(index)
                    name = f'{name} — {detail}'
                cursor = connection.execute(
                    'INSERT INTO locations (name,address,latitude,longitude,service_minutes,'
                    'notes,weekly_hours,place_id,is_home,is_imported_pin) VALUES (?,?,?,?,?,?,?,?,?,?)',
                    (name, '', lat, lon, 5, entry['note'], '{}', entry['place_id'], 0,
                     1 if not entry['place_id'] else 2))
                match = cursor.lastrowid
                counts['added'] += 1
            else:
                counts['matched'] += 1
            connection.execute('INSERT INTO txp_import_sources VALUES (?,?,?,?,?)',
                               (entry['identity'], match, entry['title'], entry['url'], entry['note']))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return counts
