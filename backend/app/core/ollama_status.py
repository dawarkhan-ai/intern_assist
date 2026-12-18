"""Shared Ollama client + cached availability check.

WHY this module exists (twice over):

1. ``ai_mapper`` used to call the bare ``ollama.chat(...)`` helper, which
   ignores the configured ``OLLAMA_HOST`` and always probes
   ``127.0.0.1:11434``. Inside the recommended Docker deployment nothing
   listens on the container's own loopback, so EVERY field mapping failed
   with a connection error even though Ollama was running fine on the host.
2. There was no availability caching: with Ollama genuinely down or a
   wrong host configured, every field / every run re-probed with the full
   120 s request timeout and spammed the log with per-field errors.

NEW (the "local AI unavailable" fix for Docker/WSL2 deployments):

3. HOST AUTO-DETECT + FALLBACK. Before, when ``OLLAMA_HOST`` was left
   blank in ``.env`` the fallback was ALWAYS ``http://127.0.0.1:11434``.
   That is correct when the backend runs natively (that is exactly the
   setup where the local AI used to be "available"), but inside a Docker
   container the container's own loopback has NO Ollama — so the local AI
   looked "unavailable" again as soon as the backend moved into
   Docker/Ubuntu, even though nothing else had changed. Now, when
   ``OLLAMA_HOST`` is blank the module tries a short list of well-known
   hosts IN ORDER and remembers the first one that actually answers:

   * native (not in a container):
       127.0.0.1 → localhost
   * inside a Docker container (/.dockerenv present):
       host.docker.internal → the Docker bridge gateways
       (172.17.0.1 … 172.20.0.1) → 127.0.0.1
   * when ``OLLAMA_HOST`` IS set: the configured host is tried first and
     the well-known hosts are still kept as a safety net.

   The winning host is cached and re-used by the shared chat client, so
   ``.env`` can keep ``OLLAMA_HOST`` empty in BOTH deployments and the
   local AI stays available without hand-editing anything.
4. One cached availability probe (short timeout, TTL cache, a single
   warning when it goes down / an info when it comes back — no more
   per-field log spam), and an actionable reason that tells the user
   WHICH failure mode it is (server down vs model missing) and how to
   fix it on the host.
"""

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import ollama

from app.core.config import OLLAMA_HOST, OLLAMA_MODEL, OLLAMA_TIMEOUT_SECONDS

_module_logger = logging.getLogger("app.ollama_status")

# The availability probe must fail FAST — the whole point is to skip
# the (advisory) local-AI steps quickly instead of burning the full
# request timeout on every call.
PROBE_TIMEOUT_SECONDS = 5
# How long a probe result is trusted before the next real probe.
CACHE_TTL_SECONDS = 60
# A FAILED probe is trusted for a much shorter window: when the user
# starts Ollama (or fixes the host) the health chip must flip back to
# "reachable" within seconds, not after a full minute of a stale
# "unavailable" result.
DOWN_TTL_SECONDS = 15

# Where Ollama usually listens when the backend runs NATIVELY
# (no container): its own loopback.
_NATIVE_CANDIDATES = [
    "http://127.0.0.1:11434",
    "http://localhost:11434",
]

# Where Ollama usually listens when the backend runs INSIDE a Docker
# container: the host machine, seen from the container's network.
# host.docker.internal  → Docker Desktop / compose extra_hosts (host-gateway)
# 172.17.0.1 … 172.20.0.1 → the docker bridge gateways of the default
#                           and commonly created custom networks
# 127.0.0.1             → last resort (Ollama inside the same container)
_CONTAINER_CANDIDATES = [
    "http://host.docker.internal:11434",
    "http://172.17.0.1:11434",
    "http://172.18.0.1:11434",
    "http://172.19.0.1:11434",
    "http://172.20.0.1:11434",
    "http://127.0.0.1:11434",
]

_client = None
_client_lock = threading.Lock()
# The host that actually answered, once auto-detect has run.
_resolved_host: str | None = None

# Probe cache — shared across threads (runs may execute in parallel).
_cache_lock = threading.Lock()
_last_probe_at = 0.0
_last_probe_ok: bool | None = None
_last_probe_error: str | None = None
# One log per state change instead of one log per failed call.
_announced_down = False


