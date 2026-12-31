"""Auto-continue watcher — resume a paused run when the user acts in the
SHARED browser (NEW).

WHY: while a run sits in ``awaiting_manual_action`` the runner thread is
blocked in ``wait_for_resume()``. The user does their part directly in
the shared browser (VNC takeover): answers the manual questions and
clicks Next, or reviews the form and clicks Submit. Until now the UI
then needed a SECOND, manual step — the Resume button — even though the
work in the browser was already done. This watcher closes that gap: it
observes the remote Chrome over the DevTools Protocol and resumes the
session by itself the moment the user's action becomes visible.

HOW:
  * runner.py launches Chrome with ``--remote-debugging-port=<port>``
    (one free port per run, so parallel runs never collide) and hands
    the port to this watcher.
  * Playwright's sync API is thread-affine (its objects may only be
    used from the thread that created them), so the watcher opens its
    OWN connection with ``chromium.connect_over_cdp()`` — the supported
    way to observe a browser from outside its owning thread.
  * On every poll a small JS snippet runs in each live page: a
    one-time click recorder (idempotent — it survives navigation
    re-installs) plus a cheap page fingerprint: URL + visible button
    labels + count of visible input fields.
  * Auto-resume fires when EITHER
      - the user clicks a Next/Submit-style button (word-boundary match
        on next / submit / continue / finish / done / send / proceed /
        forward / apply / save / review), or
      - the fingerprint changes on 2 consecutive polls (~1.5 s apart) —
        a stable page transition, not a spinner or lazy-widget blip
        (typing answers never changes the fingerprint).
  * Both triggers are SAFE even when they fire early: after a resume
    the application flow re-scrapes the CURRENT page from scratch and,
    if the manual work is not actually done, simply pauses again. No
    wrong button is ever clicked on a false trigger.

Everything is best-effort by design: if CDP is unavailable (port busy,
older Chrome, feature disabled) the run silently falls back to the
manual Resume button — nothing else changes for the user.
"""

import json
import threading

from playwright.sync_api import sync_playwright

from app.core.config import AUTO_CONTINUE_GRACE_SECONDS
from app.core.logging_utils import get_logger
from app.services.session_store import AWAITING_MANUAL_ACTION, store

logger = get_logger("auto-continue")

# How often the watcher polls the pages (seconds).
POLL_INTERVAL_SECONDS = 1.5
# A fingerprint must differ on this many CONSECUTIVE polls before it
# counts as a real page transition. Single blips — spinners appearing
# for a moment, a lazy widget popping in — reset the streak.
REQUIRED_STABLE_CHANGES = 2
# Give up after this many connect/poll failures in a row (the manual
# Resume button still works).
MAX_FAILURES = 8
CONNECT_TIMEOUT_MS = 8000

# Runs in every page: installs the one-time click recorder (if not yet
# present) and returns the page fingerprint as JSON. Keep it cheap —
# it executes on every poll of every tab.
_OBSERVE_JS = """
(() => {
  if (!window.__iaWatchInstalled) {
    window.__iaWatchInstalled = true;
    window.__iaNextClicks = 0;
    window.__iaSubmitClicks = 0;
    const WORDS = ['next', 'submit', 'continue', 'finish', 'done',
                   'send', 'proceed', 'forward', 'apply', 'save', 'review'];
    const RX = new RegExp('\\\\b(' + WORDS.join('|') + ')\\\\b', 'i');
    document.addEventListener('click', (e) => {
      const el = e.target.closest(
        'button, input[type=submit], input[type=button], a, [role=button]');
      if (!el) return;
      const label = ((el.innerText || el.value || '') + ' ' +
                     (el.getAttribute('aria-label') || '')).trim();
      if (RX.test(label)) window.__iaNextClicks += 1;
      if (/\\b(submit|submit application|send application|complete application)\\b/i.test(label)) {
        window.__iaSubmitClicks += 1;
      }
    }, true);
  }
  const vis = (sel) => Array.from(document.querySelectorAll(sel))
    .filter((el) => {
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden';
    });
  const buttons = vis('button, input[type=submit], input[type=button], [role=button]')
    .map((el) => ((el.innerText || el.value || '') + '').trim()
                 .toLowerCase().slice(0, 24))
    .sort().slice(0, 30).join('|');
  return JSON.stringify({
    url: location.href,
    // performance.timeOrigin changes on a full reload even when URL,
    // controls and field counts are identical. Include it so refreshes
    // also wake the runner and trigger a fresh scrape/parse/fill pass.
    navigation: performance.timeOrigin,
    clicks: window.__iaNextClicks || 0,
    submitClicks: window.__iaSubmitClicks || 0,
    buttons: buttons,
    fields: vis('input, textarea, select').length,
  });
})()
"""


