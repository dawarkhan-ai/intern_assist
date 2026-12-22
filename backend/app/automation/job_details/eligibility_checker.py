"""Eligibility check via the user's local AI model (browser AI bridge).

Ollama models run ONLY on the user's computer, so inference is always
dispatched through the AI bridge (app/services/ai_broker.py): the
backend parks the prompt + model-specific configuration, the browser
runs it on the user's own Ollama, and posts the answer back.

Uses the exact best-test prompts and Ollama configurations from
ModelEvaluation/EligibilityCheckingAndScoreFinding:
  - qwen3.5:2b-q4_K_M          -> Test 2 (compact facts + rubric + repeat_penalty, think=False)
  - llama3.2:1b-instruct-q4_K_M -> Test 1 (baseline shared JSON prompt)
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.core.config import SKIP_ELIGIBILITY_IF_MODEL_UNAVAILABLE
from app.services import ai_broker
from app.services.session_store import store

DEFAULT_ELIGIBILITY_MODEL = "qwen3.5:2b-q4_K_M"

# =====================================================================
# ModelEvaluation Test 2 — qwen3.5:2b-q4_K_M
# =====================================================================
_QWEN_SYSTEM_PROMPT = """You are a strict, realistic HR screening evaluator.
Compare the candidate facts against the job requirements.

Return ONLY valid JSON with these exact keys (in this exact order):
{
  "missing_mandatory": ["short unmet mandatory item, or empty list []"],
  "eligible": true or false,
  "matching_score": integer from 0 to 100,
  "reasoning": "1 short sentence (max 30 words)"
}

Decision rules:
- Set "eligible" to false if ANY mandatory requirement is clearly unmet (wrong city for On-site role, fewer years of experience than required, wrong career domain, or missing required core skills/degree/language).
- If the job lists NO mandatory requirements (empty), set "eligible" to true when the candidate matches the role domain.
- Scoring rubric:
  * 0-35: Wrong career track or almost no overlap (eligible MUST be false)
  * 36-65: Partial/adjacent skills but major gap or wrong location/type (eligible usually false)
  * 66-80: Strong skills, missing 1 mandatory gate like years of experience (eligible false)
  * 81-96: Meets all mandatory requirements and most preferred items (eligible true)
  * Avoid giving 100 unless literally zero gaps exist.
- Keep "reasoning" concise (max 30 words). Never repeat words."""

_QWEN_USER_TEMPLATE = """CANDIDATE:
{candidate_text}

JOB:
{job_text}

Output JSON only."""

_QWEN_OPTIONS = {
    "temperature": 0.0,
    "num_ctx": 4096,
    "num_predict": 512,
    "repeat_penalty": 1.12,
}

# =====================================================================
# ModelEvaluation Test 1 — llama3.2:1b-instruct-q4_K_M (and default)
# =====================================================================
_LLAMA_SYSTEM_PROMPT = """You are an accurate candidate eligibility and job-matching evaluator.
Given a Candidate Profile JSON and a Job Description JSON, decide:
1. Whether the candidate is eligible (true or false) based on mandatory requirements.
2. A matching score from 0 to 100 representing how well the resume matches the job description.

Return ONLY a valid JSON object matching this exact schema:
{
  "eligible": true or false,
  "matching_score": number (0 to 100),
  "reasoning": "short factual explanation grounded in the profile and job description"
}

Rules:
- "eligible" MUST be a JSON boolean (true or false), NOT a string like "yes" or "no".
- "matching_score" MUST be a number between 0 and 100.
- Base your decision strictly on facts present in the candidate profile and job description.
- Return pure JSON only (no markdown fences, no commentary)."""

_LLAMA_USER_TEMPLATE = """Evaluate the candidate's eligibility and matching score for this job role.

CANDIDATE PROFILE JSON:
{profile_json}

