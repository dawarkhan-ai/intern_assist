"""Resolve unambiguous application labels against their own profile sections."""

import re


def field_intent(field):
    if str(field.get("type") or "").lower() == "file":
        return None
    label = re.sub(r"[^a-z0-9]+", " ", str(field.get("label") or "").lower()).strip()
    if not label:
        return None
    if re.search(r"\b(why|reason (for|to)|motivation|motivates|interested in|what makes|what interests|tell us about|describe|explain|elaborate|cover letter|personal statement|essay)\b", label):
        return "written_answer"
    if re.search(r"\b(applying|desired|target|applied for)\b", label) and re.search(r"\b(job title|position title|role|position)\b", label):
        return "written_answer"
    if re.fullmatch(r"(?:(?:your|expected|desired|salary|compensation|pay|expectation|expectations) ?)+", label) and re.search(r"\b(expected|desired|expectation|expectations)\b", label) and re.search(r"\b(salary|compensation|pay)\b", label):
        return "salary_expectation"
    if re.search(r"\b(applying|application|desired|target|expected|applied for)\b", label):
        return None
    if re.search(r"\b(job title|position title|designation|most recent role|latest role)\b", label):
        if "current" in label:
            return "current_title"
        return "job_title"
    if re.search(r"\b(current employer|current company)\b", label):
        return "current_employer"
    if re.search(r"\b(most recent employer|last employer|latest employer|most recent company)\b", label):
        return "employer"
    if re.search(r"\b(university name|college name|school name|institution name)\b", label) or label in ("university", "college", "school", "institution"):
        return "institution"
    if re.search(r"\b(degree earned|highest degree|degree completed|degree qualification)\b", label) or label == "degree":
        return "degree"
    if re.search(r"\b(graduation year|year of graduation)\b", label):
        return "graduation_year"
    if re.fullmatch(r"(?:(?:brief|professional|personal|your) )*(?:bio|summary)", label):
        return "summary"
    if re.fullmatch(r"(?:(?:your|relevant|professional|key|list) )*certifications?", label):
        return "certifications"
    if re.fullmatch(r"(?:(?:your|relevant|selected|key|list) )*projects", label):
        return "projects"
    if re.fullmatch(r"(?:(?:list|your|relevant|key|technical|professional|core|programming) )*(?:skills|competencies)", label):
        return "skills"
    return None


def profile_value(intent, profile, field):
    if intent == "written_answer":
        answers = profile.get("application_answers") or {}
        if not isinstance(answers, dict):
            return None
        keys = [field.get("id"), field.get("name")]
        label = str(field.get("label") or "").lower()
        if "cover letter" in label:
            keys.append("cover_letter")
        for key in keys:
            value = answers.get(key) if key else None
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    if intent == "summary":
        personal = profile.get("personal_information") or {}
        value = profile.get("summary") or (
            personal.get("summary") if isinstance(personal, dict) else None
        )
    elif intent == "certifications":
        certs = profile.get("certifications") or []
        value = [item.get("name") if isinstance(item, dict) else item for item in certs] if isinstance(certs, list) else None
        value = [item for item in value if item is not None] if value else None
    elif intent == "projects":
        projects = profile.get("projects") or []
        value = [item.get("name") if isinstance(item, dict) else item for item in projects] if isinstance(projects, list) else None
        value = [item for item in value if item is not None] if value else None
    elif intent == "skills":
        value = profile.get("skills")
    elif intent == "salary_expectation":
        sources = (profile.get("application_answers") or {}, profile, profile.get("personal_information") or {})
        value = next((source.get(key) for source in sources if isinstance(source, dict)
                      for key in ("salary_expectation", "expected_salary") if source.get(key) not in (None, "")), None)
    else:
        if intent in ("current_title", "current_employer"):
            entries = profile.get("experience") or []
            if not isinstance(entries, list):
                return None
            active = [entry for entry in entries if isinstance(entry, dict) and
                      (entry.get("is_current") is True or re.search(
                          r"\b(present|current|ongoing|now)\b", str(entry.get("end_date") or entry.get("duration") or ""), re.I))]
            if len(active) != 1:
                return None
            keys = ("role", "job_title", "title", "designation") if intent == "current_title" else ("company", "employer", "company_name")
            value = next((active[0].get(key) for key in keys if active[0].get(key) not in (None, "")), None)
            return str(value).strip() if isinstance(value, (str, int, float)) and not isinstance(value, bool) else None
        section, keys = {
            "job_title": ("experience", ("role", "job_title", "title", "designation")),
            "employer": ("experience", ("company", "employer", "company_name")),
            "institution": ("education", ("institution", "university", "college", "school")),
            "degree": ("education", ("degree", "qualification")),
            "graduation_year": ("education", ("year", "graduation_year", "end_year")),
        }.get(intent, (None, ()))
        entries = (profile.get(section) or []) if section else []
        if isinstance(entries, dict):
            entries = [entries]
        entry = entries[0] if isinstance(entries, list) and entries else None
        value = next((entry.get(key) for key in keys if entry.get(key) not in (None, "")), None) if isinstance(entry, dict) else None
    if isinstance(value, list):
        parts = [str(item).strip() for item in value if isinstance(item, (str, int, float)) and str(item).strip()]
        return ", ".join(parts) or None
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value).strip() or None
    return None