def _in_container() -> bool:
    """Is the backend running inside a Docker container?

    ``/.dockerenv`` exists in every normal container. The
    ``INTERN_ASSIST_IN_CONTAINER`` env var is an escape hatch for exotic
    runtimes (podman with a masked root, tests, …).
    """
    if os.path.exists("/.dockerenv"):
        return True
    return os.getenv("INTERN_ASSIST_IN_CONTAINER", "").strip().lower() in {
        "1", "true", "yes", "on",
    }


def candidate_hosts() -> list[str]:
    """The ordered list of hosts to try. The configured ``OLLAMA_HOST``
    (when set) always comes first; the well-known defaults follow, so a
    misconfigured host can still be rescued by the fallback."""
    configured = (OLLAMA_HOST or "").strip()
    ordered: list[str] = []
    if configured:
        ordered.append(configured)
    defaults = (
        _CONTAINER_CANDIDATES if _in_container() else _NATIVE_CANDIDATES
    )
    for host in defaults:
        if host not in ordered:
            ordered.append(host)
    # The OTHER environment's defaults too — cheap insurance when the
    # detection is wrong (connection-refused fails in milliseconds).
    for host in _NATIVE_CANDIDATES + _CONTAINER_CANDIDATES:
        if host not in ordered:
            ordered.append(host)
    return ordered


def _default_host() -> str:
    """The single best guess BEFORE any probe has run."""
    configured = (OLLAMA_HOST or "").strip()
    if configured:
        return configured
    if _in_container():
        return _CONTAINER_CANDIDATES[0]
    return _NATIVE_CANDIDATES[0]


def _client_for(host: str) -> "ollama.Client":
    return ollama.Client(host=host, timeout=OLLAMA_TIMEOUT_SECONDS)


def _set_resolved_host(host: str) -> bool:
    """Remember the working host and rebuild the shared client when it
    changed. Returns True when the host changed."""
    global _client, _resolved_host
    changed = False
    with _client_lock:
        if _resolved_host != host:
            _resolved_host = host
            _client = _client_for(host)
            changed = True
    return changed


def get_client() -> "ollama.Client":
    """The shared chat client, bound to the RESOLVED Ollama host.

    If no probe has ever succeeded yet, resolve once on the spot so a
    caller that skips ``is_available()`` still talks to the right host.
    """
    global _client
    with _client_lock:
        if _client is None:
            host = _resolved_host or _default_host()
            _client = _client_for(host)
        return _client


def describe_host() -> str:
    """Where the model is expected — for user-facing messages."""
    return _resolved_host or _default_host()


def resolved_host() -> str | None:
    """The host that the last successful probe found (None until then)."""
    with _client_lock:
        return _resolved_host


def last_error_detail() -> str | None:
    """Why the last probe failed (None when it succeeded) — for the
    health endpoint and user-facing messages."""
    with _cache_lock:
        return _last_probe_error


def _probe_host(host: str) -> tuple[bool, str | None]:
    """ONE real network check against ONE host: is Ollama reachable AND
    the model pulled?

    Returns ``(ok, human_readable_reason_if_not)`` — the reason tells
    the user WHICH of the two failure modes it is (server down vs model
    missing) instead of a raw stack trace.
    """
    probe_client = ollama.Client(host=host, timeout=PROBE_TIMEOUT_SECONDS)
    try:
        # show() fails both when the server is unreachable AND when the
        # model is not pulled — exactly the two "unavailable" cases.
        probe_client.show(OLLAMA_MODEL)
        return True, None
    except Exception as exc:  # noqa: BLE001 — classified below
        raw = f"{type(exc).__name__}: {exc}".strip()
        lowered = raw.lower()
        status = getattr(exc, "status_code", None)
        # The ollama client wraps ANY HTTP >= 400 as ResponseError (with
        # .status_code) — a 404 from /api/show means the server IS
        # reachable but the model is missing.
        if status == 404 or ("not found" in lowered and "pull" not in lowered
                             and status is not None):
            return False, (f"model '{OLLAMA_MODEL}' is not pulled yet — "
                           "run: ollama pull " + OLLAMA_MODEL)
        # The ollama client turns every httpx ConnectError into the
        # BUILTIN ConnectionError with a GENERIC message (no "refused",
        # no host name) — classify by exception TYPE, not by message
        # text.
        if isinstance(exc, ConnectionError) or "refused" in lowered:
            return False, f"Ollama is not reachable at {host} (connection failed)"
        if "timed out" in lowered or "timeout" in lowered:
            return False, (f"connection timed out — a firewall is likely "
                           f"blocking {host}")
        return False, raw


