"""Main application flow.

Walks the application form page by page: scrape → parse → rule-map →
AI-map → fill, then click Next. It pauses for the human at the points
where automation must stop:

  - CLI mode  (interact_cb=None)  → console input()
  - API mode  (interact_cb given) → runner parks the session in
    "awaiting_manual_action" until POST /applications/{id}/resume
"""

from app.core.config import OLLAMA_MODEL
from app.automation.application.app_scraper import app_scrap
from app.automation.application.app_parser import app_parse
from app.automation.application.rule_mapper import rule_map
from app.automation.application.ai_mapper import ai_map
from app.automation.application.filler import fill
from app.automation.application.app_utility import (
    click_next_button,
    merge,
    pick_visible_button,
)


def run_application_flow(page, resume_data, candidate_profile, logger,
                         resume_path=None, max_pages=15,
                         interact_cb=None, model=None):
    def _pause(message):
        if interact_cb is not None:
            interact_cb(message)
        else:
            input(message)

    # Model for the AI field mapper (None = built-in default). Passed
    # through from app.config so .env can change it in one place.
    ai_model = model or OLLAMA_MODEL

    for page_no in range(1, max_pages + 1):
        logger.info("=========== PAGE %d/%d ===========", page_no, max_pages)
        try:
            # 1. Scrape + parse
            scraped_output = app_scrap(page)
            parsed_output = app_parse(scraped_output)
            logger.info("Page %d scraped+parsed.", page_no)

            if not parsed_output.get("form_found") and not (
                parsed_output["buttons"]["next"]
                or parsed_output["buttons"]["submit"]
            ):
                _pause(
                    "No form or Next/Submit button found on this page. "
                    "Check it manually, then press Enter (abort: Ctrl+C)..."
                )
                continue

            # 2. Field matching — rule_map first, AI mapper for the rest.
            rule_output, remaining_parsed_output = rule_map(
                parsed_output["fields"],
                resume_data,
                candidate_profile
            )

            ai_output = None
            if remaining_parsed_output is not None:
                # Fields rule_map could not match go to the AI mapper.
                ai_output = ai_map(
                    remaining_parsed_output,
                    resume_data,
                    candidate_profile,
                    model=ai_model
                )
            mapped_output = merge(rule_output, ai_output)
            logger.info("Matching completed.")

            # 3. Autofill (resume only when the upload widget exists).
            resume_available = bool(
                (parsed_output.get("resume_upload") or {}).get("available")
            )
            status = fill(
                page,
                mapped_output,
                resume_path if resume_available else None
            )
            logger.info("Auto filling done.")

            # 4. Final application page — stop and hand over to the user.
            if parsed_output["buttons"]["submit"]:
                _pause(
                    "Final application page detected. "
                    "Review everything and submit manually. "
                    "Press Enter after completion..."
                )
                logger.info(
                    "Application workflow finished (final review by user)."
                )
                return True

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

            if status != 1:
                logger.error(
                    "Unknown mandatory status: %r — stopping workflow.",
                    status,
                )
                return False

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

            # Transition confirmed; brief settle time.
            page.wait_for_timeout(1500)

        except KeyboardInterrupt:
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
