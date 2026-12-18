import unittest

from shortcut_address import parse_shortcut_text


class ShortcutAddressTests(unittest.TestCase):
    def test_groups_name_street_inline_locality_and_following_postcode(self):
        rows, fields = parse_shortcut_text(
            'Shipping address\nAmanda Abdilla\n57, Triq Filippo Zammit Qrendi\nQRD1620'
        )
        self.assertEqual(rows, ['57, Triq Filippo Zammit, Qrendi, QRD 1620'])
        self.assertEqual(fields, {0: {
            'recipient': 'Amanda Abdilla',
            'street': '57, Triq Filippo Zammit',
            'locality': 'Qrendi',
            'postcode': 'QRD 1620',
        }})

    def test_groups_separate_locality_and_postcode_lines(self):
        rows, fields = parse_shortcut_text(
            'Maria Borg\nFlat 2, 8 Triq il-Kampjun\nQormi\nQRM 1000'
        )
        self.assertEqual(rows, ['Flat 2, 8 Triq il-Kampjun, Qormi, QRM 1000'])
        self.assertEqual(fields[0]['recipient'], 'Maria Borg')
        self.assertEqual(fields[0]['locality'], 'Qormi')

    def test_splits_locality_and_postcode_when_ocr_joins_them(self):
        rows, fields = parse_shortcut_text(
            'Amanda Abdilla\n57 Triq Filippo Zammit\nQormi QRD1620'
        )
        self.assertEqual(rows, ['57 Triq Filippo Zammit, Qormi, QRD 1620'])
        self.assertEqual(fields[0]['locality'], 'Qormi')

    def test_groups_name_flat_and_bracketed_locality_correction(self):
        rows, fields = parse_shortcut_text(
            'TO\nAlex Sample\n131 FL 1\n24 Triq il-Kampjun Gzira [Il-Gzira] -'
        )
        self.assertEqual(rows, ['131 FL 1, 24 Triq il-Kampjun, Gzira'])
        self.assertEqual(fields[0], {
            'recipient': 'Alex Sample',
            'street': '131 FL 1, 24 Triq il-Kampjun',
            'locality': 'Gzira',
            'postcode': '',
        })

    def test_keeps_other_stop_lines_in_their_original_order(self):
        rows, fields = parse_shortcut_text(
            'TEST STOP ONE\n12 Triq il-Kbira\nQormi\nTEST STOP TWO'
        )
        self.assertEqual(rows, ['12 Triq il-Kbira, Qormi', 'TEST STOP TWO'])
        self.assertEqual(fields[0]['recipient'], 'TEST STOP ONE')

    def test_does_not_split_a_street_named_after_a_locality(self):
        rows, fields = parse_shortcut_text('Triq San Ġwann')
        self.assertEqual(rows, ['Triq San Ġwann'])
        self.assertEqual(fields[0]['street'], 'Triq San Ġwann')
        self.assertEqual(fields[0]['locality'], '')

    def test_rejects_excessive_or_overlong_shortcut_text(self):
        with self.assertRaisesRegex(ValueError, 'too many or overly long'):
            parse_shortcut_text('\n'.join('line' for _ in range(31)))
        with self.assertRaisesRegex(ValueError, 'too many or overly long'):
            parse_shortcut_text('x' * 241)


if __name__ == '__main__':
    unittest.main()
