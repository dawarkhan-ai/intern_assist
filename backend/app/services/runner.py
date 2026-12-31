"""End-to-end application orchestration.

    run_job_application(url, session_id=None, logger=None, user_id=None)

Flow:

    1. Setup          open the job page in Chrome (visible window)
    2. Job details    jd_scrap → jd_parse (title, description, Apply button)
    3. Data           the logged-in user's structured profile and resume
                      PDF from PostgreSQL (storage.py)
    4. Eligibility    local AI check — the prompt goes to the user's
                      BROWSER (AI bridge) and runs on THEIR OWN Ollama.
                      Stops when not eligible; the verdict is persisted
                      as an AIEvaluation.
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
import socket
import time

from playwright.sync_api import sync_playwright

from app.db import repository as db_service
from app.services import storage
from app.core.config import (
    AUTO_CONTINUE_SHARED_BROWSER,
    HEADLESS_BROWSER,
    MANUAL_PAUSE_TIMEOUT_SECONDS,
    MAX_APPLICATION_PAGES,
    REMOTE_BROWSER_CONTROL,
)
from app.core.logging_utils import get_logger
from app.services.interaction_watch import ManualActionWatcher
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
#   --enable-smooth-scrolling             THE FIX (hanging scroll in the
#                                        shared/live browser): without it
#                                        Chrome on Linux scrolls in fixed
#                                        line-jumps, and over VNC every
#                                        jump waits a network round-trip —
#                                        the stream looked like it hung
#                                        between steps. Animated scrolling
#                                        turns those jumps into a steady
#                                        flow the viewer can follow.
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
    "--enable-smooth-scrolling",
]


def _pick_free_port() -> int | None:
    """A free localhost port for Chrome's remote-debugging CDP endpoint
    (used by the auto-continue watcher). Best-effort — None means "no
    watcher", the run then simply uses the manual Resume button."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]
    except OSError:
        return None


def _make_interact_cb(session_id: str, cdp_port: int | None):
    """Build the callback handed to run_application_flow: the pause is
    recorded on the session and the runner thread waits for the user to
    resume (or cancel) it through the API.

    NEW — auto-continue: with a CDP port, a ManualActionWatcher observes
    the shared browser during the pause. When the user's Next/Submit
    click or page change is detected, the watcher resumes the session
    by itself — pressing Resume is only the manual fallback. The callback
    returns "submit" only when the watcher observed that specific click.
    """
    def interact(message: str) -> str | None:
        store.pause_for_manual_action(session_id, message)
        logger.info("Manual action needed (session %s): %s", session_id, message)
        watcher = None
        if cdp_port is not None:
            watcher = ManualActionWatcher(session_id, cdp_port)
            watcher.start()
        try:
            outcome = store.wait_for_resume(
                session_id, timeout=MANUAL_PAUSE_TIMEOUT_SECONDS
            )
        finally:
            if watcher is not None:
                watcher.stop()
        if outcome == CANCELLED:
            raise ApplicationCancelled("Cancelled by user.")
        if outcome == TIMEOUT:
            raise ApplicationCancelled(
                f"No manual action within {MANUAL_PAUSE_TIMEOUT_SECONDS}s — "
                "run aborted."
            )
        return watcher.action if watcher is not None else None
    return interact


def _close_quietly(resource, label: str) -> None:
    """Best-effort close — one closer failing must not hide the next."""
    if resource is None:
        return
    try:
        resource.close()
    except Exception as exc:  # noqa: BLE001 — cleanup must never raise
        logger.warning("Could not close %s: %s", label, exc)


def _switch_to_application_page(
    context, page, logger, original_url=None, apply_clicked=True
):
    """After the Apply click the application form often opens in a NEW
    tab (``target="_blank"`` / window.open). Wait for delayed pop-ups
    instead of scraping the job listing after a short fixed delay.
    """
    if not apply_clicked:
        return page
    new_page = None
    for _ in range(40):
        try:
            pages = context.pages
        except Exception:  # noqa: BLE001
            return page

        for candidate in reversed(pages):
            if candidate is page:
                continue
            try:
                url = (candidate.url or "").strip()
            except Exception:  # noqa: BLE001 — tab may be closing
                continue
            if url and not url.startswith("about:"):
                new_page = candidate
                break

        if new_page is not None:
            break
        try:
            if original_url and page.url != original_url:
                return page
        except Exception:  # noqa: BLE001 — original tab may be closing
            pass
        try:
            page.wait_for_timeout(250)
        except Exception:  # noqa: BLE001 — page may be mid-navigation
            time.sleep(0.25)

    if new_page is None:
        return page  # same-tab navigation or an in-page application form

    try:
        new_page.wait_for_load_state("domcontentloaded", timeout=20000)
    except Exception:  # noqa: BLE001 — slow portal, continue anyway
        pass

    logger.info(
        "Apply opened a new tab — continuing the application there: %s",
        new_page.url,
    )
    return new_page


