
from datetime import datetime
import json
import sqlite3
from pathlib import Path

from streamlit.testing.v1 import AppTest
import database
import google_maps
import integrated_matrix
from route_departure import MALTA

APP = Path(__file__).resolve().parents[1] / 'app.py'


def test_release_traverses_real_ui_and_guard_without_http(monkeypatch, tmp_path):
    state_db = tmp_path / 'routes-synthetic.db'
    journal_db = tmp_path / 'journal-synthetic.db'
    monkeypatch.setattr(database, 'DB_PATH', state_db)
    monkeypatch.setenv('ROUTES_DB_PATH', str(state_db))
    monkeypatch.setenv('ROUTES_REQUEST_JOURNAL_PATH', str(journal_db))
    monkeypatch.setenv('ROUTES96_TRIAL_MODE', '1')
    monkeypatch.setenv('GOOGLE_MAPS_API_KEY','fake-offline-test-key')
    database.init_db()
    with database.connect() as c:
        c.executemany('INSERT INTO locations(id,name,latitude,longitude,address,weekly_hours) VALUES(?,?,?,?,?,?)', [
            (1, 'Harbour Pharmacy', 35.90, 14.49, 'Gzira', '{}'),
            (2, 'Harbour Pharmacy', 35.91, 14.50, 'Sliema', '{}'),
        ])
    database.save_setting('active_route_ids', '[1,2]')
    database.save_setting('depot_json', json.dumps({'name':'Synthetic depot','address':'Malta','latitude':35.91,'longitude':14.49}))
    import route_departure
    monkeypatch.setattr(route_departure, 'malta_now', lambda: datetime(2026, 12, 3, 10, 4, tzinfo=MALTA))
    calls = []

    def matrix(stops, **kwargs):
        calls.append(len(stops))
        return [[0 if a == b else 9 for b in range(len(stops))] for a in range(len(stops))]

    monkeypatch.setattr(integrated_matrix, 'trial_route_matrix', matrix)
    test = AppTest.from_file(APP).run(timeout=25)
    assert not test.exception
    assert not any(b.label=='Calculate optimised route' for b in test.button)
    assert calls == []
    test.button(key='r96_open_optimisation').click().run(timeout=25)
    assert not test.exception
    assert not any('Maximum route duration' in f.label for f in test.number_input)
    calc = next(b for b in test.button if b.label=='Calculate optimised route')
    assert not calc.disabled
    calc.click().run(timeout=25)
    assert not test.exception
    assert calls == [4], ([x.value for x in test.error], [x.value for x in test.warning])
    assert journal_db.exists()
    with sqlite3.connect(journal_db) as journal:
        state, matrix_count, payload = journal.execute('SELECT state,matrix_count,result_json FROM attempts').fetchone()
    assert state == 'succeeded' and matrix_count == 1
    assert json.loads(payload)['departure_at'] == '2026-12-03T10:04:00+01:00'
    test.run(timeout=25)
    assert not test.exception
    assert calls == [4], ([x.value for x in test.error], [x.value for x in test.warning])
    assert not any(e.label == 'Open a saved route' for e in test.expander)
    assert not any(w.label == 'Saved route' for w in test.selectbox)
    from saved_routes import save_route
    save_route('Before change', [2], True, None)
    test.button(key='new_route_top').click().run(timeout=25)
    test.button(key='r96_open').click().run(timeout=25)
    assert not test.exception
    saved = next(r for r in __import__('saved_routes').list_routes() if r['name'] == 'Before change')
    assert test.button(key=f"open_saved_route_{saved['id']}")
    test.button(key='r96_back_from_load').click().run(timeout=25)
    test.button(key='r96_start_new').click().run(timeout=25)
    assert test.button(key='r96_clear_only')
    assert database.active_route_snapshot()[1] == (1, 2)


def test_upload_dropdown_only_saved_matching_options(monkeypatch,tmp_path):
    monkeypatch.setattr(database,'DB_PATH',tmp_path/'upload.db')
    monkeypatch.setenv('ROUTES_REQUEST_JOURNAL_PATH',str(tmp_path/'journal.db'))
    database.init_db()
    with database.connect() as c:
        c.executemany('INSERT INTO locations(id,name,address) VALUES(?,?,?)', [
            (1,'Harbour Pharmacy','Gzira'),(2,'Harbour Pharmacy','Sliema'),(3,'Very Different Outlet','Mosta'),
        ])
    test=AppTest.from_file(APP)
    test.session_state['pilot_bulk']=('browser-upload',('Harbour Pharmacy','Not found 123999'), 'upload')
    test.run(timeout=25)
    test.button(key='route_tool_import').click().run(timeout=25)
    assert not test.exception
    choice=test.selectbox(key='pilot_choice_browser-upload_0')
    assert choice.options==['Harbour Pharmacy | Gzira','Harbour Pharmacy | Sliema']
    assert choice.value is None
    assert not any(w.key == 'pilot_choice_browser-upload_1' for w in test.selectbox)
    assert test.text_input(key='pilot_line_browser-upload_0').value=='Harbour Pharmacy'
    assert test.button(key='pilot_add_selected').disabled