def _host_side_fix_hint() -> str:
    return (
        "HOST-SIDE FIX: 1) on the host machine make sure Ollama is running "
        "and exposed to the network — Windows Ollama app: Settings → "
        "'Expose Ollama to the network' (OLLAMA_HOST=0.0.0.0), CLI: set "
        "OLLAMA_HOST=0.0.0.0 and restart Ollama; 2) pull the model: "
        "ollama pull " + OLLAMA_MODEL + "; 3) test it in the host browser: "
        "http://localhost:11434 should say 'Ollama is running'."
    )


def _probe() -> tuple[bool, str | None]:
    """Probe every candidate host and remember the first one that
    answers. Returns ``(ok, reason_if_not)`` where the reason is the
    MOST USEFUL one: a reachable server that lacks the model beats a
    generic "cannot connect" from an earlier candidate.

    The candidates are probed IN PARALLEL (short per-host timeout):
    serially, a firewall that silently drops packets would make one
    probe last 8 × PROBE_TIMEOUT_SECONDS — the /health endpoint and the
    eligibility fallback both used to hang for tens of seconds on it.
    """
    hosts = candidate_hosts()
    tried: list[str] = []
    reasons: list[str | None] = [None] * len(hosts)
    with ThreadPoolExecutor(max_workers=len(hosts)) as pool:
        futures = {
            host: pool.submit(_probe_host, host) for host in hosts
        }
        for index, host in enumerate(hosts):
            tried.append(host)
            ok, reason = futures[host].result()
            if ok:
                if _set_resolved_host(host):
                    if host != (OLLAMA_HOST or "").strip():
                        _module_logger.info(
                            "Local AI auto-detect: Ollama answered at %s "
                            "(using it for all AI calls).", host)
                return True, None
            reasons[index] = reason

    # Prefer an actionable reason: "model not pulled" means a server
    # DID answer (the user only has to pull the model); a generic
    # connect failure from the first candidate is less helpful.
    cleaned = [r for r in reasons if r]
    best = next((r for r in cleaned if "not pulled" in r), None) \
        or (cleaned[0] if cleaned else "unreachable")
    detail = best + f" — tried: {', '.join(tried)}. {_host_side_fix_hint()}"
    return False, detail


def is_available(logger=None) -> bool:
    """Cached true/false: is the local AI usable right now?

    At most one real probe per CACHE_TTL_SECONDS; every other call is a
    cheap cache hit, so per-field loops never spam the network or the
    log. Pass a logger to get exactly ONE warning when the model goes
    away and ONE info when it comes back.
    """
    global _last_probe_at, _last_probe_ok, _last_probe_error, _announced_down

    with _cache_lock:
        ttl = CACHE_TTL_SECONDS if _last_probe_ok else DOWN_TTL_SECONDS
        fresh = (time.monotonic() - _last_probe_at) < ttl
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
            logger.info("Local AI model %s is reachable again (at %s).",
                        OLLAMA_MODEL, describe_host())
        elif not ok and not was_down:
            logger.warning(
                "Local AI model %s is unavailable (%s). AI-assisted steps "
                "(eligibility, field matching, resume parsing) are skipped — "
                "runs continue with the rule-based mapping.",
                OLLAMA_MODEL, reason)
    return ok


def reset_state() -> None:
    """Forget every cached result (probe cache + resolved host).

    For tests and for callers that changed OLLAMA_HOST at runtime —
    normal application code never needs this.
    """
    global _client, _resolved_host, _last_probe_at, _last_probe_ok
    global _last_probe_error, _announced_down
    with _client_lock:
        _client = None
        _resolved_host = None
    with _cache_lock:
        _last_probe_at = 0.0
        _last_probe_ok = None
        _last_probe_error = None
        _announced_down = False
