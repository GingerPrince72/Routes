from location_search import location_locality, matches_location
from stop_entry import match_saved_outlets, preselected_outlet_id


BRANCHES = [
    dict(id=11, name="Bortex", address="Pjazza Rotunda, Mosta"),
    dict(id=12, name="Bortex PAMA", address="PAMA Shopping Village, Triq Valletta, Il-Mosta MST 9010"),
    dict(id=13, name="Bortex", address="Triq il-Kanun, Marsa"),
    dict(id=14, name="Bortex", address="Triq it-Torri, Sliema"),
    dict(id=15, name="Christian", address="Triq Ħal Qormi, Marsa"),
    dict(id=16, name="Christian's Outlet", address="Triq San Ġorġ, Il-Gżira"),
    dict(id=17, name="Borlex", address="Pjazza Rotunda, Mosta"),
    dict(id=18, name="Other Outlet", address="Bortex Industrial Block, Il-Marsa"),
]
HOMES = [
    dict(id=31, name="Anna's delivery", address="12 Triq San Ġwann, Il-Mosta MST 1234", is_home=1),
    dict(id=32, name="Ben's delivery", address="12 Triq San Ġwann, Marsa MRS 1234", is_home=1),
    dict(id=33, name="Cara's delivery", address="112 Triq San Ġwann, Naxxar NXR 1234", is_home=1),
    dict(id=34, name="Dan's delivery", address="12 Triq San Ġwann", is_home=1),
]


def manual_ids(query, rows):
    return {row["id"] for row in rows if matches_location(row, query)}


def ranked_ids(query, rows, **kwargs):
    return {row["id"] for row in match_saved_outlets(query, rows, **kwargs)}


def test_unqualified_business_keeps_all_literal_matches():
    rows = [row for row in BRANCHES if row["id"] != 18]
    assert manual_ids("  Bortex ", rows) == ranked_ids("Bortex", rows) == {11, 12, 13, 14}
    assert manual_ids("Christian", rows) == ranked_ids("Christian", rows) == {15, 16}
    assert preselected_outlet_id("Christian", rows) is None


def test_town_qualifier_preserves_pama_and_other_mosta_branch_and_excludes_marsa():
    for query in ("Bortex Mosta", "Bortex, Mosta", "Bortex in Il-Mosta"):
        assert manual_ids(query, BRANCHES) == {11, 12}
        assert ranked_ids(query, BRANCHES, include_fuzzy=True) == {11, 12}
        assert preselected_outlet_id(query, BRANCHES) is None
    assert location_locality(BRANCHES[1]) == "Il-Mosta"


def test_no_fallback_to_another_town_or_near_name():
    assert not manual_ids("Bortex Qormi", BRANCHES)
    assert not ranked_ids("Bortex Qormi", BRANCHES, include_fuzzy=True)
    assert not ranked_ids("Bortux Mosta", BRANCHES, include_fuzzy=True)
    assert ranked_ids("Bortx", BRANCHES) >= {11, 13, 14}


def test_a_street_name_that_looks_like_a_town_is_not_treated_as_a_town():
    assert manual_ids("Triq San Gwann", HOMES) == ranked_ids("Triq San Gwann", HOMES) == {31, 32, 33, 34}
    assert manual_ids("Triq San Gwann Mosta", HOMES) == ranked_ids("Triq San Ġwann, Mosta", HOMES) == {31}
    assert not manual_ids("Triq San Gwann Attard", HOMES)
    assert not ranked_ids("Triq San Gwann, Attard", HOMES)
    query = "12 Triq San Gwann, Mosta MST 1234, Malta"
    assert manual_ids(query, HOMES) == ranked_ids(query, HOMES) == {31}
    assert not ranked_ids("12 Triq San Ġwann Naxxar", HOMES)
    assert not location_locality(HOMES[-1])