JOB DESCRIPTION JSON:
{jd_json}"""

_LLAMA_OPTIONS = {
    "temperature": 0.0,
    "num_ctx": 8192,
    "num_predict": 1024,
}


def _parse_json_maybe(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw
    return raw


def _summarize_candidate(candidate_profile: Any) -> str:
    """Compact facts summary matching ModelEvaluation Test 2's summarize_profile."""
    prof = _parse_json_maybe(candidate_profile)
    if not isinstance(prof, dict):
        prof = {}

    personal = prof.get("personal_information") or {}
    if not isinstance(personal, dict):
        personal = {}

    full_name = personal.get("full_name") or prof.get("full_name") or ""
    location = personal.get("location") or prof.get("location") or ""
    summary = prof.get("summary") or ""
    skills = prof.get("skills") or []
    experiences = prof.get("experience") or []
    educations = prof.get("education") or []
    certifications = prof.get("certifications") or []
    languages = prof.get("languages") or []

    def _exp_period(e: dict) -> str:
        if e.get("duration"):
            return str(e["duration"])
        return f"{e.get('start_date', '')}-{e.get('end_date', '')}"

    exps = "; ".join(
        f"{e.get('role')} at {e.get('company')} ({_exp_period(e)}, {e.get('location', '')})"
        for e in experiences if isinstance(e, dict)
    )
    edus = "; ".join(
        f"{e.get('degree')} @ {e.get('institution')} ({e.get('year') or e.get('year_or_period', '')})"
        for e in educations if isinstance(e, dict)
    )
    certs = ", ".join(
        c.get("name", str(c)) if isinstance(c, dict) else str(c)
        for c in certifications
    ) or "None"
    langs = ", ".join(str(l) for l in languages) or "Not specified"

    return "\n".join([
        f"Name: {full_name}",
        f"Location: {location}",
        f"Summary: {summary}",
        f"Skills: {', '.join(str(s) for s in skills)}",
        f"Experience: {exps}",
        f"Education: {edus}",
        f"Certifications: {certs}",
        f"Languages: {langs}",
    ])


def _summarize_jd(web_data: Any) -> str:
    """Compact JD summary matching ModelEvaluation Test 2's summarize_jd,
    with support for scraped jd_parse dicts (title, description, etc.)."""
    jd = _parse_json_maybe(web_data)
    if not isinstance(jd, dict):
        return str(jd or "")

    if "job_overview" in jd or "requirements" in jd:
        m = jd.get("metadata") or {}
        ov = jd.get("job_overview") or {}
        req = jd.get("requirements") or {}
        mand = req.get("mandatory_requirements")
        pref = req.get("preferred_qualifications")
        comb = req.get("qualifications_combined")
        disq = req.get("disqualifiers")
        lines = [
            f"Company: {m.get('company')}",
            f"Title: {m.get('job_title')}",
            f"Work Mode: {ov.get('work_mode')}",
            f"Locations: {', '.join(ov.get('locations') or [])}",
            f"Seniority: {ov.get('seniority')}",
            f"Role Summary: {(jd.get('description_sections') or {}).get('role_summary')}",
        ]
        if mand is not None:
            lines.append("Mandatory Requirements: " + ("; ".join(mand) if mand else "NONE (no strict mandatory checklist)"))
        if pref is not None:
            lines.append("Preferred Qualifications: " + ("; ".join(pref) if pref else "NONE"))
        if comb:
            lines.append("Combined Qualifications (must-have & familiarity mixed): " + "; ".join(comb))
        if disq:
            lines.append("Disqualifiers: " + "; ".join(disq))
        return "\n".join(lines)

    # Scraped web_data from jd_parse ({page_title, page_url, job_content, jsonld_postings})
    lines = []
    if jd.get("company"):
        lines.append(f"Company: {jd.get('company')}")
    title = jd.get("title") or jd.get("page_title")
    if title:
        lines.append(f"Title: {title}")
    if jd.get("location"):
        lines.append(f"Locations: {jd.get('location')}")
    if jd.get("page_url"):
        lines.append(f"URL: {jd.get('page_url')}")
    if jd.get("jsonld_postings"):
        lines.append(f"Structured Posting: {json.dumps(jd['jsonld_postings'], ensure_ascii=False)}")
    content = jd.get("description") or jd.get("job_content")
    if content:
        lines.append(f"Description:\n{content}")
    if not lines:
        cleaned = {k: v for k, v in jd.items() if k != "apply_actions"}
        lines.append(json.dumps(cleaned, ensure_ascii=False))
    return "\n".join(lines)


