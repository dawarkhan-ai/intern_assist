"""Resume parsing pipeline.

The user uploads only the original PDF — this module turns it into the
structured ``resume.json``-shaped data without any manual JSON editing:

    1. raw text   — PyMuPDF (fitz) extracts the PDF's plain text
    2. structure  — the resume JSON is built from that text

CHANGED (local AI placement): step 2 no longer runs on the backend.
The local Ollama model lives on the USER'S machine, so the BROWSER
does the inference (frontend/src/lib/localAI.ts → parseResumeText)
and posts the structured result back via POST /me/resume/parse
{"resume": …}. This module now provides:

* ``extract_pdf_text``      — step 1 (plain text, NOT AI), used by the
                              upload endpoint to store the raw text
                              with parse_status="pending".
* ``shape_parsed_resume``   — validates + normalises the browser's
                              JSON before it is stored.
* ``parse_resume``          — the LEGACY full backend-side pipeline
                              (text + Ollama). Kept as the fallback
                              for a native same-machine deployment
                              (POST /me/resume/parse without a body).

The raw text and the parse outcome are stored alongside the parsed
JSON (``extracted_resumes`` table) so the AI evaluation step can reuse
the text and re-parsing stays possible.
"""

import json
import re

import ollama  # noqa: F401 — kept for backward-compat imports elsewhere

from app.core.config import OLLAMA_MODEL
from app.core.ollama_status import describe_host, get_client, is_available, \
    last_error_detail
from app.core.logging_utils import get_logger

logger = get_logger(__name__)

MAX_RESUME_CHARS = 20000

PARSE_STATUS_OK = "parsed"
PARSE_STATUS_FAILED = "failed"

_PROMPT = """You are a resume parser. Convert the resume text below into
exactly this JSON shape (omit keys you have no data for; use "" or []
for unknown values — never invent facts):

{{
  "personal_information": {{
    "full_name": "", "email": "", "phone": "", "phone_number": "",
    "location": "", "linkedin": "", "github": "", "portfolio": ""
  }},
  "summary": "",
  "skills": ["..."],
  "education": [{{"degree": "", "institution": "", "year": "", "grade": ""}}],
  "experience": [{{"role": "", "company": "", "duration": "", "description": ""}}],
  "projects": [{{"name": "", "description": "", "technologies": [""]}}],
  "certifications": [{{"name": "", "issuer": "", "year": ""}}]
}}

Resume text:
"""


def extract_pdf_text(content: bytes) -> str:
    """Plain text from PDF bytes (PyMuPDF). Raises ValueError when no
    text layer exists (scanned image PDFs)."""
    import fitz  # PyMuPDF — imported here so the app boots without it

    try:
        with fitz.open(stream=content, filetype="pdf") as doc:
            text = "\n".join(page.get_text() for page in doc)
    except Exception as exc:  # noqa: BLE001 — corrupt/encrypted PDFs
        raise ValueError(f"Could not read the PDF: {exc}") from exc
    text = text.strip()
    if not text:
        raise ValueError(
            "No text layer in this PDF (it looks like a scan). "
            "Upload a text-based PDF.")
    return text[:MAX_RESUME_CHARS]


def _clean(value):
    """Normalise one parsed value: strings stripped, lists kept."""
    if isinstance(value, str):
        return value.strip()
    return value


