"""Eligibility check via the local AI model.

CHANGED (local AI placement): the model now runs on the USER'S machine
and the BROWSER does the inference. When ``session_id`` is given the
check FIRST goes through the AI bridge (app/services/ai_broker.py):
the prompt is parked, the frontend picks it up, runs it on the user's
own Ollama and posts the answer back. Only when the bridge does not
answer (no open tab, browser Ollama down, timeout) does the backend
try its own Ollama client — the fallback for a native same-machine
deployment — and otherwise behave exactly as before.

CHANGED (Neon integration): on a *negative* verdict the function now
returns the full result dict (``eligible=false`` + reason + matching
score) instead of a bare ``None`` — the runner records it as an
AIEvaluation row. The caller-visible contract stays "falsy/None → not
eligible" because ``result["eligible"]`` is False in that case; only the
reason/score are no longer dropped.
"""

import json

# CHANGED: shared Ollama client + cached availability probe — a down
# model is detected in seconds (short probe timeout) and logged ONCE
# instead of hanging for the full request timeout on every run.
from app.core.ollama_status import get_client, is_available, \
    last_error_detail
from app.core.config import OLLAMA_MODEL, SKIP_ELIGIBILITY_IF_MODEL_UNAVAILABLE
from app.services import ai_broker
from app.services.session_store import store


def _validated(result) -> dict | None:
    """Shape-check one eligibility verdict (shared by the bridge and
    the backend-Ollama paths). None = invalid."""
    if not isinstance(result, dict):
        return None
    if not isinstance(result.get("eligible"), bool):
        return None
    if not isinstance(result.get("reason"), str):
        return None
    if not isinstance(result.get("matching_score"), (int, float)):
        return None
    return result


def _skipped_verdict(why: str) -> dict:
    """The advisory 'the AI gate could not run' verdict (shared by the
    probe-fail and exception paths — built twice before, and the two
    copies had already started to drift)."""
    return {
        "eligible": True,
        "reason": f"Eligibility check skipped: local AI unavailable ({why}).",
        "matching_score": None,
        "skipped": True,
    }


def _log_verdict(result: dict, logger) -> dict:
    """One place that logs the verdict (both AI paths share it)."""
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


def check_eligibility(web_data, resume_data, candidate_profile, logger,
                      model=None, session_id=None):

    # None = the caller did not pass the configured model — use the
    # single default from app.core.config instead of a second hardcoded
    # copy that can drift away from it.
    model = model or OLLAMA_MODEL

    prompt = f"""
You are an intelligent Job Eligibility Checker.

Your task is to determine whether a candidate is eligible
for a given job based on the provided information.

INPUT DATA:
1. Website Data: Contains job details and eligibility criteria.
2. Resume Data: Contains candidate's qualifications, skills and experience.
3. Candidate Profile: Contains additional candidate information.

RULES:

1. Identify all mandatory and preferred criteria separately
   from website data.

2. Compare those criteria with the resume and candidate profile.

3. Consider educational qualifications, experience,
   required skills and other job requirements.

4. Never invent, assume or fabricate candidate information.

5. STRICT ELIGIBILITY RULE:
   Return eligible = false ONLY when the candidate
   violates an explicitly mandatory requirement.

6. Educational qualification:
   If the job explicitly requires a specific degree,
   such as MA, and the candidate has B.Tech instead,
   return eligible = false only if MA is mandatory
   and equivalent qualifications are not accepted.

7. If a requirement is preferred, desirable,
   or good-to-have, its absence must NOT cause rejection.

8. Missing preferred skills must not affect eligibility.

9. If a mandatory requirement cannot be verified
   because information is missing, mention it in reason.
   Do not automatically reject unless the job explicitly
   requires that information to be provided.

10. Calculate matching_score (0-100) based on overall
    alignment between candidate qualifications, skills,
    experience and job requirements.

11. The matching_score must consider both mandatory
    and preferred requirements.

12. Return a concise and accurate reason.

OUTPUT FORMAT:
Return ONLY a valid JSON object:

{{
    "eligible": true,
    "reason": "Candidate satisfies all mandatory eligibility criteria.",
    "matching_score": 85
}}

WEBSITE DATA:
{web_data}

RESUME DATA:
{resume_data}

CANDIDATE PROFILE:
{candidate_profile}
"""

    try:
        # ----------------------------------------------------------
        # PATH 1 (NEW, primary) — the AI bridge: the user's browser
        # runs this prompt on THEIR OWN Ollama. This is what makes
        # the local AI work when the backend is deployed to the
        # cloud: the browser is the only client that can reach the
        # model on the user's machine.
        # ----------------------------------------------------------
        if session_id:
            bridge_content = ai_broker.request_inference(
                session_id,
                "eligibility",
                prompt,
                model,
                cancel_check=lambda: store.is_cancelled(session_id),
            )
            if bridge_content:
                try:
                    result = _validated(json.loads(bridge_content))
                    if result is not None:
                        logger.info("Eligibility check done via the user's "
                                    "browser AI bridge (model: %s).", model)
                        return _log_verdict(result, logger)
                    logger.warning(
                        "Browser AI bridge returned an invalid eligibility "
                        "JSON — falling back to the backend model.")
                except (json.JSONDecodeError, ValueError):
                    logger.warning(
                        "Browser AI bridge returned non-JSON — falling "
                        "back to the backend model.")
            # No bridge answer → fall through to the backend-side model.

        # ----------------------------------------------------------
        # PATH 2 (fallback) — the backend's own Ollama client. Only
        # useful when the backend runs on the same machine as the
        # model (native deployment); from a cloud deployment this is
        # simply unreachable and the check is skipped below.
        # ----------------------------------------------------------
        # CHANGED: fast cached probe first — if the local AI is down
        # (or the model is not pulled) the gate is skipped immediately
        # with the same advisory result instead of waiting for a
        # timeout.
        if not is_available(logger):
            why = (last_error_detail()
                   or "not reachable at the configured OLLAMA_HOST")
            return _skipped_verdict(why)
        client = get_client()
        response = client.chat(
            model=model,
            messages=[
                {
                    "role": "user",
                    "content": prompt
                }
            ],
            format="json",
            options={
                "temperature": 0,
                "num_ctx": 16384,
                "num_predict": 256
            }
        )
        local_result = response["message"]["content"]

        if not local_result:
            raise Exception("Empty Ollama response")

        # Parse the JSON response
        result = _validated(json.loads(local_result))
        if result is None:
            raise ValueError("Invalid eligibility verdict shape")

        logger.info("Eligibility check done (local model: %s).", model)

        return _log_verdict(result, logger)

    except Exception as e:
        if SKIP_ELIGIBILITY_IF_MODEL_UNAVAILABLE:
            # Model unavailable (Ollama not running, model not pulled,
            # timeout…) — the eligibility gate is advisory, so skip it
            # instead of failing the whole run. Logged loudly on purpose.
            logger.warning(
                "Eligibility check skipped (%s) — continuing WITHOUT the "
                "eligibility gate.", e,
            )
            # CHANGED: the stored verdict now says WHY (exact probe
            # reason), so "AI eligibility evaluations" in the UI shows
            # the real cause instead of a generic "unavailable".
            why = (last_error_detail()
                   or f"{type(e).__name__}: {e}")
            return _skipped_verdict(why)
        raise Exception(f"Local AI eligibility checking failed: {e}") from e