def test_qualification_requires_real_locality_and_accepts_explicit_town_field():
    rows = [
        dict(id=41, name="Bortex", address="Warehouse near Mosta Road, Marsa"),
        dict(id=42, name="Bortex", address="PAMA Shopping Centre", town="Mosta"),
        dict(id=43, name="Bortex", address="Mosta Road"),
    ]
    assert manual_ids("Bortex Mosta", rows) == ranked_ids("Bortex Mosta", rows) == {42}
    assert ranked_ids("Bortex", rows) == {41, 42, 43}
    assert preselected_outlet_id("Bortex Mosta", rows) == 42


def test_alias_diacritics_and_phone_search():
    assert manual_ids("Christian Gzira", BRANCHES) == ranked_ids("Christian Gzira", BRANCHES) == {16}
    assert manual_ids("Gzira", BRANCHES) == ranked_ids("Gżira", BRANCHES) == {16}
    assert manual_ids("Hal Qormi", BRANCHES) == {15}
    assert matches_location(dict(phone="+356 2123-4567"), "2123 4567")
    assert not matches_location(dict(phone="+356 2123-4567"), "outlet 2123 4567")


def test_ranked_list_deduplicates_an_id_not_a_branch_name():
    assert ranked_ids("Bortex Mosta", [BRANCHES[0], BRANCHES[0], BRANCHES[1]]) == {11, 12}
    assert len(match_saved_outlets("Bortex Mosta", [BRANCHES[0], BRANCHES[0], BRANCHES[1]])) == 2
    assert not ranked_ids("bo ", BRANCHES)


def test_zabbar_spelling_variants_choose_same_rows_once():
    rows = [
        dict(id=51, name="Central Shop", address="Triq il-Kbira, Żabbar ZBR 1000"),
        dict(id=51, name="Central Shop", address="Triq il-Kbira, Ħaż-Żabbar"),
        dict(id=52, name="Central Shop", address="Triq il-Kbira, Haz-Zabbar"),
        dict(id=53, name="Central Shop", address="Żabbar Road, Fgura"),
    ]
    for town in ("Żabbar", "Zabbar", "Ħaż-Żabbar", "Haz-Zabbar"):
        assert manual_ids("Central Shop " + town, rows) == {51, 52}
        ranked = match_saved_outlets("Central Shop " + town, rows)
        assert [row["id"] for row in ranked] == [51, 52]


def test_route_entry_preserves_branch_choice_without_paid_lookup(tmp_path, monkeypatch):
    from pathlib import Path
    from streamlit.testing.v1 import AppTest
    import database
    import google_maps

    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'locality.db')
    monkeypatch.setenv('ROUTES_REQUEST_JOURNAL_PATH', str(tmp_path / 'journal.db'))
    remote_calls = []
    monkeypatch.setattr(google_maps, 'search_place', lambda *args: remote_calls.append(args) or [])
    database.init_db()
    with database.connect() as connection:
        connection.executemany(
            'INSERT INTO locations(id,name,address,is_home) VALUES(?,?,?,?)',
            [(r['id'], r['name'], r['address'], r.get('is_home', 0)) for r in BRANCHES[:7] + HOMES],
        )
    test = AppTest.from_file(Path(__file__).resolve().parents[1] / 'app.py').run(timeout=25)

    def verify(query, ids):
        test.text_input(key='outlet_query').set_value(query).run(timeout=25)
        assert not test.exception
        shown = {int(button.key[4:]) for button in test.button
                 if isinstance(button.key, str) and button.key.startswith('add_')
                 and button.key[4:].isdecimal()}
        assert shown == set(ids)
        assert not remote_calls

    verify('Bor', [])
    verify('Bor-', [])  # Punctuation is not a fourth letter.
    verify('Bort', [11, 12, 13, 14])
    assert database.get_setting('active_route_ids') in (None, '', '[]')
    verify('Bor', [])  # Backspacing hides the stale suggestions.
    verify('Christian', [15, 16])
    verify('Bortex', [11, 12, 13, 14])
    verify('Bortex Mosta', [11, 12])
    assert 'Mosta' in test.button(key='add_11').label
    assert 'Mosta' in test.button(key='add_12').label
    assert 'PAMA' in test.button(key='add_12').label
    verify('Bortex Qormi', [])
    assert any('No saved match' in status.value for status in test.info)
    verify('Bortex Mosta', [11, 12])
    test.button(key='add_12').click().run(timeout=25)
    assert not test.exception
    assert database.get_setting('active_route_ids') == '[12]'
    assert not remote_calls


