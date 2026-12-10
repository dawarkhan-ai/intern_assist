# intern_assist — Backend

This is the backend of the **Auto-Fill Job Application Tool**. It turns the
old one-shot CLI script into a service: you give it a job URL over HTTP, it
opens the job page in a real Chrome window, checks whether you are eligible
using a local AI model (Ollama), and then **fills the application form for
you** using your saved profile and resume.

One important rule, same as before: **it never submits the application by
itself.** It fills the form, stops at the final Submit button, and lets you
review and click submit yourself.

**Works with:** Internshala, Lever, Greenhouse, Workday-style dropdowns,
Ashby, and most simple ATS forms.

---

## Project structure

```
backend/
├── .env                  ← all settings in one place (host, port, model, …)
├── requirements.txt      ← playwright, ollama, fastapi, uvicorn, python-dotenv, pydantic
├── data/
│   ├── candidate_profile.json   your details: name, education, skills, answers
│   ├── resume.json              your resume as structured JSON
│   └── resume.pdf               your real resume PDF (used for the upload widget)
└── app/
    ├── __init__.py
    ├── main.py           Step 1, 8  FastAPI app: HTTP endpoints, starts one
    │                                background thread per application run
    ├── config.py         Step 1     reads .env once, exposes all settings
    ├── storage.py        Step 3     loads/saves candidate_profile.json and
    │                                resume.json (replaces project_utility.py)
    ├── session_store.py  Step 4     thread-safe in-memory registry of runs
    │                                (status, progress log, pause/resume)
    ├── logging_utils.py  Step 6     one logging setup for the whole app
    ├── runner.py         Step 7     the end-to-end flow: open page → scrape →
    │                                eligibility → apply → fill → stop at Submit
    │                                (also runnable as a CLI: python -m app.runner)
    └── automation/
        ├── __init__.py
        ├── job_details/             reads and understands the job post
        │   ├── jd_scraper.py        captures the page (HTML, buttons, links)
        │   ├── jd_parser.py         cleans the text, finds the real Apply button
        │   └── eligibility_checker.py  AI check: should you apply?
        └── application/             fills the form
            ├── app_scraper.py       finds all form fields on the page
            ├── app_parser.py        works out each field's type, options, rules
            ├── rule_maper.py        matches fields to your data (no AI needed)
            ├── ai_mapper.py         AI backup for fields the rules missed
            ├── app_utility.py       shared helpers (aliases, matching, buttons)
            ├── filler.py            types the values, verifies, uploads resume
            └── applyer.py           runs the page-by-page loop, pauses for you
```

---

## How it works

### The big picture

```
 you (curl / browser)
        │  POST /applications {"url": "..."}
        ▼
 app/main.py ──creates──▶ session in app/session_store.py
        │
        └──starts──▶ background thread → app/runner.py
                                            │
                          opens job page in visible Chrome (playwright)
                                            │
        ┌───────────────────────────────────┤
        ▼                                   ▼
 automation/job_details/            data/ (via app/storage.py)
   jd_scrap → jd_parse               resume.json
   check_eligibility (Ollama)        candidate_profile.json
        │                                   │
        ▼                                   ▼
   not eligible? ──yes──▶ run ends ("Not eligible — application stopped")
        │ no
        ▼
 automation/application/
   click Apply → loop per page:
   app_scrap → app_parse → rule_map → ai_map → fill
        │
        ▼
   needs a human? ──yes──▶ session → "awaiting_manual_action"
        │ no                  (you do the work in the Chrome window, then
        ▼                      POST /applications/{id}/resume)
   Submit button detected
        ▼
   session → "completed" — final review and the actual Submit are YOURS
```

### Step by step

1. You start a run with a job URL (API or CLI).
2. `runner.py` opens the page in a **visible** Chrome window — visible
   because you will need to interact with it later.
3. `jd_scrap` captures the page; `jd_parse` cleans the text and finds the
   real Apply button.
4. Your `resume.json` and `candidate_profile.json` are loaded through
   `storage.py`.
5. `check_eligibility` sends the job data + your data to the local Ollama
   model and gets back `{eligible, reason, matching_score}`. If it says
   not eligible, the run ends there — nothing is filled.
6. `click_apply_button` opens the application form. Then `applyer.py`
   loops over the form pages: scrape the fields, match them first with
   rules (`rule_map`) and then with the AI (`ai_map`), and fill them
   (`filler.py`), including the resume upload.
7. Whenever the flow cannot proceed safely — manual/declarative questions,
   missing mandatory fields, a Next button it cannot find, or the final
   Submit page — the session goes to `awaiting_manual_action` and the
   runner thread waits. You do the work in the Chrome window, then call
   the resume endpoint (or press Enter, in CLI mode).
