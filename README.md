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

**NEW — Neon Cloud PostgreSQL + accounts:** the backend now integrates
Neon Cloud PostgreSQL (free plan) through SQLAlchemy 2.0, Psycopg 3 and
Alembic. Candidate profiles, original resume PDFs (BYTEA), extracted resume
data, AI eligibility evaluations and application history are stored per user,
protected by JWT authentication (bcrypt password hashing). Users can only
access and modify their own data. **The React UI was updated to match:** a
login/signup screen with a guest-mode escape hatch, a session header chip,
and — for logged-in users — *My data* (profile editor, resume PDF upload,
extracted resume, AI evaluations) and *History* (persisted runs) tabs. The
backend and the whole tool still work exactly as before without a database
(legacy file-based mode).

---

## How it works

```
 you (browser / curl)
        │  POST /auth/signup → POST /auth/login (JWT)
        │  POST /me/resume, /me/profile, /me/resume/extracted …
        │  POST /applications {"url": "..."}   (Authorization: Bearer …)
        ▼
 FastAPI backend ──creates──▶ session (in-memory store + Neon mirror)
        │
        └──starts──▶ background thread → runner
                                            │
                          opens the job page in a visible Chrome window
                                            │
        ┌───────────────┬───────────────────┴──────────────────┐
        ▼               ▼                                  ▼
 job_details/    Neon PostgreSQL (your rows only)    legacy data/ fallback
   scrape           candidate_profiles                  resume.json
   parse            extracted_resumes                   candidate_profile.json
   eligibility      resumes (PDF, BYTEA)                resume.pdf
   check (Ollama)   ai_evaluations
        │           application_history
        ▼
   not eligible? ──yes──▶ run ends ("Not eligible — application stopped"),
        │ no               the verdict is stored in ai_evaluations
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

Sessions still live in memory for the human-in-the-loop coordination, but
**every status change is mirrored into Neon** (`application_history`), so run
history survives backend restarts. If the database is unreachable the
in-memory store keeps working (a warning is logged).

---

## Neon Cloud PostgreSQL setup (free plan)

### 1. Create the database

1. Sign up at <https://neon.tech> (free plan) and create a project.
2. Open **Dashboard → Connect → Connection string** and copy the string. It
   looks like:
   ```
   postgresql://USER:PASSWORD@EP-COOL-NAME-123456.aws.neon.tech/neondb?sslmode=require
   ```
3. Paste it into `backend/.env`:
   ```bash
   cd backend
   cp .env.example .env
   # edit .env:  DATABASE_URL=postgresql://…neondb?sslmode=require
   ```
   The `sslmode=require` parameter is required by Neon. If it is missing,
   the app adds it automatically. The `postgresql://` scheme from the Neon
   console is translated to the Psycopg 3 SQLAlchemy dialect
   (`postgresql+psycopg://`) for you.

### 2. Install the new dependencies

```bash
cd backend
pip install -r requirements.txt
```

New packages: `SQLAlchemy>=2.0`, `psycopg[binary]>=3.1` (Psycopg 3),
`alembic>=1.13`, `PyJWT`, `bcrypt`, `email-validator`, `python-multipart`.

### 3. Create the schema — two options

**Option A (automatic, recommended for a fresh Neon project):** start the
backend. With `DB_AUTO_CREATE=true` (the default) it runs
`Base.metadata.create_all()` on startup and creates all six tables.

**Option B (Alembic migrations, recommended for real projects):**

```bash
cd backend
alembic upgrade head                  # applies alembic/versions/0001_initial.py
alembic history                       # list migrations
# after future model changes:
alembic revision --autogenerate -m "describe change"
alembic upgrade head
```

Alembic reads the **same** `DATABASE_URL` from `backend/.env` (through
`app/config.py`), so migrations always target the database the app uses.

### 4. Verify

```bash
curl http://127.0.0.1:8000/health     # "database": "connected"
```

---

## Authentication (JWT + bcrypt)

