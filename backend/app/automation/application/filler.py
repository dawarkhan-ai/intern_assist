import logging
import re
from pathlib import Path

import app.automation.application.app_utility as app_ut

logger = logging.getLogger("autofill")


def fill(page, mapped_output, resume_path=None, config=None):

    cfg = {**app_ut.PORTAL_CONFIG, **(config or {})}

    report = {
        "success": [],
        "failed": [],
        "skipped": [],
        "manual_required": [],
        "resume_upload": None,
    }

    current_required = False

    def add_status(status, label, value=None, reason=None, required=None):

        if required is None:
            required = current_required

        report[status].append({
            "label": label,
            "value": value,
            "reason": reason,
            "required": required,
        })

    def field_value(field):
        value = field.get("value")
        return value.strip() if isinstance(value, str) else value

    def text_value(value):
        if isinstance(value, list):
            if any(isinstance(item, (dict, list)) for item in value):
                raise ValueError("Structured values cannot be filled as text.")
            return ", ".join(str(item).strip() for item in value if str(item).strip())
        if isinstance(value, dict):
            raise ValueError("Structured values cannot be filled as text.")
        return str(value)

    def get_phone_parts(fields):

        for item in fields:

            label = app_ut._norm(item.get("label"))
            value = field_value(item)

            # Alias-aware phone detection — the old literal "phone" in
            # label check never matched "Mobile number" / "Contact
            # number", so the full "+91 …" string was typed into
            # portals that expect the bare national number.
            if value and app_ut.is_phone_label(label):

                # Shared splitter — also handles separator-less
                # ("+919876543210") and trunk-prefixed ("09876543210")
                # numbers the old regex silently rejected.
                cc, number = app_ut.split_phone_parts(value)

                if cc and number:
                    return cc, number

        return None, None

    def verify_input(locator, expected):

        actual = locator.input_value()

        expected = str(expected).strip()
        actual = str(actual).strip()

        if (locator.get_attribute("type") or "").lower() == "tel":

            expected = re.sub(r"\D", "", expected)
            actual = re.sub(r"\D", "", actual)

        if app_ut._norm(actual) != app_ut._norm(expected):

            raise RuntimeError(
                f"Verification mismatch: expected={expected!r}, actual={actual!r}"
            )

    def _attr_escape(value):
        return (
            str(value)
            .replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\a ")
        )

    def resolve_locator(field, selector):
        """Locate a field's control even after an SPA re-render.

        The scraped selector goes stale when the page re-renders between
        scrape and fill (modals, lazy hydration, React updates). Fall
        back to the field's stable attributes — id, name, autocomplete,
        placeholder — in that order. When several nodes match, the first
        VISIBLE one is returned.
        """
        candidates = []

        if selector:
            candidates.append(selector)

        if field.get("id"):
            candidates.append(f'[id="{_attr_escape(field["id"])}"]')

        if field.get("name"):
            tag = field.get("tag") or ""
            base = f'{tag}[name="{_attr_escape(field["name"])}"]' if tag \
                else f'[name="{_attr_escape(field["name"])}"]'
            candidates.append(base)

        if field.get("autocomplete"):
            candidates.append(
                f'[autocomplete="{_attr_escape(field["autocomplete"])}"]'
            )

        if field.get("placeholder"):
            candidates.append(
                f'[placeholder="{_attr_escape(field["placeholder"])}"]'
            )

        for sel in candidates:
            try:
                locator = page.locator(sel)
                count = locator.count()
            except Exception:
                continue

            if count == 0:
                continue

            if count == 1:
                return locator

            # Several matches — first VISIBLE one (sticky headers keep
            # hidden copies of inputs in the DOM).
            for i in range(count):
                candidate = locator.nth(i)
                try:
                    if candidate.is_visible():
                        return candidate
                except Exception:
                    continue
            continue

        return None

    def set_input_value(locator, value):
        """Type a value with a framework-safe fallback.

        locator.fill() handles plain inputs, but React/Vue-controlled
        inputs (value managed in component state) can silently revert a
        fill that bypassed their change handlers. When fill+verify
        fails, set the value through the native property descriptor and
        dispatch real input/change events so the framework picks it up.
        """
        value = str(value)

        try:
            locator.fill(value, timeout=5000)
            verify_input(locator, value)
            return
        except Exception:
            pass

        # Framework-safe DOM-level fill
        locator.evaluate(
            """(el, value) => {
                const proto = Object.getPrototypeOf(el);
                const descriptor =
                    Object.getOwnPropertyDescriptor(proto, "value") ||
                    Object.getOwnPropertyDescriptor(
                        HTMLInputElement.prototype, "value"
                    );
                descriptor.set.call(el, value);
                el.dispatchEvent(new Event("input", {bubbles: true}));
                el.dispatchEvent(new Event("change", {bubbles: true}));
            }""",
            arg=value,
        )

        page.wait_for_timeout(200)

        verify_input(locator, value)

    def set_choice(locator):
        """Robust radio/checkbox selection.

        - strict-mode guard: a group selector (input[name=X]) matches
          EVERY option of the group — .check()/.click() then fails with
          "strict mode violation" and the field is reported failed even
          though the data was correct. Pin the first match.
        - native input: .check(); visually hidden inputs (opacity-0 inside
          a custom wrapper — the scraper keeps those via the wrapper) fall
          back to a DOM-level click, because .check() requires visibility.
        - custom div[role=radio]/div[role=checkbox]: .check() throws
          ("not an input"), .click() is the correct toggle.
        """

        if locator.count() > 1:
            locator = locator.first

        tag = locator.evaluate(
            "el => el.tagName.toLowerCase()"
        )

        if tag == "input":

            try:

                locator.check(timeout=3000)

            except Exception:

                if not locator.is_checked():
                    locator.evaluate("el => el.click()")

        else:

            locator.click(timeout=3000)

    def clear_choice(locator):
        """Counterpart of set_choice for UNchecking an option."""

        if locator.count() > 1:
            locator = locator.first

        tag = locator.evaluate(
            "el => el.tagName.toLowerCase()"
        )

        if tag == "input":

            try:

                locator.uncheck(timeout=3000)

            except Exception:

                if locator.is_checked():
                    locator.evaluate("el => el.click()")

        else:

            locator.click(timeout=3000)

    def is_selected(locator):
        """Verification that works for inputs AND aria-based widgets."""

        if locator.count() > 1:
            locator = locator.first

        try:

            return locator.is_checked()

        except Exception:

            return locator.get_attribute("aria-checked") == "true"

    def resolve_option(field, value):
        return app_ut.match_option(field.get("options"), value)

    def select_custom(locator, option_label):

        locator.click()

        controls = locator.get_attribute("aria-controls")
        safe_controls = _attr_escape(controls) if controls else None

        if safe_controls:

            popup = page.locator(f'[id="{safe_controls}"]').first

        else:
            # Select2-style widgets expose no aria-controls; their
            # open dropdown lives in a body-level .select2-dropdown node.
            # Without this fallback every Select2 select failed filling.
            popup = page.locator(
                ".select2-dropdown--above, "
                ".select2-dropdown--below, "
                ".select2-dropdown"
            ).first

            if popup.count() == 0 or not popup.is_visible():
                raise RuntimeError("Custom dropdown has no aria-controls")

        if safe_controls and not popup.is_visible():

            toggle = page.locator(
                f'button[aria-controls="{safe_controls}"]'
            )

            if toggle.count():
                toggle.first.click()

        popup.wait_for(
            state="visible",
            timeout=cfg["dropdown_timeout_ms"]
        )

        desired = app_ut._norm(option_label)

        candidates = popup.locator(
            '[role="option"], [role="gridcell"], [role="row"], li, button'
        )

        chosen = None

        for i in range(candidates.count()):

            candidate = candidates.nth(i)

            if (
                candidate.is_visible()
                and app_ut._norm(candidate.inner_text()) == desired
            ):
                chosen = candidate
                break

        if chosen is None:

            exact = popup.get_by_text(
                str(option_label).strip(),
                exact=True
            )

            for i in range(exact.count()):

                if exact.nth(i).is_visible():
                    chosen = exact.nth(i)
                    break

        if chosen is None:
            raise RuntimeError(
                f"Dropdown option not found: {option_label}"
            )

        chosen.click()

        page.wait_for_timeout(250)

        actual = (
            locator.get_attribute("aria-valuetext")
            or locator.get_attribute("value")
            or ""
        )

        if not app_ut._norm(actual):
            # Select2 renders the chosen text in a child node — the
            # widget itself has no value/aria-valuetext, so verification
            # always failed even though the selection succeeded.
            rendered = locator.locator(
                ".select2-selection__rendered"
            )

            if rendered.count():
                actual = rendered.first.inner_text() or ""

        if app_ut._norm(actual) != desired:

            raise RuntimeError(
                f"Dropdown selection not verified: {actual!r}"
            )

    # ==========================================
    # RESUME UPLOAD
    # ==========================================

    def upload_resume_file(file_path):

        result = {
            "status": "not_attempted",
            "success": False,
            "filename": None,
            "size_kb": None,
            "file_selected": False,
            "upload_verified": False,
            "reason": None,
        }

        try:

            existing = page.locator(cfg["uploaded_file_name"])

            existing_names = [
                name.strip()
                for name in existing.all_text_contents()
                if name.strip()
            ]

            download = page.locator(cfg["download_file_link"])

            if existing_names and download.count() > 0:

                result.update({
                    "status": "already_uploaded",
                    "success": True,
                    "filename": existing_names[0],
                    "file_selected": True,
                    "upload_verified": True,
                    "reason": "Existing uploaded resume detected.",
                })

                return result

            file_input = page.locator(cfg["resume_file_input"])

            if file_input.count() == 0:
                # PORTAL_CONFIG's selector is Internshala-specific. On
                # generic ATS forms prefer the EXACT per-page selector the
                # scraper computed for THIS resume widget (threaded in via
                # config["scraped_resume_file_input"]) — a bare
                # input[type=file] matches the FIRST upload widget, so on
                # forms with several uploads the resume used to go to
                # the wrong one.
                scraped = cfg.get("scraped_resume_file_input")
                if scraped:
                    file_input = page.locator(scraped)

            if file_input.count() == 0:

                file_input = page.locator(
                    cfg["generic_resume_file_input"]
                )

            if file_input.count() == 0:

                result.update({
                    "status": "not_present",
                    "reason": "Resume upload widget not present.",
                })

                return result

            if file_input.count() > 1:
                # Several inputs match — prefer the scraper's exact
                # selector (the widget the form itself labelled as the
                # resume upload). The OLD fallback compared the generic
                # locator against itself and could never fire.
                scraped = cfg.get("scraped_resume_file_input")
                if scraped:
                    exact = page.locator(scraped)
                    if exact.count() == 1:
                        file_input = exact
                else:
                    generic = page.locator(
                        cfg["generic_resume_file_input"]
                    )
                    if generic.count() == 1:
                        file_input = generic

            path = Path(file_path).expanduser()

            if not path.exists() or not path.is_file():

                raise FileNotFoundError(
                    f"Resume file not found: {path}"
                )

            if path.suffix.lower() not in tuple(
                cfg["resume_allowed_extensions"]
            ):

                raise ValueError(
                    f"Unsupported resume format: {path.suffix}"
                )

            size_bytes = path.stat().st_size

            if size_bytes > cfg["resume_max_mb"] * 1024 * 1024:

                raise ValueError(
                    f"Resume exceeds {cfg['resume_max_mb']:g} MB limit."
                )

            result["filename"] = path.name
            result["size_kb"] = round(size_bytes / 1024, 2)

            file_input.set_input_files(str(path))

            selected_name = file_input.evaluate(
                "el => el.files?.length ? el.files[0].name : null"
            )

            if selected_name != path.name:

                raise RuntimeError(
                    "Browser did not retain selected resume."
                )

            result.update({
                "file_selected": True,
                "status": "selected_unverified",
            })

            # The portal-specific verification selectors only
            # exist on Internshala-style markup. On generic ATS forms
            # (Lever/Greenhouse/Ashby) fall back to verifying that the
            # file is still retained by the input instead of timing out
            # for 15s and reporting selected_unverified.
            portal_specific = (
                page.locator(cfg["uploaded_file_name"]).count() > 0
                or page.locator(cfg["download_file_link"]).count() > 0
            )

            if portal_specific:

                page.wait_for_function(
                    """(sel) => {
                        const name = document.querySelector(sel.nameSel);
                        const link = document.querySelector(sel.linkSel);

                        return name?.textContent.trim() && link?.getAttribute('href');
                    }""",
                    arg={
                        "nameSel": cfg["uploaded_file_name"],
                        "linkSel": cfg["download_file_link"],
                    },
                    timeout=cfg["upload_verify_timeout_ms"],
                )

                uploaded_name = page.locator(
                    cfg["uploaded_file_name"]
                ).first.inner_text().strip()

                if (
                    app_ut._norm(uploaded_name) != app_ut._norm(path.name)
                    and path.name not in uploaded_name
                ):

                    raise RuntimeError(
                        f"Uploaded filename mismatch: {uploaded_name}"
                    )

                result.update({
                    "status": "uploaded",
                    "success": True,
                    "upload_verified": True,
                    "filename": uploaded_name,
                    "reason": "Website upload verified.",
                })

            else:

                page.wait_for_timeout(1500)

                retained = file_input.evaluate(
                    "el => el.files?.length ? el.files[0].name : null"
                )

                if retained != path.name:

                    raise RuntimeError(
                        "Browser did not retain selected resume."
                    )

                result.update({
                    "status": "uploaded",
                    "success": True,
                    "upload_verified": True,
                    "reason": (
                        "Generic verification: file retained in input "
                        "(portal-specific upload widget not detected)."
                    ),
                })

        except Exception as exc:

            result["status"] = (
                "selected_unverified"
                if result["file_selected"]
                else "failed"
            )

            result["reason"] = str(exc)

        return result

    # ==========================================
    # GET RULE MAP OUTPUT
    # ==========================================

    if not isinstance(mapped_output, dict):
        raise TypeError("mapped_output must be a dictionary")

    fields = mapped_output.get("fields", [])

    manual_fields = mapped_output.get(
        "manual_required_fields", []
    )

    remaining_fields = (
        mapped_output.get("remaining_web_data") or {}
    ).get("fields", [])

    # ==========================================
    # INITIALIZE MANUAL REQUIRED FIELDS
    # ==========================================

    mapped_ids = {
        str(field.get("id"))
        for field in fields
        if field.get("id") is not None
    }

    # The same field could reach the manual report twice — once
    # from this init loop and once from the fill loop below (mapped
    # fields carrying manual_required=True), and merge() only dedupes by
    # (id, label) which misses id=None pairs across sources. Track a
    # normalized key so every field is reported exactly once.
    reported_manual_keys = set()

    for field in manual_fields:

        # Already handled through mapped fields
        if (
            field.get("id") is not None
            and str(field.get("id")) in mapped_ids
        ):
            continue

        _mkey = (
            str(field.get("id")),
            app_ut._norm(field.get("label") or ""),
        )

        if _mkey in reported_manual_keys:
            continue

        reported_manual_keys.add(_mkey)

        add_status(
            "manual_required",
            field.get("label") or "Unknown field",
            None,
            field.get("reason") or "Candidate input required.",
            required=field.get("required", False),
        )

    # ==========================================
    # CHECK UNMATCHED REQUIRED FIELDS
    # ==========================================

    manual_ids = {
        str(field.get("id"))
        for field in manual_fields
        if field.get("id") is not None
    }

    for field in remaining_fields:

        field_id = field.get("id")

        # Already included in manual fields
        if (
            field_id is not None
            and str(field_id) in manual_ids
        ):
            continue

        required = app_ut.is_required(field)

        if required:

            add_status(
                "failed",
                field.get("label") or "Unknown field",
                None,
                "Required field has no mapped value.",
                required=True,
            )

    # ==========================================
    # RESUME UPLOAD
    # ==========================================

    if resume_path:

        report["resume_upload"] = upload_resume_file(resume_path)

        if report["resume_upload"]["status"] == "failed":

            add_status(
                "failed",
                "Resume upload",
                resume_path,
                report["resume_upload"]["reason"],
                # A REQUIRED resume that could not be uploaded must count
                # as a mandatory failure (status 0 → the flow pauses for
                # the user); a failed optional upload must not stop the
                # page. Before, required-ness was ignored here and the
                # flow happily clicked Next without the resume.
                required=bool(cfg.get("resume_required")),
            )

    elif cfg.get("resume_required"):

        # The form marks its resume upload as REQUIRED but no resume is
        # available at all (upload widget present, resume_path None) —
        # report it so the caller pauses instead of silently submitting
        # a resume-less application.
        report["resume_upload"] = {
            "status": "failed",
            "reason": "Resume upload is required but no resume PDF is stored.",
            "success": False,
        }
        add_status(
            "failed",
            "Resume upload",
            None,
            report["resume_upload"]["reason"],
            required=True,
        )

    # ==========================================
    # PHONE DETAILS
    # ==========================================

    country_code, phone_number = get_phone_parts(fields)

    # Alias-aware CC detection — scraper hints (autocomplete
    # tel-country-code), name/id (countryCode) and literal labels all
    # count; a phone input that merely mentions "(include country
    # code)" does not.
    has_country_field = any(
        app_ut.is_country_code_label(
            field.get("label"),
            name=field.get("name") or field.get("id"),
            autocomplete=field.get("autocomplete"),
        )
        for field in fields
    )

    # ==========================================
    # FILL FIELDS
    # ==========================================

    for index, field in enumerate(fields, start=1):

        label = field.get("label") or f"Field {index}"
        label_n = app_ut._norm(label)

        selector = field.get("selector")
        value = field_value(field)

        field_type = app_ut._norm(field.get("type"))

        required = field.get(
            "required",
            app_ut.is_required(field)
        )

        current_required = required

        manual_required = field.get("manual_required", False)

        if manual_required and value is None:

            # Skip if the init loop already reported this field
            _mkey = (str(field.get("id")), label_n)

            if _mkey not in reported_manual_keys:
                reported_manual_keys.add(_mkey)
                add_status(
                    "manual_required",
                    label,
                    value,
                    "Candidate input required."
                )

            continue

        if value is None and country_code and app_ut.is_country_code_label(
                label):
            # Same guarded detection as above — a plain phone field
            # whose label merely mentions "(include country code)"
            # must NOT get the bare +NN prefix typed into it.
            value = country_code

        if value is None or (
            isinstance(value, str) and not value.strip()
        ):

            add_status(
                "manual_required" if required else "skipped",
                label,
                value,
                "No reliable matched value; not guessed."
            )

            continue

        # ======================================
        # POSTAL CODE VALIDATION
        # ======================================

        if any(
            term in label_n
            for term in (
                "postal code", "pin code", "zip code",
                "pincode", "zipcode"
            )
        ):

            compact = re.sub(r"[\s\-]", "", str(value))
            digits = re.sub(r"\D", "", compact)

            if (
                not re.fullmatch(r"\d{4,10}", digits)
                or compact != digits
            ):

                add_status(
                    "manual_required" if required else "skipped",
                    label,
                    value,
                    "Invalid postal code."
                )

                continue

        # ======================================
        # DATE VALIDATION
        # ======================================

        if field_type == "date" and not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}",
            str(value).strip()
        ):

            add_status(
                "manual_required" if required else "skipped",
                label,
                value,
                "Date must be in yyyy-mm-dd format."
            )

            continue

        # ======================================
        # ACTUAL FILLING
        # ======================================

        try:

            # ----------------------------------
            # RADIO
            # ----------------------------------

            if field_type in ("radio", "radiogroup"):

                option = resolve_option(field, value)

                if not option or not option.get("selector"):

                    raise RuntimeError(
                        "Matching radio option not found."
                    )

                locator = page.locator(option["selector"])

                set_choice(locator)

                if not is_selected(locator):

                    raise RuntimeError(
                        "Radio selection verification failed."
                    )

            # ----------------------------------
            # CHECKBOX
            # ----------------------------------

            elif field_type in ("checkbox", "checkboxes"):

                options = field.get("options") or []

                if options:

                    selected = (
                        value if isinstance(value, list) else [value]
                    )

                    selected_n = {
                        app_ut._norm(x) for x in selected
                    }

                    for option in options:

                        should_check = any(
                            app_ut._norm(option.get(k)) in selected_n
                            for k in ("value", "label", "text")
                            if option.get(k) is not None
                        )

                        opt_selector = option.get("selector")

                        if not opt_selector:
                            if should_check:
                                # An option the candidate DID select but
                                # that has no scraped selector would be
                                # silently skipped and the field still
                                # reported as "Filled and verified" —
                                # the same situation the radio branch
                                # reports as an error. Do the same here.
                                raise RuntimeError(
                                    "Matching checkbox option not found: "
                                    f"{option.get('label')}"
                                )
                            continue

                        checkbox = page.locator(opt_selector)

                        if should_check:

                            set_choice(checkbox)

                            if not is_selected(checkbox):

                                raise RuntimeError(
                                    f"Checkbox verification failed: {option.get('label')}"
                                )

                        elif is_selected(checkbox):
                            # A pre-checked option the candidate did
                            # NOT select was silently submitted (stale
                            # portal defaults). Uncheck it.
                            clear_choice(checkbox)

                else:

                    if not selector:

                        raise RuntimeError(
                            "Checkbox selector missing."
                        )

                    checkbox = page.locator(selector)

                    if bool(value):

                        set_choice(checkbox)

                        if not is_selected(checkbox):

                            raise RuntimeError(
                                "Checkbox verification failed."
                            )

                    elif required:

                        raise RuntimeError(
                            "Required checkbox not selected."
                        )

            # ----------------------------------
            # SELECT / COMBOBOX
            # ----------------------------------

            elif field_type in (
                "select", "combobox", "dropdown", "selectbox",
            ):

                locator = resolve_locator(field, selector)

                if locator is None:

                    raise RuntimeError(
                        "Dropdown control not found (selector stale, "
                        "no id/name/autocomplete fallback)."
                    )

                option = resolve_option(field, value)

                if locator.is_disabled():

                    existing = locator.input_value()

                    option_value = (
                        str(option.get("value"))
                        if option else None
                    )

                    if (
                        option is not None
                        and existing is not None
                        and app_ut._norm(option_value or "")
                        == app_ut._norm(existing)
                    ):

                        add_status(
                            "success",
                            label,
                            existing,
                            "Disabled dropdown already correctly prefilled."
                        )

                        continue

                    raise RuntimeError(
                        "Dropdown is disabled."
                    )

                if option is None:

                    raise RuntimeError(
                        f"Exact dropdown option not found: {value}"
                    )

                if (
                    field.get("is_custom_select")
                    or field_type == "combobox"
                ):

                    target = locator

                    widget_selector = field.get("widget_selector")

                    if widget_selector:

                        widget = page.locator(widget_selector)

                        if widget.count() >= 1:
                            target = widget.first

                    option_label = (
                        option.get("text")
                        or option.get("label")
                        or option.get("value")
                    )

                    select_custom(
                        target,
                        str(option_label)
                    )

                else:

                    option_value = option.get("value")

                    if option_value is None:

                        raise RuntimeError(
                            "Dropdown option has no value."
                        )

                    try:

                        locator.select_option(
                            value=str(option_value)
                        )

                    except Exception:

                        # Option value may be an internal id the page
                        # re-rendered; retry by visible label.
                        locator.select_option(
                            label=str(
                                option.get("text")
                                or option.get("label")
                                or option_value
                            )
                        )

                    verify_input(locator, option_value)

            # ----------------------------------
            # CONTENTEDITABLE (rich text, e.g. cover letter)
            # Contenteditable fields are scraped but fill() has no
            # branch for them — they always failed as "Unsupported field
            # type" and required questions dragged the flow into manual.
            # ----------------------------------

            elif field.get("contenteditable") or field_type in (
                "contenteditable",
            ):

                locator = resolve_locator(field, selector)

                if locator is None:

                    raise RuntimeError(
                        "Contenteditable control not found."
                    )

                if locator.is_disabled():

                    raise RuntimeError(
                        "Field is disabled."
                    )

                locator.click()

                formatted_value = text_value(value)
                locator.fill(formatted_value)

                actual = locator.inner_text() or ""

                if app_ut._norm(actual) != app_ut._norm(formatted_value):

                    raise RuntimeError(
                        f"Verification mismatch: expected={value!r}, actual={actual!r}"
                    )

            # ----------------------------------
            # TEXT / INPUT
            # ----------------------------------

            elif field_type in (
                "input", "text", "email", "tel", "number",
                "url", "date", "textarea", "",
            ):
                # "" — some scraped fields (plain div inputs without a
                # type attr) carry an empty type; they are plain text
                # inputs. "Unsupported field type: unknown" used to
                # abort the fill of an otherwise well-mapped field.

                locator = resolve_locator(field, selector)

                if locator is None:

                    raise RuntimeError(
                        "Input control not found (scraped selector stale "
                        "and no id/name/autocomplete/placeholder fallback "
                        "matched)."
                    )

                if locator.is_disabled():

                    raise RuntimeError(
                        "Field is disabled."
                    )

                final_value = text_value(value)

                # Phone splitting — alias-aware: any phone-ish label
                # ("Mobile number", "Contact no…") paired with a
                # dedicated country-code control gets the bare national
                # number, not the full "+91 …" string.
                if (
                    app_ut.is_phone_label(label_n)
                    and not app_ut.is_country_code_label(
                        label_n, name=field.get("name")
                    )
                    and has_country_field
                    and country_code
                    and phone_number
                ):

                    final_value = phone_number

                # maxlength — truncate instead of failing verification
                # (portals truncate silently, so filling the full string
                # was reported as a verification mismatch).
                constraints = field.get("constraints") or {}
                max_length = constraints.get("max_length")

                if (
                    max_length
                    and isinstance(final_value, str)
                    and len(final_value) > int(max_length)
                ):

                    final_value = final_value[:int(max_length)]

                if locator.get_attribute("readonly") is not None:

                    existing = (
                        locator.input_value() or ""
                    ).strip()

                    if (
                        existing
                        and app_ut._norm(existing)
                        == app_ut._norm(str(final_value))
                    ):

                        add_status(
                            "success",
                            label,
                            existing,
                            "Readonly field already correctly prefilled."
                        )

                        continue

                    if "email" in label_n:

                        edit_button = page.locator(
                            cfg["email_edit_button"]
                        )

                        if edit_button.count() != 1:

                            raise RuntimeError(
                                "Email edit button not found."
                            )

                        edit_button.click()

                        page.wait_for_function(
                            "el => el && !el.readOnly",
                            arg=locator.element_handle(),
                            timeout=cfg["dropdown_timeout_ms"],
                        )

                    else:

                        raise RuntimeError(
                            "Readonly field requires manual review."
                        )

                try:

                    set_input_value(locator, final_value)

                except Exception:

                    # Type-aware normalization retry: tel inputs reject
                    # formatting, number inputs reject unit words.
                    _norm_candidate = None

                    if field_type == "tel" or (
                        field.get("input_type") == "tel"
                    ):

                        _norm_candidate = re.sub(
                            r"\D", "", str(final_value)
                        )

                    elif field_type == "number":

                        _norm_candidate = re.sub(
                            r"[^\d.\-]", "", str(final_value)
                        )

                    if (
                        _norm_candidate is not None
                        and _norm_candidate != str(final_value)
                        and _norm_candidate
                    ):

                        set_input_value(locator, _norm_candidate)

                        final_value = _norm_candidate

                    else:

                        raise

            else:

                raise RuntimeError(
                    f"Unsupported field type: {field_type or 'unknown'}"
                )

            add_status(
                "success",
                label,
                value,
                "Filled and verified."
            )

        except Exception as exc:

            add_status(
                "failed",
                label,
                value,
                str(exc)
            )

    # ==========================================
    # FINAL MANDATORY STATUS
    # ==========================================

    required_failed = any(
        item["required"]
        for item in report["failed"]
    )

    required_manual = any(
        item["required"]
        for item in report["manual_required"]
    )

    if required_failed:

        mandatory_status = 0

    elif required_manual:

        mandatory_status = 2

    else:

        mandatory_status = 1

    # ==========================================
    # FINAL REPORT
    # ==========================================

    logger.info("========== FILL REPORT ==========")

    for status in (
        "success",
        "failed",
        "skipped",
        "manual_required"
    ):

        items = report[status]

        logger.info("%s (%d)", status.upper(), len(items))

        for item in items:

            logger.info("  - %s: %s", item['label'], item['value'])

            if item["reason"]:

                logger.info("    Reason: %s", item["reason"])

    if report["resume_upload"]:

        logger.info("RESUME UPLOAD: %s", report["resume_upload"])

    return mandatory_status
