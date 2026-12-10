"""End-to-end application orchestration — Step 7.

Ports the old top-level ``app/runner.py`` (which executed ``main()`` on
import and printed to the console) into an importable function:

    run_job_application(url, session_id=None, logger=None)

Flow (same stages as before, now with session progress):

    1. Setup          open the job page in Chrome (visible window)
    2. Job details    jd_scrap → jd_parse (title, description, Apply button)
    3. Data           load resume.json + candidate_profile.json (storage.py)
    4. Eligibility    local AI check via Ollama (stop when not eligible)
    5. Application    click Apply, then walk page by page, filling fields.
                      Whenever the flow needs a human (manual fields,
                      final Submit review) the session goes to
                      ``awaiting_manual_action`` and the thread blocks
                      until POST /applications/{id}/resume — Step 5
                      integration with session_store. The tool still
                      never submits by itself.
"""

import json

from playwright.sync_api import sync_playwright

from app import storage
from app.config import (
    HEADLESS_BROWSER,
    MANUAL_PAUSE_TIMEOUT_SECONDS,
    MAX_APPLICATION_PAGES,
    OLLAMA_MODEL,
)
from app.logging_utils import get_logger
from app.session_store import (
    AWAITING_MANUAL_ACTION,
    CANCELLED,
    COMPLETED,
    FAILED,
    RUNNING,
    TIMEOUT,
    TERMINAL_STATUSES,
    store,
)
from app.automation.job_details import jd_scrap, jd_parse, check_eligibility
from app.automation.application import click_apply_button, run_application_flow


class ApplicationCancelled(Exception):
    """Raised when a run is cancelled or its manual-action wait times out."""


def _make_interact_cb(session_id: str):
    """Build the callback handed to run_application_flow.

    The old flow paused with ``input()`` on the console; in the backend
    the pause is recorded on the session and the runner thread waits for
    the user to resume (or cancel) it through the API.
    """
    def interact(message: str) -> None:
        store.pause_for_manual_action(session_id, message)
        logger.info("Manual action needed (session %s): %s", session_id, message)
        outcome = store.wait_for_resume(
            session_id, timeout=MANUAL_PAUSE_TIMEOUT_SECONDS
        )
        if outcome == CANCELLED:
            raise ApplicationCancelled("Cancelled by user.")
        if outcome == TIMEOUT:
            raise ApplicationCancelled(
                f"No manual action within {MANUAL_PAUSE_TIMEOUT_SECONDS}s — "
                "run aborted."
            )
    return interact


def run_job_application(url: str, session_id: str | None = None,
                        logger=None) -> dict:
    """Run the full scrape → eligibility → apply flow for one job URL.

    Returns a summary dict. Progress (and pauses) are reported to the
    session store when ``session_id`` is given, so the API can expose
    them; without a session id it behaves like the old CLI runner.
    Raises on failure (the caller records the error).
    """
    logger = logger or get_logger()

    if session_id:
        store.update_session(session_id, status=RUNNING,
                             message="Starting browser…")

    summary = {"url": url, "eligible": None, "pages_filled": 0,
               "final_review": False}

    try:
        with sync_playwright() as p:
            # 1. Setup — visible Chrome window: the user has to complete
            #    manual fields and click the final Submit themselves.
            browser = p.chromium.launch(
                channel="chrome",
                headless=HEADLESS_BROWSER,
            )
            context = browser.new_context()
            page = context.new_page()
            page.goto(url)

            # 2. Job details — scrape and parse the job post.
            raw_web_data = jd_scrap(page)
            logger.info("Raw web data is scrapped.")

            web_data = jd_parse(page, raw_web_data)
            logger.info("Web data is parsed.")
            if session_id:
                store.update_session(
                    session_id, message="Job page scraped and parsed."
                )

            # 3. Candidate data — storage layer (Step 3) replaces the
            #    old hardcoded user_config/ paths.
            resume_data = storage.load_resume()
            logger.info("Fetching resume is successfull.")

            candidate_profile = storage.load_candidate_profile()
            logger.info("Fetching candidate profile is successfull.")

            # 4. Eligibility check via the local AI model.
            if session_id:
                store.update_session(
                    session_id, message="Checking eligibility (local AI)…"
                )
            print("===================Checking Eligibility===================")
            eligible = check_eligibility(
                json.dumps(web_data, indent=4),
                json.dumps(resume_data, indent=4),
                json.dumps(candidate_profile, indent=4),
                logger,
                model=OLLAMA_MODEL,
            )
            logger.info("Eligibility checking is done successfully.")
            summary["eligible"] = bool(eligible)

            if eligible is None:
                # Not eligible — the checker already logged the reason.
                summary["stopped"] = "not_eligible"
                if session_id:
                    store.update_session(
                        session_id,
                        status=COMPLETED,
                        message="Not eligible — application stopped.",
                        result=summary,
                    )
                context.close()
                return summary

            print("===============Applying application form=====================")
            if session_id:
                store.update_session(
                    session_id, message="Clicking the Apply button…"
                )

            # 5. Application — click Apply, then walk the form pages.
            click_apply_button(page, web_data["apply_actions"])
            logger.info("Apply button clicked.")

            resume_path = str(storage.resume_pdf_path())
            # FIX-2 (carried over): the real PDF path is passed through,
            # so the resume-upload flow can trigger.
            run_application_flow(
                page,
                resume_data,
                candidate_profile,
                logger,
                resume_path=resume_path,
                max_pages=MAX_APPLICATION_PAGES,
                interact_cb=_make_interact_cb(session_id) if session_id else None,
            )
            summary["final_review"] = True
            logger.info("Application flow finished at the Submit step.")

            # 6. Resources cleanup.
            context.close()

        if session_id:
            store.update_session(
                session_id,
                status=COMPLETED,
                message="Form filled — final review and Submit are yours.",
                result=summary,
            )
        return summary

    except ApplicationCancelled as exc:
        # cancel_session() already left a terminal status; a timeout does
        # not — the session is still parked on awaiting_manual_action, so
        # mark it failed here (a dead thread must never look resumable).
        if (session_id
                and store.get_session(session_id)["status"] == AWAITING_MANUAL_ACTION):
            store.update_session(
                session_id,
                status=FAILED,
                error=str(exc),
                message=f"Run aborted: {exc}",
            )
        if session_id:
            store.update_session(session_id, result=summary)
        raise
    except Exception as exc:
        if (session_id
                and store.get_session(session_id)["status"] not in TERMINAL_STATUSES):
            store.update_session(
                session_id,
                status=FAILED,
                error=str(exc),
                message=f"Run failed: {exc}",
            )
        raise


# ---------------------------------------------------------------
# CLI mode — kept for local testing without the API server.
# The old runner.py executed this on import; it is now guarded.
# ---------------------------------------------------------------
def main() -> None:
    url = input("Enter Application URL: ")
    run_job_application(url)
    print("InternPilot AI completed 1 task.")


if __name__ == "__main__":
    from app.logging_utils import setup_logging

    setup_logging()
    try:
        main()
    except ApplicationCancelled as exc:
        print(f"Stopped: {exc}")
    except Exception as exc:  # noqa: BLE001 — same behaviour as the old CLI
        print("Exception caught:", exc)
