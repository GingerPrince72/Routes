"""Regression tests for the browser location trust boundary."""

import unittest

from current_location import normalise_location_result


class CurrentLocationResultTests(unittest.TestCase):
    NOW = 1_800_000_000
    FIX = {
        "status": "success",
        "latitude": 35.9,
        "longitude": 14.5,
        "accuracy": 19,
        "timestamp": NOW * 1000,
    }

    def test_initial_render_does_not_produce_a_location(self):
        self.assertIsNone(normalise_location_result(None, now=self.NOW))

    def test_valid_fresh_fix_is_accepted_and_unknown_fields_discarded(self):
        actual = normalise_location_result({**self.FIX, "extra": "ignore"}, now=self.NOW)
        self.assertEqual(self.FIX, actual)

    def test_invalid_fixes_are_rejected(self):
        bad = (
            ("latitude", 91), ("latitude", float("nan")), ("latitude", True),
            ("longitude", 181), ("longitude", "14.5"),
            ("accuracy", -1), ("accuracy", float("inf")),
            ("timestamp", self.FIX["timestamp"] - 121_000),
            ("timestamp", self.FIX["timestamp"] + 121_000),
        )
        for field, value in bad:
            with self.subTest(field=field, value=value):
                actual = normalise_location_result({**self.FIX, field: value}, now=self.NOW)
                self.assertEqual(("error", "invalid"), (actual["status"], actual["code"]))

    def test_error_message_is_selected_by_known_code_not_client_text(self):
        actual = normalise_location_result(
            {"status": "error", "code": "denied", "message": "injected message"}
        )
        self.assertEqual("denied", actual["code"])
        self.assertNotIn("injected message", actual["message"])
        invalid = normalise_location_result({"status": "error", "code": []})
        self.assertEqual("invalid", invalid["code"])


if __name__ == "__main__":
    unittest.main()
