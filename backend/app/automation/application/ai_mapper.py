import json
import logging
import re

# All AI inference runs on the user's computer via the browser AI bridge
# (app/services/ai_broker.py) using the exact ModelEvaluation best-test
# prompts and configurations:
#   - qwen3.5:2b-q4_K_M          -> Test 3
#   - llama3.2:1b-instruct-q4_K_M -> Test 2
from app.services import ai_broker
from app.services.session_store import store

logger = logging.getLogger("autofill")

DEFAULT_FIELD_MATCHING_MODEL = "qwen3.5:2b-q4_K_M"

_QWEN_FM_SYSTEM_PROMPT = """You are an accurate web job-application field mapping engine.
Map EVERY form field to its candidate profile SCHEMA KEY PATH (never actual candidate values like names, emails, phones, or company names).

Return ONLY valid JSON:
{
  "mappings": [
    {
      "field_id": "<exact field_id from the web form>",
      "mapping_type": "<one of: direct, derived, array_item, file_upload, boolean_check, unmapped_custom>",
      "mapped_profile_field": "<exact path string or null>"
    }
  ]
}

CRITICAL TYPE <-> PATH CONSISTENCY RULES:
1. If mapped_profile_field starts with "experience[" or "education[" (containing `[0]` or `[1]`), mapping_type MUST be "array_item" — NEVER "direct" or "derived"! (Sole exception: "currently work here" -> "derived", "experience[0].end_date (== 'Present')".)
2. If mapping_type is "file_upload", mapped_profile_field MUST be "SOURCE_RESUME_PDF" (file input) or "SOURCE_RESUME_TEXT" (pasted CV textarea) — NEVER null.
3. If mapped_profile_field is null, mapping_type MUST be "boolean_check" or "unmapped_custom" — NEVER put descriptive text inside mapped_profile_field!
4. SINGLE vs SPLIT rule (do NOT over-qualify bare fields!):
   - Single full/legal name field -> "direct", "full_name" (ONLY use "derived" + "full_name (first token)" / "full_name (last token)" for separate First Name / Last Name inputs).
   - Single phone field -> "direct", "phone" (ONLY use "derived" + "phone (country code)" / "phone (national number)" when split into separate code + number inputs).
   - Single location/city field -> "direct", "location" (ONLY use "derived" + "location (city)" / "location (state)" / "location (country)" when address is split into multiple inputs; standalone State field -> "derived", "location (state)").
   - General spoken languages field -> "direct", "languages" (ONLY use CEFR qualifier for explicit German/French/English proficiency fields; NEVER invent "(all languages)" or "(Hindi CEFR)").
5. Do NOT force unrelated custom screening questions or Lever `cards[...]` fields onto profile paths — return "unmapped_custom" with JSON null.

Exact allowed paths by type:
- "direct": full_name, email, phone, location, linkedin, github_or_portfolio, summary, skills, certifications, projects, languages
- "derived": full_name (first token), full_name (last token), location (city), location (state), location (country), phone (country code), phone (national number), experience (computed duration), experience[0].end_date (== 'Present'), languages (German CEFR), languages (French CEFR), languages (English CEFR)
- "array_item": experience[0].company, experience[1].company, experience[0].role, experience[0].location, experience[0].start_date, experience[0].highlights, education[0].institution, education[0].degree, education[0].grade, education[0].year_or_period
- "file_upload": SOURCE_RESUME_PDF, SOURCE_RESUME_TEXT
- "boolean_check": null (consent / GDPR / privacy / terms / policy / declaration checkboxes ONLY)
- "unmapped_custom": null (cover letters, EEO/demographics, salary/CTC, notice period, availability/start date, visa/work permit/sponsorship, relocation/work mode, referral/source checkboxes, street address, salutation, govt ID/PAN/clearance, hidden/UTM/honeypot, alternate email, sliders, custom essays, Lever custom cards)

Note: In "How did you hear about us" checkboxes, keep general sources (Recruiter, Careers Page, University, X, Podcast, Community, Customer) as "unmapped_custom" with null.
Include EVERY field_id from the web form exactly once. Pure JSON only."""

