"""Eligibility check via the local Ollama model.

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

from app.core.config import SKIP_ELIGIBILITY_IF_MODEL_UNAVAILABLE


def check_eligibility(web_data, resume_data, candidate_profile, logger,
                      model="phi4-mini:3.8b-q4_K_M"):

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
        # CHANGED: fast cached probe first — if the local AI is down
        # (or the model is not pulled) the gate is skipped immediately
        # with the same advisory result instead of waiting for a
        # timeout.
        if not is_available(logger):
            why = (last_error_detail()
                   or f"not reachable at the configured OLLAMA_HOST")
            return {
                "eligible": True,
                "reason": f"Eligibility check skipped: local AI unavailable "
                          f"({why}).",
                "matching_score": None,
                "skipped": True,
            }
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
        result = json.loads(local_result)

        # Validate the response
        if not isinstance(result.get("eligible"), bool):
            raise ValueError("Invalid eligibility value")

        if not isinstance(result.get("reason"), str):
            raise ValueError("Invalid eligibility reason")

        if not isinstance(result.get("matching_score"), (int, float)):
            raise ValueError("Invalid matching score")

        logger.info("Eligibility check done (local model: %s).", model)

        # Eligibility decision
        if not result["eligible"]:
            logger.info("You are not eligible.")
            logger.info("Due to: %s", result["reason"])
            logger.info("Matching Score: %s", result["matching_score"])
            logger.info("Application stopped: candidate is not eligible.")
            # CHANGED: keep the full verdict so the runner can store it.
            return result

        logger.info("You are eligible.")
        logger.info("Due to: %s", result["reason"])
        logger.info("Matching Score: %s", result["matching_score"])
        return result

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
            return {
                "eligible": True,
                "reason": f"Eligibility check skipped: local AI unavailable "
                          f"({why}).",
                "matching_score": None,
                "skipped": True,
            }
        raise Exception(f"Local AI eligibility checking failed: {e}") from e