def run_job_eligibility_check(
    url: str,
    session_id: str | None = None,
    logger=None,
    user_id: str | None = None,
    eligibility_model: str | None = None,
) -> dict:
    """Job Queue stage: scrape a job URL, run AI eligibility checking
    via the user's browser AI bridge, record the evaluation, and return
    the result without opening the application form."""
    logger = logger or get_logger()
    if user_id is None:
        raise ValueError(
            "user_id is required — eligibility checks read the logged-in "
            "user's profile from the database.")

    def _check_cancelled() -> None:
        if session_id and store.is_cancelled(session_id):
            raise ApplicationCancelled("Cancelled by user.")

    chosen_elig_model = eligibility_model or "qwen3.5:2b-q4_K_M"
    summary: dict = {
        "url": url,
        "stage": "job_queue",
        "eligible": None,
        "matching_score": None,
        "reason": None,
        "pages_filled": 0,
        "final_review": False,
    }

    if session_id:
        store.update_session(
            session_id, status=RUNNING, message="Opening job page for eligibility check…"
        )

    try:
        with sync_playwright() as p:
            browser = None
            context = None
            try:
                try:
                    browser = p.chromium.launch(
                        channel="chrome",
                        headless=True,
                        args=list(_BROWSER_LAUNCH_ARGS),
                    )
                except Exception:
                    browser = p.chromium.launch(
                        headless=True,
                        args=list(_BROWSER_LAUNCH_ARGS),
                    )
                context = browser.new_context(no_viewport=True)
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                _check_cancelled()

                raw_web_data = jd_scrap(page)
                web_data = jd_parse(page, raw_web_data)
                if session_id:
                    store.update_session(
                        session_id, message="Job page scraped — checking eligibility…"
                    )
                _check_cancelled()

                candidate_profile = storage.load_candidate_profile(user_id=user_id)
                eligibility_result = check_eligibility(
                    json.dumps(web_data, indent=4),
                    json.dumps(candidate_profile, indent=4),
                    logger,
                    model=chosen_elig_model,
                    session_id=session_id,
                )
                # Persist the AI verdict (never raises; skipped silently
                # when Neon is unavailable). A SKIPPED verdict must be
                # stored as eligible=NULL ("the gate never ran"), not as
                # eligible=true — GET /me/evaluations used to show
                # AI-unavailable checks as a pass.
                db_service.record_evaluation(
                    user_id, session_id, url, chosen_elig_model,
                    (
                        {**eligibility_result, "eligible": None}
                        if isinstance(eligibility_result, dict)
                        and eligibility_result.get("skipped")
                        else eligibility_result
                    ),
                )
                _check_cancelled()

                eligible = bool(
                    eligibility_result and eligibility_result.get("eligible")
                )
                skipped = bool(
                    eligibility_result and eligibility_result.get("skipped")
                )
                summary["eligible"] = eligible
                summary["skipped"] = skipped
                summary["matching_score"] = (
                    eligibility_result.get("matching_score")
                    if isinstance(eligibility_result, dict)
                    else None
                )
                summary["reason"] = (
                    eligibility_result.get("reason")
                    if isinstance(eligibility_result, dict)
                    else None
                )
                summary["stopped"] = (
                    "skipped"
                    if skipped
                    else (None if eligible else "not_eligible")
                )

                if session_id:
                    # A skipped check (local AI unavailable) must be honest
                    # about it: it is NOT a pass through the filter, the
                    # job is not auto-forwarded to the Application Queue.
                    if skipped:
                        msg = (
                            "Eligibility check skipped — local AI "
                            "unavailable. Review this job and forward it "
                            "manually if you want to apply."
                        )
                    elif eligible and summary["matching_score"] is not None:
                        msg = (
                            f"Eligible (score {summary['matching_score']}/100)"
                            " — ready for Application Queue."
                        )
                    elif eligible:
                        msg = "Eligible — ready for Application Queue."
                    else:
                        msg = (
                            f"Not eligible: "
                            f"{summary['reason'] or 'did not pass filter'}"
                        )
                    store.update_session(
                        session_id,
                        status=COMPLETED,
                        message=msg,
                        result=summary,
                    )
                return summary
            finally:
                _close_quietly(context, "browser context")
                _close_quietly(browser, "browser")
    except ApplicationCancelled:
        if session_id:
            store.update_session(session_id, status=CANCELLED, message="Cancelled.")
        raise
    except Exception as exc:
        logger.exception("Job Queue check failed for %s: %s", url, exc)
        if session_id:
            store.update_session(
                session_id, status=FAILED, message=str(exc), error=str(exc)
            )
        raise


