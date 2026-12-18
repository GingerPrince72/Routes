import unittest

from entry_state import clear_new_address_entry_state


class ClearAddressEntryStateTests(unittest.TestCase):
    def test_clears_entry_methods_but_preserves_route_and_save_notice(self):
        state = {
            'outlet_query': 'Old address',
            'manual_address_to_verify': 'Old manual address',
            'pilot_bulk': ('scan', ('Old photo line',), 'shortcut'),
            'pilot_file': object(),
            'pilot_pasted': 'Old pasted list',
            'pilot_assistant_cmd': 'Old voice/text request',
            'txp_address_abc_0_recipient': 'Old recipient',
            'google_address_verified_photo_abc_0': ('query', [], 'ticket'),
            'google_choice_photo_abc_0': 0,
            'manager_new_query': 'Old manager query',
            'new_outlet_2_name': 'Old outlet name',
            'new_outlet_2_address': 'Old outlet address',
            'new_outlet_2_Monday': '09:00-17:00',
            'route_entry_tool': 'import',
            'show_new_outlet': True,
            'manager_add_outlet_open': True,
            'keep_outlet_search_open': True,
            'active_route_ids': [1, 2, 3],
            'save_notice': 'Saved to database',
        }

        clear_new_address_entry_state(state)

        for key in (
            'manual_address_to_verify', 'pilot_bulk', 'pilot_file', 'pilot_pasted',
            'pilot_assistant_cmd', 'txp_address_abc_0_recipient',
            'google_address_verified_photo_abc_0', 'google_choice_photo_abc_0',
            'manager_new_query',
            'new_outlet_2_name', 'new_outlet_2_address', 'new_outlet_2_Monday',
        ):
            self.assertNotIn(key, state)
        self.assertEqual(state['route_entry_tool'], None)
        self.assertFalse(state['show_new_outlet'])
        self.assertFalse(state['manager_add_outlet_open'])
        self.assertEqual(state['places_matches'], [])
        self.assertTrue(state['clear_outlet_query'])
        self.assertEqual(state['active_route_ids'], [1, 2, 3])
        self.assertEqual(state['save_notice'], 'Saved to database')


if __name__ == '__main__':
    unittest.main()
