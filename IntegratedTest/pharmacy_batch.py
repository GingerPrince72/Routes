"""Prepare and apply conservative pharmacy.mt matches for saved pharmacies."""
import argparse
from collections import Counter
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from urllib.parse import urljoin, urlparse

import pharmacy_hours as source

DAYS = source.DAYS[:-1]


def listing(name):
    search = source.SearchPage()
    search.feed(source.get_page(urljoin(source.BASE, 'search/'), {'q': name}))
    wanted = source.normalise(name)
    urls = []
    for href, label in search.results:
        url = urljoin(source.BASE, href)
        if wanted and wanted in source.normalise(label) and urlparse(url).hostname == 'www.pharmacy.mt':
            if url not in urls:
                urls.append(url)
    if len(urls) != 1:
        return None
    time.sleep(0.5)
    page = source.ListingPage()
    page.feed(source.get_page(urls[0])); page.close()
    businesses = [x for x in page.metadata if isinstance(x, dict) and x.get('@type') == 'LocalBusiness']
    if len(businesses) != 1 or source.normalise(businesses[0].get('name', '')) != wanted:
        return None
    info = businesses[0]
    hours = {}
    for row in page.rows:
        for day in DAYS:
            if row.startswith(day + ' '):
                raw = row[len(day):].strip()
                periods = 'CLOSED' if raw.casefold() == 'closed' else source.parse_periods(raw)
                if periods:
                    hours[day] = periods
    phone = str(info.get('telephone') or '').strip()
    if len(phone) > 50 or not re.fullmatch(r'[+()0-9 .-]*', phone):
        phone = ''
    return {'name': info.get('name', ''), 'address': info.get('address') or {},
            'geo': info.get('geo') or {}, 'phone': phone, 'hours': hours, 'url': urls[0]}


def confirmed_location(row, result):
    """Require exact name and either close coordinates or matching street and locality."""
    if source.normalise(row['name']) != source.normalise(result['name']):
        return False
    try:
        lat, lon = float(row['latitude']), float(row['longitude'])
        geo = result['geo']
        plat, plon = float(geo['latitude']), float(geo['longitude'])
        distance = math.hypot((plat-lat)*111000, (plon-lon)*111000*math.cos(math.radians(lat)))
        return math.isfinite(distance) and distance <= 150
    except (KeyError, TypeError, ValueError):
        pass
    address = source.normalise(row['address'] or '')
    listing_address = result['address']
    if not isinstance(listing_address, dict):
        return False
    street = source.normalise(listing_address.get('streetAddress', ''))
    locality = source.normalise(listing_address.get('addressLocality', ''))
    return bool(street and locality and street in address and locality in address)


def prepare(db_path, report_path):
    with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(row) for row in db.execute('SELECT * FROM locations WHERE COALESCE(is_depot,0)=0 AND COALESCE(is_home,0)=0 ORDER BY id')]
    pharmacies = [row for row in rows if 'pharmacy' in source.normalise(row['name']).split()]
    counts = Counter(source.normalise(row['name']) for row in pharmacies)
    results = []
    for index, row in enumerate(pharmacies, 1):
        record = {'id': row['id'], 'name': row['name'], 'address': row.get('address'),
                  'latitude': row.get('latitude'), 'longitude': row.get('longitude'),
                  'is_home': row.get('is_home'), 'weekly_hours': row.get('weekly_hours'),
                  'phone': row.get('phone'), 'status': 'not_found'}
        try:
            if counts[source.normalise(row['name'])] > 1:
                record['status'] = 'duplicate_saved_name'
            else:
                match = listing(row['name'])
                if match:
                    record['match'] = match
                    record['status'] = 'confirmed' if confirmed_location(row, match) else 'needs_location_review'
        except Exception as error:
            record['status'] = 'lookup_error'
            record['error_type'] = type(error).__name__
        results.append(record)
        print(f'Checked {index}/{len(pharmacies)}', flush=True)
        time.sleep(0.5)
    os.umask(0o077)
    with report_path.open('x', encoding='utf-8') as f:
        json.dump({'version': 1, 'results': results}, f, ensure_ascii=False, indent=2)
    print('Match results:', dict(Counter(row['status'] for row in results)))
    print('Private report:', report_path)


def apply(db_path, report_path, backup_dir):
    report = json.loads(report_path.read_text(encoding='utf-8'))
    if report.get('version') != 1:
        raise ValueError('Unknown report version')
    os.umask(0o077); backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix='before-pharmacy-import-', dir=backup_dir)) / 'routes.db'
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        with closing(sqlite3.connect(backup)) as dst:
            db.backup(dst)
        with closing(sqlite3.connect(backup)) as check:
            if check.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise RuntimeError('Database backup failed')
        db.execute('BEGIN IMMEDIATE')
        changed = 0; skipped = 0
        for record in report['results']:
            if record.get('status') != 'confirmed':
                continue
            current = db.execute('SELECT * FROM locations WHERE id=?', (record['id'],)).fetchone()
            keys = ('name', 'address', 'latitude', 'longitude', 'is_home', 'weekly_hours', 'phone')
            if current is None or any(current[k] != record[k] for k in keys):
                skipped += 1; continue
            try:
                old_hours = json.loads(current['weekly_hours'] or '{}')
                if not isinstance(old_hours, dict):
                    raise ValueError('Invalid hours')
            except (ValueError, TypeError):
                skipped += 1; continue
            match = record['match']
            hours = dict(old_hours)
            for day, periods in match['hours'].items():
                if day in DAYS and not hours.get(day):
                    hours[day] = periods
            phone = current['phone'] or match['phone']
            if hours != old_hours or phone != current['phone']:
                db.execute('UPDATE locations SET weekly_hours=?,phone=? WHERE id=?',
                           (json.dumps(hours, ensure_ascii=False), phone, record['id']))
                changed += 1
        db.commit()
    print('Backup:', backup)
    print('Locations updated:', changed, '; changed records skipped:', skipped)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['prepare', 'apply'])
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--backups', type=Path)
    args = parser.parse_args()
    if args.action == 'prepare':
        prepare(args.db, args.report)
    elif args.backups:
        apply(args.db, args.report, args.backups)
    else:
        parser.error('--backups is required when applying')