def _build_inference_payload(model: str, web_data: Any, candidate_profile: Any) -> dict[str, Any]:
    """Build exact messages, options, and think mode for the chosen model."""
    normalized = model.strip().lower()
    if normalized.startswith("qwen3.5:2b"):
        user_prompt = _QWEN_USER_TEMPLATE.format(
            candidate_text=_summarize_candidate(candidate_profile),
            job_text=_summarize_jd(web_data),
        )
        return {
            "messages": [
                {"role": "system", "content": _QWEN_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "prompt": f"{_QWEN_SYSTEM_PROMPT}\n\n{user_prompt}",
            "options": dict(_QWEN_OPTIONS),
            "think": False,
            "response_format": "json",
        }

    # llama3.2:1b-instruct-q4_K_M (Test 1) & fallback for custom models
    prof_obj = _parse_json_maybe(candidate_profile)
    jd_obj = _parse_json_maybe(web_data)
    user_prompt = _LLAMA_USER_TEMPLATE.format(
        profile_json=json.dumps(prof_obj, indent=2, ensure_ascii=False) if isinstance(prof_obj, (dict, list)) else str(prof_obj),
        jd_json=json.dumps(jd_obj, indent=2, ensure_ascii=False) if isinstance(jd_obj, (dict, list)) else str(jd_obj),
    )
    return {
        "messages": [
            {"role": "system", "content": _LLAMA_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "prompt": f"{_LLAMA_SYSTEM_PROMPT}\n\n{user_prompt}",
        "options": dict(_LLAMA_OPTIONS),
        "think": None,
        "response_format": "json",
    }


def _extract_json_dict(raw: str) -> dict | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(cleaned[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None
        return None


def _validated(result) -> dict | None:
    """Shape-check and normalize one eligibility verdict. Accepts both
    ``reason`` and ModelEvaluation's ``reasoning`` key."""
    if not isinstance(result, dict):
        return None

    elig = result.get("eligible")
    if isinstance(elig, str):
        s = elig.strip().lower()
        if s in ("true", "yes", "eligible", "1"):
            elig = True
        elif s in ("false", "no", "not eligible", "ineligible", "0"):
            elig = False
    if not isinstance(elig, bool):
        return None

    reason = result.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        reason = result.get("reasoning")
    if not isinstance(reason, str) or not reason.strip():
        return None

    score = result.get("matching_score")
    if isinstance(score, str):
        m = re.search(r"(-?\d+(?:\.\d+)?)", score)
        score = float(m.group(1)) if m else None
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    score = max(0.0, min(100.0, float(score)))

    out = dict(result)
    out["eligible"] = elig
    out["reason"] = reason.strip()
    out["matching_score"] = score
    return out


def _skipped_verdict(why: str) -> dict:
    return {
        "eligible": True,
        "reason": f"Eligibility check skipped: local AI unavailable ({why}).",
        "matching_score": None,
        "skipped": True,
    }


def _log_verdict(result: dict, logger) -> dict:
    if not result["eligible"]:
        logger.info("You are not eligible.")
        logger.info("Due to: %s", result["reason"])
        logger.info("Matching Score: %s", result["matching_score"])
        logger.info("Application stopped: candidate is not eligible.")
    else:
        logger.info("You are eligible.")
        logger.info("Due to: %s", result["reason"])
        logger.info("Matching Score: %s", result["matching_score"])
    return result


def check_eligibility(web_data, candidate_profile, logger,
                      model=None, session_id=None):
    model = model or DEFAULT_ELIGIBILITY_MODEL
    payload = _build_inference_payload(model, web_data, candidate_profile)

    try:
        if not session_id:
            raise RuntimeError("No active browser session for AI bridge inference")

        bridge_content = ai_broker.request_inference(
            session_id,
            "eligibility",
            payload["prompt"],
            model,
            messages=payload["messages"],
            options=payload["options"],
            think=payload["think"],
            response_format=payload["response_format"],
            cancel_check=lambda: store.is_cancelled(session_id),
        )
        if not bridge_content:
            raise RuntimeError("Browser AI bridge did not answer in time or local Ollama is unavailable")

        parsed = _extract_json_dict(bridge_content)
        result = _validated(parsed)
        if result is None:
            raise ValueError("Browser AI bridge returned an invalid eligibility JSON")

        logger.info("Eligibility check done via the user's browser AI bridge (model: %s).", model)
        return _log_verdict(result, logger)

    except Exception as e:
        if SKIP_ELIGIBILITY_IF_MODEL_UNAVAILABLE:
            logger.warning(
                "Eligibility check skipped (%s) — continuing WITHOUT the "
                "eligibility gate.", e,
            )
            return _skipped_verdict(f"{type(e).__name__}: {e}")
        raise Exception(f"Local AI eligibility checking failed: {e}") from e
