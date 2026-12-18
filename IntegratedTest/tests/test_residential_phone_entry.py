from unittest.mock import patch
from pathlib import Path
import database, google_maps
from streamlit.testing.v1 import AppTest

def test_residential_phone_flow(tmp_path, monkeypatch):
    monkeypatch.setattr(database,'DB_PATH',tmp_path/'qa.sqlite3')
    monkeypatch.setenv('ROUTES96_TRIAL_MODE','1')
    monkeypatch.delenv('ROUTES_DRIVER_REVIEW_BUDGET', raising=False)
    database.init_db()
    database.upsert_location({'name':'Saved Resident','address':'4 Example Road','phone':'00356 7990 0101','is_home':True,'latitude':35.9,'longitude':14.5,'weekly_hours':'{}','place_id':'test-pin','service_minutes':5})
    database.upsert_location({'name':'Retail Same Phone','address':'5 Example Road','phone':'79900101','latitude':35.9,'longitude':14.5,'weekly_hours':'{}','place_id':'test-pin','service_minutes':5})
    result = {'name':'17 Sample Street','address':'17 Sample Street, Malta','place_id':'test-home','latitude':35.9,'longitude':14.5}
    with patch.object(google_maps,'search_place',side_effect=[[dict(result, address='17 Other Street, Malta')], [result, dict(result, place_id='ambiguous')], [result]]) as google:
        app=AppTest.from_file(str(Path(__file__).resolve().parents[1]/'app.py')).run(timeout=30)
        assert not app.exception
        app.text_input(key='residential_phone').set_value('7990').run()
        assert not any(w.key=='residential_confirm' for w in app.checkbox)
        for number in ('7990', '+356 7990', '00356 7990'):
            app.text_input(key='residential_phone').set_value(number).run()
            choices = [b for b in app.button if (b.key or '').startswith('residential_phone_suggestion_')]
            assert len(choices) == 1 and 'Saved Resident' in choices[0].label
            assert not database.active_route_snapshot()[1]
        choices[0].click().run()
        assert app.text_input(key='residential_phone').value == '+35679900101'
        matches=[b for b in app.button if (b.key or '').startswith('residential_add_')]
        assert len(matches)==1 and 'Saved Resident' in matches[0].label
        matches[0].click().run()
        assert not app.exception
        google.assert_not_called()
        app.text_input(key='residential_phone').set_value('7990 0102').run()
        app.checkbox(key='residential_confirm').check().run()
        app.text_input(key='residential_name').set_value('Test Recipient').run()
        app.text_input(key='residential_address').set_value('17 Sample Street').run()
        google.assert_not_called()
        app.button(key='google_check_residential').click().run()
        assert not app.exception
        assert google.call_args.args == ('17 Sample Street',)
        assert len(database.all_locations())==2
        assert any('Nothing was saved' in w.value for w in app.info)
        app.button(key='google_check_residential').click().run()
        assert len(database.all_locations())==2
        assert any('Nothing was saved' in w.value for w in app.info)
        app.button(key='google_check_residential').click().run()
        assert not app.exception
        home=next(x for x in database.all_locations() if x['name']=='Test Recipient')
        assert home['is_home'] and home['phone']=='+35679900102' and home['place_id']=='test-home'
        assert home['id'] not in database.active_route_snapshot()[1]
        assert google.call_count==3
        assert all(call.args == ('17 Sample Street',) for call in google.call_args_list)



def test_manager_confirms_named_home_without_door_number(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'manager.sqlite3')
    monkeypatch.setenv('ROUTES96_TRIAL_MODE', '1')
    monkeypatch.delenv('ROUTES_DRIVER_REVIEW_BUDGET', raising=False)
    database.init_db()
    options = [
        {'name': 'Example Villa', 'address': 'Example Villa, Town A',
         'place_id': 'villa-a', 'latitude': 35.9, 'longitude': 14.5},
        {'name': 'Example Villa', 'address': 'Example Villa, Town B',
         'place_id': 'villa-b', 'latitude': 35.92, 'longitude': 14.52},
    ]
    with patch.object(google_maps, 'search_place', return_value=options) as google:
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'app.py'))
        app.session_state['main_app_tabs'] = 'Outlets'
        app.run(timeout=30)
        app.button(key='manager_open_add').click().run()
        app.radio(key='manager_add_kind').set_value('Residential').run()
        app.text_input(key='residential_manager_phone').set_value('79900103').run()
        app.text_input(key='residential_manager_name').set_value('Test Resident').run()
        app.text_input(key='residential_manager_address').set_value('Example Villa').run()
        app.button(key='google_check_residential_manager').click().run()
        assert not app.exception
        assert not database.all_locations()
        choice = next(x for x in app.selectbox if x.label == 'Choose the correct Google result')
        assert choice.value is None
        assert not any(b.label == 'Confirm and save address' for b in app.button)
        choice.set_value(1).run()
        assert not app.exception
        assert not database.all_locations()
        confirm = next(b for b in app.button if b.label == 'Confirm and save address')
        confirm.click().run()
        assert not app.exception
        saved, = database.all_locations()
        assert saved['address'] == 'Example Villa, Town B'
        assert saved['place_id'] == 'villa-b'
        assert saved['name'] == 'Test Resident'
        assert saved['phone'] == '+35679900103'
        assert not database.active_route_snapshot()[1]
        google.assert_called_once_with('Example Villa', trial_places=True)

