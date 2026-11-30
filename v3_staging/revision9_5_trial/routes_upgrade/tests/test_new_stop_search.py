"""Exercise saved-outlet search against a temporary database."""

from pathlib import Path

from streamlit.testing.v1 import AppTest

import database


def test_new_stop_search_waits_for_three_characters(monkeypatch, tmp_path):
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'routes.db')
    monkeypatch.setenv('ROUTES_REQUEST_JOURNAL_PATH', str(tmp_path / 'journal.db'))
    database.init_db()
    with database.connect() as db:
        db.execute('INSERT INTO locations (name, address) VALUES (?, ?)',
                   ('Krypton Pharmacy', '123 Main Street'))

    app = AppTest.from_file(Path(__file__).resolve().parents[1] / 'app.py').run(timeout=20)
    for query in ('Kr', '12', '  Kr  '):
        app.text_input(key='outlet_query').set_value(query).run(timeout=20)
        assert not app.exception
        assert any('at least 3 characters' in item.value for item in app.info)
        assert not app.success

    for query in ('kRy', '123', '  Kry  '):
        app.text_input(key='outlet_query').set_value(query).run(timeout=20)
        assert not app.exception
        assert any('1 saved outlet(s) found' in item.value for item in app.success)

    app.text_input(key='outlet_query').set_value('zzz').run(timeout=20)
    assert any('No saved outlet matches' in item.value for item in app.info)
