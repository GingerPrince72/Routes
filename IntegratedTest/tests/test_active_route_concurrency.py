from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
import database
from database import ActiveRouteChanged
from saved_routes import activate_route, list_routes, save_route
from trial_saved_replace import lookup_saved_route, replace_saved_route


@pytest.fixture
def route_db(monkeypatch, tmp_path):
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'routes.sqlite3')
    database.init_db()
    with database.connect() as db:
        db.executemany('INSERT INTO locations(id,name) VALUES(?,?)',
                       ((i, f'Test outlet {i}') for i in range(1, 7)))
    return database


def test_two_simultaneous_additions_are_preserved(route_db):
    bc = Barrier(2, timeout=5)

    def add(ids):
        bc.wait()
        return route_db.append_active_route(ids)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(add, [1, 2])
        b = pool.submit(add, [2, 3])
        committed = a.result(timeout=12) + b.result(timeout=12)
    _, ids = route_db.active_route_snapshot()
    assert sorted(ids) == [1, 2, 3]
    assert sorted(committed) == [1, 2, 3]


def test_stale_move_and_clear_do_not_overwrite_new_addition(route_db):
    assert route_db.append_active_route([1, 2]) == [1, 2]
    first = route_db.active_route_snapshot()
    route_db.append_active_route([3])
    with pytest.raises(ActiveRouteChanged):
        route_db.replace_active_route([2, 1], expected=first)
    with pytest.raises(ActiveRouteChanged):
        route_db.replace_active_route([], expected=first)
    assert route_db.active_route_snapshot()[1] == (1, 2, 3)


def test_save_before_clear_uses_same_transaction(route_db):
    route_db.append_active_route([1])
    first = route_db.active_route_snapshot()
    route_db.append_active_route([2])
    with pytest.raises(ActiveRouteChanged):
        save_route('Do not save stale draft', [1], True, None, expected_active=first, clear_active=True)
    assert list_routes() == []
    second = route_db.active_route_snapshot()
    save_route('Saved draft', [1, 2], True, None, expected_active=second, clear_active=True)
    assert route_db.active_route_snapshot()[1] == ()
    assert list_routes()[0]['stop_ids'] == '[1, 2]'


def test_stale_load_cannot_overwrite_and_detects_replaced_saved_route(route_db):
    save_route('Named', [3], True, None)
    saved = list_routes()[0]
    route_db.append_active_route([1])
    first = route_db.active_route_snapshot()
    route_db.append_active_route([2])
    with pytest.raises(ActiveRouteChanged):
        activate_route(saved['id'], expected_active=first, expected_saved=saved)
    second = route_db.active_route_snapshot()
    replace_saved_route(lookup_saved_route('Named'), [4], True, None, None)
    with pytest.raises(ValueError, match='saved route changed'):
        activate_route(saved['id'], expected_active=second, expected_saved=saved)
    assert route_db.active_route_snapshot()[1] == (1, 2)


def test_identical_stop_list_after_new_action_still_changes_revision(route_db):
    route_db.append_active_route([1])
    first = route_db.active_route_snapshot()
    route_db.replace_active_route([], expected=first)
    route_db.append_active_route([1])
    second = route_db.active_route_snapshot()
    assert first[1] == second[1]
    assert first[0] != second[0]
    with pytest.raises(ActiveRouteChanged):
        route_db.replace_active_route([], expected=first)


def test_append_rolls_back_if_any_outlet_missing(route_db):
    first = route_db.active_route_snapshot()
    with pytest.raises(ValueError, match='no longer available'):
        route_db.append_active_route([1, 99])
    assert route_db.active_route_snapshot() == first

def test_two_planner_sessions_add_using_real_buttons(route_db, monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv('ROUTES96_TRIAL_MODE', '1')
    # Rename two synthetic locations to distinct searchable names.
    with route_db.connect() as db:
        db.executemany('UPDATE locations SET name=? WHERE id=?', [('Alpha Test',1),('Bravo Test',2)])
    a = AppTest.from_file(Path(__file__).resolve().parents[1] / 'app.py', default_timeout=15).run()
    b = AppTest.from_file(Path(__file__).resolve().parents[1] / 'app.py', default_timeout=15).run()
    for page, query in [(a,'Alpha'),(b,'Bravo')]:
        page.text_input(key='outlet_query').set_value(query).run()
        assert not page.exception, page.exception
    for page, name in [(a,'Alpha Test'),(b,'Bravo Test')]:
        next(button for button in page.button if name in button.label).click().run()
        assert not page.exception, page.exception
    assert route_db.active_route_snapshot()[1] == (1, 2)

def test_stale_stop_form_retains_changes_made_by_another_tab(route_db):
    from streamlit.testing.v1 import AppTest
    route_db.append_active_route([1, 2])
    page = AppTest.from_file(Path(__file__).resolve().parents[1] / 'app.py', default_timeout=15).run()
    assert not page.exception, page.exception
    page.button(key='r96_open_stop_editor').click().run()
    page.selectbox(key='compact_selected_stop').set_value(1)
    page.radio(key='compact_stop_action').set_value('Remove from route')
    route_db.append_active_route([3])
    next(b for b in page.button if b.label=='Apply stop action').click().run()
    assert not page.exception, page.exception
    assert route_db.active_route_snapshot()[1] == (1, 2, 3)
    assert any('changed in another tab' in w.value for w in page.warning)