def _rebalance_sections(resume: dict) -> dict:
    """Fix the section mix-ups the small local model makes.

    The local model regularly swaps sections — most often PROJECTS land
    in EXPERIENCE (a project row with no company reads like a job) —
    and those rows then fill the wrong profile sections end-to-end
    (store_resume → profile auto-fill → form filler). Detect each row
    by what it actually contains and move it to the section it belongs:

      - experience row: needs a real employer-ish value (company /
        employer / organization) — a "company" that is just a
        technology/name reference is not a job;
      - project row: has technologies / a name but no employer;
      - education row: has institution + (degree | year).

    Rows are only MOVED, never invented or dropped; ambiguous rows
    stay where the model put them.

    NEW — two holes that kept PROJECTS inside EXPERIENCE are closed:
      1. A project row the model emitted WITHOUT a technologies key
         (it omits the key instead of sending []) never matched
         _looks_like_project, so it stayed in experience. Such a row
         is now recognized by its content: no employer, but a name /
         description that clearly reads as a build ("built",
         "developed", "created", …).
      2. An experience row whose "company" is actually a TECHNOLOGY
         (the model put "React" / "Python" in the company field) is a
         project — the company value is rescued into technologies.
    """
    _TECH_HINTS = ("tech", "stack", "tool", "language", "framework")

    # Verbs that mark a row as a BUILD (project), not an employment.
    _PROJECT_VERBS = (
        "built", "developed", "created", "designed", "implemented",
        "made", "developing", "building", "project", "prototype",
        "deployed", "coded", "programmed", "engineered",
    )

    # Bare stack words — a single-token "company" that is one of these
    # is not an employer, the model put the project's stack there.
    _STACK_WORDS = {
        "react", "node", "nodejs", "python", "django", "flask",
        "java", "javascript", "typescript", "angular", "vue",
        "nextjs", "ml", "ai", "dl", "nlp", "sql", "mongodb",
        "html", "css", "flutter", "android", "kotlin", "swift",
        "aws", "gcp", "azure", "docker", "kubernetes", "git",
        "c", "c++", "c#", "r", "go", "rust", "php", "laravel",
    }

    def _text(val) -> str:
        return str(val or "").strip().lower()

    def _tech_value(row: dict) -> list:
        """The row's technologies-ish value under any known key."""
        for key in ("technologies", "tech_stack", "tech", "tools",
                    "technology"):
            val = row.get(key)
            if isinstance(val, list) and val:
                return [str(v).strip() for v in val if str(v).strip()]
            if isinstance(val, str) and val.strip():
                return [t.strip() for t in val.split(",") if t.strip()]
        return []

    def _has_tech_key(row: dict) -> bool:
        if any(k in row for k in ("technologies", "tech_stack", "tools")):
            return True
        return any(
            any(h in _text(key) for h in _TECH_HINTS) and val
            for key, val in row.items()
        )

    def _is_project_text(row: dict) -> bool:
        """A build-style row: its name/description uses build verbs or
        the word 'project', and it has NO employer."""
        haystack = " ".join(filter(None, (
            _text(row.get("name") or row.get("project_name")
                  or row.get("role") or row.get("title")),
            _text(row.get("description") or row.get("summary")),
        )))
        if not haystack:
            return False
        return any(verb in haystack for verb in _PROJECT_VERBS)

    def _company_is_tech(row: dict) -> bool:
        """The 'company' value is really a technology name."""
        techs = _tech_value(row)
        company = _text(row.get("company") or row.get("employer")
                        or row.get("organization") or row.get("organisation"))
        if not company:
            return False
        if techs and company in [t.lower() for t in techs]:
            return True
        return len(company.split()) == 1 and company in _STACK_WORDS

    def _looks_like_project(row: dict) -> bool:
        # technologies / tech_stack / tech …
        if _has_tech_key(row):
            return True
        # No tech key — a build-style description/name with no employer
        # marks a project the model simply emitted without technologies.
        if not _looks_like_experience(row) and _is_project_text(row):
            return True
        return False

    def _looks_like_experience(row: dict) -> bool:
        company = _text(row.get("company") or row.get("employer")
                        or row.get("organization") or row.get("organisation"))
        role = _text(row.get("role") or row.get("title")
                     or row.get("position") or row.get("job_title"))
        if not (company and role):
            return False
        # "company": "React" on a build-style row is a project, not a job.
        if _company_is_tech(row) and (_has_tech_key(row)
                                     or _is_project_text(row)):
            return False
        return True

    def _looks_like_education(row: dict) -> bool:
        institution = _text(row.get("institution") or row.get("school")
                            or row.get("university") or row.get("college"))
        degree = _text(row.get("degree") or row.get("qualification"))
        year = _text(row.get("year"))
        return bool(institution and (degree or year))

    experience = [r for r in resume.get("experience", [])
                  if isinstance(r, dict)]
    projects = [r for r in resume.get("projects", [])
                if isinstance(r, dict)]
    education = [r for r in resume.get("education", [])
                 if isinstance(r, dict)]

    # 1. experience rows that are actually projects
    kept_experience = []
    for row in experience:
        if not _looks_like_experience(row) and _looks_like_project(row):
            # normalize onto the project keys; rescue a tech-named
            # "company" into technologies (original casing preserved)
            techs = _tech_value(row)
            if _company_is_tech(row):
                company_raw = str(
                    row.get("company") or row.get("employer")
                    or row.get("organization") or ""
                ).strip()
                if company_raw and company_raw.lower() not in [
                        t.lower() for t in techs]:
                    techs.append(company_raw)
            projects.append({
                "name": row.get("name") or row.get("role") or row.get("title")
                        or row.get("project_name") or "",
                "description": row.get("description") or row.get("summary")
                                or "",
                "technologies": techs,
            })
        else:
            kept_experience.append(row)

    # 2. project rows that are actually experience entries
    kept_projects = []
    for row in projects:
        if _looks_like_experience(row) and not _looks_like_project(row):
            kept_experience.append({
                "role": row.get("role") or row.get("title")
                        or row.get("position") or row.get("name") or "",
                "company": row.get("company") or row.get("employer")
                            or row.get("organization") or "",
                "duration": row.get("duration") or row.get("period") or "",
                "description": row.get("description") or "",
            })
        else:
            kept_projects.append(row)

    # 3. education rows that are really experience (institution+degree
    #    but with a role/company — the model mixing them up)
    kept_education = []
    for row in education:
        if _looks_like_experience(row) and not _looks_like_education(row):
            kept_experience.append({
                "role": row.get("role") or row.get("title")
                        or row.get("position") or row.get("degree") or "",
                "company": row.get("company")
                            or row.get("employer")
                            or row.get("institution") or "",
                "duration": row.get("year") or row.get("duration") or "",
                "description": row.get("description") or "",
            })
        else:
            kept_education.append(row)

    resume["experience"] = kept_experience
    resume["projects"] = kept_projects
    resume["education"] = kept_education
    return resume


