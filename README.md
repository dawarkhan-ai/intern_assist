# Intern Assist

Intern Assist is a local, human-in-the-loop tool that applies to jobs and
internships **for you**. Give it a job-posting URL and it opens the page in a
real Chrome window, reads the posting, checks whether you are eligible using a
local AI model (Ollama), and then fills out the application form field by
field — using your saved profile and resume.

**It never submits the application.** The tool stops at the final Submit
button so you can review everything and click Submit yourself.

**Works with:** Internshala, Lever, Greenhouse, Ashby, Workday-style dropdown
forms, and most simple ATS pages.

---

## How it works

```
 you (browser / curl)
        │  POST /applications {"url": "..."}
        ▼
 FastAPI backend ──creates──▶ session (in-memory store)
        │
        └──starts──▶ background thread → runner
                                            │
                          opens the job page in a visible Chrome window
                                            │
        ┌───────────────────────────────────┤
        ▼                                   ▼
 job_details/                        data/ (your files)
   scrape the posting                 resume.json
   parse title + Apply button         candidate_profile.json
   eligibility check (Ollama)         resume.pdf (for upload)
        │                                   │
        ▼                                   ▼
   not eligible? ──yes──▶ run ends ("Not eligible — application stopped")
        │ no
        ▼
 application/                       click Apply, then loop per page:
   scrape fields → classify them      rule-based match → AI match → fill
        │
        ▼
   needs a human? ──yes──▶ session → "awaiting_manual_action"
        │ no                 (you do the work in the Chrome window, then
        ▼                     press Resume — API or UI button)
   Submit button detected
        ▼
   session → "completed" — final review and the actual Submit are YOURS
```

Every run is a session whose status moves through:

```
pending → running → (awaiting_manual_action ⇄ running)* → completed
                 ↘ failed (error or manual-action timeout)
                 ↘ cancelled (by you)
```

Sessions live in memory: restarting the backend clears the run history (your
data files and the browser window are not affected).

---

## Project structure

```
├── backend/
│   ├── .env.example        ← copy to .env — all settings in one place
│   ├── requirements.txt
│   ├── data/               ← your personal files (git-ignored, created at startup)
│   │   ├── candidate_profile.json   name, education, skills, saved answers
│   │   ├── resume.json              your resume as structured JSON
│   │   └── resume.pdf               the PDF used by the upload widget
│   └── app/
│       ├── main.py           FastAPI app: HTTP endpoints, one background
│       │                     thread per application run
│       ├── config.py         reads .env once, exposes all settings
│       ├── storage.py        loads candidate_profile.json and resume.json
│       ├── session_store.py  thread-safe in-memory registry of runs
│       ├── logging_utils.py  one logging setup for the whole app
│       ├── runner.py         end-to-end flow (also runnable as a CLI)
│       └── automation/
│           ├── job_details/        reads and understands the job post
│           │   ├── jd_scraper.py         captures the page
│           │   ├── jd_parser.py          cleans the text, finds the Apply button
│           │   └── eligibility_checker.py  AI check: should you apply?
│           └── application/        fills the form
│               ├── app_scraper.py       finds all form fields on the page
│               ├── app_parser.py        field types, options, button rules
│               ├── rule_mapper.py       matches fields to your data (no AI)
│               ├── ai_mapper.py         AI fallback for unmatched fields
│               ├── app_utility.py       shared helpers (aliases, buttons)
│               ├── filler.py            types values, verifies, uploads resume
│               └── applyer.py           page-by-page loop, pauses for you
└── frontend/
    ├── .env.example       ← copy to .env — backend URL for the UI
    └── src/
        ├── api.ts             backend calls
        ├── types.ts           types mirroring the backend session shapes
        ├── hooks/useRun.ts    polling + start/resume/cancel mutations
        └── components/        StartForm, StatusCard, WaitingBanner, LogsPanel
```

---

## Getting started

### Prerequisites

