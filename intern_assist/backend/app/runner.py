"""End-to-end application orchestration.

    run_job_application(url, session_id=None, logger=None, user_id=None)

Flow:

    1. Setup          open the job page in Chrome (visible window)
    2. Job details    jd_scrap → jd_parse (title, description, Apply button)
    3. Data           load resume.json + candidate_profile.json (storage.py;
                      NEW: per-user rows from Neon when user_id is given)
    4. Eligibility    local AI check via Ollama (stop when not eligible;
                      NEW: the verdict is persisted as an AIEvaluation)
    5. Application    click Apply, then walk page by page, filling fields.
                      Whenever the flow needs a human (manual fields,
                      final Submit review) the session goes to
                      ``awaiting_manual_action`` and the thread blocks
                      until POST /applications/{id}/resume. The tool
                      still never submits by itself.

CHANGED (Neon integration):
* ``user_id``: candidate data is loaded for that user from Neon (the
  legacy data/ files are the fallback), the resume PDF for upload
  widgets comes from the user's stored BYTEA version, and every
  eligibility verdict is written to ``ai_evaluations``.
* The session store mirrors run progress into ``application_history``
  automatically; nothing extra to call here.
"""

import json

from playwright.sync_api import sync_playwright

from app import db_service, storage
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


logger = get_logger()


class ApplicationCancelled(Exception):
    """Raised when a run is cancelled or its manual-action wait times out."""


def _make_interact_cb(session_id: str):
    """Build the callback handed to run_application_flow: the pause is
    recorded on the session and the runner thread waits for the user to
    resume (or cancel) it through the API.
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
                        logger=None, user_id: str | None = None) -> dict:
    """Run the full scrape → eligibility → apply flow for one job URL.

    Returns a summary dict. Progress (and pauses) are reported to the
    session store when ``session_id`` is given; without a session id it
    behaves like the CLI runner. With ``user_id`` the candidate data
    comes from that user's Neon rows.
    Raises on failure (the caller records the error).
    """
    logger = logger or get_logger()

    def _check_cancelled() -> None:
        if session_id and store.is_cancelled(session_id):
            raise ApplicationCancelled("Cancelled by user.")

    if session_id:
        store.update_session(session_id, status=RUNNING,
                             message="Starting browser…")

    summary = {"url": url, "eligible": None, "pages_filled": 0,
               "final_review": False}

    try:
        with sync_playwright() as p:
            # 1. Setup — visible Chrome window: the user has to complete
            #    manual fields and click the final Submit themselves.
            #    `channel="chrome"` needs a real Google Chrome install; if
            #    it is missing, fall back to Playwright's bundled Chromium
            #    so the tool still runs out of the box.
            #
            #    LAG FIXES: first-run Chrome variants (first-run wizards,
            #    default-browser prompts, background restore, crash
            #    restore bubbles) used to delay/partially render the
            #    window; the args below skip them. A real window size
            #    (no_viewport) avoids the 1280x720 letterboxed window
            #    that looked "not opened properly".
            launch_args = [
                "--start-maximized",
                "--disable-notifications",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-session-crashed-bubble",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                "--password-store=basic",
                "--disable-blink-features=AutomationControlled",
            ]
            try:
                browser = p.chromium.launch(
                    channel="chrome",
                    headless=HEADLESS_BROWSER,
                    args=launch_args,
                )
                logger.info("Browser: Google Chrome.")
            except Exception:
                browser = p.chromium.launch(
                    headless=HEADLESS_BROWSER,
                    args=launch_args,
                )
                logger.info(
                    "Google Chrome not found — using bundled Chromium."
                )
            context = browser.new_context(
                no_viewport=not HEADLESS_BROWSER,
                viewport=(1920, 1080) if HEADLESS_BROWSER else None,
                locale="en-IN",
            )
            context.set_default_timeout(20000)
            context.set_default_navigation_timeout(60000)
            page = context.new_page()

            # domcontentloaded returns control as soon as the DOM is
            # interactive; the old default ("load") blocked on every
            # heavy/slow asset and made the run feel like the browser
            # never opened. The optional "load" settle below is capped.
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
            except Exception:
                logger.warning(
                    "Initial navigation slow — continuing with what "
                    "loaded so far."
                )
            try:
                page.wait_for_load_state("load", timeout=15000)
            except Exception:
                pass
            _check_cancelled()

            # 2. Job details — scrape and parse the job post.
            raw_web_data = jd_scrap(page)
            logger.info("Raw web data scraped.")

            web_data = jd_parse(page, raw_web_data)
            logger.info("Web data parsed.")
            if session_id:
                store.update_session(
                    session_id, message="Job page scraped and parsed."
                )

            _check_cancelled()

            # 3. Candidate data — storage layer (Neon per-user rows with
            #    the legacy data/ files as fallback).
            resume_data = storage.load_resume(user_id=user_id)
            logger.info("Resume fetched successfully.")

            candidate_profile = storage.load_candidate_profile(user_id=user_id)
            logger.info("Candidate profile fetched successfully.")

            # 4. Eligibility check via the local AI model.
            if session_id:
                store.update_session(
                    session_id, message="Checking eligibility (local AI)…"
                )
            logger.info("Checking eligibility…")
            eligibility_result = check_eligibility(
                json.dumps(web_data, indent=4),
                json.dumps(resume_data, indent=4),
                json.dumps(candidate_profile, indent=4),
                logger,
                model=OLLAMA_MODEL,
            )
            logger.info("Eligibility check done.")

            # NEW — persist the AI verdict (never raises; skipped silently
            # when Neon is unavailable).
            db_service.record_evaluation(
                user_id, session_id, url, OLLAMA_MODEL, eligibility_result,
            )

            _check_cancelled()
            summary["eligible"] = bool(
                eligibility_result and eligibility_result.get("eligible")
            )

            if not summary["eligible"]:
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

            logger.info("Applying application form…")
            if session_id:
                store.update_session(
                    session_id, message="Clicking the Apply button…"
                )

            # 5. Application — click Apply, then walk the form pages.
            click_apply_button(page, web_data["apply_actions"])
            logger.info("Apply button clicked.")

            # The resume PDF (user's stored BYTEA version when user_id is
            # given, legacy file otherwise) is only needed when a form has
            # an upload widget; a missing PDF must not kill runs that
            # never upload it.
            try:
                resume_path = str(storage.resume_pdf_path(user_id=user_id))
            except storage.StorageError as exc:
                logger.warning("%s — resume upload will be skipped.", exc)
                resume_path = None
            run_application_flow(
                page,
                resume_data,
                candidate_profile,
                logger,
                resume_path=resume_path,
                max_pages=MAX_APPLICATION_PAGES,
                interact_cb=_make_interact_cb(session_id) if session_id else None,
                model=OLLAMA_MODEL,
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
# CLI mode — for local testing without the API server.
# ---------------------------------------------------------------
def main() -> None:
    url = input("Enter Application URL: ")
    run_job_application(url)
    print("Run finished.")


if __name__ == "__main__":
    from app.logging_utils import setup_logging

    setup_logging()
    try:
        main()
    except ApplicationCancelled as exc:
        print(f"Stopped: {exc}")
    except Exception as exc:  # noqa: BLE001 — CLI behaviour
        print("Exception caught:", exc)
