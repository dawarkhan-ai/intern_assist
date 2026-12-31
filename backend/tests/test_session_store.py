import unittest
from unittest.mock import patch

from app.services.session_store import (
    AWAITING_MANUAL_ACTION,
    CANCELLED,
    COMPLETED,
    RESUMED,
    SUBMITTED,
    SessionStore,
)


class SessionStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()
        self.mirror = patch.object(self.store, "_mirror")
        self.mirror.start()
        self.addCleanup(self.mirror.stop)
        self.session_id = self.store.create_session("https://example.com/job")["id"]

    def test_cancel_publishes_status_before_waking_runner(self):
        self.store.pause_for_manual_action(self.session_id, "Review")
        observed = []
        store = self.store
        session_id = self.session_id

        class ObservingEvent:
            def set(self):
                observed.append(store.get_session(session_id)["status"])

        self.store._resume_events[session_id] = ObservingEvent()
        result = self.store.cancel_session(session_id)
        self.assertEqual(observed, [CANCELLED])
        self.assertEqual(result["status"], CANCELLED)
        self.assertEqual(self.store.get_session(session_id)["status"], CANCELLED)

    def test_cancel_does_not_change_completed_session(self):
        self.store.update_session(self.session_id, status=COMPLETED)
        result = self.store.cancel_session(self.session_id)
        self.assertEqual(result["status"], COMPLETED)

    def test_cancelled_session_cannot_resume(self):
        self.store.update_session(self.session_id, status=AWAITING_MANUAL_ACTION)
        self.store.cancel_session(self.session_id)
        with self.assertRaises(ValueError):
            self.store.resume_session(self.session_id)

    def test_auto_resume_marks_submit_only_when_submit_click_was_observed(self):
        self.store.pause_for_manual_action(self.session_id, "Review and submit")
        self.store.auto_resume_session(self.session_id, submitted=False)
        self.assertEqual(self.store.wait_for_resume(self.session_id, 0), RESUMED)

        self.store.pause_for_manual_action(self.session_id, "Review and submit")
        self.store.auto_resume_session(self.session_id, submitted=True)
        self.assertEqual(self.store.wait_for_resume(self.session_id, 0), SUBMITTED)


if __name__ == "__main__":
    unittest.main()
