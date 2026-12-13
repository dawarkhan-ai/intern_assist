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

CHANGED (browser lifecycle — the three long-standing browser bugs):
* Launch flags (``--start-maximized``, ``--disable-dev-shm-usage``,
  ``--no-sandbox`` …) and ``no_viewport=True``: the window used to open
  half-drawn at a fixed 1280x720 and lag/freeze on Linux. NOTE the GPU
  flag was REMOVED: ``--disable-gpu`` forces CPU software rendering,
  which was the actual cause of the laggy, half-redrawn window on
  Linux/Chrome — the GPU path is left enabled now.
* ``context.close()`` AND ``browser.close()`` now run in a ``finally``
  on EVERY exit path (success, not-eligible, cancel, timeout, error) —
  before, only the success path closed the context and the Chrome
  window/process stayed open after the submit. A cancelled run ALSO
  exits for real now: applyer used to swallow the cancellation
  exception and pause again, so the browser was never closed.
* After the Apply click the form often opens in a NEW tab
  (``target="_blank"``). The flow used to keep scraping the original
  job-listing page, so the first application page never filled.
  ``_switch_to_application_page()`` picks the new tab up and continues
  there; a failed Apply click now pauses for the user instead of
  walking a page with no form.
"""

import json
import os

from playwright.sync_api import sync_playwright

from app.db import repository as db_service
from app.services import storage
from app.core.config import (
    HEADLESS_BROWSER,
    MANUAL_PAUSE_TIMEOUT_SECONDS,
    MAX_APPLICATION_PAGES,
    OLLAMA_MODEL,
    REMOTE_BROWSER_CONTROL,
)
from app.core.logging_utils import get_logger
from app.services.session_store import (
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
from app.automation.application.exceptions import ApplicationCancelled
from app.services.vnc_manager import vnc_manager
from app.services.frame_store import frame_store, capture_page_frame


logger = get_logger()


# Chrome flags for a stable, responsive automation window:
#   --start-maximized                    window opens full-size
#   --disable-dev-shm-usage             /dev/shm limits in containers
#                                        made pages lag/freeze
#   --no-sandbox                        mandatory in many containers/
#                                        CI sandboxes, else Chrome
#                                        renders blank/frozen
#   --no-first-run / --no-default-…      no first-run dialogs over the form
#   --disable-background-networking / --disable-sync
#                                        fewer competing requests → snappier
#   NOTE: no --disable-gpu — it forces software rendering and was the
#   real cause of the "laggy / half-drawn" window.
_BROWSER_LAUNCH_ARGS = [
    "--start-maximized",
    "--disable-dev-shm-usage",
    "--no-sandbox",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-networking",
    "--disable-sync",
]


def _make_interact_cb(session_id: str, page_slot=None):
    """Build the callback handed to run_application_flow: the pause is
    recorded on the session and the runner thread waits for the user to
    resume (or cancel) it through the API.

    With ``page_slot`` given (screenshot mode — hosts without VNC) the
    pause does not just block: it loops capturing a frame every ~2s, so
    the frontend's screenshot live view keeps updating while the
    automation waits. All Playwright calls stay on THIS thread (the
    runner's own) — the sync API forbids cross-thread use.
    """
    def interact(message: str) -> None:
        store.pause_for_manual_action(session_id, message)
        logger.info("Manual action needed (session %s): %s", session_id, message)
        page = page_slot[0] if page_slot is not None else None
        if page is None:
            outcome = store.wait_for_resume(
                session_id, timeout=MANUAL_PAUSE_TIMEOUT_SECONDS
            )
        else:
            outcome = _wait_with_frames(
                session_id, page)
        if outcome == CANCELLED:
            raise ApplicationCancelled("Cancelled by user.")
        if outcome == TIMEOUT:
            raise ApplicationCancelled(
                f"No manual action within {MANUAL_PAUSE_TIMEOUT_SECONDS}s — "
                "run aborted."
            )
    return interact


def _wait_with_frames(session_id: str, page) -> str:
    """Pause loop with live frames (screenshot mode): poll the session
    every ~2s (instead of one long blocking wait), capturing a frame on
    each tick. Ends with the same outcomes as wait_for_resume."""
    import time as _time
    deadline = _time.monotonic() + MANUAL_PAUSE_TIMEOUT_SECONDS
    while _time.monotonic() < deadline:
        capture_page_frame(session_id, page)
        outcome = store.poll_resume(session_id, timeout=2.0)
        if outcome is not None:
            return outcome
    return TIMEOUT


def _close_quietly(resource, label: str) -> None:
    """Best-effort close — one closer failing must not hide the next."""
    if resource is None:
        return
    try:
        resource.close()
    except Exception as exc:  # noqa: BLE001 — cleanup must never raise
        logger.warning("Could not close %s: %s", label, exc)


def _switch_to_application_page(context, page, logger):
    """After the Apply click the application form often opens in a NEW
    tab (``target="_blank"`` / window.open). The old flow kept scraping
    the ORIGINAL job-listing page, so the first application page never
    got filled. Give the tab a moment, pick it up (skipping blank
    pop-ups), wait for it to load and return the page to continue on.
    """
    try:
        page.wait_for_timeout(1500)
    except Exception:  # noqa: BLE001 — page may be mid-navigation
        pass

    try:
        pages = context.pages
    except Exception:  # noqa: BLE001
        return page

    others = [p for p in pages if p is not page]
    if not others:
        return page  # same-tab navigation (or overlay) — keep the page

    # Pick the NEWEST tab that is a real page (not about:blank and not a
    # still-blank pre-navigation popup). Iterating newest-first with a
    # small settle wait per candidate makes slow portals work too.
    new_page = None
    for candidate in reversed(others):
        try:
            candidate.wait_for_load_state(
                "domcontentloaded", timeout=8000)
        except Exception:  # noqa: BLE001 — slow portal, continue anyway
            pass
        url = (candidate.url or "").strip()
        if url and not url.startswith("about:"):
            new_page = candidate
            break

    if new_page is None:
        return page

    try:
        new_page.wait_for_load_state("domcontentloaded", timeout=20000)
    except Exception:  # noqa: BLE001 — slow portal, continue anyway
        pass

    logger.info(
        "Apply opened a new tab — continuing the application there: %s",
        new_page.url,
    )
    return new_page


def run_job_application(url: str, session_id: str | None = None,
                        logger=None, user_id: str | None = None) -> dict:
    """Run the full scrape → eligibility → apply flow for one job URL.

    Returns a summary dict. Progress (and pauses) are reported to the
    session store when ``session_id`` is given; without a session id it
    behaves like the CLI runner. ``user_id`` is required — the candidate
    data comes from that user's database rows (the legacy file fallback
    was removed). Raises on failure (the caller records the error).
    """
    logger = logger or get_logger()

    if user_id is None:
        raise ValueError(
            "user_id is required — application runs read the logged-in "
            "user's profile/resume from the database (no anonymous runs).")

    def _check_cancelled() -> None:
        if session_id and store.is_cancelled(session_id):
            raise ApplicationCancelled("Cancelled by user.")

    if session_id:
        store.update_session(session_id, status=RUNNING,
                             message="Starting browser…")

    interact_cb = None
    # Screenshot mode: the interact callback needs the page to capture
    # frames during the manual pause — but the page only exists AFTER the
    # browser launches, while the callback must be built before. A small
    # mutable holder bridges the two moments (the closure reads it late).
    page_slot: list = [None]
    if session_id:
        interact_cb = _make_interact_cb(session_id, page_slot)

    summary = {"url": url, "eligible": None, "pages_filled": 0,
               "final_review": False}

    try:
        with sync_playwright() as p:
            browser = None
            context = None
            # NEW — Remote Browser Control: bring up the per-session
            # virtual display + VNC server BEFORE the browser launches,
            # so Chrome renders inside that display from the first frame.
            # Returns None when the feature is unavailable/disabled —
            # then the run keeps the legacy local-window behaviour.
            vnc_handle = None
            if session_id and REMOTE_BROWSER_CONTROL:
                vnc_handle = vnc_manager.start_session_vnc(session_id)
                if vnc_handle is not None:
                    store.update_session(
                        session_id,
                        message=(f"Remote browser view ready — display "
                                 f":{vnc_handle.display} "
                                 f"({vnc_handle.width}x{vnc_handle.height})."),
                    )
                else:
                    # The share failed to come up — say WHY in the
                    # progress log (missing binaries / no free display)
                    # instead of the live view silently never appearing.
                    missing = vnc_manager.missing_vnc_binaries()
                    if missing:
                        store.update_session(
                            session_id,
                            message=("Live browser view unavailable — "
                                     f"missing on the server: "
                                     f"{', '.join(missing)}. Install "
                                     "xvfb + x11vnc to enable it; the run "
                                     "continues with a local browser "
                                     "window."),
                        )
                    else:
                        store.update_session(
                            session_id,
                            message=("Live browser view unavailable — "
                                     "no free X display on the server. "
                                     "The run continues with a local "
                                     "browser window."),
                        )
            # Chrome must "see" the virtual display: the env is copied
            # (NOT inherited os.environ mutation) per launch.
            launch_env = None
            if vnc_handle is not None:
                launch_env = {**os.environ,
                              "DISPLAY": f":{vnc_handle.display}"}
            # FALLBACK — screenshot frames: when the VNC share cannot run
            # on this host (Windows/macOS — Xvfb/x11vnc are Linux-only)
            # the live view is NOT silently missing. The runner thread
            # captures frames at key moments and during manual pauses
            # (see _make_interact_cb / _capture helpers) — Playwright's
            # sync API forbids capturing from any other thread.
            screenshot_mode = (session_id and vnc_handle is None
                               and REMOTE_BROWSER_CONTROL)
            # A headless Chrome (chrome-headless-shell) never opens a real
            # X window — the VNC stream would show an empty black screen
            # while the automation happily fills forms. Whenever the VNC
            # share is up the browser MUST be headed, whatever
            # HEADLESS_BROWSER says.
            headed = HEADLESS_BROWSER is False or vnc_handle is not None
            try:
                # 1. Setup — visible Chrome window: the user has to complete
                #    manual fields and click the final Submit themselves.
                #    With remote control enabled the "window" is the session's
                #    virtual display, mirrored to the user's browser via VNC.
                #    `channel="chrome"` needs a real Google Chrome install; if
                #    it is missing, fall back to Playwright's bundled Chromium
                #    so the tool still runs out of the box.
                try:
                    browser = p.chromium.launch(
                        channel="chrome",
                        headless=headed is False,
                        args=_BROWSER_LAUNCH_ARGS,
                        env=launch_env,
                    )
                    logger.info("Browser: Google Chrome.")
                except Exception:
                    browser = p.chromium.launch(
                        headless=headed is False,
                        args=_BROWSER_LAUNCH_ARGS,
                        env=launch_env,
                    )
                    logger.info(
                        "Google Chrome not found — using bundled Chromium."
                    )
                # no_viewport → the page renders in the real (maximized)
                # window. The old default 1280x720 viewport made the
                # browser look "half open" next to a maximized window.
                # (On a VNC display no_viewport would size the window to
                # the whole virtual screen — fine, that is what we want.)
                context = browser.new_context(no_viewport=True)
                page = context.new_page()
                # Screenshot fallback live view — only when there is no
                # VNC stream (Windows/macOS hosts) and the feature flag
                # is on. Frames are captured on THIS thread: the pause
                # loop inside interact_cb reads the page through
                # page_slot, plus a capture after each major step below.
                if screenshot_mode:
                    page_slot[0] = page
                    store.update_session(
                        session_id,
                        message=("Live browser view (screenshot mode) — "
                                 "frames refresh every ~2s on this host "
                                 "(no VNC). Control the real window "
                                 "locally."),
                    )
                # domcontentloaded instead of the default 'load': heavy
                # job boards keep trackers/ads loading for minutes and
                # the run timed out before the form even appeared.
                page.goto(url, wait_until="domcontentloaded",
                          timeout=60000)
                _check_cancelled()
                if screenshot_mode:
                    capture_page_frame(session_id, page)

                # 2. Job details — scrape and parse the job post.
                raw_web_data = jd_scrap(page)
                logger.info("Raw web data scraped.")
                if screenshot_mode:
                    capture_page_frame(session_id, page)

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

                candidate_profile = storage.load_candidate_profile(
                    user_id=user_id)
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
                    return summary

                logger.info("Applying application form…")
                if session_id:
                    store.update_session(
                        session_id, message="Clicking the Apply button…"
                    )

                # 5. Application — click Apply, then walk the form pages.
                #    A failed click must NOT be walked silently: the flow
                #    would scrape the job listing (no form) and the first
                #    application page never filled.
                clicked = click_apply_button(page, web_data["apply_actions"])
                if screenshot_mode:
                    capture_page_frame(session_id, page)
                if clicked:
                    logger.info("Apply button clicked.")
                else:
                    logger.warning(
                        "Apply button not found/clickable — handing over to "
                        "the user."
                    )
                    if interact_cb is not None:
                        interact_cb(
                            "The Apply button could not be clicked "
                            "automatically. Click it yourself in the browser "
                            "window, then press Resume."
                        )

                # The form may open in a new tab — follow it. Remember
                # the LISTING page so the application flow never
                # "follows" back onto it (that was why the first
                # application page never got filled).
                listing_page = page
                page = _switch_to_application_page(context, page, logger)
                if screenshot_mode:
                    capture_page_frame(session_id, page)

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
                    interact_cb=interact_cb,
                    model=OLLAMA_MODEL,
                    context=context,
                    listing_page=listing_page,
                )
                summary["final_review"] = True
                logger.info("Application flow finished at the Submit step.")

            finally:
                # 6. Resources cleanup — EVERY exit path (success, cancel,
                #    timeout, error) closes the context AND the browser.
                #    Before, only the success path closed the context and
                #    the Chrome window stayed open after the submit.
                _close_quietly(context, "browser context")
                _close_quietly(browser, "browser")
                # Screenshot mode: the run's browser is gone — drop the
                # stale frame so /frame 404s and the panel folds away.
                if screenshot_mode and session_id:
                    frame_store.pop(session_id)
                # NEW — the session's VNC pair goes down with the browser;
                # a still-open noVNC view in the frontend simply sees the
                # stream end (and the run is terminal in the store).
                if vnc_handle is not None:
                    vnc_manager.stop_session_vnc(session_id)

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
    from app.core.logging_utils import setup_logging

    setup_logging()
    try:
        main()
    except ApplicationCancelled as exc:
        print(f"Stopped: {exc}")
    except Exception as exc:  # noqa: BLE001 — CLI behaviour
        print("Exception caught:", exc)
