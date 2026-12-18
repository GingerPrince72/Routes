"""Exercise the actual staged Routes input with no external lookup."""
import json
from pathlib import Path

import database
import google_maps
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / 'app.py'


def test_one_search_field_handles_alias_and_confirmable_typo(tmp_path, monkeypatch):
    state = tmp_path / 'toolbar.db'
    monkeypatch.setattr(database, 'DB_PATH', state)
    monkeypatch.setenv('ROUTES_DB_PATH', str(state))
    monkeypatch.setenv('ROUTES_REQUEST_JOURNAL_PATH', str(tmp_path / 'requests.db'))
    monkeypatch.setenv('ROUTES96_TRIAL_MODE', '1')
    def blocked(*args, **kwargs):
        raise AssertionError('Do not call Google during an autocomplete test.')
    monkeypatch.setattr(google_maps, 'search_place', blocked)
    database.init_db()
    with database.connect() as con:
        con.executemany('INSERT INTO locations(id,name,address,is_home) VALUES(?,?,?,?)', [
            (1, '12 Triq San Gwann', '12 Triq San Gwann, Il-Gzira', 1),
            (2, '12 Triq San Gwann', '12 Triq San Gwann, Marsa', 1),
        ])
    at = AppTest.from_file(APP).run(timeout=20)
    assert not at.exception
    assert {x.key for x in at.text_input} == {'outlet_query', 'residential_phone'}
    at.text_input(key='outlet_query').set_value('12 Triq San Gwann, Gzara').run(timeout=20)
    assert not at.exception
    assert not any(b.key in {'add_1','add_2'} for b in at.button)
    hint=next(b for b in at.button if b.label.startswith('Did you mean'))
    hint.click().run(timeout=20)
    assert not at.exception
    assert at.text_input(key='outlet_query').value.endswith('G\u017cira')
    assert not database.get_setting('active_route_ids')
    assert not any(b.key=='add_2' for b in at.button)
    at.button(key='add_1').click().run(timeout=20)
    assert json.loads(database.get_setting('active_route_ids')) == [1]