_QWEN_FM_USER_TEMPLATE = """Map every web form field below to its candidate profile SCHEMA KEY PATH (NOT candidate data values).

CANDIDATE PROFILE JSON (reference only):
{profile_json}

WEB FORM METADATA:
{form_meta_json}

WEB FORM FIELDS JSON ({field_count} fields):
{fields_json}

Final self-check before emitting JSON:
- Every "experience[0/1].*" and "education[0].*" path uses mapping_type "array_item" (not "direct"/"derived").
- Full name -> "full_name", single phone -> "phone", single city/location -> "location", all languages -> "languages".
- file_upload -> "SOURCE_RESUME_PDF" or "SOURCE_RESUME_TEXT".
- Custom questions / Lever cards / cover letters / EEO / salary / visa -> "unmapped_custom" with null (never descriptive strings)."""

_LLAMA_FM_SYSTEM_PROMPT = """You are a precise web job-application field mapping engine.
Output ONLY a valid JSON object: {"mappings": [ ... ]} with EXACTLY one compact object per field_id listed in REQUIRED FIELD_IDS IN ORDER.

Each object MUST contain ONLY these 3 keys (NO extra keys like derived_type or raw_platform_type):
- "field_id": exact string from REQUIRED FIELD_IDS IN ORDER
- "mapping_type": EXACTLY ONE of these 6 strings:
  "direct", "derived", "array_item", "file_upload", "boolean_check", "unmapped_custom"
  (NEVER use widget words like "text", "email", "tel", "select", "file", "checkbox", "radio_cards", "hidden_tracking", "number", "range", or "textarea".)
- "mapped_profile_field": exact path from the CLOSED ALLOWLIST below, OR null

CLOSED ALLOWLIST (use ONLY these exact strings — NEVER invent email_eu, mobile_no, linkedin_profile, website, work_permit, current_org, or copy field_id!):
1. "direct" -> full_name, email, phone, location, linkedin, github_or_portfolio, summary, skills, certifications, projects, languages
   - Full Name / Legal Name / पूरा नाम -> "full_name"
   - Primary Email / Courriel / ईमेल -> "email"
   - Phone / Mobile / मोबाइल -> "phone"
   - Full Location / Current City / शहर -> "location"
   - LinkedIn URL / Profile -> "linkedin"
   - GitHub / Portfolio / Website / Research Profile -> "github_or_portfolio"
   - Summary / Bio / About / सारांश -> "summary"
   - Skills / Tech Stack / Tools -> "skills"
   - Certifications / Licenses -> "certifications"
   - Projects / CVEs / Publications -> "projects"
   - Spoken Languages -> "languages"
2. "derived" ->
   - First Name / Given Name / Prénom / Vorname -> "full_name (first token)"
   - Last Name / Family Name / Nom / Nachname -> "full_name (last token)"
   - City only -> "location (city)" | State only / राज्य -> "location (state)" | Country only -> "location (country)"
   - Phone country code only -> "phone (country code)" | Local phone without code -> "phone (national number)"
   - Total years of experience -> "experience (computed duration)"
   - "Currently work here" checkbox -> "experience[0].end_date (== 'Present')"
3. "array_item" (MUST use "array_item", NOT "direct"! Use snake_case keys, NOT camelCase!):
   - Current / #1 employer / कंपनी -> "experience[0].company" | #2 employer -> "experience[1].company"
   - Current / #1 job title / role / पद -> "experience[0].role"
   - Current job location -> "experience[0].location"
   - Current job start date -> "experience[0].start_date"
   - Current job highlights / description -> "experience[0].highlights"
   - University / College / Institute -> "education[0].institution"
   - Degree / Major -> "education[0].degree" | GPA/CGPA/Grade -> "education[0].grade" | Year -> "education[0].year_or_period"
4. "file_upload" (MUST use "file_upload", NOT "direct"!):
   - Resume / CV file upload -> "SOURCE_RESUME_PDF"
   - Pasted Resume / CV text -> "SOURCE_RESUME_TEXT"
5. "boolean_check" -> mapped_profile_field MUST be null:
   - Consent, GDPR, privacy, terms, policy, acknowledgement, honesty, declaration checkbox.
6. "unmapped_custom" -> mapped_profile_field MUST be null:
   - Cover letter (upload or text), "How did you hear" / referral / source checkboxes, EEO / gender / race / ethnicity / nationality / veteran / disability, salary / CTC / expected compensation, notice period / start date / availability, visa / work permit / sponsorship / work authorization, work mode / relocation / travel, alternate / recovery email, street address, salutation / title, PAN / govt ID / membership / clearance number, hidden / UTM / honeypot fields, custom screening essays / Lever cards / self-ratings.

Rules:
- Map EVERY field_id in REQUIRED FIELD_IDS IN ORDER exactly once, in compact single-line JSON objects.
- Pure JSON only — no commentary, no markdown, no extra keys."""

