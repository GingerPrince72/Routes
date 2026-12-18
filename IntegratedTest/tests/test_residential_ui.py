"""Exercise verified residential saves and local route addition offline."""
from pathlib import Path
from unittest.mock import patch
import database
import google_maps
from streamlit.testing.v1 import AppTest


def test_home_search_and_both_save_options(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'ui.db')
    monkeypatch.setenv('ROUTES96_TRIAL_MODE', '1')
    monkeypatch.delenv('ROUTES_DRIVER_REVIEW_BUDGET', raising=False)
    database.init_db()
    result = {'name': '1 Example Road', 'address': '1 Example Road, Malta',
              'latitude': 35.9, 'longitude': 14.5, 'place_id': 'home-1'}
    with patch.object(google_maps, 'search_place', return_value=[result]) as search:
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py')).run(timeout=30)
        app.text_input(key='residential_phone').set_value('79900104').run()
        app.checkbox(key='residential_confirm').check().run()
        app.text_input(key='residential_name').set_value('Test Resident').run()
        app.text_input(key='residential_address').set_value('1 Example Road').run()
        search.assert_not_called()
        app.button(key='google_check_residential').click().run()
        assert not app.exception
        home, = database.all_locations()
        assert home['is_home'] and database.active_route_snapshot()[1] == ()
        app.text_input(key='residential_phone').set_value('79900104').run()
        app.button(key=f"residential_add_{home['id']}").click().run()
        assert not app.exception
        assert database.active_route_snapshot()[1] == (home['id'],)
        search.assert_called_once_with('1 Example Road', trial_places=True)