def run_job_application(url: str, session_id: str | None = None,
                        logger=None, user_id: str | None = None,
                        eligibility_model: str | None = None,
                        field_matching_model: str | None = None,
                        skip_eligibility: bool = False) -> dict:
    """Run the full scrape → eligibility → apply flow for one job URL.

    Returns a summary dict. Progress (and pauses) are reported to the
    session store when ``session_id`` is given. ``user_id`` is required —
    the candidate data comes from that user's database rows. Raises on
    failure (the caller records the error).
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
    # NEW — auto-continue: launch Chrome with a private CDP endpoint so
    # the ManualActionWatcher can observe the shared browser during
    # manual pauses (None when the feature is off → manual Resume only).
    cdp_port = None
    if session_id and AUTO_CONTINUE_SHARED_BROWSER:
        cdp_port = _pick_free_port()
    if session_id:
        interact_cb = _make_interact_cb(session_id, cdp_port)

    summary = {"url": url, "eligible": None, "pages_filled": 0,
               "final_review": False, "submitted": False}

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
                                     f"{', '.join(missing)}. Deploy the "
                                     "backend with docker-compose (see "
                                     "docker-compose.yml) to enable it; "
                                     "the run continues with a local "
                                     "browser window."),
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
            # A headless Chrome (chrome-headless-shell) never opens a real
            # X window — the VNC stream would show an empty black screen
            # while the automation happily fills forms. Whenever the VNC
            # share is up the browser MUST be headed, whatever
            # HEADLESS_BROWSER says.
            headed = not HEADLESS_BROWSER or vnc_handle is not None
            # Per-run launch args: the base flags plus the watcher's CDP
            # endpoint (localhost-only, inside the run's own browser).
            launch_args = list(_BROWSER_LAUNCH_ARGS)
            if cdp_port is not None:
                launch_args.append(f"--remote-debugging-port={cdp_port}")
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
                        headless=not headed,
                        args=launch_args,
                        env=launch_env,
                    )
                    logger.info("Browser: Google Chrome.")
                except Exception:
                    browser = p.chromium.launch(
                        headless=not headed,
                        args=launch_args,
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
                # domcontentloaded instead of the default 'load': heavy
                # job boards keep trackers/ads loading for minutes and
                # the run timed out before the form even appeared.
                page.goto(url, wait_until="domcontentloaded",
                          timeout=60000)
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

                # 3. Candidate data — storage layer (Neon per-user profile_* tables)
                candidate_profile = storage.load_candidate_profile(
                    user_id=user_id)
                logger.info("Candidate profile fetched successfully.")

                # 4. Eligibility check (skipped when coming from the Job Queue
                #    into the Application Queue, which only clicks Apply and
                #    fills the application form).
                chosen_elig_model = eligibility_model or "qwen3.5:2b-q4_K_M"
                chosen_fm_model = field_matching_model or "qwen3.5:2b-q4_K_M"
                if skip_eligibility:
                    summary["eligible"] = True
                    summary["stage"] = "application_queue"
                    logger.info("Skipping eligibility check (Application Queue mode).")
                else:
                    if session_id:
                        store.update_session(
                            session_id, message="Checking eligibility (local AI via your browser)…"
                        )
                    logger.info("Checking eligibility…")
                    eligibility_result = check_eligibility(
                        json.dumps(web_data, indent=4),
                        json.dumps(candidate_profile, indent=4),
                        logger,
                        model=chosen_elig_model,
                        session_id=session_id,
                    )
                    logger.info("Eligibility check done.")

                    # Persist the AI verdict (never raises; skipped silently
                    # when Neon is unavailable). A SKIPPED verdict is stored as
                    # eligible=NULL — the gate never actually ran.
                    db_service.record_evaluation(
                        user_id, session_id, url, chosen_elig_model,
                        (
                            {**eligibility_result, "eligible": None}
                            if isinstance(eligibility_result, dict)
                            and eligibility_result.get("skipped")
                            else eligibility_result
                        ),
                    )

                    _check_cancelled()
                    summary["eligible"] = bool(
                        eligibility_result and eligibility_result.get("eligible")
                    )
                    summary["skipped"] = bool(
                        eligibility_result and eligibility_result.get("skipped")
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
                listing_url = page.url
                clicked = click_apply_button(page, web_data["apply_actions"])
                manual_apply_action = None
                if clicked:
                    logger.info("Apply button clicked.")
                else:
                    logger.warning(
                        "Apply button not found/clickable — handing over to "
                        "the user."
                    )
                    if interact_cb is not None:
                        manual_apply_action = interact_cb(
                            "The Apply button could not be clicked "
                            "automatically. Click it yourself in the browser "
                            "window, then press Resume."
                        )

                # The form may open in a new tab — follow it. Remember
                # the LISTING page so the application flow never
                # "follows" back onto it (that was why the first
                # application page never got filled).
                listing_page = page
                page = _switch_to_application_page(
                    context, page, logger,
                    original_url=listing_url,
                    apply_clicked=(
                        clicked or manual_apply_action is not None
                    ),
                )

                # The resume PDF (user's stored BYTEA version when user_id is
                # given, legacy file otherwise) is only needed when a form has
                # an upload widget; a missing PDF must not kill runs that
                # never upload it.
                try:
                    resume_path = str(storage.resume_pdf_path(user_id=user_id))
                except (storage.StorageError, OSError) as exc:
                    # StorageError AND plain OSError: the cache write can
                    # fail with one too, and a missing PDF must not kill
                    # runs that never upload it.
                    logger.warning("%s — resume upload will be skipped.", exc)
                    resume_path = None
                submitted = run_application_flow(
                    page,
                    candidate_profile,
                    logger,
                    resume_path=resume_path,
                    max_pages=MAX_APPLICATION_PAGES,
                    interact_cb=interact_cb,
                    model=chosen_fm_model,
                    context=context,
                    listing_page=listing_page,
                    session_id=session_id,
                    # NEW — honour a cancel while the flow is ACTIVELY
                    # filling: before, is_cancelled was only checked at
                    # stage boundaries, so a cancel during a multi-page
                    # fill kept clicking Next through the whole form.
                    cancel_check=(
                        (lambda: store.is_cancelled(session_id))
                        if session_id else None
                    ),
                )
                summary["submitted"] = submitted
                summary["final_review"] = True
                if not submitted:
                    raise RuntimeError(
                        "Application flow stopped before a Submit button click "
                        "was detected."
                    )
                logger.info("Application Submit click detected.")

            finally:
                # 6. Resources cleanup — EVERY exit path (success, cancel,
                #    timeout, error) closes the context AND the browser.
                #    Before, only the success path closed the context and
                #    the Chrome window stayed open after the submit.
                _close_quietly(context, "browser context")
                _close_quietly(browser, "browser")
                # The session's VNC pair goes down with the browser —
                # UNCONDITIONALLY (not only when this run started it):
                # the API's self-heal path (browser_router) can start a
                # pair AFTER start_session_vnc() returned None, and that
                # pair would otherwise leak its Xvfb/x11vnc processes and
                # reserve the display number forever. Tearing down a
                # session without a pair is a no-op. A still-open noVNC
                # view in the frontend simply sees the stream end (and
                # the run is terminal in the store).
                if session_id:
                    vnc_manager.stop_session_vnc(session_id)

        if session_id:
            store.update_session(
                session_id,
                status=COMPLETED,
                message="Application Submit button clicked — check the portal confirmation.",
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
