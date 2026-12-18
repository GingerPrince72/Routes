
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import database
import integrated_matrix
import pytest
from saved_routes import apply_calculated_order, list_routes
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / 'app.py'


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'routes.db')
    monkeypatch.setenv('ROUTES_REQUEST_JOURNAL_PATH', str(tmp_path / 'journal.db'))
    monkeypatch.setenv('ROUTES96_TRIAL_MODE', '1')
    database.init_db()
    with database.connect() as db:
        db.executemany('INSERT INTO locations(id,name,latitude,longitude) VALUES(?,?,?,?)',
                       [(i, f'Test Outlet {i}', 35.90, 14.50 + i/100) for i in range(1, 7)])
    database.append_active_route([1, 2, 3, 4])
    database.save_setting('depot_json', json.dumps(
        {'name': 'Test Depot', 'address': 'Malta', 'latitude': 35.90, 'longitude': 14.50}))
    calls = []

    def matrix(stops, **kwargs):
        calls.append(1)
        good = {('TXP', 4), (4, 3), (3, 2), (2, 1), (1, 'TXP'),
                ('TXP', 3), (2, 4)}
        return [[0 if a == b else 2 if (a['id'], b['id']) in good else 70
                 for b in stops] for a in stops]

    monkeypatch.setattr(integrated_matrix, 'trial_route_matrix', matrix)
    return calls


def button(page, label):
    return next(b for b in page.button if b.label == label)


def checked(page):
    assert not page.exception, page.exception
    assert not page.error, page.error
    return page


def test_reorders_saved_active_and_named_and_refreshes_without_charge(setup):
    page = checked(AppTest.from_file(APP).run())
    page.button(key='r96_open_optimisation').click().run()
    checked(button(page, 'Calculate optimised route').click().run())
    assert database.active_route_snapshot()[1] == (4, 3, 2, 1)
    assert page.selectbox(key='compact_selected_stop').options == [
        'Test Outlet 4', 'Test Outlet 3', 'Test Outlet 2', 'Test Outlet 1']
    fresh = checked(AppTest.from_file(APP).run())
    checked(fresh.button(key='r96_open_optimisation').click().run())
    assert button(fresh, 'Calculate optimised route').disabled
    assert setup == [1]
    controls = list(fresh.main)
    start_link = next(i for i, item in enumerate(controls)
                      if item.type == 'link_button' and item.proto.label.startswith('Start route'))
    stop_editor = next(i for i, item in enumerate(controls)
                       if item.type == 'button' and item.key == 'r96_open_stop_editor')
    optim = next(i for i, item in enumerate(controls)
                 if item.type == 'button' and item.key == 'r96_open_optimisation')
    stops = [i for i, item in enumerate(controls)
             if item.type == 'markdown' and item.value.startswith(('**1. Test Outlet', '**4. Test Outlet'))]
    assert len(stops) == 2 and start_link < min(stops) <= max(stops) < stop_editor < optim

    checked(fresh.button(key='r96_open_stop_editor').click().run())
    fresh.selectbox(key='compact_selected_stop').set_value(3)
    fresh.radio(key='compact_stop_action').set_value('Move up')
    checked(button(fresh, 'Apply stop action').click().run())
    assert database.active_route_snapshot()[1] == (3, 4, 2, 1)
    assert setup == [1]
    raw = next(x for x in fresh.get('link_button') if x.proto.label.startswith('Start edited route'))
    params = parse_qs(urlsplit(raw.proto.url).query)
    assert params['waypoints'][0].split('|')[0] == 'Test Outlet 3'
    assert all('Open optimised route' not in x.proto.label for x in fresh.get('link_button'))
    fresh.text_input(key='saved_route_name_input').set_value('Edited sequence')
    checked(next(b for b in fresh.button if b.label == 'Save route').click().run())
    assert json.loads(list_routes()[0]['stop_ids']) == [3, 4, 2, 1]


def test_custom_endpoints_are_separate_and_restored(setup):
    page = checked(AppTest.from_file(APP).run())
    checked(page.button(key='r96_open_optimisation').click().run())
    checked(page.checkbox(key='start_from_txp').uncheck().run())
    checked(page.selectbox(key='temporary_start_id').set_value(1).run())
    checked(page.checkbox(key='return_to_txp').uncheck().run())
    checked(page.selectbox(key='temporary_end_id').set_value(4).run())
    checked(button(page, 'Calculate optimised route').click().run())
    assert database.active_route_snapshot()[1] == (1, 3, 2, 4)
    fresh = checked(AppTest.from_file(APP).run())
    checked(fresh.button(key='r96_open_stop_editor').click().run())
    for view in (page, fresh):
        assert view.selectbox(key='compact_selected_stop').options == ['Test Outlet 3', 'Test Outlet 2']
        assert any('Start: Test Outlet 1' in x.value for x in view.caption)
        assert any('Finish: Test Outlet 4' in x.value for x in view.caption)
    assert setup == [1]


def test_bad_result_or_stale_route_cannot_overwrite_stops(setup):
    original = database.active_route_snapshot()
    plan = lambda ids: {'payload': {'route': [{'id': i} for i in ids]}}
    with pytest.raises(ValueError, match='every delivery exactly once'):
        apply_calculated_order(original, plan(['TXP', 1, 2, 2, 4, 'TXP']))
    database.append_active_route([5])
    with pytest.raises(database.ActiveRouteChanged):
        apply_calculated_order(original, plan(['TXP', 4, 3, 2, 1, 'TXP']))
    assert database.active_route_snapshot()[1] == (1, 2, 3, 4, 5)



def test_edit_stops_button_opens_and_closes_editor_without_calculating(setup):
    page = checked(AppTest.from_file(APP).run())
    assert not page.selectbox
    checked(page.button(key='r96_open_stop_editor').click().run())
    assert page.selectbox(key='compact_selected_stop').options == [
        'Test Outlet 1', 'Test Outlet 2', 'Test Outlet 3', 'Test Outlet 4']
    assert page.button(key='r96_open_optimisation').label == 'Optimise'
    assert page.selectbox(key='compact_selected_stop').value is None
    page.radio(key='compact_stop_action').set_value('Remove from route')
    checked(button(page, 'Apply stop action').click().run())
    assert any('Choose a stop before applying' in item.value for item in page.warning)
    assert database.active_route_snapshot()[1] == (1, 2, 3, 4)
    page.selectbox(key='compact_selected_stop').set_value(2).run()
    checked(page.checkbox(key='route_stop_details_checkbox').check().run())
    checked(page.button(key='r96_open_stop_editor').click().run())
    assert not page.selectbox
    checked(page.button(key='r96_open_stop_editor').click().run())
    assert page.checkbox(key='route_stop_details_checkbox').value is True
    assert page.selectbox(key='compact_selected_stop').value is None
    assert database.active_route_snapshot()[1] == (1, 2, 3, 4)
    assert not setup
