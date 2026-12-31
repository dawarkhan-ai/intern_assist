"""Global API-based job discovery across free, no-key public job APIs.

Supports:
  - Remotive:  https://remotive.com/api/remote-jobs
  - Arbeitnow: https://www.arbeitnow.com/api/job-board-api
  - Jobicy:    https://jobicy.com/api/v2/remote-jobs

(The Muse's legacy keyless /api/public/jobs endpoint is retired and returns
HTTP 404, so Jobicy is used instead.)

Users search directly by keyword and/or location across one or all
sources — no company slug or API key required. Results are normalized
into a uniform shape so the frontend can forward selected jobs straight
into the existing Job Queue (POST /jobs/batch) or Application Queue
(POST /applications/batch).
"""

from __future__ import annotations

import concurrent.futures
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

SUPPORTED_PROVIDERS = (
    "all",
    "remotive",
    "arbeitnow",
    "jobicy",
)

_USER_AGENT = "InternAssist/1.0 (+https://github.com/dawarkhan-ai/intern_assist)"
_TIMEOUT_SECONDS = 15


class JobDiscoveryError(Exception):
    """Raised when a job search API cannot be reached or returns an error."""


def _fetch_json(url: str) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        raise JobDiscoveryError(
            f"Job API returned HTTP {exc.code} for {url}"
        ) from exc
    except urllib.error.URLError as exc:
        raise JobDiscoveryError(
            f"Could not reach job API ({exc.reason})"
        ) from exc
    except json.JSONDecodeError as exc:
        raise JobDiscoveryError(
            f"Invalid JSON from job API: {exc}"
        ) from exc


def _matches_filters(
    job: dict[str, Any],
    q: str,
    loc: str,
    *,
    extra_text: str = "",
) -> bool:
    if q:
        hay = " ".join(
            [
                str(job.get("title") or ""),
                str(job.get("company") or ""),
                str(job.get("department") or ""),
                str(job.get("location") or ""),
                extra_text,
            ]
        ).lower()
        terms = [t for t in q.split() if t]
        if not all(t in hay for t in terms):
            return False
    if loc:
        job_loc = str(job.get("location") or "").lower()
        if loc not in job_loc:
            return False
    return True