```bash
# 1. Sign up
curl -X POST http://127.0.0.1:8000/auth/signup \
  -H "Content-Type: application/json" \
  -d '{"email": "me@example.com", "password": "s3cretPass", "full_name": "Me"}'

# 2. Log in (OAuth2 password form — also what Swagger's Authorize button uses)
curl -X POST http://127.0.0.1:8000/auth/login \
  -d "username=me@example.com&password=s3cretPass"
# → {"access_token": "…", "token_type": "bearer"}

# 3. Call protected endpoints with the token
curl http://127.0.0.1:8000/auth/me -H "Authorization: Bearer <token>"
```

Passwords are hashed with bcrypt (cost 12). Tokens are PyJWT HS256 carrying
the user id, valid for `ACCESS_TOKEN_EXPIRE_MINUTES` (default 24 h).
**Set a strong `JWT_SECRET_KEY` in `.env`** — the default is for local
development only.

**Per-user data isolation:** every `/me` endpoint derives the user id from
the verified token, never from the request. Sessions started with a token
belong to that user: `GET /applications` returns only your runs, and resume/
cancel/detail on someone else's session returns 401/403. Anonymous runs (no
token) keep the original shared behaviour so the existing UI flow is
unaffected.

---

## User data API

| Method & path | Purpose |
|---|---|
| `POST /auth/signup` | create an account |
| `POST /auth/login` | email + password → JWT token |
| `GET /auth/me` | the authenticated user |
| `GET /me/profile` | your candidate profile |
| `PUT /me/profile` | create/update your candidate profile |
| `GET /me/resume` | metadata of your stored resume PDFs |
| `POST /me/resume` | upload your resume PDF (stored as BYTEA, max 10 MB) |
| `GET /me/resume/pdf` | download your current resume PDF |
| `DELETE /me/resume/current` | delete the current PDF version |
| `GET /me/resume/extracted` | your structured resume data |
| `PUT /me/resume/extracted` | store/replace the structured resume JSON |
| `GET /me/evaluations` | your AI eligibility evaluations |
| `GET /me/applications` | your application history (survives restarts) |
| `GET /me/applications/{sid}` | one history entry |

A run started by a logged-in user loads the **user's** profile, extracted
resume and PDF from Neon (the legacy `data/` files are only a fallback for
users who never uploaded anything, or when no database is configured).

---

## Project structure

