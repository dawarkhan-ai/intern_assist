import logging
import unittest
from unittest.mock import patch

from app.automation.application.applyer import run_application_flow


FINAL_PAGE = {
    "form_found": True,
    "fields": [],
    "buttons": {"next": [], "submit": [{"text": "Submit application"}]},
    "resume_upload": {},
}
CONFIRMATION_PAGE = {
    "form_found": False,
    "fields": [],
    "buttons": {"next": [], "submit": [], "other": []},
    "resume_upload": {},
}
FORM_PAGE = {
    "form_found": True,
    "fields": [],
    "buttons": {"next": [], "submit": [], "other": []},
    "resume_upload": {},
}


class ApplicationFlowTests(unittest.TestCase):
    def setUp(self):
        self.page = type("Page", (), {
            "is_closed": lambda _self: False,
        })()
        self.logger = logging.getLogger("application-flow-test")

    def _run(self, parsed_pages, interact_cb, fill_status=1, max_pages=3):
        with (
            patch(
                "app.automation.application.applyer.app_scrap",
                return_value={},
            ) as scrape,
            patch(
                "app.automation.application.applyer.app_parse",
                side_effect=parsed_pages,
            ),
            patch(
                "app.automation.application.applyer.rule_map",
                return_value=({"fields": []}, None),
            ),
            patch(
                "app.automation.application.applyer.merge",
                return_value={"fields": []},
            ),
            patch(
                "app.automation.application.applyer.fill",
                return_value=fill_status,
            ),
        ):
            result = run_application_flow(
                self.page,
                {},
                self.logger,
                interact_cb=interact_cb,
                max_pages=max_pages,
            )
        return result, scrape.call_count

    def test_transition_from_final_page_is_not_a_successful_submission(self):
        result, _ = self._run(
            [FINAL_PAGE],
            interact_cb=lambda _message: "page_changed",
            max_pages=1,
        )
        self.assertFalse(result)

    def test_submit_click_and_confirmation_complete_the_flow(self):
        result, scrapes = self._run(
            [FINAL_PAGE, CONFIRMATION_PAGE],
            interact_cb=lambda _message: "submit",
        )
        self.assertTrue(result)
        self.assertEqual(scrapes, 2)

    def test_page_change_repeats_scrape_and_fill(self):
        interactions = []

        def resume(message):
            interactions.append(message)
            return "page_changed"

        result, scrapes = self._run(
            [FORM_PAGE, FORM_PAGE],
            interact_cb=resume,
            fill_status=2,
            max_pages=2,
        )
        self.assertFalse(result)
        self.assertEqual(scrapes, 2)
        self.assertEqual(len(interactions), 2)


if __name__ == "__main__":
    unittest.main()