def _fetch_remotive(query: str, location: str, limit: int) -> list[dict[str, Any]]:
    params: dict[str, str] = {"limit": str(max(limit * 2, 50))}
    if query:
        params["search"] = query
    url = f"https://remotive.com/api/remote-jobs?{urllib.parse.urlencode(params)}"
    data = _fetch_json(url)
    if not isinstance(data, dict):
        return []
    jobs: list[dict[str, Any]] = []
    for item in data.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        loc = str(item.get("candidate_required_location") or "Remote").strip()
        job = {
            "id": str(item.get("id") or ""),
            "title": str(item.get("title") or "").strip(),
            "company": str(item.get("company_name") or "").strip(),
            "location": loc or "Remote",
            "department": str(item.get("category") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "provider": "remotive",
            "published_at": item.get("publication_date"),
        }
        # Remotive already filters by ?search= against title + description;
        # include tags & description when matching locally so valid hits
        # are not accidentally dropped.
        tags = item.get("tags") or []
        extra = " ".join(
            [
                " ".join(str(t) for t in tags) if isinstance(tags, list) else "",
                str(item.get("description") or ""),
            ]
        )
        if job["url"] and job["title"] and _matches_filters(job, query, location, extra_text=extra):
            jobs.append(job)
    return jobs


def _fetch_arbeitnow(query: str, location: str, limit: int) -> list[dict[str, Any]]:
    del limit  # Arbeitnow returns a page of recent postings; we filter locally.
    url = "https://www.arbeitnow.com/api/job-board-api"
    data = _fetch_json(url)
    if not isinstance(data, dict):
        return []
    jobs: list[dict[str, Any]] = []
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        raw_loc = str(item.get("location") or "").strip()
        if item.get("remote") and "remote" not in raw_loc.lower():
            raw_loc = f"{raw_loc} (Remote)".strip() if raw_loc else "Remote"
        tags = item.get("tags") or []
        dept = ", ".join(str(t).strip() for t in tags[:2] if str(t).strip()) if isinstance(tags, list) else ""
        job = {
            "id": str(item.get("slug") or ""),
            "title": str(item.get("title") or "").strip(),
            "company": str(item.get("company_name") or "").strip(),
            "location": raw_loc,
            "department": dept,
            "url": str(item.get("url") or "").strip(),
            "provider": "arbeitnow",
            "published_at": item.get("created_at"),
        }
        extra = " ".join(
            [
                " ".join(str(t) for t in tags) if isinstance(tags, list) else "",
                str(item.get("description") or ""),
            ]
        )
        if job["url"] and job["title"] and _matches_filters(job, query, location, extra_text=extra):
            jobs.append(job)
    return jobs


def _fetch_jobicy(query: str, location: str, limit: int) -> list[dict[str, Any]]:
    params: dict[str, str] = {"count": str(min(max(limit * 2, 50), 100))}
    if query:
        params["tag"] = query
    url = f"https://jobicy.com/api/v2/remote-jobs?{urllib.parse.urlencode(params)}"
    data = _fetch_json(url)
    if not isinstance(data, dict):
        return []
    jobs: list[dict[str, Any]] = []
    for item in data.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        industries = item.get("jobIndustry") or []
        dept = (
            ", ".join(str(i).strip() for i in industries[:2] if str(i).strip())
            if isinstance(industries, list)
            else str(industries or "").strip()
        )
        geo = str(item.get("jobGeo") or "Remote").strip()
        job = {
            "id": str(item.get("id") or ""),
            "title": str(item.get("jobTitle") or "").strip(),
            "company": str(item.get("companyName") or "").strip(),
            "location": geo or "Remote",
            "department": dept,
            "url": str(item.get("url") or "").strip(),
            "provider": "jobicy",
            "published_at": item.get("pubDate"),
        }
        extra = " ".join(
            [
                str(item.get("jobExcerpt") or ""),
                str(item.get("jobDescription") or ""),
            ]
        )
        if job["url"] and job["title"] and _matches_filters(job, query, location, extra_text=extra):
            jobs.append(job)
    return jobs


_FETCHERS = {
    "remotive": _fetch_remotive,
    "arbeitnow": _fetch_arbeitnow,
    "jobicy": _fetch_jobicy,
}


def discover_jobs(
    provider: str = "all",
    *,
    query: str | None = None,
    location: str | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Fetch and filter open jobs from Remotive, Arbeitnow, and/or Jobicy."""
    prov = (provider or "all").strip().lower()
    if prov not in SUPPORTED_PROVIDERS:
        raise JobDiscoveryError(f"Unsupported provider: {prov}")

    q = (query or "").strip()
    loc = (location or "").strip()
    q_low = q.lower()
    loc_low = loc.lower()
    safe_limit = max(1, min(limit, 100))

    targets = list(_FETCHERS.keys()) if prov == "all" else [prov]
    merged: list[dict[str, Any]] = []
    errors: dict[str, str] = {}

    if len(targets) == 1:
        name = targets[0]
        merged = _FETCHERS[name](q_low, loc_low, safe_limit)
    else:
        by_provider: dict[str, list[dict[str, Any]]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(targets)) as pool:
            future_map = {
                pool.submit(_FETCHERS[name], q_low, loc_low, safe_limit): name
                for name in targets
            }
            for fut in concurrent.futures.as_completed(future_map):
                name = future_map[fut]
                try:
                    by_provider[name] = fut.result()
                except JobDiscoveryError as exc:
                    errors[name] = str(exc)
                except Exception as exc:
                    errors[name] = f"Unexpected error: {exc}"

        # Interleave providers round-robin so a single fast/large source
        # does not push other providers past `limit`.
        ordered_buckets = [by_provider[name] for name in targets if by_provider.get(name)]
        max_len = max((len(b) for b in ordered_buckets), default=0)
        for idx in range(max_len):
            for bucket in ordered_buckets:
                if idx < len(bucket):
                    merged.append(bucket[idx])

        if errors and not merged and len(errors) == len(targets):
            summary = "; ".join(f"{k}: {v}" for k, v in errors.items())
            raise JobDiscoveryError(f"All job sources failed ({summary})")

    # Deduplicate by URL while preserving order
    seen_urls: set[str] = set()
    unique_jobs: list[dict[str, Any]] = []
    for job in merged:
        url = job["url"]
        if url in seen_urls:
            continue
        seen_urls.add(url)
        unique_jobs.append(job)

    return {
        "provider": prov,
        "query": q,
        "location": loc,
        "total": len(unique_jobs),
        "jobs": unique_jobs[:safe_limit],
        "errors": errors,
    }
