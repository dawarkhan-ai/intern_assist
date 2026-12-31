"""Main application flow.

Walks the application form page by page: scrape → parse → rule-map →
AI-map → fill, then click Next. It pauses for the human at the points
where automation must stop:

  - CLI mode  (interact_cb=None)  → console input()
  - API mode  (interact_cb given) → runner parks the session in
    "awaiting_manual_action" until POST /applications/{id}/resume
"""

from app.automation.application.app_scraper import app_scrap
from app.automation.application.app_parser import app_parse
from app.automation.application.rule_mapper import rule_map
from app.automation.application.ai_mapper import ai_map
from app.automation.application.filler import fill
from app.automation.application.exceptions import ApplicationCancelled
from app.services.session_store import SUBMITTED
from app.automation.application.app_utility import (
    click_next_button,
    merge,
    pick_visible_button,
)


def run_application_flow(page, candidate_profile, logger,
                         resume_path=None, max_pages=15,
                         interact_cb=None, model=None, context=None,
                         listing_page=None, session_id=None,
                         cancel_check=None):
    submit_observed = False

    def _pause(message):
        nonlocal submit_observed
        if interact_cb is not None:
            # Raises ApplicationCancelled on cancel/timeout — a cancelled
            # run must abort IMMEDIATELY so the runner's finally block
            # closes the browser instead of pausing again on the next
            # loop iteration (the old loop swallowed this and kept the
            # Chrome window open forever on a cancelled run).
            outcome = interact_cb(message)
            if outcome == SUBMITTED:
                submit_observed = True
            return outcome
        else:
            input(message)

    # Model for the AI field mapper (None = default qwen3.5:2b-q4_K_M).
    ai_model = model or "qwen3.5:2b-q4_K_M"

    # The ORIGINAL job-listing page — the form NEVER lives here once it
    # has moved to its own tab. When the caller (the runner, which just
    # clicked Apply and followed the new tab) passes the listing page
    # explicitly, use that. The fallback ``page`` is only correct when
    # the flow STARTS on the listing page (CLI/legacy path) — the
    # previous behaviour assumed exactly that and, on the API path where
    # the flow already starts ON the form tab, it marked the FORM tab as
    # the listing and then "followed" away to the real listing page: the
    # first application page never got filled.
    if listing_page is None:
        listing_page = page

    def _current_form_page():
        """Follow the form when it moves to a NEW tab/window.

        Some portals submit the form into a fresh tab on every step
        (target=submit / window.open). The old loop kept filling the
        ORIGINAL page — after the first submit nothing was filled
        anymore. Always re-resolve which page holds the form and switch
        to it before scraping.

        Identify the form tab by IDENTITY with the LISTING page (never
        fill there again), not by URL diffing — right after the Apply
        click a URL diff would point back at the listing page and the
        first application page never got filled.

        CLOSED tabs are skipped, and None is returned when the current
        page is closed too — a form tab that disappears mid-flow usually
        means the portal closed it right after the final Submit.
        """
        def _alive(pg):
            try:
                return pg is not None and not pg.is_closed()
            except Exception:  # noqa: BLE001 — page object already gone
                return False

        if context is None:
            return page if _alive(page) else None
        try:
            pages = context.pages
        except Exception:  # noqa: BLE001
            return page if _alive(page) else None
        if len(pages) < 2:
            return page if _alive(page) else None
        # The form page is the newest non-blank tab that is NOT the
        # original listing page (it stays open behind the form).
        for candidate in reversed(pages):
            if candidate is listing_page:
                continue
            if not _alive(candidate):
                continue
            url = (candidate.url or "").strip()
            if not url or url.startswith("about:"):
                continue
            if candidate is not page:
                logger.info("Form moved to another tab — following: %s", url)
            return candidate
        return page if _alive(page) else None

    # NEW — has any page of this flow shown a form so far? Used to tell
    # "the form disappeared" (the usual post-Submit confirmation, which
    # should FINISH the run) from "there was never a form here" (the
    # old behaviour — pause for the user to look at the page).
    saw_form = False

    for page_no in range(1, max_pages + 1):
        # NEW — honour a cancel while the flow is ACTIVELY filling. The
        # runner's stage-boundary checks never ran during the page loop,
        # so a cancelled multi-page fill kept scraping and clicking Next
        # until the next manual pause (or the end of the form).
        if cancel_check is not None and cancel_check():
            raise ApplicationCancelled("Cancelled by user.")
        logger.info("=========== PAGE %d/%d ===========", page_no, max_pages)
        try:
            # 0. Follow the form into a new tab when it moved there.
            page = _current_form_page()

            if page is None:
                # Every tab of the application window is gone. Mid-flow
                # that means the portal closed the form — typically right
                # after the user clicked Submit in the shared browser.
                # Treat it as submitted instead of pausing forever on a
                # page that no longer exists.
                if saw_form:
                    logger.info(
                        "Application tab closed after the form — treating "
                        "the application as submitted.")
                    return submit_observed
                _pause(
                    "The application tab was closed. Open the form again "
                    "in the browser, then press Enter..."
                )
                continue

            # 1. Scrape + parse
            scraped_output = app_scrap(page)
            parsed_output = app_parse(scraped_output)
            logger.info("Page %d scraped+parsed.", page_no)

            if not parsed_output.get("form_found") and not (
                parsed_output["buttons"]["next"]
                or parsed_output["buttons"]["submit"]
            ):
                # NEW — a form we already worked on, and now it is gone
                # with no Next/Submit left: the regular shape of a
                # post-Submit confirmation page. Give a still-loading
                # page one re-check, then FINISH the run — pausing here
                # again would ask the user to "press Resume" for an
                # application they already submitted.
                if saw_form:
                    try:
                        page.wait_for_timeout(3000)
                        parsed_output = app_parse(app_scrap(page))
                    except Exception:  # noqa: BLE001 — page may navigate
                        pass
                    if not parsed_output.get("form_found") and not (
                        parsed_output["buttons"]["next"]
                        or parsed_output["buttons"]["submit"]
                    ):
                        logger.info(
                            "Form and Next/Submit buttons are gone — the "
                            "application looks submitted. Finishing.")
                        return submit_observed
                _pause(
                    "No form or Next/Submit button found on this page. "
                    "Check it manually, then press Enter (abort: Ctrl+C)..."
                )
                continue
            saw_form = True

            # 2. Field matching — rule_map first, AI mapper for the rest.
            rule_output, remaining_parsed_output = rule_map(
                parsed_output["fields"],
                candidate_profile
            )

            ai_output = None
            if remaining_parsed_output is not None:
                # Fields rule_map could not match go to the AI mapper.
                # session_id is forwarded so the mapper hands its prompts
                # to the user's BROWSER (AI bridge → the user's own
                # Ollama) instead of calling a backend-side model. See
                # app/services/ai_broker.py.
                ai_output = ai_map(
                    remaining_parsed_output,
                    candidate_profile,
                    model=ai_model,
                    session_id=session_id
                )
            # The rule mapper's residual (fields it could not match AND
            # that the AI mapper did not take over) is passed through so
            # merge() can carry it as remaining_web_data — filler's
            # "unmatched required field" check reads it. Without this,
            # a required field with no mapped value would never be
            # reported as failed.
            mapped_output = merge(rule_output, ai_output,
                                  remaining_parsed_output)
            logger.info("Matching completed.")

            # 3. Autofill (resume only when the upload widget exists).
            resume_upload_info = parsed_output.get("resume_upload") or {}
            resume_available = bool(resume_upload_info.get("available"))
            # The scraper computed the EXACT file-input selector of THIS
            # page's resume widget — thread it into the filler so that on
            # forms with several uploads (resume + portfolio + …) the
            # resume does not go to the first generic input[type=file].
            # Pass the scraped file-size limit when the portal advertises
            # one; keep the 1 MB default for .resume-section widgets and
            # allow up to 10 MB (matching POST /me/resume) on generic ATS
            # portals that advertise no limit.
            max_size_info = resume_upload_info.get("max_file_size") or {}
            scraped_max_mb = None
            if isinstance(max_size_info, dict) and max_size_info.get("value"):
                try:
                    raw_val = float(max_size_info["value"])
                    unit = str(max_size_info.get("unit") or "MB").upper()
                    if raw_val > 0:
                        scraped_max_mb = raw_val / 1024.0 if unit == "KB" else raw_val
                except (TypeError, ValueError):
                    scraped_max_mb = None
            resume_cfg = {
                "scraped_resume_file_input": (
                    (resume_upload_info.get("file_input") or {}).get("selector")
                    or None
                ),
                "resume_required": bool(resume_upload_info.get("required")),
            }
            if scraped_max_mb is not None:
                resume_cfg["resume_max_mb"] = scraped_max_mb
            elif not resume_upload_info.get("section_found"):
                resume_cfg["resume_max_mb"] = 10
            status = fill(
                page,
                mapped_output,
                resume_path if resume_available else None,
                config=resume_cfg,
            )
            logger.info("Auto filling done.")

            # 4. Final application page — stop and hand over to the user.
            if parsed_output["buttons"]["submit"]:
                outcome = _pause(
                    "Final application page detected. "
                    "Review everything and submit manually. "
                    "Press Enter after completion..."
                )
                if outcome == SUBMITTED:
                    logger.info("Submit button click observed; application submitted.")
                    return True
                continue

            # 5. Mandatory field status
            if status == 0:
                # Required data fields are missing values.
                _pause(
                    "Some mandatory fields are missing values. "
                    "Complete remaining fields and click Next manually. "
                    "Press Enter after navigation..."
                )
                continue

            if status == 2:
                # Manual/declarative questions are left for the user.
                _pause(
                    "Some questions need your manual answers "
                    "(declarations/eligibility/radio). Answer them and "
                    "click Next. Press Enter after navigation..."
                )
                continue

            # Status 1: everything filled — auto-advance to the next page.
            # pick_visible_button picks the visible+enabled Next button;
            # click_next_button itself confirms the page transition.
            next_button = pick_visible_button(
                page, parsed_output["buttons"]["next"]
            )

            if not next_button:
                _pause(
                    "Next button not found/visible. "
                    "Handle manually and press Enter..."
                )
                continue

            if not click_next_button(page, next_button, logger):
                _pause(
                    "Navigation could not be confirmed. "
                    "Handle manually and press Enter..."
                )
                continue

            # Transition confirmed; brief settle time before the next
            # scrape (the new page must finish rendering its form).
            page.wait_for_timeout(1500)

        except KeyboardInterrupt:
            # CLI abort (Ctrl+C) — surface as ApplicationCancelled so the
            # runner treats it as a controlled stop and closes the
            # browser instead of crashing out through the generic path.
            raise ApplicationCancelled("Aborted by user (Ctrl+C).")
        except ApplicationCancelled:
            # Cancel/timeout from a manual pause — MUST propagate to the
            # runner so the browser is closed. The old generic handler
            # swallowed this exception, re-paused and effectively made a
            # cancelled run un-cancellable (browser stayed open).
            raise
        except Exception as exc:
            logger.exception("Error on page %d: %s", page_no, exc)
            _pause(
                "An error occurred. Handle it manually and press Enter "
                "(continue), or Ctrl+C (abort)..."
            )
            continue

    logger.warning(
        "MAX_PAGES (%d) reached — stopping the flow as a safety measure.",
        max_pages,
    )
    return False
