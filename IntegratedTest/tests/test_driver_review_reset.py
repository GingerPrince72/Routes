
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest
import database
from driver_review_budget import remaining, reserve, ReviewBudgetExhausted

def test_review_cap_atomic_and_new_run_starts_fresh(tmp_path, monkeypatch):
    monkeypatch.setenv('ROUTES_DRIVER_REVIEW_BUDGET',str(tmp_path/'first.db'))
    def consume(i):
        try:
            reserve('places')
            return 1
        except ReviewBudgetExhausted:
            return 0
    with ThreadPoolExecutor(max_workers=5) as pool:
        assert sum(pool.map(consume,range(8)))==2
    for args in ({'elements':36},{'elements':25,'traffic':True}):
        with pytest.raises(ReviewBudgetExhausted):
            reserve('matrix',**args)
    assert remaining()=={'places':0,'matrix':1}
    reserve('matrix',elements=25)
    with pytest.raises(ReviewBudgetExhausted):
        reserve('matrix',elements=25)
    monkeypatch.setenv('ROUTES_DRIVER_REVIEW_BUDGET',str(tmp_path/'second.db'))
    assert remaining()=={'places':2,'matrix':1}

def test_review_address_only_retains_hours_and_back_preserves_route(tmp_path,monkeypatch):
    import google_maps
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv('ROUTES96_TRIAL_MODE','1')
    monkeypatch.setattr(database,'DB_PATH',tmp_path/'routes.db')
    database.init_db()
    with database.connect() as db:
        db.execute("INSERT INTO locations(id,name) VALUES(1,?)",("D'Argens Pharmacy",))
        db.execute("INSERT INTO locations(id,name) VALUES(2,'Existing delivery')")
    database.append_active_route([2])
    before=database.active_route_snapshot()
    calls=[]
    def lookup(query,**kw):
        calls.append(query)
        return [{'name':"D'Argens Pharmacy",'address':"330 Triq D'Argens, Il-Gzira",
                 'latitude':35.9,'longitude':14.49,'place_id':'test-place',
                 'weekly_hours':{'Monday':[['08:30','12:30'],['16:00','19:00']], 'Sunday':'CLOSED'}}]
    monkeypatch.setattr(google_maps,'search_place',lookup)
    page=AppTest.from_file(Path(__file__).resolve().parents[1]/'app.py').run()
    page.session_state['main_app_tabs'] = 'Outlets'
    page.run()
    page.selectbox(key='review_missing_id').set_value(1).run()
    page.button(key='google_check_review_1').click().run()
    next(w for w in page.selectbox if w.label=='Select the exact Google Maps address').set_value(0).run()
    assert not page.exception and not page.error
    assert page.button(key='review_save_hours_1').disabled
    page.button(key='review_save_address_1').click().run()
    assert not page.exception and not page.error
    with database.connect() as db:
        addr,hours=db.execute('SELECT address,weekly_hours FROM locations WHERE id=1').fetchone()
    assert '330 Triq' in addr and json.loads(hours)=={}
    assert page.button(key='review_save_hours_1').disabled
    page.session_state['main_app_tabs'] = 'Routes'
    page.run()
    assert not page.exception and any(w.value=='Your delivery route' for w in page.subheader)
    assert database.active_route_snapshot()==before
    assert len(calls)==1


def test_blank_outlet_blocks_calculation_until_fixed(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv('ROUTES96_TRIAL_MODE', '1')
    monkeypatch.setenv('ROUTES_DRIVER_REVIEW_BUDGET', str(tmp_path/'allowance.db'))
    monkeypatch.setattr(database, 'DB_PATH', tmp_path/'routes.db')
    database.init_db()
    with database.connect() as db:
        db.execute("INSERT INTO locations(id,name,is_depot,latitude,longitude) VALUES(1,'TXP',1,35.9,14.49)")
        db.execute("INSERT INTO locations(id,name,latitude,longitude) VALUES(2,'Existing delivery',35.9,14.5)")
        db.execute("INSERT INTO locations(id,name) VALUES(3,?)", ("D'Argens Pharmacy",))
    database.save_setting('depot_json', json.dumps({'name':'TXP','address':'Malta','latitude':35.9,'longitude':14.49}))
    monkeypatch.setenv('ROUTES_REQUEST_JOURNAL_PATH', str(tmp_path/'journal.db'))
    database.append_active_route([2,3])
    before = database.active_route_snapshot()
    page = AppTest.from_file(Path(__file__).resolve().parents[1]/'app.py').run()
    next(b for b in page.button if b.label == 'Optimise').click().run()
    assert not page.exception
    assert next(b for b in page.button if b.label == 'Calculate optimised route').disabled
    assert any("Missing a usable map location: D'Argens Pharmacy" in w.value for w in page.warning)
    assert remaining() == {'places':2,'matrix':1}
    page.session_state['main_app_tabs'] = 'Outlets'
    page.run()
    assert not page.exception and any(w.value.startswith('Outlet Manager') for w in page.subheader)
    with database.connect() as db:
        db.execute("UPDATE locations SET latitude=35.9,longitude=14.52 WHERE id=3")
    page.session_state['main_app_tabs'] = 'Routes'
    page.run()
    assert database.active_route_snapshot() == before
    if not any(b.label == 'Calculate optimised route' for b in page.button):
        next(b for b in page.button if b.label == 'Optimise').click().run()
    assert not page.exception
    assert not next(b for b in page.button if b.label == 'Calculate optimised route').disabled