- Python 3.10+
- Node.js 18+
- Google Chrome
- [Ollama](https://ollama.com) running locally

### 1. Backend

```bash
cd backend
pip install -r requirements.txt
playwright install chrome            # the automation drives real Chrome
ollama pull phi4-mini:3.8b-q4_K_M   # the local AI model

cp .env.example .env                 # defaults work out of the box
```

Then add your data to `backend/data/` (the folder is created on first start;
the files are personal and git-ignored):

| File | What to put in it |
|------|-------------------|
| `candidate_profile.json` | Your details: name, email, phone, education, saved answers to common questions |
| `resume.json` | Your resume as structured JSON |
| `resume.pdf` | Your real resume PDF (used for the upload widget) |

### 2. Frontend

```bash
cd frontend
npm install
cp .env.example .env                 # points the UI at http://localhost:8000
npm run dev                          # http://localhost:5173
```

### 3. Start the backend server

```bash
cd backend
uvicorn app.main:app --reload        # or: python -m app.main
```

Interactive API docs: `http://127.0.0.1:8000/docs`.

---

## Configuration

All settings live in `.env` files (see the `.env.example` templates):

| Setting | Default | Meaning |
|---------|---------|---------|
| `APP_HOST` / `APP_PORT` | `127.0.0.1` / `8000` | where the API listens |
| `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `DATA_DIR` | `data` | where the three data files live |
| `OLLAMA_MODEL` | `phi4-mini:3.8b-q4_K_M` | model for eligibility + field mapping |
| `HEADLESS_BROWSER` | `false` | keep it `false` — you interact with the window |
| `MAX_APPLICATION_PAGES` | `15` | safety stop for very long forms |
| `MANUAL_PAUSE_TIMEOUT_SECONDS` | `900` | how long a run waits for you before aborting |
| `VITE_API_URL` (frontend) | `http://localhost:8000` | where the UI finds the backend |

---

## Usage

### Web UI

With both servers running, open `http://localhost:5173`:

1. Paste a job URL and press **Start** — a Chrome window opens and the run
   begins.
2. Watch the status badge and the live progress log.
3. When the run needs you (manual/declarative questions, missing mandatory
   fields, or the final Submit page), an amber banner shows exactly what to
   do. Do the work in the Chrome window, then press **Resume run**.
4. When the status turns **Completed**, review the form in Chrome and click
   Submit yourself.

The active run id is kept in `localStorage`, so refreshing the page
reattaches to a run that is still going.

### API

```bash
# Start an application run (202; the new session is returned)
curl -X POST http://127.0.0.1:8000/applications \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/job/123"}'

# Watch progress (status, message, full event log)
curl http://127.0.0.1:8000/applications/<id>

# Continue after doing the manual work
curl -X POST http://127.0.0.1:8000/applications/<id>/resume

# Abort a run
curl -X POST http://127.0.0.1:8000/applications/<id>/cancel
```

| Method & path | Purpose |
|---|---|
| `GET /health` | service up + active config (model, headless, limits) |
| `POST /applications` | start a run for a job URL → `202` + session |
| `GET /applications` | list all sessions |
| `GET /applications/{id}` | one session: status, progress log, error, result |
| `POST /applications/{id}/resume` | continue after a manual-action pause |
| `POST /applications/{id}/cancel` | cancel a running or paused session |

### CLI (no server)

For a single run straight from the terminal:

```bash
cd backend
python -m app.runner
# paste the job URL when it asks
```

Pauses ask in the console — do the manual work in the Chrome window and press
Enter.

---

## Known limitations

- **Logins**: Internshala, Naukri and LinkedIn require signing in to apply;
  the tool does not store passwords.
- **Naukri anti-bot**: Naukri blocks automated browsers at the connection
  level.
- **Ollama required**: without the local model running, the eligibility
  check and AI field mapping fail.
- **Hidden file inputs**: some sites hide the file picker in ways browser
  automation cannot use.
- **Pages that redraw themselves**: e.g. Lever can visually reset a filled
  field right after it is filled (site behaviour, not a tool bug).
- **In-memory sessions**: restarting the backend loses run history.
- **One Chrome window per run**: closing the window fails the run.
