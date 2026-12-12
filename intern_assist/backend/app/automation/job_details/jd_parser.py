PARSE_JS = r"""
(data) => {

    // Clean text helper.
    // Helpers run on ATTACHED clones (see staging below), so
    // innerText is layout-aware again (newlines + hidden-text filtering).
    const getText = el =>
        el?.innerText?.replace(/\s+/g, ' ').trim() || null;

    const MIN_CONTENT_CHARS = 150;

    // Cleaning is parameterised so we can retry with <form> kept.
    const buildClone = (removeForms) => {
        const c = document.createElement('div');
        c.innerHTML = data.main_html;

        const removals = [
            'script',
            'style',
            'noscript',
            'svg',
            'iframe',
            'canvas',
            'nav',
            'footer',
            'input',
            'select',
            'textarea',
            'button',
            '[role="navigation"]',
            '[role="dialog"]',
            '[aria-hidden="true"]',
            '[hidden]'
        ];
        if (removeForms) removals.push('form');

        c.querySelectorAll(removals.join(',')).forEach(el => el.remove());
        return c;
    };

    const irrelevantPatterns = [
        /^skip to (main )?content$/i,
        /^back to top$/i,
        /^home$/i,
        /^search jobs$/i,
        /^sign in$/i,
        /^log in$/i,
        /^register$/i,
        /^subscribe$/i,
        /^download our app$/i,
        /^follow us$/i,
        /^join us on/i,
        /^privacy policy$/i,
        /^terms (of use|and conditions)$/i,
        /^cookie policy$/i
    ];

    // 5. Semantic content filtering
    const filterIrrelevant = clone => {
        clone.querySelectorAll('p, li, h1, h2, h3, h4, h5, h6, a').forEach(el => {
            const text = getText(el);
            if (!text) return;
            if (irrelevantPatterns.some(pattern => pattern.test(text))) {
                el.remove();
            }
        });
    };

    // 6. Remove duplicate text blocks
    const dedupBlocks = clone => {
        const seen = new Set();
        clone.querySelectorAll('h1,h2,h3,h4,h5,h6,p,li').forEach(el => {
            const text = getText(el);
            if (!text) return;
            const normalized = text.toLowerCase();
            if (seen.has(normalized)) {
                el.remove();
            } else {
                seen.add(normalized);
            }
        });
    };

    // Off-screen staging container. Children keep their classes, so
    // CSS rules (display:none etc.) still apply to them — innerText is now
    // computed by a real layout pass instead of falling back to textContent.
    const stage = document.createElement('div');
    stage.style.cssText =
        'position:absolute; left:-99999px; top:0; width:900px; margin:0; padding:0;';
    document.body.appendChild(stage);

    const extractText = clone => {
        stage.appendChild(clone);
        const text = clone.innerText
            .replace(/[ \t]+/g, ' ')
            .replace(/\n{3,}/g, '\n\n')
            .trim();
        clone.remove();
        return text;
    };

    let job_content;

    // Pass 1 — remove forms.
    const cloneA = buildClone(true);
    filterIrrelevant(cloneA);
    dedupBlocks(cloneA);
    const textA = extractText(cloneA);

    if (textA.length >= MIN_CONTENT_CHARS) {
        job_content = textA;
    } else {
        // Pass 2 — job description probably lives inside/next to a
        // <form>; retry keeping it (interactive controls are still stripped).
        const cloneB = buildClone(false);
        filterIrrelevant(cloneB);
        dedupBlocks(cloneB);
        const textB = extractText(cloneB);

        job_content = textB.length > textA.length ? textB : textA;
        if (textB.length > textA.length) {
            var used_form_fallback = true;
        }
    }

    stage.remove(); // Always clean up the staging container

    // 9. Apply button filtering, with false-positive guard.
    const APPLY_RE =
        /\bapply\b|\bapply now\b|\beasy apply\b|\bstart application\b/i;

    // "How to apply", "Ways to apply" etc. are informational links, not CTAs.
    const FALSE_POS_RE =
        /^(how\s+to\s+apply|ways\s+to\s+apply|learn\s+how\s+to\s+apply)/i;

    // Found during live testing: some ATS buttons are icon-only
    // anchors with EMPTY text but an unambiguous apply href
    // (e.g. Lever: <a class="postings-btn" href=".../apply"></a>).
    // Match those by URL so they are not lost.
    const APPLY_HREF_RE = /\/apply([\/?#]|$)/i;

    // Found during live testing on Internshala: FAQ lines like
    // "Q. How do I apply for this internship?" and "What is the last date
    // to apply..." contain the word "apply" but are informational, not
    // CTAs. A question-mark ending or "date to apply" / "how do I apply"
    // phrasing excludes them. Unambiguous /apply hrefs still win.
    const FAQ_RE =
        /\b(last\s+date\s+to\s+apply|how\s+(do\s+i|can\s+i|to)\s+apply)\b|\?\s*$/i;

    const apply_actions = (data.raw_actions || []).filter(({ text, url }) => {
        const t = (text || '').trim();
        if (!!url && APPLY_HREF_RE.test(url)) return true;
        return APPLY_RE.test(t) && !FALSE_POS_RE.test(t) && !FAQ_RE.test(t);
    });

    // 10. Output
    return {
        page_title: data.page_title,
        page_url: data.page_url,
        captured_at: data.captured_at,
        // Lets the caller detect that the page changed between scrape & parse
        page_moved: data.page_url !== location.href,
        used_form_fallback: !!used_form_fallback,
        job_content,
        jsonld_postings: data.jsonld_postings || [],
        apply_actions
    };
}
"""





def jd_parse(page, raw_data):
    """Clean + structure the raw capture into job content and apply actions.

    Raises ValueError on invalid input, PlaywrightError if evaluate fails.
    """
    # Validate input before touching the browser
    if not raw_data or not raw_data.get("main_html"):
        raise ValueError("parse(): raw_data is missing or has no main_html")

    web_data = page.evaluate(PARSE_JS, raw_data)
    return web_data


