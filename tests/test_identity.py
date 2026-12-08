import unittest

from slipbot.identity import canonical_selection, reference_ids_compatible


class WagerIdentityTests(unittest.TestCase):
    def test_game_total_team_order_has_one_identity(self):
        self.assertEqual(
            canonical_selection("u189.5 Sun/Mystics"),
            canonical_selection("u189.5 mystics/sun"),
        )

    def test_distinct_short_tickets_never_merge_as_ocr_drift(self):
        self.assertFalse(reference_ids_compatible("123456", "123457", allow_ocr_drift=True))

    def test_same_uuid_with_small_tail_ocr_error_can_merge_within_one_source(self):
        self.assertTrue(
            reference_ids_compatible(
                "5161fb93-8e13-11f1-9ad0-51eab3bc7e43",
                "5161fb93-8e13-11f1-9ad0-51eab3bc7e4",
                allow_ocr_drift=True,
            )
        )


if __name__ == "__main__":
    unittest.main()
