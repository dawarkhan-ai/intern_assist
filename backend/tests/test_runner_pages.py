import logging
import unittest

from app.services.runner import _switch_to_application_page


class FakePage:
    def __init__(self, url, context=None):
        self.url = url
        self.context = context
        self.waits = 0

    def wait_for_timeout(self, milliseconds):
        self.waits += 1
        if self.waits == 8 and self.context is not None:
            self.context.pages.append(
                FakePage("https://example.test/application")
            )

    def wait_for_load_state(self, _state, timeout=None):
        return None


class FakeContext:
    def __init__(self, pages):
        self.pages = pages
        for page in pages:
            page.context = self


class RunnerPageTests(unittest.TestCase):
    def test_waits_for_a_delayed_apply_popup(self):
        listing = FakePage("https://example.test/job")
        context = FakeContext([listing])

        form_page = _switch_to_application_page(
            context,
            listing,
            logging.getLogger("runner-page-test"),
            original_url=listing.url,
        )

        self.assertIsNot(form_page, listing)
        self.assertEqual(form_page.url, "https://example.test/application")
        self.assertGreaterEqual(listing.waits, 8)


if __name__ == "__main__":
    unittest.main()
