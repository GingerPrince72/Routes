import os
import unittest
from unittest.mock import patch

from PIL import Image

import photo_review_regions as scanner


class TrialScannerFallbackTests(unittest.TestCase):
    def test_trial_mode_uses_windows_ocr_when_node_reader_is_unavailable(self):
        expected = [scanner.Region('12 Sample Street, Qormi', 10, 8, 70, 30, 0)]
        photo = Image.new('RGB', (80, 40), 'white')
        with (
            patch.dict(os.environ, {'ROUTES96_TRIAL_MODE': '1'}),
            patch.object(scanner.sys, 'platform', 'win32'),
            patch.object(scanner, '_server_printed_regions',
                         side_effect=scanner.ScannerUnavailable('missing Node OCR package')),
            patch.object(scanner, '_windows_printed_regions', return_value=expected) as windows_ocr,
        ):
            actual = scanner._recognize_printed(photo)
        self.assertEqual(actual, expected)
        windows_ocr.assert_called_once()

    def test_trial_mode_still_reports_unavailable_when_fallback_fails(self):
        photo = Image.new('RGB', (80, 40), 'white')
        with (
            patch.dict(os.environ, {'ROUTES96_TRIAL_MODE': '1'}),
            patch.object(scanner.sys, 'platform', 'win32'),
            patch.object(scanner, '_server_printed_regions',
                         side_effect=scanner.ScannerUnavailable('missing Node OCR package')),
            patch.object(scanner, '_windows_printed_regions', return_value=[]),
        ):
            with self.assertRaises(scanner.ScannerUnavailable):
                scanner._recognize_printed(photo)


if __name__ == '__main__':
    unittest.main()
