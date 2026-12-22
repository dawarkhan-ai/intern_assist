"""API-based job discovery across public ATS job board APIs.

Supports:
  - Greenhouse:       https://boards-api.greenhouse.io/v1/boards/{company}/jobs
  - Lever:            https://api.lever.co/v0/postings/{company}?mode=json
  - Ashby:            https://api.ashbyhq.com/posting-api/job-board/{company}
  - Workable:         https://apply.workable.com/api/v1/widget/accounts/{company}
  - SmartRecruiters:  https://api.smartrecruiters.com/v1/companies/{company}/postings

Users can pass a provider + company slug, or paste a board URL and let
``auto`` detect both. Results are normalized into a uniform shape so the
frontend can forward selected jobs straight into the existing Job Queue
(POST /jobs/batch) or Application Queue (POST /applications/batch).
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

SUPPORTED_PROVIDERS = (
    "auto",
    "greenhouse",
    "lever",
    "ashby",
    "workable",
    "smartrecruiters",
)

_USER_AGENT = "InternAssist/1.0 (+https://github.com/dawarkhan-ai/intern_assist)"
_TIMEOUT_SECONDS = 15


class JobDiscoveryError(Exception):
    """Raised when a job board API cannot be reached or returns an error."""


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
        if exc.code == 404:
            raise JobDiscoveryError(
                f"Job board not found (HTTP 404) at {url}. Check the company slug."
            ) from exc
        raise JobDiscoveryError(
            f"Job board API returned HTTP {exc.code} for {url}"
        ) from exc
    except urllib.error.URLError as exc:
        raise JobDiscoveryError(
            f"Could not reach job board API ({exc.reason})"
        ) from exc
    except json.JSONDecodeError as exc:
        raise JobDiscoveryError(
            f"Invalid JSON from job board API: {exc}"
        ) from exc


def resolve_provider_and_company(provider: str, company_or_url: str) -> tuple[str, str]:
    """Normalize provider + company slug, auto-detecting from board URLs."""
    prov = (provider or "auto").strip().lower()
    raw = (company_or_url or "").strip()
    if not raw:
        raise JobDiscoveryError("Provide a company slug or job board URL.")

    if raw.lower().startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(raw)
        host = (parsed.netloc or "").lower()
        parts = [p for p in parsed.path.split("/") if p]
        if "greenhouse.io" in host and parts:
            return ("greenhouse" if prov == "auto" else prov), parts[0]
        if "lever.co" in host and parts:
            return ("lever" if prov == "auto" else prov), parts[0]
        if "ashbyhq.com" in host and parts:
            return ("ashby" if prov == "auto" else prov), parts[0]
        if "workable.com" in host and parts:
            return ("workable" if prov == "auto" else prov), parts[0]
        if "smartrecruiters.com" in host and parts:
            return ("smartrecruiters" if prov == "auto" else prov), parts[0]
        if prov == "auto":
            raise JobDiscoveryError(
                "Could not auto-detect ATS provider from that URL. "
                "Select a provider (Greenhouse, Lever, Ashby, Workable, SmartRecruiters)."
            )
        slug = parts[0] if parts else raw
        return prov, slug

    slug = re.sub(r"^/+|/+$", "", raw)
    if prov == "auto":
        prov = "greenhouse"
    if prov not in SUPPORTED_PROVIDERS:
        raise JobDiscoveryError(f"Unsupported provider: {prov}")
    return prov, slug


def _fetch_greenhouse(company: str) -> list[dict[str, Any]]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(company)}/jobs"
    data = _fetch_json(url)
    jobs = []
    for item in data.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        loc = item.get("location") or {}
        depts = item.get("departments") or []
        dept_name = depts[0].get("name") if depts and isinstance(depts[0], dict) else None
        jobs.append({
            "id": str(item.get("id") or ""),
            "title": str(item.get("title") or "").strip(),
            "company": company,
            "location": str(loc.get("name") or "").strip() if isinstance(loc, dict) else "",
            "department": str(dept_name or "").strip(),
            "url": str(item.get("absolute_url") or "").strip(),
            "provider": "greenhouse",
            "published_at": item.get("updated_at"),
        })
    return [j for j in jobs if j["url"] and j["title"]]


def _fetch_lever(company: str) -> list[dict[str, Any]]:
    url = f"https://api.lever.co/v0/postings/{urllib.parse.quote(company)}?mode=json"
    data = _fetch_json(url)
    if not isinstance(data, list):
        return []
    jobs = []
    for item in data:
        if not isinstance(item, dict):
            continue
        cats = item.get("categories") or {}
        jobs.append({
            "id": str(item.get("id") or ""),
            "title": str(item.get("text") or "").strip(),
            "company": company,
            "location": str(cats.get("location") or "").strip() if isinstance(cats, dict) else "",
            "department": str(cats.get("team") or cats.get("department") or "").strip() if isinstance(cats, dict) else "",
            "url": str(item.get("hostedUrl") or item.get("applyUrl") or "").strip(),
            "provider": "lever",
            "published_at": item.get("createdAt"),
        })
    return [j for j in jobs if j["url"] and j["title"]]


def _fetch_ashby(company: str) -> list[dict[str, Any]]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(company)}"
    data = _fetch_json(url)
    jobs = []
    for item in data.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        jobs.append({
            "id": str(item.get("id") or ""),
            "title": str(item.get("title") or "").strip(),
            "company": company,
            "location": str(item.get("location") or "").strip(),
            "department": str(item.get("department") or "").strip(),
            "url": str(item.get("jobUrl") or item.get("applyUrl") or "").strip(),
            "provider": "ashby",
            "published_at": item.get("publishedAt"),
        })
    return [j for j in jobs if j["url"] and j["title"]]


def _fetch_workable(company: str) -> list[dict[str, Any]]:
    url = f"https://apply.workable.com/api/v1/widget/accounts/{urllib.parse.quote(company)}"
    data = _fetch_json(url)
    jobs = []
    for item in data.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        loc_parts = [str(item.get("city") or "").strip(), str(item.get("country") or "").strip()]
        loc = ", ".join(p for p in loc_parts if p)
        jobs.append({
            "id": str(item.get("shortcode") or item.get("id") or ""),
            "title": str(item.get("title") or "").strip(),
            "company": company,
            "location": loc,
            "department": str(item.get("department") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "provider": "workable",
            "published_at": item.get("published_on"),
        })
    return [j for j in jobs if j["url"] and j["title"]]


def _fetch_smartrecruiters(company: str) -> list[dict[str, Any]]:
    url = f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(company)}/postings"
    data = _fetch_json(url)
    jobs = []
    for item in data.get("content") or []:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or "").strip()
        loc = item.get("location") or {}
        loc_parts = [
            str(loc.get("city") or "").strip(),
            str(loc.get("country") or "").strip(),
        ] if isinstance(loc, dict) else []
        dept = item.get("department") or {}
        jobs.append({
            "id": pid,
            "title": str(item.get("name") or "").strip(),
            "company": company,
            "location": ", ".join(p for p in loc_parts if p),
            "department": str(dept.get("label") or "").strip() if isinstance(dept, dict) else "",
            "url": f"https://jobs.smartrecruiters.com/{company}/{pid}" if pid else "",
            "provider": "smartrecruiters",
            "published_at": item.get("releasedDate"),
        })
    return [j for j in jobs if j["url"] and j["title"]]


_FETCHERS = {
    "greenhouse": _fetch_greenhouse,
    "lever": _fetch_lever,
    "ashby": _fetch_ashby,
    "workable": _fetch_workable,
    "smartrecruiters": _fetch_smartrecruiters,
}


def discover_jobs(
    provider: str,
    company_or_url: str,
    *,
    query: str | None = None,
    location: str | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Fetch and filter open jobs from the selected ATS job board API."""
    resolved_provider, company = resolve_provider_and_company(provider, company_or_url)
    fetcher = _FETCHERS.get(resolved_provider)
    if fetcher is None:
        raise JobDiscoveryError(f"Unsupported provider: {resolved_provider}")

    jobs = fetcher(company)
    q = (query or "").strip().lower()
    loc = (location or "").strip().lower()

    if q:
        jobs = [
            j for j in jobs
            if q in j["title"].lower() or q in j["department"].lower()
        ]
    if loc:
        jobs = [
            j for j in jobs
            if loc in j["location"].lower()
        ]

    total = len(jobs)
    capped = jobs[: max(1, min(limit, 100))]
    return {
        "provider": resolved_provider,
        "company": company,
        "total": total,
        "jobs": capped,
    }
