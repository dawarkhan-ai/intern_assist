"""
Best-test prompts and Ollama configurations for Eligibility Checking & Score Finding
from ModelEvaluation/EligibilityCheckingAndScoreFinding:
  - qwen3.5:2b-q4_K_M           -> test2 (compact facts + rubric + repeat_penalty, think=False)
  - qwen3:4b-instruct-2507-q4_K_M -> test2 (compact facts + rubric + repeat_penalty, think=None)
  - llama3.2:1b-instruct-q4_K_M -> test1 (baseline shared JSON prompt)
"""

QWEN_ELIGIBILITY_SYSTEM_PROMPT = """You are a strict, realistic HR screening evaluator.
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

QWEN_ELIGIBILITY_USER_TEMPLATE = """CANDIDATE:
{candidate_text}

JOB:
{job_text}

Output JSON only."""

QWEN_ELIGIBILITY_OPTIONS = {
    "temperature": 0.0,
    "num_ctx": 4096,
    "num_predict": 512,
    "repeat_penalty": 1.12,
}

LLAMA_ELIGIBILITY_SYSTEM_PROMPT = """You are an accurate candidate eligibility and job-matching evaluator.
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

LLAMA_ELIGIBILITY_USER_TEMPLATE = """Evaluate the candidate's eligibility and matching score for this job role.

CANDIDATE PROFILE JSON:
{profile_json}

JOB DESCRIPTION JSON:
{jd_json}"""

LLAMA_ELIGIBILITY_OPTIONS = {
    "temperature": 0.0,
    "num_ctx": 8192,
    "num_predict": 1024,
}
