import unittest

from message_deduplication import claim_message_once


class MessageDeduplicationTests(unittest.TestCase):
    def test_claims_a_message_only_once(self):
        seen = {}
        self.assertTrue(claim_message_once(100, seen))
        self.assertFalse(claim_message_once(100, seen))

    def test_allows_different_messages(self):
        seen = {}
        self.assertTrue(claim_message_once(100, seen))
        self.assertTrue(claim_message_once(101, seen))

    def test_bounds_recent_message_history(self):
        seen = {}
        self.assertTrue(claim_message_once(100, seen, max_entries=2))
        self.assertTrue(claim_message_once(101, seen, max_entries=2))
        self.assertTrue(claim_message_once(102, seen, max_entries=2))
        self.assertEqual(list(seen), [101, 102])
        self.assertFalse(claim_message_once(102, seen, max_entries=2))
        self.assertTrue(claim_message_once(100, seen, max_entries=2))


if __name__ == "__main__":
    unittest.main()