def _shape(result: dict) -> dict:
    """Force the parsed dict into the resume.json shape (defensive —
    the model sometimes adds or nests keys)."""
    personal = result.get("personal_information")
    if not isinstance(personal, dict):
        personal = {}

    def _list_of_dicts(key):
        items = result.get(key)
        if not isinstance(items, list):
            return []
        return [dict(item) for item in items if isinstance(item, dict)]

    skills = result.get("skills")
    if not isinstance(skills, list):
        skills = []
    skills = [_clean(s) for s in skills if isinstance(s, str) and s.strip()]

    shaped = {
        "personal_information": {
            "full_name": _clean(personal.get("full_name")
                                or personal.get("name") or ""),
            "email": _clean(personal.get("email") or ""),
            "phone": _clean(personal.get("phone")
                            or personal.get("phone_number") or ""),
            "location": _clean(personal.get("location") or ""),
            "linkedin": _clean(personal.get("linkedin") or ""),
            "github": _clean(personal.get("github") or ""),
            "portfolio": _clean(personal.get("portfolio") or ""),
        },
        "summary": _clean(result.get("summary") or ""),
        "skills": skills,
        "education": _list_of_dicts("education"),
        "experience": _list_of_dicts("experience"),
        "projects": _list_of_dicts("projects"),
        "certifications": _list_of_dicts("certifications"),
    }
    shaped = _rebalance_sections(shaped)
    return shaped


def _looks_parsed(resume: dict) -> bool:
    """Cheap sanity check: did the model actually produce anything
    usable? (name or a skill or an experience entry)"""
    personal = resume.get("personal_information", {})
    return bool(
        personal.get("full_name")
        or resume.get("skills")
        or resume.get("experience")
        or resume.get("education")
    )


def _parse_json_block(content: str) -> dict:
    """The model must answer with JSON; tolerate markdown fences just
    in case."""
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if not match:
        raise ValueError("The model did not return a JSON object.")
    return json.loads(match.group(0))


def shape_parsed_resume(result) -> dict:
    """Validate + normalise the BROWSER's parsed resume before it is
    stored (POST /me/resume/parse {"resume": …}). Raises ValueError
    when the payload is not usable — the endpoint turns that into a
    parse_status="failed" row instead of a 400, so the raw text is
    never lost."""
    if not isinstance(result, dict):
        raise ValueError("The parsed resume must be a JSON object.")
    shaped = _shape(result)
    if not _looks_parsed(shaped):
        raise ValueError(
            "The parsed resume has no usable data (no name, skill or "
            "experience entry).")
    return shaped


def parse_resume(content: bytes, model: str | None = None) -> dict:
    """Full pipeline: PDF bytes → {resume, raw_text, parse_status,
    parse_error}. Never raises — failures are reported through
    ``parse_status``/``parse_error`` so the upload always succeeds."""
    model = model or OLLAMA_MODEL
    out = {"resume": {}, "raw_text": "", "parse_status": PARSE_STATUS_FAILED,
           "parse_error": None}
    try:
        raw_text = extract_pdf_text(content)
    except ValueError as exc:
        out["parse_error"] = str(exc)
        return out
    out["raw_text"] = raw_text

    try:
        # CHANGED: fast cached probe — when the local AI is down the
        # parse fails in seconds with a clear, ACTIONABLE message
        # (exact reason + the host-side fix) instead of hanging on a
        # full request timeout.
        if not is_available(logger):
            why = last_error_detail() or f"not reachable at {describe_host()}"
            raise RuntimeError(
                f"{why}. HOST-SIDE FIX: 1) on the host, make sure Ollama is "
                "running and exposed to the network — Windows Ollama app: "
                "Settings → 'Expose Ollama to the network' (OLLAMA_HOST="
                "0.0.0.0), CLI: set OLLAMA_HOST=0.0.0.0 and restart Ollama; "
                "2) pull the model: ollama pull " + model + "; 3) test it in "
                "the host browser: http://localhost:11434 should say "
                "'Ollama is running'.")
        client = get_client()
        response = client.chat(
            model=model,
            messages=[{"role": "user",
                       "content": _PROMPT + raw_text}],
            format="json",
            options={"temperature": 0, "num_ctx": 16384,
                     "num_predict": 2048},
        )
        result = _parse_json_block(response["message"]["content"])
        if not isinstance(result, dict):
            raise ValueError("The model returned a non-object JSON value.")
        resume = _shape(result)
        if not _looks_parsed(resume):
            raise ValueError(
                "The model returned JSON without usable resume data.")
        out["resume"] = resume
        out["parse_status"] = PARSE_STATUS_OK
        logger.info("Resume parsed with local model %s.", model)
    except Exception as exc:  # noqa: BLE001 — Ollama down, bad JSON, …
        logger.warning("Resume parsing failed: %s", exc)
        out["parse_error"] = (
            f"Local AI could not structure this resume ({exc}). "
            "The raw text was saved — fill the profile form manually or "
            "retry the parse.")
    return out
