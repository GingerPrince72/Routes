import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import database
from saved_routes import save_route, activate_route, list_routes
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / "app.py"


def launch(tmp_path, monkeypatch):
    monkeypatch.setenv('ROUTES96_TRIAL_MODE', '1')
    monkeypatch.setenv('ROUTES_DRIVER_REVIEW_BUDGET', str(tmp_path/'quota.sqlite3'))
    monkeypatch.setattr(database, 'DB_PATH', tmp_path/'routes.sqlite3')
    database.init_db()
    with database.connect() as db:
        db.executemany("INSERT INTO locations(id,name,address,latitude,longitude) VALUES(?,?,?,?,?)",
                       [(i, f'Stop {i}', f'{i} Triq Test, Mosta, MST 9059', 35.9,14.48+i/100)
                        for i in range(1,5)])
    database.save_setting('depot_json', json.dumps(
        {'name':'TXP','address':'Ta Xbiex, Malta','latitude':35.9,'longitude':14.48}))


def maps_links(at):
    return [parse_qs(urlsplit(el.proto.url).query) for el in at.get('link_button')
            if 'segment 1 of' in el.proto.label or el.proto.label.startswith('Segment 2:')]


def test_reopened_saved_links_include_edited_order_and_depot(tmp_path, monkeypatch):
    launch(tmp_path, monkeypatch)
    save_route('Driver QA', [3,1,4,2], True, None)
    activate_route(list_routes()[0]['id'])
    at = AppTest.from_file(str(APP)).run()
    assert not at.exception
    parts = maps_links(at)
    assert len(parts)==2
    assert [s.split(',')[0] for s in parts[0]['waypoints'][0].split('|')] == ['Stop 3','Stop 1','Stop 4']
    assert parts[0]['destination']==parts[1]['origin']
    assert parts[1]['destination']==parts[0]['origin']
    assert database.active_route_snapshot()[1]==(3,1,4,2)


def test_postcode_forms_and_input_help(tmp_path, monkeypatch):
    launch(tmp_path, monkeypatch)
    at = AppTest.from_file(str(APP)).run()
    at.button(key='route_tool_postcode').click().run()
    for code in ('MST 9059','MST9059'):
        at.text_input(key='route_postcode').set_value(code)
        at.text_input(key='route_house').set_value('2')
        next(b for b in at.button if b.label=='Find saved address').click().run()
        assert not at.exception
        assert [b.key for b in at.button if b.key and b.key.startswith('route_postcode_add_')]==['route_postcode_add_2']
    at.button(key='route_tool_import').click().run()
    assert not at.exception
    assert len(at.get('file_uploader'))==2
    assert at.button(key='scan_fallback_photo').disabled
    from driver_review_budget import reserve
    reserve('places')
    reserve('places')
    assert not any(b.label=='Add outlet manually' for b in at.button)
    at.session_state['main_app_tabs']='Outlets'
    at.run()
    at.button(key='manager_open_add').click().run()
    at.text_input(key='manager_new_query').set_value('A new test address').run()
    assert at.button(key='google_check_manager_add').disabled
    assert any('no Google verifications left' in i.value for i in at.info)
    assert database.active_route_snapshot()[1]==()



def test_upload_csv_reaches_review_and_invalid_photo_is_explained(tmp_path, monkeypatch):
    launch(tmp_path, monkeypatch)
    at = AppTest.from_file(str(APP)).run()
    at.button(key='route_tool_import').click().run()
    next(f for f in at.get('file_uploader') if f.key=='pilot_file').upload(
        'stops.csv', b'Outlet,Address\nStop 1,"1 Triq Test, Mosta"\n', 'text/csv').run()
    assert not at.exception
    assert any('Stop 1' in x.value for x in at.text_input if x.label == 'Uploaded entry 1')
    assert database.active_route_snapshot()[1]==()
    next(f for f in at.get('file_uploader') if f.key=='routes_fallback_photo').upload(
        'test.jpg', b'not a photograph', 'image/jpeg').run()
    at.button(key='scan_fallback_photo').click().run()
    assert not at.exception
    assert any('Choose a JPEG or PNG photo' in w.value for w in at.warning)
    assert database.active_route_snapshot()[1]==()
