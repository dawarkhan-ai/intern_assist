"""Shared exception for the application automation package."""


class ApplicationCancelled(Exception):
    """Raised when a run is cancelled by the user or its manual-action
    wait times out.

    This lives in a dependency-free module on purpose: BOTH the runner
    (services/runner.py) and the application flow (applyer.py) need to
    recognize it. Before, only the runner defined it, and applyer's
    generic ``except Exception`` swallowed it — a cancelled (or timed
    out) run then called ``_pause()`` again and looped forever with the
    browser window left open. applyer now re-raises it so the runner's
    cleanup (context + browser close) actually runs on every exit path.
    """
