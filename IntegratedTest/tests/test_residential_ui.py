"""Exercise the private-home flow with fake Google responses and a temporary DB."""

import json
from pathlib import Path
from unittest.mock import patch

import database
import google_maps
from streamlit.testing.v1 import AppTest


def test_home_search_and_both_save_options(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'ui.db')
    database.init_db()
    database.save_setting('active_route_ids', '[]')
    app_file = Path(__file__).resolve().parents[1] / 'app.py'
    places = [
        {'name': '1 Example Road', 'address': '1 Example Road',
         'latitude': 35.9, 'longitude': 14.5, 'place_id': 'home-1',
         'weekly_hours': {}, 'is_home': True, 'approximate': False},
        {'name': '2 Example Road', 'address': '2 Example Road',
         'latitude': 35.91, 'longitude': 14.51, 'place_id': 'home-2',
         'weekly_hours': {}, 'is_home': True, 'approximate': False},
    ]
    with patch.object(google_maps, 'search_place', side_effect=[[places[0]], [places[1]]]) as search:
        app = AppTest.from_file(str(app_file)).run(timeout=30)
        assert not app.exception
        app.text_input(key='outlet_query').set_value('1 Example Road').run()
        assert not app.exception
        assert app.button(key='search_google')
        assert not any('Search Google instead' in exp.label for exp in app.expander)
        search.assert_not_called()

        app.button(key='search_google').click().run()
        assert not app.exception
        assert search.call_count == 1
        assert search.call_args.args == ('1 Example Road',)
        app.checkbox(key='save_as_home').check().run()
        app.text_input(key='home_delivery_name').set_value('Flat A').run()
        app.button(key='save_google_only').click().run()
        assert not app.exception
        assert json.loads(database.get_setting('active_route_ids')) == []
        assert [(loc['name'], loc['is_home']) for loc in database.all_locations()] == [('Flat A', 1)]

        app.text_input(key='outlet_query').set_value('2 Example Road').run()
        app.button(key='search_google').click().run()
        assert not app.exception
        if not app.checkbox(key='save_as_home').value:
            app.checkbox(key='save_as_home').check().run()
        app.text_input(key='home_delivery_name').set_value('Flat B').run()
        app.button(key='save_google_to_route').click().run()
        assert not app.exception
        assert len(json.loads(database.get_setting('active_route_ids'))) == 1
        assert len(database.all_locations()) == 2
        assert search.call_count == 2