def _clicks_of(fingerprint: str) -> int:
    try:
        return int(json.loads(fingerprint).get("clicks", 0))
    except (ValueError, TypeError):
        return 0


def _submit_clicks_of(fingerprint: str) -> int:
    try:
        return int(json.loads(fingerprint).get("submitClicks", 0))
    except (ValueError, TypeError):
        return 0


class ManualActionWatcher:
    """Watch one paused session's shared browser; see module docstring."""

    def __init__(self, session_id: str, cdp_port: int):
        self._session_id = session_id
        self._cdp_port = cdp_port
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, daemon=True,
            name=f"auto-continue-{session_id}",
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # -- internals ----------------------------------------------------

    def _still_paused(self) -> bool:
        """False once the session was resumed/cancelled elsewhere (or is
        gone) — the watcher exits instead of fighting the runner."""
        try:
            return (store.get_session(self._session_id)["status"]
                    == AWAITING_MANUAL_ACTION)
        except Exception:  # noqa: BLE001 — unknown/missing = not paused
            return False

    def _snapshot(self, browser) -> dict:
        """Map ``page URL → fingerprint`` for every live page."""
        pages = {}
        for context in browser.contexts:
            for page in context.pages:
                try:
                    if page.is_closed():
                        continue
                    url = (page.url or "").strip()
                    if not url or url.startswith("about:"):
                        continue
                    pages[url] = page.evaluate(_OBSERVE_JS)
                except Exception:  # noqa: BLE001 — page navigating
                    continue
        return pages

    def _auto_resume(self, why: str, *, submitted: bool = False) -> None:
        try:
            store.auto_resume_session(self._session_id, submitted=submitted)
            logger.info(
                "Auto-continue: resuming session %s — %s in the shared "
                "browser.", self._session_id, why)
        except Exception:  # noqa: BLE001 — someone resumed/cancelled first
            pass

    def _run(self) -> None:
        try:
            self._watch()
        except Exception as exc:  # noqa: BLE001 — best-effort by design
            logger.warning(
                "Auto-continue watcher for session %s stopped: %s",
                self._session_id, exc)

    def _watch(self) -> None:
        failures = 0
        with sync_playwright() as playwright:
            browser = None
            while browser is None:
                if self._stop.is_set() or not self._still_paused():
                    return
                try:
                    browser = playwright.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{self._cdp_port}",
                        timeout=CONNECT_TIMEOUT_MS)
                except Exception:  # noqa: BLE001 — port not up (yet)
                    failures += 1
                    if failures >= MAX_FAILURES:
                        logger.info(
                            "Auto-continue: cannot attach to the shared "
                            "browser (CDP port %d) — the manual Resume "
                            "button still works.", self._cdp_port)
                        return
                    if self._stop.wait(POLL_INTERVAL_SECONDS):
                        return

            # Install the recorder before the grace period so an immediate
            # user click is not lost, then wait for the page to settle before
            # evaluating the first action/transition.
            baseline = self._snapshot(browser)
            if self._stop.wait(AUTO_CONTINUE_GRACE_SECONDS):
                return
            changes = 0
            while not self._stop.is_set() and self._still_paused():
                if self._stop.wait(POLL_INTERVAL_SECONDS):
                    return
                try:
                    current = self._snapshot(browser)
                except Exception:  # noqa: BLE001 — connection hiccup
                    failures += 1
                    if failures >= MAX_FAILURES:
                        return
                    continue
                failures = 0

                # 1) A Next/Submit-style click — the strongest signal.
                clicked = any(
                    _clicks_of(fp) > _clicks_of(baseline.get(url, "{}"))
                    for url, fp in current.items()
                )
                if clicked:
                    submitted = any(
                        _submit_clicks_of(fp) > _submit_clicks_of(baseline.get(url, "{}"))
                        for url, fp in current.items()
                    )
                    self._auto_resume("a Next/Submit-style click", submitted=submitted)
                    return

                # 2) A stable page change — navigation, form step
                #    advancing, the form disappearing after a submit.
                if current != baseline:
                    changes += 1
                    if changes >= REQUIRED_STABLE_CHANGES:
                        self._auto_resume("the form page changed")
                        return
                else:
                    changes = 0
                    baseline = current
