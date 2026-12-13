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

**v0.4 — database-first, structured storage:**

* **No legacy mode.** PostgreSQL (Neon Cloud free plan, or any local/server
  Postgres) is required: the backend refuses to start without a valid
  `DATABASE_URL` and every run belongs to a logged-in account.
* **Structured storage, no JSON dumps.** The candidate profile and the parsed
  resume live in proper relational tables (one row per skill, education
  entry, experience entry, project, certification, saved answer). Alembic
  migration `0003` copies any old JSONB documents into the new tables.
* **Session history is durable.** Runs are mirrored into
  `application_history`; after a backend restart a finished run is served
  read-only from the database instead of the frontend polling 404s forever.
* **Restructured codebase** (`app/core`, `app/db`, `app/services`,
  `app/routers`, `app/automation`) and a fixed Alembic setup (migrations now
  live in `alembic/versions/` and the revision chain is valid).

---

## How it works

```
 you (browser / curl)
        │  POST /auth/signup → POST /auth/login (JWT)
        │  POST /me/resume, /me/profile, /me/resume/extracted …
        │  POST /applications {"url": "..."}   (Authorization: Bearer …)
        ▼
 FastAPI backend ──creates──▶ session (in-memory store + PostgreSQL mirror)
        │
        └──starts──▶ background thread → runner
                                            │
                          opens the job page in a visible Chrome window
                                            │
        ┌───────────────────┬───────────────┴──────────────────┐
        ▼                   ▼                                  ▼
 job_details/       PostgreSQL (your rows only)          profile_* tables
   scrape              profile_infos, profile_skills,       assembled by
   parse               profile_educations, …                app/db/repository
   eligibility         resume_infos, resume_skills, …
   check (Ollama)      resumes (PDF, BYTEA)
        │              ai_evaluations, application_history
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

Sessions live in memory for the human-in-the-loop coordination, but **every
status change is mirrored into PostgreSQL** (`application_history`), so run
history survives backend restarts. `GET /applications/{id}` falls back to the
persistent history (read-only, marked `"archived": true`) when a session is
no longer live.

---

## Database setup

### 1. Neon Cloud (free) or local PostgreSQL

**Neon:** sign up at <https://neon.tech>, create a project, copy the
connection string from **Dashboard → Connect → Connection string**:

```
postgresql://USER:PASSWORD@EP-COOL-NAME-123456.aws.neon.tech/neondb?sslmode=require
```

**Local:** any PostgreSQL instance works the same way, e.g.
`postgresql://postgres:password@localhost:5432/intern_assist`.

### 2. Configure the backend

```bash
cd backend
cp .env.example .env
# edit .env → DATABASE_URL=postgresql://… (and a strong JWT_SECRET_KEY)
```

