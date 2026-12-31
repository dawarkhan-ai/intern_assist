import unittest

from app.services.interaction_watch import _submit_was_clicked


class InteractionWatchTests(unittest.TestCase):
    def test_navigation_action_is_not_a_submit(self):
        current = {
            "https://example.test/apply": '{"clicks": 1, "submitClicks": 0}',
        }
        baseline = {
            "https://example.test/apply": '{"clicks": 0, "submitClicks": 0}',
        }
        self.assertFalse(_submit_was_clicked(current, baseline))

    def test_submit_click_is_detected_across_a_page_change(self):
        current = {
            "https://example.test/confirmation":
                '{"clicks": 0, "submitClicks": 1}',
        }
        baseline = {
            "https://example.test/apply": '{"clicks": 2, "submitClicks": 0}',
        }
        self.assertTrue(_submit_was_clicked(current, baseline))


if __name__ == "__main__":
    unittest.main()
