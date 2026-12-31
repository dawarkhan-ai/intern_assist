import unittest

from app.services.interaction_watch import _submit_clicks_of


class InteractionWatchTests(unittest.TestCase):
    def test_submit_click_count_is_read_from_page_fingerprint(self):
        self.assertEqual(_submit_clicks_of('{"submitClicks": 1}'), 1)
        self.assertEqual(_submit_clicks_of('{"clicks": 2}'), 0)
        self.assertEqual(_submit_clicks_of("not json"), 0)


if __name__ == "__main__":
    unittest.main()
