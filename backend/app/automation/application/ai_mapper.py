import json
import logging
import re
from datetime import date

# All AI inference runs on the user's computer via the browser AI bridge
# (app/services/ai_broker.py) using the exact ModelEvaluation best-test
# prompts and configurations (see app/automation/ai_prompts/field_matching.py):
#   - qwen3:4b-instruct-2507-q4_K_M -> Test 2
#   - qwen3.5:2b-q4_K_M           -> Test 3
#   - llama3.2:1b-instruct-q4_K_M -> Test 2
from app.automation.ai_prompts.field_matching import (
    FM_OLLAMA_OPTIONS as _FM_OLLAMA_OPTIONS,
    LLAMA_FM_SYSTEM_PROMPT as _LLAMA_FM_SYSTEM_PROMPT,
    LLAMA_FM_USER_TEMPLATE as _LLAMA_FM_USER_TEMPLATE,
    QWEN3_4B_FM_SYSTEM_PROMPT as _QWEN3_4B_FM_SYSTEM_PROMPT,
    QWEN3_4B_FM_USER_TEMPLATE as _QWEN3_4B_FM_USER_TEMPLATE,
    QWEN35_2B_FM_SYSTEM_PROMPT as _QWEN_FM_SYSTEM_PROMPT,
    QWEN35_2B_FM_USER_TEMPLATE as _QWEN_FM_USER_TEMPLATE,
)
from app.services import ai_broker
from app.services.session_store import store
from app.automation.application.app_utility import (
    split_location_parts,
    split_phone_parts,
    state_for_city,
)
from app.automation.application.field_values import field_intent, profile_value

logger = logging.getLogger("autofill")

DEFAULT_FIELD_MATCHING_MODEL = "qwen3.5:2b-q4_K_M"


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
    if not mapped_path or mapping_type not in ("direct", "derived", "array_item"):
        return None

    norm = re.sub(r"\s+", " ", str(mapped_path).strip().lower())
    is_present_flag = norm == "experience[0].end_date (== 'present')" and mapping_type == "derived"
    if not is_present_flag and re.match(r"^(experience|education)\[\d+\]\.", norm) and mapping_type != "array_item":
        return None
    if mapping_type == "array_item" and not re.match(r"^(experience|education)\[\d+\]\.", norm):
        return None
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
        cc, _ = split_phone_parts(phone)
        return cc
    if norm == "phone (national number)":
        if not phone:
            return None
        cc, national = split_phone_parts(phone)
        return national if cc or national else None
    if norm == "location":
        return location
    if norm in ("location (city)", "location (state)", "location (country)"):
        if not location:
            return None
        loc_parts = split_location_parts(location)
        if norm == "location (city)":
            return loc_parts.get("city") or location
        if norm == "location (state)":
            return loc_parts.get("state") or state_for_city(loc_parts.get("city"))
        if norm == "location (country)":
            return loc_parts.get("country")
    if norm == "experience (computed duration)":
        return _pick("years_of_experience", "total_experience")
    if norm == "experience[0].end_date (== 'present')":
        exps = candidate_profile.get("experience") or []
        if isinstance(exps, list) and exps and isinstance(exps[0], dict):
            item = exps[0]
            if item.get("is_current") is True:
                return True
            period = str(item.get("end_date") or item.get("duration") or "")
            return bool(re.search(r"\b(present|current|ongoing|now)\b", period, re.I))
        return None
    if norm == "linkedin":
        return _pick("linkedin")
    if norm == "github_or_portfolio":
        return _pick("github", "portfolio", "github_or_portfolio", "website")
    if norm == "summary":
        return candidate_profile.get("summary") or cand_p.get("summary") or None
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
        langs = candidate_profile.get("languages") or cand_p.get("languages") or []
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

            if not isinstance(option, dict):
                option = {"value": option, "label": option}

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
        if field_intent(field) is not None:
            continue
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
        if normalized_model.startswith("qwen3:4b"):
            fid_list = [f["field_id"] for f in llm_candidates]
            user_prompt = _QWEN3_4B_FM_USER_TEMPLATE.format(
                profile_json=profile_json_str,
                platform="web_form",
                field_count=len(llm_candidates),
                fields_text=_format_fields_compact(llm_candidates),
                field_id_list_json=json.dumps(fid_list, ensure_ascii=False),
            )
            messages = [
                {"role": "system", "content": _QWEN3_4B_FM_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]
            options = dict(_FM_OLLAMA_OPTIONS)
            think = None
            full_prompt = f"{_QWEN3_4B_FM_SYSTEM_PROMPT}\n\n{user_prompt}"
        elif normalized_model.startswith("llama3.2:1b"):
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
            options = dict(_FM_OLLAMA_OPTIONS)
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
            options = dict(_FM_OLLAMA_OPTIONS)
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

        elif field_intent(field) is not None:
            intent = field_intent(field)
            value = profile_value(intent, candidate_profile, field)
            if value is None:
                manual_required = True
            else:
                value_source = "candidate_application_answers" if intent == "written_answer" else "candidate_profile"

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
            # Use shared country-code splitter so separator-less numbers
            # like "+919876543210" resolve to "+91" instead of "+9198".
            cc, _ = split_phone_parts(phone)

            if cc:

                value = cc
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

        # HTML date inputs require ISO YYYY-MM-DD. A weak semantic match
        # (for example candidate state "Bavaria" to a label like "Pick
        # date...") must never be typed into a date widget as if it were
        # valid profile data.
        if value is not None and field_type == "date":
            try:
                date.fromisoformat(str(value).strip())
            except (TypeError, ValueError):
                logger.warning(
                    "Rejecting non-ISO date mapping for field %s: %r",
                    field.get("label") or field.get("id"), value,
                )
                value = None
                value_source = None
                manual_required = True
                manual_reason = "No valid date in candidate profile; answer manually."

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

        if isinstance(value, bool) and field_type not in (
            "checkbox", "checkboxes", "radio", "radiogroup"
        ):
            value = "Yes" if value else "No"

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