_LLAMA_FM_USER_TEMPLATE = """CANDIDATE PROFILE JSON (reference only — do NOT echo back):
{profile_json}

WEB FORM: {platform} ({field_count} fields)
{fields_text}

REQUIRED FIELD_IDS IN ORDER ({field_count} total):
{field_id_list_json}

Return ONLY {{"mappings": [...]}} with exactly {field_count} entries in order, using ONLY the 3 keys "field_id", "mapping_type", and "mapped_profile_field"."""


def _format_fields_compact(fields: list[dict]) -> str:
    lines = []
    for idx, fld in enumerate(fields, start=1):
        fid = fld.get("field_id", "")
        parts = [f"{idx}. id={json.dumps(fid, ensure_ascii=False)}"]
        lbl = fld.get("label") or fld.get("aria_label")
        if lbl:
            lbl_s = str(lbl).replace("\n", " ").strip()
            if len(lbl_s) > 100:
                lbl_s = lbl_s[:97] + "..."
            parts.append(f"label={json.dumps(lbl_s, ensure_ascii=False)}")
        itype = fld.get("input_type") or fld.get("type") or fld.get("tag")
        if itype:
            parts.append(f"widget={itype}")
        ac = fld.get("autocomplete")
        if ac:
            parts.append(f"ac={ac}")
        opts = fld.get("options")
        if isinstance(opts, list) and opts:
            sample = [str(o.get("label") if isinstance(o, dict) else o) for o in opts[:4]]
            parts.append(f"opts={json.dumps(sample, ensure_ascii=False)}")
        lines.append(" | ".join(parts))
    return "\n".join(lines)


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


