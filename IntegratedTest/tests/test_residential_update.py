"""Offline checks for private addresses and saving without changing a route."""

import ast
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import database
import google_maps
from malta_postcode import format_address_postcodes


class SearchTests(unittest.TestCase):
    def test_short_name_uses_one_unfiltered_request(self):
        with patch.object(google_maps, '_post', return_value={'places': []}) as post:
            google_maps.search_place('Felice')
        self.assertEqual(post.call_count, 1)
        payload = post.call_args.args[1]
        self.assertEqual(payload['textQuery'], 'Felice')
        self.assertNotIn('includedType', payload)
        self.assertNotIn('strictTypeFiltering', payload)
        self.assertEqual(payload['pageSize'], 10)

    def test_depot_search_is_not_biased_to_pharmacies(self):
        with patch.object(google_maps, '_post', return_value={'places': []}) as post:
            google_maps.search_place('TXP depot')
        self.assertNotIn('includedType', post.call_args.args[1])

    def test_private_address_is_sent_without_business_filter_or_extra_terms(self):
        with patch.object(google_maps, '_post', return_value={'places': []}) as post:
            google_maps.search_place('1 Example Street')
        self.assertEqual(post.call_count, 1)
        payload = post.call_args.args[1]
        self.assertEqual(payload['textQuery'], '1 Example Street')
        self.assertNotIn('includedType', payload)

    def test_overnight_and_24_hour_results_are_never_marked_closed(self):
        overnight = {'regularOpeningHours': {'periods': [{
            'open': {'day': 1, 'hour': 22},
            'close': {'day': 2, 'hour': 2},
        }]}}
        hours = google_maps._parse_periods(overnight)
        self.assertEqual(hours['Monday'], [])
        self.assertEqual(hours['Tuesday'], [])
        always_open = {'regularOpeningHours': {'periods': [{'open': {'day': 0, 'hour': 0}}]}}
        self.assertIsNone(google_maps._parse_periods(always_open))


class SessionState(dict):
    def __setattr__(self, name, value):
        self[name] = value


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_path = database.DB_PATH
        database.DB_PATH = Path(self.temp.name) / 'test.db'
        with closing(sqlite3.connect(database.DB_PATH)) as conn, conn:
            conn.execute('CREATE TABLE locations (id INTEGER PRIMARY KEY, name TEXT NOT NULL, '
                         'latitude REAL, longitude REAL, open_time TEXT, close_time TEXT, '
                         'is_depot INTEGER DEFAULT 0)')
            conn.execute("INSERT INTO locations(id, name) VALUES (1, 'Existing outlet')")
        database.init_db()
        self.st = Mock()
        self.st.session_state = SessionState()
        self.st.rerun = Mock()
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'app.py').read_text(encoding='utf-8'))
        func = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == 'save_google_result_to_route')
        validate = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'valid_google_result')
        module = ast.fix_missing_locations(ast.Module(body=[validate, func], type_ignores=[]))
        scope = {'DB_PATH': database.DB_PATH, 'closing': closing, 'sqlite3': sqlite3,
                 'json': json, 'math': math, 'st': self.st,
                 'format_address_postcodes': format_address_postcodes,
                 'append_active_route': database.append_active_route}
        exec(compile(module, '<isolated-save-test>', 'exec'), scope)
        save = scope['save_google_result_to_route']
        def verified_save(place, *args, **kwargs):
            self.st.session_state['verified'] = (place['address'], [place])
            return save(place, *args, verification_key='verified', query=place['address'], **kwargs)
        self.save = verified_save

    def tearDown(self):
        database.DB_PATH = self.old_path
        self.temp.cleanup()

    def place(self, name):
        return {'name': name, 'address': '1 Example Street', 'place_id': 'building-id',
                'latitude': 35.9, 'longitude': 14.5, 'is_home': True, 'weekly_hours': {}}

    def test_migration_and_save_only_preserve_route_and_other_flats(self):
        database.save_setting('active_route_ids', '[1]')
        self.save(self.place('Flat A'), add_to_current_route=False)
        self.save(self.place('Flat B'), add_to_current_route=False)
        self.save(self.place('Flat A'), add_to_current_route=False)
        self.assertEqual(database.get_setting('active_route_ids'), '[1]')
        locations = database.all_locations()
        self.assertEqual(len(locations), 3)
        self.assertEqual(sum(bool(loc['is_home']) for loc in locations), 2)
        self.assertIn('Existing outlet', [loc['name'] for loc in locations])

    def test_save_and_add_remains_atomic(self):
        database.save_setting('active_route_ids', '[1]')
        self.save(self.place('Flat A'))
        ids = json.loads(database.get_setting('active_route_ids'))
        self.assertEqual(len(ids), 2)
        self.assertEqual(len(database.all_locations()), 2)
        self.save(self.place('Flat A'))
        self.assertEqual(json.loads(database.get_setting('active_route_ids')), ids)

    def test_legacy_update_does_not_erase_home_flag(self):
        home_id = database.upsert_location({'name': 'Home', 'is_home': True,
                                            'service_minutes': 5, 'weekly_hours': '{}', 'place_id': ''})
        database.upsert_location({'name': 'Updated', 'service_minutes': 5,
                                  'weekly_hours': '{}', 'place_id': ''}, home_id)
        home = next(loc for loc in database.all_locations() if loc['id'] == home_id)
        self.assertTrue(home['is_home'])


if __name__ == '__main__':
    unittest.main()
