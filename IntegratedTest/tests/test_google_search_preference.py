import unittest
from unittest.mock import patch

import google_maps


class SearchPreferenceTests(unittest.TestCase):
    def test_short_name_is_unchanged_and_uses_one_unfiltered_request(self):
        with patch.object(google_maps, '_post', return_value={'places': []}) as post:
            self.assertEqual(google_maps.search_place('Felice'), [])

        self.assertEqual(post.call_count, 1)
        payload = post.call_args.args[1]
        self.assertEqual(payload['textQuery'], 'Felice')
        self.assertNotIn('includedType', payload)
        self.assertNotIn('strictTypeFiltering', payload)
        self.assertEqual(payload['pageSize'], 10)

    def test_specific_query_and_address_are_preserved(self):
        for query, expected in (
            ('Felice Pharmacy Zabbar', 'Felice Pharmacy Zabbar'),
            ('95 Triq is-Santwarju', '95 Triq is-Santwarju'),
            ('95', '95'),
            ('chemist', 'chemist'),
        ):
            with self.subTest(query=query), patch.object(
                google_maps, '_post', return_value={'places': []}
            ) as post:
                google_maps.search_place(query)
                self.assertEqual(post.call_args.args[1]['textQuery'], expected)


if __name__ == '__main__':
    unittest.main()