```
├── backend/
│   ├── .env.example        ← copy to .env — all settings in one place
│   ├── requirements.txt
│   ├── alembic.ini         ← NEW: Alembic configuration
│   ├── alembic/            ← NEW: migrations
│   │   ├── env.py            reads DATABASE_URL, autogenerate-ready
│   │   ├── script.py.mako
│   │   └── versions/0001_initial.py   creates the six Neon tables
│   ├── data/               ← your personal fallback files (git-ignored)
│   │   ├── candidate_profile.json   used when no DB profile exists
│   │   ├── resume.json              used when no DB resume exists
│   │   └── resume.pdf               used when no DB PDF exists
│   └── app/
│       ├── main.py           FastAPI app: HTTP endpoints, ownership checks,
│       │                     one background thread per application run
│       ├── config.py         reads .env once, exposes all settings
│       │                     (NEW: DATABASE_URL, JWT_*, DB_*)
│       ├── database.py       NEW: SQLAlchemy 2.0 engine for Neon (Psycopg 3,
│       │                     sslmode, pool_pre_ping, graceful fallback)
│       ├── models.py         NEW: User, CandidateProfile, ResumeFile (BYTEA),
│       │                     ExtractedResume, AIEvaluation, ApplicationHistory
│       ├── schemas.py        NEW: Pydantic request/response models
│       ├── auth.py           NEW: bcrypt hashing + PyJWT + FastAPI dependencies
│       ├── db_service.py     NEW: per-user CRUD, failure-tolerant
│       ├── routers/
│       │   ├── auth.py         NEW: /auth/signup, /auth/login, /auth/me
│       │   ├── user_data.py    NEW: /me/profile, /me/resume*, /me/evaluations,
│       │   │                        /me/applications
│       │   └── deps.py         NEW: session dependency (503 when DB down)
│       ├── storage.py        loads profile/resume/PDF — Neon per-user first,
│       │                     data/ files as fallback
│       ├── session_store.py  thread-safe registry of runs (NEW: user_id owner,
│       │                     Neon mirror of run history)
│       ├── logging_utils.py  one logging setup for the whole app
│       ├── runner.py         end-to-end flow (also runnable as a CLI;
│       │                     NEW: per-user data + AI evaluation recording)
│       └── automation/
│           ├── job_details/        reads and understands the job post
│           │   ├── jd_scraper.py         captures the page
│           │   ├── jd_parser.py          cleans the text, finds the Apply button
│           │   └── eligibility_checker.py  AI check: should you apply?
│           │                              (verdict is stored per user now)
│           └── application/        fills the form (unchanged)
│               ├── app_scraper.py       finds all form fields on the page
│               ├── app_parser.py        field types, options, button rules
│               ├── rule_mapper.py       matches fields to your data (no AI)
│               ├── ai_mapper.py         AI fallback for unmatched fields
│               ├── app_utility.py       shared helpers (aliases, buttons)
│               ├── filler.py            types values, verifies, uploads resume
│               └── applyer.py           page-by-page loop, pauses for you
└── frontend/               React + Vite UI (UPDATED for auth)
    ├── .env.example       ← copy to .env — backend URL for the UI
    └── src/
        ├── api.ts             backend calls (UPDATED: bearer token on every
        │                      request + auth and /me endpoints)
        ├── types.ts           types (UPDATED: user, token, resume meta,
        │                      evaluations, history)
        ├── authContext.ts     NEW: auth context object (component-free)
        ├── AuthProvider.tsx   NEW: JWT session state, localStorage token,
        │                      login / signup / logout / guest actions
        ├── useAuth.ts         NEW: useAuth() hook + isAuthError helper
        ├── App.tsx            UPDATED: auth screen gate, session header chip,
        │                      Run / My data / History tabs
        ├── hooks/useRun.ts    run polling (UPDATED: exposes setRunId for the
        │                      History tab)
        ├── index.css          styling (UPDATED: auth screen, tabs, panels,
        │                      history table)
        └── components/
            ├── AuthPanel.tsx     NEW: login + signup + "continue as guest"
            ├── MyDataPanel.tsx   NEW: profile editor, resume PDF upload/
            │                     download/delete, extracted resume JSON,
            │                     AI evaluation list
            ├── HistoryPanel.tsx  NEW: persisted application history table
            ├── StartForm.tsx     job URL form (unchanged)
            ├── StatusCard.tsx    run status (unchanged)
            ├── WaitingBanner.tsx manual-action prompt (unchanged)
            └── LogsPanel.tsx     live progress log (unchanged)
```

---

## Getting started

### Prerequisites