def test_gzira_with_or_without_article_is_same_locality():
    rows = [
        dict(id=61, name="Harbour Cafe", address="Triq ix-Xatt, Gzira GZR 1000"),
        dict(id=62, name="Harbour Cafe", address="Triq ir-Rebha, Il-Gżira"),
        dict(id=63, name="Harbour Cafe", address="Gżira Road, Sliema"),
    ]
    for town in ("Gzira", "Gżira", "Il-Gżira", "Il Gzira"):
        assert manual_ids("Harbour Cafe, " + town, rows) == {61, 62}
        assert ranked_ids("Harbour Cafe " + town, rows) == {61, 62}
        assert ranked_ids(town, rows) >= {61, 62}
    assert not ranked_ids("Harbour Cafe Msida", rows)

def test_locality_typo_prompts_are_explicit_and_do_not_change_results():
    from location_search import suggest_locality_corrections

    assert suggest_locality_corrections("Gzara") == [("Gżira", "Gżira")]
    assert suggest_locality_corrections("Christian, Il-Gzara") == [("Gżira", "Christian, Gżira")]
    assert suggest_locality_corrections("Christian Gzara") == [("Gżira", "Christian Gżira")]
    assert not suggest_locality_corrections("Christian Il Gzira")
    assert not suggest_locality_corrections("Christian Fictitious")
    assert not suggest_locality_corrections("Triq Gzara")
    assert not manual_ids("Christian Gzara", BRANCHES)
    assert not ranked_ids("Christian Gzara", BRANCHES, include_fuzzy=True)
    assert not ranked_ids("Triq San Gwann, Gzara", HOMES, include_fuzzy=True)
    assert manual_ids("Christian Gżira", BRANCHES) == {16}


def test_one_letter_outlet_and_street_suggestions_preserve_town_and_house_number():
    from location_search import suggest_saved_corrections

    assert suggest_saved_corrections("Bortax Mosta", BRANCHES) == [
        ("Bortex, Mosta", "Bortex, Mosta"),
    ]
    assert not suggest_saved_corrections("Bortex Mosta", BRANCHES)
    assert not suggest_saved_corrections("Bortax Qormi", BRANCHES)
    assert suggest_saved_corrections("12 Triq San Gwonn Mosta", HOMES) == [
        ("12 Triq San Ġwann, Mosta", "12 Triq San Ġwann, Mosta"),
    ]
    assert not suggest_saved_corrections("99 Triq San Gwonn Mosta", HOMES)


def test_locality_reads_maltese_forms_and_separate_postcodes():
    from location_search import locality_key

    for address, expected in (
        ("10 Ghar Bittija, \u0126ad-Dingli, Malta", "dingli"),
        ("Triq Il-Qaliet, Wied il-G\u0127ajn MSK 3311, Malta", "marsaskala"),
        ("Triq Haz Zabbar, Ra\u0127al \u0120did, Malta", "paola"),
        ("Triq Ic-Cavi, L-Imqabba", "mqabba"),
        ("Triq Il-Miratur, Il-Furjana, Malta", "floriana"),
        ("Marina Court, 49A, Triq l-Abate Rigord Ta' Xbiex, XBX 1120", "ta xbiex"),
    ):
        assert locality_key(location_locality({"address": address})) == expected
    assert not location_locality({"address": "12 Triq San Gwann"})
    assert not location_locality({"address": ""})
