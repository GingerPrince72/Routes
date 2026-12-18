from pathlib import Path
from unittest.mock import patch

import database
import google_maps
import pharmacy_hours
from streamlit.testing.v1 import AppTest


def test_new_outlet_hours_before_save(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'outlets.sqlite3')
    monkeypatch.setenv('ROUTES96_TRIAL_MODE', '1')
    monkeypatch.delenv('ROUTES_DRIVER_REVIEW_BUDGET', raising=False)
    database.init_db()
    full = {d: [['09:00', '17:00']] for d in pharmacy_hours.DAYS}
    full['Sunday'] = 'CLOSED'
    def candidate(name, hours):
        return {'name': name, 'address': 'Example Road, Malta',
                'place_id': name, 'latitude': 35.9, 'longitude': 14.5,
                'weekly_hours': hours}
    results = {
        'Example Shop': candidate('Example Shop', {}),
        'Example Pharmacy': candidate('Example Pharmacy', {'Sunday': 'CLOSED'}),
        'Complete Shop': candidate('Complete Shop', full),
    }
    suggested = {d: full[d] for d in pharmacy_hours.DAYS[:-1]}
    with patch.object(google_maps, 'search_place',
                      side_effect=lambda q, **_: [results[q]]) as google, patch.object(
            pharmacy_hours, 'lookup', return_value={'hours': suggested, 'url': 'https://www.pharmacy.mt/'}) as fallback:
        at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'))
        at.session_state['main_app_tabs'] = 'Outlets'
        at.run(timeout=30)
        at.button(key='manager_open_add').click().run()
        def verify(name):
            at.text_input(key='manager_new_query').set_value(name).run()
            at.button(key='google_check_manager_add').click().run()
            choice = next(x for x in at.selectbox if x.label == 'Select the exact Google Maps address')
            choice.set_value(0).run()
            assert not at.exception

        verify('Example Shop')
        assert any('No regular opening hours confirmed' in e.value for e in at.warning)
        assert not at.button(key='save_google_only_manager_add').disabled
        assert not database.all_locations()
        fallback.assert_not_called()
        at.checkbox(key='save_as_home_manager_add').check().run()
        assert not any('opening hours confirmed' in e.value for e in at.warning)
        fallback.assert_not_called()
        at.checkbox(key='save_as_home_manager_add').uncheck().run()

        verify('Example Pharmacy')
        assert any('Opening hours still unknown' in e.value for e in at.warning)
        fallback.assert_called_once_with('Example Pharmacy', 35.9, 14.5)
        use = next(x for x in at.checkbox if x.label == 'Use these hours for the missing days')
        use.check().run()
        assert not any('Opening hours still unknown' in e.value for e in at.warning)
        assert fallback.call_count == 1

        verify('Complete Shop')
        assert not any('opening hours confirmed' in e.value or 'Opening hours still unknown' in e.value
                       for e in at.warning)
        assert fallback.call_count == 1
        assert google.call_count == 3
        assert not database.all_locations()