- Python 3.10+
- Node.js 18+
- Google Chrome
- [Ollama](https://ollama.com) running locally
- A Neon Cloud account (free plan) — <https://neon.tech>

### 1. Backend

```bash
cd backend
pip install -r requirements.txt
playwright install chrome            # the automation drives real Chrome
ollama pull phi4-mini:3.8b-q4_K_M   # the local AI model

cp .env.example .env                 # defaults work out of the box
# edit .env → paste your Neon DATABASE_URL and a strong JWT_SECRET_KEY
```

Then add your data — either through the API (`/me/profile`, `/me/resume`,
`/me/resume/extracted`) or, for the legacy fallback mode, into
`backend/data/`:

| File | What to put in it |
|------|-------------------|
| `candidate_profile.json` | Your details: name, email, phone, education, saved answers to common questions |
| `resume.json` | Your resume as structured JSON |
| `resume.pdf` | Your real resume PDF (used by the upload widget) |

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

The first start connects to Neon and (with `DB_AUTO_CREATE=true`) creates
the tables. Interactive API docs: `http://127.0.0.1:8000/docs` — use the
**Authorize** button (username = email, password = your password) to call
the protected endpoints from Swagger.

---

## Configuration

All settings live in `.env` files (see the `.env.example` templates):

| Setting | Default | Meaning |
|---------|---------|---------|
| `APP_HOST` / `APP_PORT` | `127.0.0.1` / `8000` | where the API listens |
| `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `DATA_DIR` | `data` | where the fallback data files live |
| `DATABASE_URL` | *(empty)* | **NEW** Neon connection string (`postgresql://…?sslmode=require`); empty = legacy mode without persistence |
| `DB_AUTO_CREATE` | `true` | **NEW** create tables at startup (Alembic is the canonical path) |
| `DB_ECHO` | `false` | **NEW** log every SQL statement (debugging) |
| `JWT_SECRET_KEY` | dev placeholder | **NEW** signing key for access tokens — change it! |
| `JWT_ALGORITHM` | `HS256` | **NEW** JWT signing algorithm |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `1440` | **NEW** token lifetime (24 h) |
| `OLLAMA_MODEL` | `phi4-mini:3.8b-q4_K_M` | model for eligibility + field mapping |
| `HEADLESS_BROWSER` | `false` | keep it `false` — you interact with the window |
| `MAX_APPLICATION_PAGES` | `15` | safety stop for very long forms |
| `MANUAL_PAUSE_TIMEOUT_SECONDS` | `900` | how long a run waits for you before aborting |
| `VITE_API_URL` (frontend) | `http://localhost:8000` | where the UI finds the backend |

---

## Usage

### Web UI

With both servers running, open `http://localhost:5173`:

1. **Sign up / log in** (first screen). Your profile, resume PDF, extracted
   resume data, AI evaluations and application history are stored privately
   in Neon — visible only to you. Prefer the old behaviour? Press
   **Continue without account (legacy mode)**: runs work but nothing is
   saved to an account.
2. Under the **Run** tab, paste a job URL and press **Start** — a Chrome
   window opens and the run begins. Logged-in runs automatically use *your*
   stored profile, resume and PDF.
3. Watch the status badge and the live progress log.
4. When the run needs you (manual/declarative questions, missing mandatory
   fields, or the final Submit page), an amber banner shows exactly what to
   do. Do the work in the Chrome window, then press **Resume run**.
5. When the status turns **Completed**, review the form in Chrome and click
   Submit yourself.
6. **My data** tab: edit your candidate profile (JSON), upload/replace/
   download your resume PDF, save your extracted resume JSON, and review
   every AI eligibility verdict.
7. **History** tab: every run you started while logged in, persisted in
   Neon — it survives backend restarts. "Open" reattaches the live view to
   a stored run.

The session token and the active run id are kept in `localStorage`, so
refreshing the page keeps you logged in and reattaches to a run that is
still going.

### API

```bash
# Start an application run (202; the new session is returned)
curl -X POST http://127.0.0.1:8000/applications \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"url": "https://example.com/job/123"}'

# Watch progress (status, message, full event log)
curl http://127.0.0.1:8000/applications/<id> -H "Authorization: Bearer <token>"

# Continue after doing the manual work
curl -X POST http://127.0.0.1:8000/applications/<id>/resume \
  -H "Authorization: Bearer <token>"

# Abort a run
curl -X POST http://127.0.0.1:8000/applications/<id>/cancel \
  -H "Authorization: Bearer <token>"
```

| Method & path | Purpose |
|---|---|
| `GET /health` | service up + config summary + database status |
| `POST /auth/signup` | **NEW** register (email, password) |
| `POST /auth/login` | **NEW** OAuth2 form → JWT |
| `GET /auth/me` | **NEW** validate token |
| `GET/PUT /me/profile` | **NEW** candidate profile (own only) |
| `POST/GET /me/resume`, `GET /me/resume/pdf` | **NEW** resume PDF storage (BYTEA) |
| `GET/PUT /me/resume/extracted` | **NEW** structured resume data |
| `GET /me/evaluations` | **NEW** AI eligibility evaluations |
| `GET /me/applications[/{sid}]` | **NEW** persistent application history |
| `POST /applications` | start a run for a job URL → `202` + session |
| `GET /applications` | list sessions (own only when authenticated) |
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
Enter. (The CLI uses the legacy `data/` files, as before.)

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
- **Sessions still coordinated in memory**: the human-in-the-loop pauses
  need the backend process that started the run; only the *history* is
  persisted to Neon (restart no longer loses run history, but a restart
  still kills a live browser run).
- **One Chrome window per run**: closing the window fails the run.
- **Neon free plan scale-to-zero**: after inactivity the compute parks and
  the first request takes a few seconds to wake it up; connection pooling
  (`pool_pre_ping`) already handles the stale-connection part.
