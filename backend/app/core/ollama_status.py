"""Shared Ollama client + cached availability check (NEW).

WHY: the local AI used to look "unavailable" all the time for two
reasons:

1. ``ai_mapper`` called the bare ``ollama.chat(...)`` helper, which
   ignores the configured ``OLLAMA_HOST`` and always probes
   ``127.0.0.1:11434``. Inside the recommended Docker deployment
   (OLLAMA_HOST=http://host.docker.internal:11434) nothing listens on
   the container's own loopback, so EVERY field mapping failed with a
   connection error even though Ollama was running fine on the host.
2. There was no availability caching: with Ollama genuinely down or a
   wrong host configured, every field / every run re-probed with the
   full 120 s request timeout and spammed the log with per-field
   errors.

This module gives every call site ONE client built from the configured
``OLLAMA_HOST`` and ONE cached availability probe (short timeout, TTL
cache, and a single warning when it goes down / an info when it comes
back — no more per-field log spam).
"""

import threading
import time

import ollama

from app.core.config import OLLAMA_HOST, OLLAMA_MODEL, OLLAMA_TIMEOUT_SECONDS

# The availability probe must fail FAST — the whole point is to skip
# the (advisory) local-AI steps quickly instead of burning the full
# request timeout on every call.
PROBE_TIMEOUT_SECONDS = 5
# How long a probe result is trusted before the next real probe.
CACHE_TTL_SECONDS = 60

_client = None
_client_lock = threading.Lock()

# Probe cache — shared across threads (runs may execute in parallel).
_cache_lock = threading.Lock()
_last_probe_at = 0.0
_last_probe_ok: bool | None = None
_last_probe_error: str | None = None
# One log per state change instead of one log per failed call.
_announced_down = False


def get_client() -> "ollama.Client":
    """The shared chat client, bound to the configured OLLAMA_HOST."""
    global _client
    with _client_lock:
        if _client is None:
            _client = ollama.Client(
                host=OLLAMA_HOST or "http://127.0.0.1:11434",
                timeout=OLLAMA_TIMEOUT_SECONDS,
            )
        return _client


def describe_host() -> str:
    """Where the model is expected — for user-facing messages."""
    return OLLAMA_HOST or "http://127.0.0.1:11434"


def _probe() -> tuple[bool, str | None]:
    """ONE real network check: is Ollama reachable AND the model pulled?

    Returns ``(ok, human_readable_reason_if_not)`` — the reason tells
    the user WHICH of the two failure modes it is (server down vs model
    missing) instead of a raw stack trace.
    """
    probe_client = ollama.Client(
        host=OLLAMA_HOST or "http://127.0.0.1:11434",
        timeout=PROBE_TIMEOUT_SECONDS,
    )
    try:
        # show() fails both when the server is unreachable AND when the
        # model is not pulled — exactly the two "unavailable" cases.
        probe_client.show(OLLAMA_MODEL)
        return True, None
    except Exception as exc:  # noqa: BLE001 — classified below
        raw = f"{type(exc).__name__}: {exc}".strip()
        lowered = raw.lower()
        status = getattr(exc, "status_code", None)
        if status == 404 or "not found" in lowered and "pull" not in lowered:
            return False, (f"model '{OLLAMA_MODEL}' is not pulled yet — "
                           "run: ollama pull " + OLLAMA_MODEL)
        if "refused" in lowered or "connect" in lowered and "error" in lowered:
            return False, ("connection refused — Ollama is not reachable at "
                           f"{describe_host()}")
        if "timeout" in lowered or "timed out" in lowered:
            return False, ("connection timed out — a firewall is likely "
                           f"blocking {describe_host()}")
        return False, raw


def last_error_detail() -> str | None:
    """Why the last probe failed (None when it succeeded) — for the
    health endpoint and user-facing messages."""
    with _cache_lock:
        return _last_probe_error


def is_available(logger=None) -> bool:
    """Cached true/false: is the local AI usable right now?

    At most one real probe per CACHE_TTL_SECONDS; every other call is a
    cheap cache hit, so per-field loops never spam the network or the
    log. Pass a logger to get exactly ONE warning when the model goes
    away and ONE info when it comes back.
    """
    global _last_probe_at, _last_probe_ok, _last_probe_error, _announced_down

    with _cache_lock:
        fresh = (time.monotonic() - _last_probe_at) < CACHE_TTL_SECONDS
        if fresh and _last_probe_ok is not None:
            return _last_probe_ok

    ok, reason = _probe()

    with _cache_lock:
        _last_probe_at = time.monotonic()
        _last_probe_ok = ok
        _last_probe_error = reason
        was_down = _announced_down
        _announced_down = not ok

    if logger is not None:
        if ok and was_down:
            logger.info("Local AI model %s is reachable again.", OLLAMA_MODEL)
        elif not ok and not was_down:
            logger.warning(
                "Local AI model %s is unavailable (%s). AI-assisted steps "
                "(eligibility, field matching, resume parsing) are skipped — "
                "runs continue with the rule-based mapping.",
                OLLAMA_MODEL, reason)
    return ok