The file must be named exactly **`.env`** (no `.txt` extension). The loader
searches `backend/.env` first, then the repo root, then the current working
directory, and it repairs common hand-editing mistakes (`DATABASE_URL : …`,
spaces around `=`, Notepad's BOM). If it cannot find a valid `DATABASE_URL`
the backend **fails at startup** and prints every path it searched.

The `sslmode=require` parameter is required by Neon; if it is missing the
engine adds it automatically (TCP connections only). The `postgresql://`
scheme from the Neon console is translated to the Psycopg 3 dialect
(`postgresql+psycopg://`) for you.

### 3. Install dependencies

```bash
cd backend
pip install -r requirements.txt
```

Key packages: `SQLAlchemy>=2.0`, `psycopg[binary]>=3.1`, `alembic>=1.13`,
`PyJWT`, `bcrypt`, `email-validator`, `python-multipart`, `PyMuPDF`.

### 4. Create the schema — two options

**Option A (automatic, recommended for a fresh database):** start the
backend. With `DB_AUTO_CREATE=true` (the default) it runs
`Base.metadata.create_all()` on startup.

**Option B (Alembic, recommended for existing databases):**

```bash
cd backend
alembic upgrade head        # 0001 → 0002 → 0003
alembic history             # list migrations
# after future model changes:
alembic revision --autogenerate -m "describe change"
alembic upgrade head
```

Migration `0003` restructures the storage: it creates the `profile_*` /
`resume_*` tables, **copies any existing JSONB profile/resume documents into
them row by row** (unknown personal-info keys become `profile_extras`
key/value rows), and drops the old `candidate_profiles` / `extracted_resumes`
JSON tables. `ai_evaluations.raw_result` and the `application_history`
progress columns become serialised-JSON text columns.

Alembic reads the **same** `DATABASE_URL` from `backend/.env` (through
`app/core/config.py`); set `ALEMBIC_DATABASE_URL` to target a different
database without touching the app config.

### 5. Verify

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
the verified token, never from the request. Runs require a token: a run
started by a logged-in user reads *their* profile, resume and PDF and belongs
to them — `GET /applications` returns only your runs, and resume/cancel/
detail on someone else's session returns 401/403. The frontend's guest mode
can browse but cannot start runs (the queue shows a log-in notice).

---

## Structured data model

The profile and the parsed resume are **not** stored as JSON documents. The
API still speaks the same dict shapes as before (so the UI and the form
filler are unchanged), but `app/db/repository.py` decomposes/assembles them
against relational tables:

| API/filler shape | Tables |
|---|---|
| `personal_information` | `profile_infos` (dedicated columns) + `profile_extras` (unknown keys as key/value rows) |
| `skills[]` | `profile_skills` / `resume_skills` (ordered rows) |
| `education[]` | `profile_educations` / `resume_educations` |
| `experience[]` | `profile_experiences` / `resume_experiences` |
| `projects[]` (+ `technologies[]`) | `profile_projects` + `profile_project_technologies` (and the `resume_*` equivalents) |
| `certifications[]` | `profile_certifications` / `resume_certifications` |
| `application_answers{q: a}` | `profile_answers` (one row per question) |
| resume personal info + raw PDF text + parse status | `resume_infos` |
| original resume PDF | `resumes` (BYTEA, versioned with `is_current`) |

List sections keep their order via `position` columns. The automated resume
parse (PyMuPDF text extraction + local Ollama model) writes straight into the
`resume_*` rows.

---

## User data API

| Method & path | Purpose |
|---|---|
| `POST /auth/signup` | create an account |
| `POST /auth/login` | email + password → JWT token |
| `GET /auth/me` | the authenticated user |
| `GET /me/profile` | your candidate profile (assembled from structured rows) |
| `PUT /me/profile` | create/update it (decomposed into structured rows) |
| `GET /me/resume` | metadata of your stored resume PDFs |
| `POST /me/resume` | upload your resume PDF (BYTEA, max 10 MB; auto-parse runs right after) |
| `GET /me/resume/pdf` | download your current resume PDF |
| `DELETE /me/resume/current` | delete the current PDF version (parsed data resets) |
| `GET /me/resume/extracted` | your structured resume data (+ `raw_text`, `parse_status`, `parse_error`) |
| `PUT /me/resume/extracted` | store/replace the structured resume |
| `POST /me/resume/parse` | re-run the automatic parse on the current PDF |
| `GET /me/evaluations` | your AI eligibility evaluations |
| `GET /me/applications[/{sid}]` | your application history (survives restarts) |
| `POST /applications` | start a run for a job URL (auth required) → `202` + session |
| `POST /applications/batch` | queue up to 10 URLs, processed one after another |
| `GET /applications` | your sessions (live + persisted history) |
| `GET /applications/{id}` | one session: status, progress log, error, result |
| `POST /applications/{id}/resume` | continue after a manual-action pause |
| `POST /applications/{id}/cancel` | cancel a running or paused session |
| `GET /health` | service up + config summary + database status |

---

## Project structure

```
├── backend/
│   ├── .env.example        ← copy to .env — all settings in one place
│   ├── requirements.txt
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py            reads DATABASE_URL (+ ALEMBIC_DATABASE_URL override)
│   │   ├── script.py.mako
│   │   └── versions/
│   │       ├── 0001_initial.py               users, resumes, evaluations, history
│   │       ├── 0002_resume_parse_columns.py  raw_text / parse_status columns
│   │       └── 0003_structured_profile_resume.py  JSONB → relational tables
│   ├── data/resume_cache/  ← disposable PDF cache for Playwright uploads
│   └── app/
│       ├── main.py           FastAPI app: endpoints, ownership checks, queue,
│       │                     one background thread per application run
│       ├── schemas.py        Pydantic request/response models
│       ├── core/
│       │   ├── config.py     .env discovery (robust) + all settings + fail-fast
│       │   ├── logging_utils.py  one logging setup for the whole app
│       │   └── security.py   bcrypt hashing + PyJWT + FastAPI dependencies
│       ├── db/
│       │   ├── base.py       SQLAlchemy declarative base
│       │   ├── engine.py     engine/session factory (DB required; Neon-aware)
│       │   ├── models.py     all ORM models incl. the structured profile/resume tables
│       │   └── repository.py per-user CRUD + profile/resume dict ⇄ rows assemblers
│       ├── services/
│       │   ├── storage.py    run-time data access (database-only)
│       │   ├── session_store.py  thread-safe registry of runs + DB mirror
│       │   ├── runner.py     end-to-end flow (also runnable as a CLI)
│       │   └── resume_parser.py  PDF → raw text → structured rows (Ollama)
│       ├── routers/
│       │   ├── auth.py       /auth/signup, /auth/login, /auth/me
│       │   ├── user_data.py  /me/profile, /me/resume*, /me/evaluations,
│       │   │                 /me/applications
│       │   └── deps.py       session dependency, auth re-exports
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
└── frontend/               React + Vite UI
    ├── .env.example       ← copy to .env — backend URL for the UI
    └── src/
        ├── api.ts             backend calls (bearer token on every request)
        ├── types.ts           shared types
        ├── authContext.ts     auth context object (component-free)
        ├── AuthProvider.tsx   JWT session state, localStorage token
        ├── useAuth.ts         useAuth() hook + isAuthError helper
        ├── App.tsx            auth screen gate, header chips, Run / My data /
        │                      History tabs
        ├── hooks/useRun.ts    run polling (stops on error/terminal, setRunId)
        ├── index.css          styling
        └── components/
            ├── AuthPanel.tsx     login + signup
            ├── MyDataPanel.tsx   profile editor, resume upload/download,
            │                     extracted resume, AI evaluations
            ├── HistoryPanel.tsx  persisted application history table
            ├── StartForm.tsx     job URL queue (disabled for guests, with a
            │                     log-in notice — runs belong to accounts now)
            ├── StatusCard.tsx    run status
            ├── WaitingBanner.tsx manual-action prompt
            └── LogsPanel.tsx     live progress log
```

---

## Getting started

### Prerequisites

- Python 3.10+
- Node.js 18+
- Google Chrome
- [Ollama](https://ollama.com) running locally
- A PostgreSQL database (Neon Cloud free plan, or local)

### 1. Backend

```bash
cd backend
pip install -r requirements.txt
playwright install chrome            # the automation drives real Chrome
ollama pull phi4-mini:3.8b-q4_K_M   # the local AI model

cp .env.example .env
# edit .env → paste your DATABASE_URL and a strong JWT_SECRET_KEY
```

### 2. Add your data (through the API or the UI)

Log in, then fill in **My data**: the profile form (or `PUT /me/profile`),
and upload your resume PDF (`POST /me/resume`) — the PDF is stored in the
database and parsed automatically into the structured `resume_*` tables. If
the local model was down, press **Re-parse** (or `POST /me/resume/parse`)
afterwards, or edit the extracted resume by hand (`PUT /me/resume/extracted`).

### 3. Frontend

```bash
cd frontend
npm install
cp .env.example .env                 # points the UI at http://localhost:8000
npm run dev                          # http://localhost:5173
```

### 4. Start the backend server

```bash
cd backend
uvicorn app.main:app --reload        # or: python -m app.main
```

The first start connects to the database and (with `DB_AUTO_CREATE=true`)
creates the tables. Interactive API docs: `http://127.0.0.1:8000/docs` — use
the **Authorize** button (username = email, password = your password).

### 5. Remote Browser Control — run the backend in Docker (recommended)

The "Live browser — you can take over" panel needs **Xvfb + x11vnc + noVNC**
in the environment the backend runs in. These are X11 tools and do not exist
as native Windows binaries, so on a Windows host the bare-metal setup cannot
enable the live view. The repo ships a ready container that ships all three
(plus Chrome) — the frontend and its noVNC panel work unchanged.

```bash
# one time: configure the backend
cp intern_assist/backend/.env.example intern_assist/backend/.env
#   edit .env → DATABASE_URL + a strong JWT_SECRET_KEY

# build + run (from the repo root, where docker-compose.yml lives)
docker compose up --build
```

Then start the frontend on the host exactly as in step 3 — it talks to
`http://localhost:8000` either way. Notes:

* `docker-compose.yml` points `OLLAMA_HOST` at
  `http://host.docker.internal:11434`, i.e. Ollama running on the host. If
  your Ollama lives elsewhere, override it there.
* Playwright is pinned in `requirements.txt` to match the base image tag
  (`backend/Dockerfile` uses `v1.49.1-jammy` ⇄ `playwright==1.49.1`). Bump
  the two together.
* Alternative (Linux/WSL2, no Docker): `sudo apt-get install xvfb x11vnc
  novnc`, then run the backend as in step 4. On native Windows this is not
  available — use the Docker path.

---

## Configuration

All settings live in `.env` files (see the `.env.example` templates):

| Setting | Default | Meaning |
|---------|---------|---------|
| `APP_HOST` / `APP_PORT` | `127.0.0.1` / `8000` | where the API listens |
| `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `DATABASE_URL` | *(empty)* | **REQUIRED** PostgreSQL connection string (`postgresql://…?sslmode=require`) |
| `DB_AUTO_CREATE` | `true` | create tables at startup (Alembic is the canonical path) |
| `DB_ECHO` | `false` | log every SQL statement (debugging) |
| `JWT_SECRET_KEY` | dev placeholder | signing key for access tokens — change it! |
| `JWT_ALGORITHM` | `HS256` | JWT signing algorithm |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `1440` | token lifetime (24 h) |
| `OLLAMA_MODEL` | `phi4-mini:3.8b-q4_K_M` | model for eligibility, field mapping and resume parsing |
| `OLLAMA_HOST` | *(empty)* | Ollama address (empty = default 127.0.0.1:11434) |
| `HEADLESS_BROWSER` | `false` | keep it `false` — you interact with the window |
| `MAX_APPLICATION_PAGES` | `15` | safety stop for very long forms |
| `MANUAL_PAUSE_TIMEOUT_SECONDS` | `900` | how long a run waits for you before aborting |
| `DATA_CACHE_DIR` | `backend/data/resume_cache` | disposable PDF cache for upload widgets |
| `ALEMBIC_DATABASE_URL` | *(unset)* | optional override for `alembic` commands |
| `VITE_API_URL` (frontend) | `http://localhost:8000` | where the UI finds the backend |

---

## Usage

### Web UI

With both servers running, open `http://localhost:5173`:

1. **Sign up / log in** (first screen). Your profile, resume PDF, extracted
   resume data, AI evaluations and application history are stored privately
   in the database — visible only to you.
2. Under the **Run** tab, add up to 10 job URLs and press **Start queue** —
   a Chrome window opens and the runs execute one after another. Each run
   automatically uses *your* stored profile, resume and PDF.
3. Watch the status badges and the live progress log.
4. When a run needs you (manual/declarative questions, missing mandatory
   fields, or the final Submit page), an amber banner shows exactly what to
   do. Do the work in the Chrome window, then press **Resume run**.
5. When the status turns **Completed**, review the form in Chrome and click
   Submit yourself.
6. **My data** tab: edit your candidate profile, upload/replace/download
   your resume PDF, review the auto-parsed resume data, and check every AI
   eligibility verdict.
7. **History** tab: every run you started, persisted in the database — it
   survives backend restarts. "Open" reattaches the live view; after a
   backend restart, finished runs open read-only from the archive.

The session token and the active run id are kept in `localStorage`, so
refreshing the page keeps you logged in and reattaches to a run that is
still going. A stale run id (backend restarted) shows the error banner once
and stops polling — it no longer spams 404s.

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

### CLI (single run, no server)

```bash
cd backend
python -m app.runner
# paste the job URL when it asks
```

The CLI run is not tied to an account; use it only for quick local tests.

---

## Known limitations

- **Logins**: Internshala, Naukri and LinkedIn require signing in to apply;
  the tool does not store passwords.
- **Naukri anti-bot**: Naukri blocks automated browsers at the connection
  level.
- **Ollama required**: without the local model running, the eligibility
  check, the AI field mapping and the automatic resume parse fail (the raw
  PDF text is still saved; re-parse later or fill the data manually).
- **Hidden file inputs**: some sites hide the file picker in ways browser
  automation cannot use.
- **Pages that redraw themselves**: e.g. Lever can visually reset a filled
  field right after it is filled (site behaviour, not a tool bug).
- **Sessions are coordinated in memory**: the human-in-the-loop pauses need
  the backend process that started the run; only the *history* is persisted,
  and a restart still kills a live browser run (the finished session stays
  viewable as an archived history entry).
- **One Chrome window per run**: closing the window fails the run.
- **Neon free plan scale-to-zero**: after inactivity the compute parks and
  the first request takes a few seconds to wake it up; connection pooling
  (`pool_pre_ping`) already handles the stale-connection part.
