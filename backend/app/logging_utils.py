"""Logging setup — Step 6.

Every module used to configure logging on its own (the old runner.py
called ``logging.basicConfig`` at import time). Centralising it here
gives one consistent format, one place to change the level (``LOG_LEVEL``
in ``.env``) and optional file output.
"""

import logging
import sys

# Same line format the old runner.py used, plus the logger name.
LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s %(message)s"
DATE_FORMAT = "%H:%M:%S"

_configured = False


def setup_logging(level: str | None = None, log_file: str | None = None) -> None:
    """Configure the root logger once. Safe to call multiple times —
    only the first call has an effect.

    ``level``    e.g. "INFO" / "DEBUG" (defaults to app.config.LOG_LEVEL)
    ``log_file`` optional path; when given, records are also written there.
    """
    global _configured
    if _configured:
        return

    if level is None:
        from app.config import LOG_LEVEL as level  # late import, no cycle

    handlers = [logging.StreamHandler(sys.stdout)]
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))

    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format=LOG_FORMAT,
        datefmt=DATE_FORMAT,
        handlers=handlers,
    )
    _configured = True


def get_logger(name: str = "autofill") -> logging.Logger:
    """Return a named logger (default "autofill", the name the
    automation modules log under). Call setup_logging() once at startup."""
    return logging.getLogger(name)