def _resolve_profile_path(mapped_path: str | None, mapping_type: str | None,
                          candidate_profile: dict):
    """Resolve a ModelEvaluation schema path (e.g. 'full_name',
    'location (city)', 'experience[0].company') to an actual candidate
    value from ``candidate_profile``, or None when unmapped."""
    if not mapped_path or mapping_type in ("unmapped_custom", "boolean_check", "file_upload"):
        return None

    norm = re.sub(r"\s+", " ", str(mapped_path).strip().lower())
    if norm in ("", "null", "none", "n/a", "unmapped", "unmapped_custom"):
        return None

    cand_p = candidate_profile.get("personal_information") or {}

    def _pick(*keys):
        for k in keys:
            v = cand_p.get(k) or candidate_profile.get(k)
            if v is not None and str(v).strip():
                return str(v).strip()
        return None

    full_name = _pick("full_name", "name")
    phone = _pick("phone", "phone_number")
    location = _pick("location")

    if norm == "full_name":
        return full_name
    if norm == "full_name (first token)":
        v = _pick("first_name", "firstname")
        if v:
            return v
        return full_name.split()[0] if full_name else None
    if norm == "full_name (last token)":
        v = _pick("last_name", "lastname", "surname")
        if v:
            return v
        parts = full_name.split() if full_name else []
        return " ".join(parts[1:]) if len(parts) >= 2 else None
    if norm == "email":
        return _pick("email")
    if norm == "phone":
        return phone
    if norm == "phone (country code)":
        m = re.match(r"^\s*(\+\d{1,4})", phone or "")
        return m.group(1) if m else None
    if norm == "phone (national number)":
        if not phone:
            return None
        return re.sub(r"^\s*\+\d{1,4}[\s-]*", "", phone).strip() or None
    if norm == "location":
        return location
    if norm in ("location (city)", "location (state)", "location (country)"):
        if not location:
            return None
        parts = [p.strip() for p in location.split(",") if p.strip()]
        if norm == "location (city)":
            return parts[0] if parts else location
        if norm == "location (state)":
            return parts[1] if len(parts) >= 3 else (parts[1] if len(parts) == 2 else None)
        if norm == "location (country)":
            return parts[-1] if len(parts) >= 2 else None
    if norm == "linkedin":
        return _pick("linkedin")
    if norm == "github_or_portfolio":
        return _pick("github", "portfolio", "github_or_portfolio", "website")
    if norm == "summary":
        return candidate_profile.get("summary") or None
    if norm == "skills":
        sk = candidate_profile.get("skills") or []
        return ", ".join(str(s) for s in sk) if isinstance(sk, list) and sk else None
    if norm == "certifications":
        certs = candidate_profile.get("certifications") or []
        if isinstance(certs, list) and certs:
            return ", ".join(c.get("name", str(c)) if isinstance(c, dict) else str(c) for c in certs)
        return None
    if norm == "projects":
        projs = candidate_profile.get("projects") or []
        if isinstance(projs, list) and projs:
            return ", ".join(p.get("name", str(p)) if isinstance(p, dict) else str(p) for p in projs)
        return None
    if norm.startswith("languages"):
        langs = candidate_profile.get("languages") or []
        return ", ".join(str(l) for l in langs) if isinstance(langs, list) and langs else None

    m_arr = re.match(r"^(experience|education)\[(\d+)\]\.([a-z_]+)", norm)
    if m_arr:
        section, idx_s, key = m_arr.group(1), int(m_arr.group(2)), m_arr.group(3)
        arr = candidate_profile.get(section) or []
        if isinstance(arr, list) and 0 <= idx_s < len(arr) and isinstance(arr[idx_s], dict):
            item = arr[idx_s]
            val = item.get(key)
            if val is None and key in ("year_or_period", "start_date"):
                val = item.get("year") or item.get("duration")
            if val is None and key == "highlights":
                val = item.get("description")
            if isinstance(val, list):
                return "\n".join(str(x) for x in val) if val else None
            return str(val).strip() if val is not None and str(val).strip() else None

    return None


