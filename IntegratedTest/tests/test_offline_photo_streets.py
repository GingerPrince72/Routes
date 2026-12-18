"""Offline address hints do not choose or invent the delivery number."""
from offline_photo_streets import suggest_photo_street


def test_clear_result_can_correct_two_ocr_words_but_never_insert_door():
    index = {
        'Il-G\u017cira': ['Triq il-Kbira', 'Triq Lemin Briffa', 'Triq l-Imrabat'],
        'Il-Mosta': ['Triq Lemin Briffa', 'Triq il-Kbira'],
    }
    assert suggest_photo_street('27 Teig Lemim beiffa, Gzara', localities=index) == 'Triq Lemin Briffa, Il-G\u017cira'


def test_named_town_is_not_switched_to_find_matching_street():
    index = {'Il-Gzira': ['Triq l-Imrabat'], 'Il-Mosta': ['Triq il-Kbira']}
    assert suggest_photo_street('Triq il-Kbira, Gzira', localities=index) is None


def test_nearly_equal_streets_are_not_guessed():
    index = {'Il-Gzira': ['Triq Toni', 'Triq Tono']}
    assert suggest_photo_street('Triq Tona, Il-Gzira', localities=index) is None
