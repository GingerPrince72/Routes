from pathlib import Path
import json
from concurrent.futures import ThreadPoolExecutor

import database
import integrated_matrix
import pytest
from saved_routes import list_routes
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / 'app.py'


@pytest.fixture
def drafts(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'DB_PATH', tmp_path/'routes.db')
    monkeypatch.setenv('ROUTES96_TRIAL_MODE', '1')
    monkeypatch.setenv('ROUTES_REQUEST_JOURNAL_PATH', str(tmp_path/'journal.db'))
    database.use_route_draft(1)
    database.init_db()
    with database.connect() as db:
        db.executemany('INSERT INTO locations (id,name,address,latitude,longitude) VALUES(?,?,?,?,?)',
                       [(i,f'Outlet {i}',f'{i} Triq Test, Mosta',35.9,14.48+i/100)
                        for i in range(1,6)])
    database.append_active_route([1,2,3])
    database.save_setting('depot_json',json.dumps({'name':'TXP','address':'Malta','latitude':35.9,'longitude':14.49}))
    yield
    database.use_route_draft(1)


def check(at):
    assert not at.exception, at.exception
    assert not at.error, at.error
    return at


def test_new_empty_draft_add_switch_save_and_clear(drafts):
    at = check(AppTest.from_file(APP).run())
    check(at.button(key='draft_create_empty').click().run())
    assert database.active_route_snapshot(slot=2)[1] == ()
    assert at.radio(key='route_draft_selector_2').value == 2

    at.text_input(key='outlet_query').set_value('Outlet 4').run()
    check(at.button(key='add_4').click().run())
    assert database.active_route_snapshot(slot=2)[1] == (4,)
    assert database.active_route_snapshot(slot=1)[1] == (1,2,3)
    check(at.button(key='new_route_top').click().run())
    check(at.button(key='r96_save_current').click().run())
    at.text_input(key='r96_save_before_clear').set_value('Draft 2 test')
    check(at.button(key='r96_save_clear').click().run())
    assert json.loads(list_routes()[0]['stop_ids']) == [4]

    check(at.radio(key='route_draft_selector_2').set_value(1).run())
    assert at.radio(key='route_draft_selector_1').value == 1
    check(at.radio(key='route_draft_selector_1').set_value(2).run())
    check(at.button(key='new_route_top').click().run())
    check(at.button(key='r96_start_new').click().run())
    check(at.button(key='r96_clear_only').click().run())
    assert database.active_route_snapshot(slot=2)[1] == ()
    assert database.active_route_snapshot(slot=1)[1] == (1,2,3)
    assert json.loads(list_routes()[0]['stop_ids']) == [4]


def test_copy_keeps_own_order_settings_and_calculation(drafts, monkeypatch):
    calls=[]
    def matrix(stops, **kw):
        calls.append(tuple(item['id'] for item in stops))
        return [[0 if a==b else 10 for b in range(len(stops))] for a in range(len(stops))]
    monkeypatch.setattr(integrated_matrix,'trial_route_matrix',matrix)
    at=check(AppTest.from_file(APP).run())
    check(at.button(key='r96_open_optimisation').click().run())
    check(at.checkbox(key='return_to_txp').uncheck().run())
    check(at.selectbox(key='temporary_end_id').set_value(3).run())
    check(at.button(key='draft_create_copy').click().run())
    assert calls == []
    second=AppTest.from_file(APP)
    second.query_params['draft']='2'
    check(second.run())
    assert database.active_route_snapshot(slot=2)[1] == (1,2,3)
    check(second.button(key='r96_open_optimisation').click().run())
    assert not second.checkbox(key='return_to_txp').value
    assert second.selectbox(key='temporary_end_id').value == 3
    calc=next(b for b in second.button if b.label=='Calculate optimised route')
    check(calc.click().run())
    assert len(calls)==1
    assert database.active_route_snapshot(slot=1)[1] == (1,2,3)
    assert database.get_setting('active_optimised_order') is None
    with database.connect() as db:
        assert db.execute("SELECT value FROM settings WHERE key='draft2:active_optimised_order'").fetchone()
    check(second.radio(key='route_draft_selector_2').set_value(1).run())
    assert not any('Open optimised route' in e.proto.label for e in second.get('link_button'))


def test_create_second_draft_never_overwrites(drafts):
    def make(i):
        try:
            database.create_second_draft(copy_from=database.active_route_snapshot() if i else None)
            return True
        except database.ActiveRouteChanged:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(make, (0, 1))) == 1
    before=database.active_route_snapshot(slot=2)
    assert before[0]
    with pytest.raises(database.ActiveRouteChanged):
        database.create_second_draft()
    assert database.active_route_snapshot(slot=2) == before



def test_identical_copies_do_not_share_calculation_history(drafts, monkeypatch):
    calls=[]
    def matrix(stops, **kw):
        calls.append(tuple(item['id'] for item in stops))
        return [[0 if a==b else 10 for b in range(len(stops))] for a in range(len(stops))]
    monkeypatch.setattr(integrated_matrix,'trial_route_matrix',matrix)
    at=check(AppTest.from_file(APP).run())
    check(at.button(key='draft_create_copy').click().run())
    check(at.button(key='r96_open_optimisation').click().run())
    check(next(b for b in at.button if b.label=='Calculate optimised route').click().run())
    assert len(calls)==1
    check(at.radio(key='route_draft_selector_2').set_value(1).run())
    check(at.button(key='r96_open_optimisation').click().run())
    assert not next(b for b in at.button if b.label=='Calculate optimised route').disabled
    check(next(b for b in at.button if b.label=='Calculate optimised route').click().run())
    assert len(calls)==2 and calls[0]==calls[1]


def test_primary_tabs_keep_the_selected_draft_and_settings(drafts):
    at = check(AppTest.from_file(APP).run())
    assert [t.label for t in at.get('tab')] == ['Routes', 'Outlets', 'Settings']
    check(at.button(key='draft_create_copy').click().run())
    check(at.button(key='r96_open_optimisation').click().run())
    check(at.checkbox(key='return_to_txp').uncheck().run())
    check(at.selectbox(key='temporary_end_id').set_value(3).run())
    before = [database.active_route_snapshot(slot=i) for i in (1,2)]
    at.session_state['main_app_tabs']='Outlets'
    check(at.run())
    assert [t.label for t in at.get('tab')] == ['Routes', 'Outlets', 'Settings']
    assert any(h.value.startswith('Outlet Manager') for h in at.subheader)
    assert not any(b.key=='new_route_top' for b in at.button)
    at.session_state['main_app_tabs']='Routes'
    check(at.run())
    assert at.radio(key='route_draft_selector_2').value == 2
    assert at.selectbox(key='temporary_end_id').value == 3
    assert before == [database.active_route_snapshot(slot=i) for i in (1,2)]
    at.session_state['main_app_tabs']='Settings'
    check(at.run())
    assert any(h.value=='Depot / base settings' for h in at.subheader)

    assert any(b.label=='Export outlets CSV' for b in at.get('download_button'))
    assert not any(b.key=='routes_settings_button' for b in at.button)
    at.session_state['main_app_tabs']='Routes'
    check(at.run())
    assert at.radio(key='route_draft_selector_2').value == 2
    assert before == [database.active_route_snapshot(slot=i) for i in (1,2)]