8. When the Submit button is detected, the run stops and is marked
   `completed`. You review everything and click Submit yourself.

### Session lifecycle

Every run is one session in the store. Its status moves like this:

```
pending → running → (awaiting_manual_action ⇄ running)* → completed
                 ↘ failed (error or manual-action timeout)
                 ↘ cancelled (you cancelled it)
```

The session keeps a `last_message`, a full `events` progress log, and
`result` (a summary dict: eligible, final_review, …). You can watch it
with `GET /applications/{id}` — that is how you know what the tool is
waiting for. Sessions live in memory: they disappear if the backend
restarts.

---

## How to set it up

Prerequisites: Python 3.10+, Google Chrome, and [Ollama](https://ollama.com)
running locally.

```bash
cd backend
pip install -r requirements.txt
playwright install chrome           # the automation drives real Chrome
ollama pull phi4-mini:3.8b-q4_K_M   # the local AI model
```

Then edit `data/`:

| File | What to put in it |
|------|-------------------|
| `candidate_profile.json` | Your details: name, email, phone, education, answers to common questions |
| `resume.json` | Your resume as JSON |
| `resume.pdf` | Your real resume PDF (used for upload) |

All other settings live in `.env` — defaults work out of the box:

| Setting | Default | Meaning |
|---------|---------|---------|
| `APP_HOST` / `APP_PORT` | 127.0.0.1 / 8000 | where the API listens |
| `LOG_LEVEL` | INFO | DEBUG / INFO / WARNING / ERROR |
| `DATA_DIR` | data | where the three data files live |
| `OLLAMA_MODEL` | phi4-mini:3.8b-q4_K_M | model for eligibility + field mapping |
| `HEADLESS_BROWSER` | false | keep it false — you must interact with the window |
| `MAX_APPLICATION_PAGES` | 15 | safety stop for very long forms |
| `MANUAL_PAUSE_TIMEOUT_SECONDS` | 900 | how long a run waits for you before aborting |

---

## How to use it

### 1. Start the server

```bash
cd backend
uvicorn app.main:app --reload        # or: python -m app.main
```

Interactive API docs are at `http://127.0.0.1:8000/docs`.

### 2. Start an application

```bash
curl -X POST http://127.0.0.1:8000/applications \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/job/123"}'
```

Response (202): the new session. A Chrome window opens on its own.

```json
{"session": {"id": "5c9fdfbef2d8", "status": "pending", ...}}
```

### 3. Watch progress

```bash
curl http://127.0.0.1:8000/applications/5c9fdfbef2d8
```

```json
{
  "session": {
    "status": "awaiting_manual_action",
    "last_message": "Final application page detected. Review everything and submit manually.",
    "events": [ ... full progress log ... ]
  }
}
```

### 4. Do the manual work, then resume

Fill the fields the tool flagged, or review the form at the Submit step,
then:

```bash
curl -X POST http://127.0.0.1:8000/applications/5c9fdfbef2d8/resume
```

You can also abort a run: `POST /applications/{id}/cancel`.

### Endpoint reference

| Method & path | Purpose |
|---|---|
| `GET /health` | service up + active config (model, headless, limits) |
| `POST /applications` | start a run for a job URL → 202 + session |
| `GET /applications` | list all sessions |
| `GET /applications/{id}` | one session: status, progress log, error, result |
| `POST /applications/{id}/resume` | continue after a manual-action pause |
| `POST /applications/{id}/cancel` | cancel a running or paused session |

### CLI mode (no server)

For a single run straight from the terminal, exactly like the old tool:

```bash
cd backend
python -m app.runner
# paste the job URL when it asks
```

When it pauses, it asks in the console — fill the manual fields in Chrome
and press Enter. When it says "Submit button detected", the form is ready
for your final review.

---

## Web UI

A React frontend lives in `../frontend/` and talks to this API — run the
backend and `npm run dev` in `frontend/`, then open
`http://localhost:5173`. It starts runs, polls the session status, shows
the progress log, and gives you the Resume button for manual-action
pauses. CORS is already enabled here for that origin.

---

## Things it cannot do (on purpose or by site limits)

- **Logins**: Internshala, Naukri, LinkedIn ask you to sign in to apply.
  The tool does not store your passwords.
- **Naukri anti-bot**: Naukri blocks automated browsers at the connection level.
- **Needs the AI model**: without Ollama running, the eligibility and
  AI-mapping steps fail.
- **Hidden file boxes**: some sites hide the file-picker in a way browsers
  do not allow automation to use.
- **Some sites redraw the page**: a site like Lever may visually reset a
  filled field right after it is filled. That is the site's own behavior.
- **Sessions are in memory**: restarting the backend loses the run history
  (the Chrome window and your data files are not affected).
- **One Chrome window per run**: each application run opens its own window;
  close it and the run fails.