def ai_map(remaining_fields, candidate_profile,
           model=None, session_id=None):

    model = model or DEFAULT_FIELD_MATCHING_MODEL

    # ==========================================
    # 1. NORMALIZE INPUT DATA
    # ==========================================

    if isinstance(remaining_fields, str):
        remaining_fields = json.loads(remaining_fields)

    if isinstance(candidate_profile, str):
        candidate_profile = json.loads(candidate_profile)

    # Callers may pass None — never crash on .get()
    candidate_profile = candidate_profile or {}

    # Accept a bare list of fields too; always work with a dict
    if isinstance(remaining_fields, list):
        remaining_fields = {"fields": remaining_fields}
    if not isinstance(remaining_fields, dict):
        remaining_fields = {}

    if not remaining_fields:

        return {
            "fields": [],
            "manual_required_fields": []
        }

    website_fields = remaining_fields.get("fields", [])

    if not website_fields:

        return {
            "fields": [],
            "manual_required_fields": []
        }

    # `or {}` (NOT .get(k, {})) — a JSON null section (e.g.
    # "personal_information": null) would make .get return None and the
    # helpers below crash with AttributeError/TypeError.
    candidate_personal = candidate_profile.get("personal_information") or {}

    application_answers = \
        candidate_profile.get("application_answers") or {}

    # ==========================================
    # 2. HELPER FUNCTIONS
    # ==========================================

    def get_value(data, *keys):

        for key in keys:

            value = data.get(key)

            if value is not None and str(value).strip():
                return str(value).strip()

        return None

    def is_empty(value):

        return (
            value is None
            or (isinstance(value, str) and not value.strip())
        )

    def normalize(text):

        return re.sub(
            r"[^a-z0-9]+",
            " ",
            str(text).lower()
        ).strip()

    def validate_dropdown(value, options):

        if value is None:
            return None

        if not isinstance(value, (str, int, float)):
            return None

        value = str(value).strip()

        for option in options:

            if option.get("disabled"):
                continue

            option_value = str(
                option.get("value", "")
            ).strip()

            option_label = str(
                option.get("label", option.get("text", ""))
            ).strip()

            if not option_value and not option_label:
                continue

            placeholder = normalize(option_label)

            if placeholder in [
                "please select",
                "select",
                "select one",
                "select an option",
                "choose",
                "choose one",
                "please choose one"
            ]:
                continue

            if value == option_value or value == option_label:

                return option_value if option_value else option_label

        return None

    def validate_multiple_dropdown(values, options):

        if not isinstance(values, list):
            return None

        validated = []

        for value in values:

            matched = validate_dropdown(value, options)

            if matched is None:
                return None

            validated.append(matched)

        return validated if validated else None

    # ==========================================
    # 3. PERSONAL / LEGAL DECLARATIONS
    # ==========================================

    MANUAL_KEYWORDS = [

        "government employment",
        "government organization",
        "government organisation",
        "government institution",
        "public institution",
        "public body",
        "government employee",
        "government contractor",

        "citizenship",
        "citizen",
        "passport",
        "dual citizenship",
        "permanent resident",
        "permanent residency",
        "refugee",
        "asylum",

        "conflict of interest",
        "family member",
        "close personal relationship",
        "personal relationship",

        "non compete",
        "noncompete",
        "non competition",
        "non solicitation",
        "non disclosure",
        "nda",
        "prior employer agreement",
        "employment agreement",
        "restrictive agreement",

        "work permit",
        "residency permit",
        "residence permit",
        "sponsorship",
        "visa sponsorship",

        "regulatory authority",
        "purchasing from"

    ]

    def requires_manual_answer(field):

        label = normalize(field.get("label", ""))
        field_id = normalize(field.get("id", ""))

        combined_text = label + " " + field_id

        return any(
            keyword in combined_text
            for keyword in MANUAL_KEYWORDS
        )

    # ==========================================
    # 4. APPLICATION ANSWER LOOKUP
    # ==========================================

    def get_application_answer(field):

        field_id = field.get("id")

        # Exact field ID matching

        if field_id and field_id in application_answers:

            answer = application_answers[field_id]

            if answer is not None:

                if not isinstance(answer, str) or answer.strip():
                    return answer

        # Semantic key matching

        label = normalize(field.get("label", ""))

        answer_key_map = {

            "government employment": "government_employment",
            "citizenship": "citizenship",
            "conflict of interest": "conflict_of_interest",
            "work permit": "work_permit",
            "residency permit": "residency_permit",
            "residence permit": "residency_permit",
            "family member": "family_relationship",
            "close personal relationship": "family_relationship",
            "sponsorship": "employment_sponsorship"

        }

        for keyword, answer_key in answer_key_map.items():

            if keyword in label and answer_key in application_answers:

                answer = application_answers[answer_key]

                if answer is not None:

                    if not isinstance(answer, str) or answer.strip():
                        return answer

        return None

    # ==========================================
    # 5. PERSONAL INFORMATION
    # ==========================================

    full_name = get_value(candidate_personal, "full_name", "name")

    email = get_value(candidate_personal, "email")

    phone = get_value(candidate_personal, "phone", "phone_number")

    # ==========================================
    # 6. PREPARE NAME
    # ==========================================

    first_name = get_value(candidate_personal, "first_name", "firstname")

    last_name = get_value(candidate_personal, "last_name", "lastname", "surname")

    # Full name fallback

    if full_name:

        name_parts = full_name.split()

        if not first_name and name_parts:
            first_name = name_parts[0]

        if not last_name and len(name_parts) >= 2:
            last_name = " ".join(name_parts[1:])

    # ======================================
    # 7. MATCH FIELDS (split rule/python vs batch LLM)
    # ======================================

    # First pass: determine which fields need LLM matching so we can
    # dispatch them in ONE batch using the exact ModelEvaluation
    # FieldMatchingEva prompt & configuration.
    llm_candidates = []
    llm_field_ids: dict[int, str] = {}
    for index, field in enumerate(website_fields, start=1):
        label = str(field.get("label") or "")
        field_type = (field.get("type") or "").lower()
        label_lower = label.lower()
        constraints = field.get("constraints")
        if not isinstance(constraints, dict):
            constraints = {}
        if constraints.get("readonly"):
            continue
        if requires_manual_answer(field):
            continue
        if field_type in ["radio", "radiogroup", "checkbox"]:
            continue
        if (
            "first name" in label_lower
            or "last name" in label_lower
            or "email" in label_lower
            or "phone" in label_lower
            or "mobile" in label_lower
        ):
            continue
        fid = str(field.get("id") or field.get("name") or f"field_{index}")
        if fid in llm_field_ids.values():
            fid = f"{fid}__{index}"
        llm_field_ids[index] = fid
        raw_opts = field.get("options") or []
        opts_sample = raw_opts[:6] if isinstance(raw_opts, list) else []
        llm_candidates.append({
            "field_id": fid,
            "label": label,
            "type": field_type,
            "input_type": field.get("input_type") or field_type,
            "autocomplete": field.get("autocomplete"),
            "placeholder": field.get("placeholder"),
            "options": opts_sample,
            "required": field.get("required"),
            "constraints": constraints,
        })

    llm_resolved: dict[str, tuple[str | None, str | None]] = {}
    if llm_candidates and session_id:
        profile_json_str = json.dumps(candidate_profile, ensure_ascii=False)
        normalized_model = model.strip().lower()
        if normalized_model.startswith("llama3.2:1b"):
            fid_list = [f["field_id"] for f in llm_candidates]
            user_prompt = _LLAMA_FM_USER_TEMPLATE.format(
                profile_json=profile_json_str,
                platform="web_form",
                field_count=len(llm_candidates),
                fields_text=_format_fields_compact(llm_candidates),
                field_id_list_json=json.dumps(fid_list, ensure_ascii=False),
            )
            messages = [
                {"role": "system", "content": _LLAMA_FM_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]
            options = {"temperature": 0.0, "num_ctx": 8192, "num_predict": 2048}
            think = None
            full_prompt = f"{_LLAMA_FM_SYSTEM_PROMPT}\n\n{user_prompt}"
        else:
            # qwen3.5:2b-q4_K_M (Test 3) & default
            user_prompt = _QWEN_FM_USER_TEMPLATE.format(
                profile_json=profile_json_str,
                form_meta_json=json.dumps({"total_fields": len(llm_candidates)}),
                field_count=len(llm_candidates),
                fields_json=json.dumps(llm_candidates, ensure_ascii=False),
            )
            messages = [
                {"role": "system", "content": _QWEN_FM_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]
            options = {"temperature": 0.0, "num_ctx": 8192, "num_predict": 2048}
            think = False if normalized_model.startswith("qwen3.5:2b") else None
            full_prompt = f"{_QWEN_FM_SYSTEM_PROMPT}\n\n{user_prompt}"

        bridge_content = ai_broker.request_inference(
            session_id,
            "field_match",
            full_prompt,
            model,
            messages=messages,
            options=options,
            think=think,
            response_format="json",
            cancel_check=lambda: store.is_cancelled(session_id),
        )
        if bridge_content:
            parsed_resp = _extract_json_dict(bridge_content)
            mappings = parsed_resp.get("mappings") if parsed_resp else None
            if isinstance(mappings, list):
                for item in mappings:
                    if not isinstance(item, dict):
                        continue
                    fid = item.get("field_id")
                    if not isinstance(fid, str):
                        continue
                    m_type = item.get("mapping_type")
                    m_path = item.get("mapped_profile_field")
                    val = _resolve_profile_path(m_path, m_type, candidate_profile)
                    llm_resolved[fid] = (val, m_type)
            else:
                logger.warning("AI bridge returned invalid field_match JSON.")

    mapped_fields = []
    manual_required_fields = []

    for index, field in enumerate(website_fields, start=1):

        label = str(field.get("label") or "")
        field_type = (field.get("type") or "").lower()
        label_lower = label.lower()

        logger.debug("Processing %d/%d: %s", index, len(website_fields), label)

        value = None
        value_source = None
        manual_required = False

        # Constraints may be missing or a non-dict — never crash on .get()
        constraints = field.get("constraints")
        if not isinstance(constraints, dict):
            constraints = {}

        # ======================================
        # 8. READONLY FIELDS
        # ======================================

        if constraints.get("readonly"):

            value = field.get("value")

            if not is_empty(value):
                value_source = "website_readonly"

            else:
                value = None

        # ======================================
        # 9. PERSONAL / LEGAL DECLARATIONS
        # ======================================

        elif requires_manual_answer(field):

            value = get_application_answer(field)

            if value is not None:

                value_source = "candidate_application_answers"

            else:

                manual_required = True

                logger.info("Manual answer required: %s", label)

        # ======================================
        # 10. RADIO / CHECKBOX
        # ======================================

        elif field_type in ["radio", "radiogroup", "checkbox"]:

            # An explicitly recorded application answer must win over
            # forcing a manual answer.
            value = get_application_answer(field)

            if value is not None:

                value_source = "candidate_application_answers"

            else:

                value = None
                manual_required = True

                logger.info("Manual answer required: %s", label)

        # ======================================
        # 11. PYTHON-BASED EXACT MATCHING
        # ======================================

        elif "first name" in label_lower:

            value = first_name
            value_source = "personal_information"

        elif "last name" in label_lower:

            value = last_name
            value_source = "personal_information"

        elif "email" in label_lower:

            value = email
            value_source = "personal_information"

        elif (
            "country code" in label_lower
            and (
                field_type in ["select", "combobox", "dropdown", "selectbox"]
                or "country" in (
                    str(field.get("name") or "")
                    + " "
                    + str(field.get("id") or "")
                ).lower()
                or bool(field.get("options"))
            )
        ):
            # Dedicated phone country-code selector. The full phone
            # number used to land in this field, because "phone" in
            # "phone country code" matched the generic phone branch below.
            # Only the leading +NN prefix belongs here. (Labels like
            # Lever's "Phone (include country code)" are plain text inputs
            # without country in name/id and without options, so they
            # still fall through to the full-phone branch.)
            prefix_match = re.match(r"^\s*(\+\d{1,4})", phone or "")

            if prefix_match:

                value = prefix_match.group(1)
                value_source = "personal_information"

        elif "phone" in label_lower or "mobile" in label_lower:

            value = phone
            value_source = "personal_information"

        # ======================================
        # 12. LLM (OLLAMA VIA BROWSER BRIDGE) MATCHING
        # ======================================

        else:

            fid = llm_field_ids.get(index)
            resolved_val, _ = llm_resolved.get(fid, (None, None)) if fid else (None, None)
            if not is_empty(resolved_val):
                value = resolved_val
                value_source = "llm"
            else:
                value = None

            # ======================================
            # 13. DROPDOWN VALIDATION
            # ======================================

        options = field.get("options", [])

        if value is not None:

            # Dropdown/selectbox types must be validated, otherwise an
            # unvalidated LLM value can fail later in the filler. The
            # scraper signals a multi-select via the ``multiple`` flag
            # (its ``type`` is the tag name — "select-multiple" never
            # occurs), so route those through the list validator.
            if field_type in [
                "select", "select-one", "combobox",
                "dropdown", "selectbox",
            ]:

                if field.get("multiple"):

                    value = validate_multiple_dropdown(
                        value,
                        options
                    )

                else:

                    value = validate_dropdown(
                        value,
                        options
                    )

                if value is None:
                    value_source = None

        # ======================================
        # 14. TEXT CONSTRAINT VALIDATION
        # ======================================

        if value is not None and isinstance(value, str):

            max_length = constraints.get("max_length")
            min_length = constraints.get("min_length")

            if max_length is not None and len(value) > max_length:

                logger.warning("Value exceeds maximum length: %s", label)

                value = None
                value_source = None

            elif min_length is not None and len(value) < min_length:

                logger.warning("Value below minimum length: %s", label)

                value = None
                value_source = None

        logger.debug("Matched value: %s (source: %s)", value, value_source)

        # ======================================
        # 15. MANUAL REQUIRED TRACKING
        # ======================================

        required = field.get("required")

        is_required = (
            required is True
            or required == 1
            or str(required).lower() == "true"
        )

        if is_required and is_empty(value):

            manual_required = True

        if manual_required:

            manual_required_fields.append({

                "id": field.get("id"),
                "label": label,
                # The `required` flag decides filler's mandatory_status
                # (0/1/2); without it every required manual question is
                # treated as optional.
                "required": bool(is_required),
                "reason": "Candidate input required.",

            })

        # ======================================
        # 16. SAVE MAPPED OUTPUT
        # ======================================

        mapped_fields.append({

            "selector": field.get("selector"),
            "widget_selector": field.get("widget_selector"),
            "is_custom_select": field.get("is_custom_select", False),
            "container_selector": field.get("container_selector"),

            "options": options,
            "constraints": constraints,

            # Pass the contenteditable flag through so filler can
            # route rich-text fields to the correct branch.
            "contenteditable": bool(field.get("contenteditable")),

            "name": field.get("name"),
            "id": field.get("id"),

            # Stable attributes carried through for filler's
            # resolve_locator fallbacks (the scraped CSS selector goes
            # stale on SPA re-renders; id/name/autocomplete/placeholder
            # survive) and its input-type aware fills. Without them the
            # AI-mapped fields lose every fallback the rule-mapped ones
            # have.
            "autocomplete": field.get("autocomplete"),
            "placeholder": field.get("placeholder"),
            "tag": field.get("tag"),
            "input_type": field.get("input_type"),

            # bool() — a None `required` must not leak into mapped fields
            # and made filler treat required fields as optional.
            "required": bool(field.get("required", False)),
            "control_visible": field.get("control_visible", True),

            "label": label,
            "value": value,
            "type": field_type,

            "value_source": value_source,
            "manual_required": manual_required

        })

    # ==========================================
    # 17. FINAL OUTPUT
    # ==========================================

    return {

        "fields": mapped_fields,

        "manual_required_fields": manual_required_fields

    }
