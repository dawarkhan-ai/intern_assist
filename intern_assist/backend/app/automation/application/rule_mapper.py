import json
import app.automation.application.app_utility as app_ut


def rule_map(fields, resume, candidate_profile):

    if isinstance(fields, str):
        fields = json.loads(fields)

    if isinstance(resume, str):
        resume = json.loads(resume)

    if isinstance(candidate_profile, str):
        candidate_profile = json.loads(candidate_profile)

    if not isinstance(fields, list):
        raise TypeError("fields must be a list")

    candidate_data = app_ut.flatten_data(candidate_profile)
    resume_data_flat = app_ut.flatten_data(resume)

    # ==========================================
    # SYNTHESIZE FULL NAME
    # ==========================================

    first_name = (
        app_ut.get_source_value(
            candidate_data, app_ut.FIELD_ALIASES["first_name"]
        )
        or app_ut.get_source_value(
            resume_data_flat, app_ut.FIELD_ALIASES["first_name"]
        )
    )

    last_name = (
        app_ut.get_source_value(
            candidate_data, app_ut.FIELD_ALIASES["last_name"]
        )
        or app_ut.get_source_value(
            resume_data_flat, app_ut.FIELD_ALIASES["last_name"]
        )
    )

    if first_name and last_name:

        full_name = f"{first_name} {last_name}"

        if app_ut.get_source_value(
            candidate_data, app_ut.FIELD_ALIASES["name"]
        ) is None:
            candidate_data["full_name"] = full_name

        if app_ut.get_source_value(
            resume_data_flat, app_ut.FIELD_ALIASES["name"]
        ) is None:
            resume_data_flat["full_name"] = full_name

    # REVERSE SYNTHESIS — the profile stores full_name (the frontend
    # form's exact shape) but most application pages ask First name /
    # Last name separately. Without the split those fields stayed
    # unmatched even though the data was accurate.
    if not first_name or not last_name:

        full_name = app_ut.get_source_value(
            candidate_data, app_ut.FIELD_ALIASES["name"]
        ) or app_ut.get_source_value(
            resume_data_flat, app_ut.FIELD_ALIASES["name"]
        )

        if full_name:

            syn_first, syn_last = app_ut.split_full_name(full_name)

            for target in (candidate_data, resume_data_flat):

                if syn_first and not app_ut.get_source_value(
                    target, app_ut.FIELD_ALIASES["first_name"]
                ):
                    target["first_name"] = syn_first

                if syn_last and not app_ut.get_source_value(
                    target, app_ut.FIELD_ALIASES["last_name"]
                ):
                    target["last_name"] = syn_last

    # ==========================================
    # SYNTHESIZE ADDRESS PARTS FROM LOCATION
    # ==========================================

    # Most profiles store only a free-text location ("Mumbai,
    # Maharashtra 400001"), but application forms ask for City / State /
    # Pin code / Address line 1 separately. Split the location into
    # parts and expose each as its own source key (explicit profile
    # values always win — the synthesized parts only fill gaps).

    location_value = (
        app_ut.get_source_value(
            candidate_data, app_ut.FIELD_ALIASES["location"]
        )
        or app_ut.get_source_value(
            resume_data_flat, app_ut.FIELD_ALIASES["location"]
        )
    )

    if location_value:

        location_parts = app_ut.split_location_parts(str(location_value))

        for part_key in ("city", "state", "postal_code", "country"):

            part_value = location_parts.get(part_key)

            if not part_value:
                continue

            for target in (candidate_data, resume_data_flat):

                if app_ut.get_source_value(
                    target, app_ut.FIELD_ALIASES[part_key]
                ) is None:
                    target[part_key] = part_value

    # "Address" (full street address) fields: prefer an explicit
    # address_line1, else the whole location string.
    for target in (candidate_data, resume_data_flat):

        if app_ut.get_source_value(
            target, app_ut.FIELD_ALIASES["address"]
        ) is None:

            line1 = app_ut.get_source_value(
                target, app_ut.FIELD_ALIASES["address_line1"]
            )

            if line1:
                target["address"] = line1
            elif location_value:
                target["address"] = location_value

    # Country selects on ADDRESS blocks may legitimately fall back to
    # the candidate's nationality when nothing better exists.
    for target in (candidate_data, resume_data_flat):

        if app_ut.get_source_value(
            target, app_ut.FIELD_ALIASES["country"]
        ) is None:

            nationality = app_ut.get_source_value(
                target, app_ut.FIELD_ALIASES["nationality"]
            )

            if nationality:
                target["country"] = nationality

    # State selects fall back to the city→state table for the big
    # Indian metros (the common "City, State" profile shape with a
    # one-token city still leaves State unmatched otherwise).
    for target in (candidate_data, resume_data_flat):

        if app_ut.get_source_value(
            target, app_ut.FIELD_ALIASES["state"]
        ) is None:

            city = app_ut.get_source_value(
                target, app_ut.FIELD_ALIASES["city"]
            )

            state_for_city = app_ut.state_for_city(city)

            if state_for_city:
                target["state"] = state_for_city

    mapped_fields = []
    unmatched_fields = []
    manual_required_fields = []

    # ==========================================
    # FIELD MAPPING
    # ==========================================

    for field in fields:

        if not isinstance(field, dict):
            # Non-dict garbage must NOT be appended to
            # unmatched_fields — ai_map and filler call .get() on every
            # remaining field and would crash on it. Drop it here.
            continue

        label = str(field.get("label") or "")
        field_name = str(field.get("name") or "")
        field_id = str(field.get("id") or "")
        field_type = (field.get("type") or "").lower()

        # F2: constraints must be a dict, anything else ignored
        constraints = field.get("constraints")
        if not isinstance(constraints, dict):
            constraints = {}

        value = None
        value_source = None
        manual_required = False
        manual_reason = None

        required = app_ut.is_required(field)

        # canonical_key was built with `or` short-circuiting, so a
        # meaningless id ("cl", "f1", "txt1") shadowed the label entirely
        # and the field never matched via its label alias (e.g. a
        # contenteditable "Cover Letter" with id="cl" stayed unmatched).
        # Collect ALL candidate keys and try them in priority order.
        candidate_keys = []

        # 0. The autocomplete attribute is the browser's own semantic
        #    for the field ("address-line1", "tel", "postal-code") —
        #    the most reliable signal on ATS forms, so it leads.
        ac_key = app_ut.autocomplete_key(field.get("autocomplete"))
        if ac_key:
            candidate_keys.append(ac_key)

        for source in (field_name, field_id, label):
            key = app_ut.canonical(source) if source else None
            if key and key not in candidate_keys:
                candidate_keys.append(key)

        # Input-type hints (tel/email/url inputs with vague labels like
        # "Contact") — lowest priority, only used when nothing else
        # produced a value.
        _input_type = (
            field.get("input_type")
            or (field_type if field_type in (
                "tel", "email", "url", "number"
            ) else None)
        )
        _input_type_key = {
            "tel": "phone",
            "email": "email",
            "url": "portfolio",
        }.get(_input_type or "")
        if _input_type_key and _input_type_key not in candidate_keys:
            candidate_keys.append(_input_type_key)

        # F1: never KeyError on unknown canonical keys — fall back to the
        # canonical key itself as a direct source lookup
        alias_lists = []
        for key in candidate_keys:
            aliases = app_ut.FIELD_ALIASES.get(key) or [key]
            if aliases not in alias_lists:
                alias_lists.append(aliases)

        # Specific groups before the generic "name" group — a form
        # input named name="name" must not make a "First Name" label
        # resolve to the FULL name.
        alias_lists = app_ut.order_alias_lists(alias_lists)

        # Prefixed labels ("Please indicate your nationality",
        # "Your current location") never equal a canonical alias key
        # exactly, so the profile value stayed unused. Add conservative
        # whole-word embedded matches on top of the exact keys.
        for key in app_ut.find_embedded_alias_keys(label, field_name, field_id):
            aliases = app_ut.FIELD_ALIASES.get(key)
            if aliases and aliases not in alias_lists:
                alias_lists.append(aliases)

        def lookup_value(flat_data):
            """First non-empty value across alias lists (priority order)."""
            for aliases in alias_lists:
                found = app_ut.get_source_value(flat_data, aliases)
                if found is not None:
                    return found
            return None

        # ==========================================
        # READONLY FIELDS
        # ==========================================

        if constraints.get("readonly"):

            value = app_ut.clean_value(field.get("value"))

            if value is not None:
                value_source = "website_readonly"

            else:
                manual_required = True
                manual_reason = "Readonly field with no prefilled value."

        # ==========================================
        # MANUAL DECLARATIONS
        # ==========================================

        elif app_ut.requires_manual_answer(field):

            # The declarative regex also matches notice-period /
            # salary labels, which forced these fields to manual even when
            # the candidate profile provides them. If the label resolves to
            # a profile-backed alias key AND a value exists (matching the
            # options for selects), map it instead of forcing manual.
            _backed = None
            _backed_source = None
            _backed_keys = list(candidate_keys) + [
                _k for _k in app_ut.find_embedded_alias_keys(
                    label, field_name, field_id
                ) if _k not in candidate_keys
            ]
            for _key in _backed_keys:
                if _key not in app_ut.PROFILE_BACKED_KEYS:
                    continue
                _aliases = app_ut.FIELD_ALIASES.get(_key) or [_key]
                _v = app_ut.get_source_value(candidate_data, _aliases)
                if _v is not None:
                    _backed, _backed_source = _v, "candidate_profile"
                    break
                _v = app_ut.get_source_value(resume_data_flat, _aliases)
                if _v is not None:
                    _backed, _backed_source = _v, "resume"
                    break

            _textish = field_type in (
                "input", "text", "number", "tel", "email", "url",
                "textarea", "date",
            ) or not field_type

            if _backed is not None and (
                (
                    field_type in app_ut._SELECT_TYPES
                    or app_ut._is_checkbox_type(field_type)
                )
                and field.get("options")
            ):
                _opt = app_ut.match_option(field.get("options"), _backed)
                if _opt is None:
                    _backed = None
                elif _opt.get("value") not in (None, ""):
                    _backed = _opt.get("value")
                else:
                    _backed = _opt.get("label") or _opt.get("text")

            elif _backed is not None and not _textish:
                # Choice-like widget without scrapeable options — the
                # value cannot be applied blindly; keep it manual.
                _backed = None

            if _backed is not None:
                # A text input cannot render a raw boolean — "True"
                # would be typed into the form.
                if isinstance(_backed, bool):
                    _backed = "Yes" if _backed else "No"
                value = _backed
                value_source = _backed_source
            else:
                manual_required = True
                manual_reason = (
                    "Declarative/eligibility question — candidate must answer."
                )

        else:

            handled = False

            # ======================================
            # PHONE COUNTRY CODE
            # ======================================

            # Only treat this as a dedicated CC selector — NOT a phone
            # input whose label merely mentions "country code" (e.g.
            # Lever's "Phone (include country code)"). Shared helper so
            # scraper hints (autocomplete=tel-country-code), name/id
            # (countryCode) and literal labels all agree.
            _is_cc_selector = app_ut.is_country_code_label(
                label,
                name=field_name or field_id,
                autocomplete=field.get("autocomplete"),
            ) and (
                field_type in app_ut._SELECT_TYPES
                or field_type in ("input", "text", "tel", "")
                or "country" in app_ut._norm(field_name or field_id)
            )

            if _is_cc_selector:

                phone_val = app_ut.get_source_value(
                    candidate_data,
                    app_ut.FIELD_ALIASES["phone"]
                )

                cc_source = "candidate_profile"

                if phone_val is None:

                    phone_val = app_ut.get_source_value(
                        resume_data_flat,
                        app_ut.FIELD_ALIASES["phone"]
                    )

                    if phone_val is not None:
                        cc_source = "resume"

                _cc, _number = app_ut.split_phone_parts(phone_val)

                prefix_match = _cc  # e.g. "+91" — None when no code present

                if prefix_match:

                    options = field.get("options") or []

                    opt = app_ut.match_option(
                        options,
                        prefix_match
                    )

                    if opt is not None:

                        value = (
                            opt.get("value")
                            if opt.get("value") not in (None, "")
                            else prefix_match
                        )

                        value_source = cc_source
                        handled = True

                    elif not options:
                        # F6: no options -> plain text input; the prefix
                        # itself is the correct value
                        value = prefix_match
                        value_source = cc_source
                        handled = True

            # ======================================
            # RADIO / CHECKBOX / MULTISELECT
            # ======================================

            if not handled and field_type in app_ut._CHOICE_TYPES:

                options = field.get("options") or []

                raw = None
                raw_source = None

                if alias_lists:

                    raw = lookup_value(candidate_data)
                    raw_source = "candidate_profile"

                    if raw is None:
                        raw = lookup_value(resume_data_flat)
                        raw_source = "resume"

                if (
                    options
                    and raw is not None
                    and app_ut._is_checkbox_type(field_type)
                ):

                    wanted_items = app_ut._as_choice_list(raw)

                    matched_options = []
                    all_matched = bool(wanted_items)

                    for item in wanted_items:

                        opt = app_ut.match_option(options, item)

                        if opt is None:
                            all_matched = False
                            break

                        matched_options.append(opt)

                    if all_matched and matched_options:

                        value = [
                            str(
                                opt.get("label")
                                or opt.get("text")
                                or opt.get("value")
                            )
                            for opt in matched_options
                        ]

                        value_source = raw_source

                    else:

                        manual_required = True
                        manual_reason = (
                            "Selected value(s) not present in checkbox options."
                        )

                elif options and raw is not None:

                    opt = app_ut.match_option(options, raw)

                    if opt is not None:

                        value = (
                            opt.get("value")
                            if opt.get("value") not in (None, "")
                            else (opt.get("label") or opt.get("text"))
                        )

                        value_source = raw_source

                    else:

                        manual_required = True
                        manual_reason = (
                            "Profile value not found in radio options."
                        )

                else:

                    manual_required = True

                    manual_reason = (
                        "Single choice/consent field — manual answer safest."
                        if not options
                        else "No matching profile value for choice field."
                    )

            # ======================================
            # RULE-BASED MATCHING
            # ======================================

            elif not handled and alias_lists:

                value = lookup_value(candidate_data)
                value_source = "candidate_profile"

                if value is None:

                    value = lookup_value(resume_data_flat)
                    value_source = "resume"

                if value is not None and (
                    field_type in app_ut._SELECT_TYPES
                    or app_ut._is_checkbox_type(field_type)
                ):

                    options = field.get("options") or []

                    if options:

                        if app_ut._is_checkbox_type(field_type):
                            # F4: multiselect reaching rule-based matching —
                            # every wanted item must exist in options
                            wanted_items = app_ut._as_choice_list(value)
                            matched = all(
                                app_ut.match_option(options, item) is not None
                                for item in wanted_items
                            )

                            if matched and wanted_items:
                                value = [
                                    str(
                                        o.get("label")
                                        or o.get("text")
                                        or o.get("value")
                                    )
                                    for o in (
                                        app_ut.match_option(options, item)
                                        for item in wanted_items
                                    )
                                ]
                            else:
                                manual_required = True
                                manual_reason = (
                                    "Selected value(s) not present in "
                                    "multiselect options."
                                )
                                value = None
                                value_source = None

                        elif app_ut.match_option(options, value) is None:
                            manual_required = True
                            manual_reason = (
                                "Profile value not present in dropdown options."
                            )
                            value = None
                            value_source = None

                        else:
                            # F5: use the canonical option value so custom
                            # selects (Workday/Greenhouse) fill correctly
                            opt = app_ut.match_option(options, value)
                            canonical_value = opt.get("value")
                            if canonical_value not in (None, ""):
                                value = canonical_value

                # F9: scalar values for text-ish inputs become strings
                if (
                    value is not None
                    and field_type not in app_ut._CHOICE_TYPES
                    and isinstance(value, (int, float))
                    and not isinstance(value, bool)
                ):
                    value = str(value)

        # ==========================================
        # MANUAL REQUIRED FIELDS
        # ==========================================

        if manual_required:

            manual_required_fields.append({

                "id": field.get("id"),
                "label": label,
                "reason": manual_reason,
                "required": required,

            })

        # ==========================================
        # SAVE MATCHED / UNMATCHED
        # ==========================================

        if value is not None:

            mapped_fields.append({

                "selector": field.get("selector"),
                "widget_selector": field.get("widget_selector"),
                "is_custom_select": field.get(
                    "is_custom_select", False
                ),
                "container_selector": field.get(
                    "container_selector"
                ),

                "options": field.get("options") or [],   # F7
                "constraints": constraints,

                # Pass the contenteditable flag through — the
                # scraper sets it, filler needs it to pick the right fill
                # branch (rich-text fields have no input value).
                "contenteditable": bool(
                    field.get("contenteditable")
                ),

                "name": field.get("name"),
                "id": field.get("id"),

                # Stable attributes carried through for filler's
                # resolve_locator fallbacks (SPA re-renders make the
                # scraped CSS selector stale; id/name/autocomplete/
                # placeholder survive) and its input-type aware fills.
                "autocomplete": field.get("autocomplete"),
                "placeholder": field.get("placeholder"),
                "tag": field.get("tag"),
                "input_type": field.get("input_type"),

                "required": required,
                "control_visible": field.get(
                    "control_visible", True
                ),

                "label": label,
                "value": value,
                "type": field_type,

                "value_source": value_source,
                "manual_required": manual_required,

            })

        else:

            unmatched_fields.append(field)

    # ==========================================
    # REMAINING WEB DATA
    # ==========================================

    remaining_web_data = (
        {"fields": unmatched_fields}
        if unmatched_fields
        else None
    )

    rule_output={
        "fields": mapped_fields,
        "manual_required_fields": manual_required_fields
    }
        
    return rule_output, remaining_web_data
