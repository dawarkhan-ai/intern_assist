# Intern Assist — Setup Guide

## Architecture — where the Local AI runs

Intern Assist's AI model (Ollama) runs on **the user's own computer**,
and the **browser does all AI inference** — no matter where the
frontend or the backend are hosted:

```text
Frontend (Browser)
      |
      ├──────> Cloud Backend      — app data: auth, profile, resume
      |                             storage, runs, history (PostgreSQL)
      |
      └──────> Local AI (Ollama)  — ALL inference: resume parsing,
                                    eligibility check, form field
                                    matching
```

* The frontend talks to the cloud backend for normal application data.
* The frontend sends inference requests to the local AI (Ollama) on
  the same machine the browser runs on (`frontend/src/lib/localAI.ts`).
* The AI response comes back to the frontend.
* When the backend needs the result (eligibility verdict, field
  mappings, parsed resume), the frontend sends it back to the backend.

How each AI feature flows now:

| Feature | How it works |
|---|---|
| Job discovery (Global APIs) | `POST /jobs/discover` searches free, no-key public job APIs — **Remotive**, **Arbeitnow**, and **Jobicy** (`job_discovery.py`) by keyword and/or location → select up to 10 jobs and send to Job Queue or Application Queue |
| Resume parsing (profile auto-fill) | backend extracts raw PDF text on the fly (`GET /me/resume/text`) → **browser** parses it with the user's selected Ollama model → auto-fills the Candidate Profile form (no parsed-resume DB tables) |
| Eligibility check (Job Queue) | `POST /jobs/batch` scrapes each job URL and parks the prompt + model config in `ai_broker` → **browser** runs it on the user's Ollama → eligible jobs automatically pass to the Application Queue. A check that could not run (local AI unreachable) is shown as **"Check skipped"** and is NOT auto-forwarded — forward such jobs manually if you still want to apply |
| Form field matching (Application Queue) | `POST /applications/batch` skips eligibility checking, clicks **Apply**, and uses the AI bridge to map remaining form fields with `candidate_profile` only |
| Per-task model selection | **Models** tab displays benchmark tables defined in `frontend/src/lib/modelConfig.ts` and lets the user pick a model per task with its exact best-test prompt & options |
| AI status chip | **browser** probes Ollama directly (`hooks/useLocalAIStatus.ts`) |

Ollama runs **only** on the user's computer — there is no backend-side
Ollama client or fallback. If the browser does not answer within
`AI_BRIDGE_TIMEOUT_SECONDS`, the run skips the AI step and never hangs.

## 1. Project Structure

```text
intern_assist/                 # Repository root
│
├── .gitignore
├── README.md
├── docker-compose.yml
│
├── backend/
│   ├── app/
│   │   ├── core/              # config, logging, security
│   │   ├── services/
│   │   │   ├── ai_broker.py      # AI bridge: parks prompts for the browser
│   │   │   ├── job_discovery.py  # Remotive, Arbeitnow, and Jobicy search
│   │   │   ├── runner.py         # end-to-end run orchestration
│   │   │   └── ...
│   │   ├── automation/
│   │   │   ├── ai_prompts/                            # per-model prompts & Ollama configs
│   │   │   │   ├── eligibility.py
│   │   │   │   └── field_matching.py
│   │   │   ├── job_details/eligibility_checker.py   # bridge → local AI
│   │   │   └── application/ai_mapper.py             # bridge → local AI
│   │   ├── routers/           # auth, user_data (+ AI bridge endpoints in main.py)
│   │   └── ...
│   └── ...
│
└── frontend/
    ├── src/
    │   ├── lib/localAI.ts                 # Ollama client IN the browser
    │   ├── lib/modelConfig.ts             # Per-task model config and benchmark tables
    │   ├── lib/ollamaExecution.ts         # Serialized Ollama & GPU-model guard
    │   ├── lib/prompts/                   # per-model prompts & Ollama configs
    │   │   └── resumeParsing.ts
    │   ├── hooks/useAIBridge.ts           # Relays backend AI tasks to local Ollama
    │   ├── hooks/useLocalAIStatus.ts      # Header chip probes Ollama directly
    │   ├── components/JobDiscoveryPanel.tsx # Global job search (Remotive/Arbeitnow/Jobicy)
    │   ├── components/ModelsPanel.tsx     # Models tab (per-task model selection)
    │   ├── components/MyDataPanel.tsx     # PDF upload + local-AI profile auto-fill
    │   └── ...
    └── ...

```

## 2. Prerequisites

- Windows 10/11 (64-bit)
- Hardware virtualization enabled in BIOS
- WSL2 with Ubuntu
- Docker Engine and Docker Compose
- Node.js and npm
- PostgreSQL database (Neon Cloud or another PostgreSQL instance)
- Ollama running locally on Windows

## 3. Windows Setup (WSL2)

Open PowerShell as Administrator.

Enable the required Windows features:

```powershell
dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart

dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart
```

Restart Windows.

Install Ubuntu:

```powershell
wsl --install -d Ubuntu
wsl --set-default-version 2
```

Verify:

```powershell
wsl --status
wsl --version
wsl -l -v
```

Ensure Ubuntu is running on WSL 2.

## 4. Install Docker Engine in Ubuntu

Open Ubuntu (WSL2):

```bash
sudo apt update
sudo apt install ca-certificates curl
```

Add Docker's official repository:

```bash
sudo install -m 0755 -d /etc/apt/keyrings

sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  -o /etc/apt/keyrings/docker.asc

sudo chmod a+r /etc/apt/keyrings/docker.asc

sudo tee /etc/apt/sources.list.d/docker.sources > /dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
```

Install Docker:

```bash
sudo apt update

sudo apt install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

Start Docker:

```bash
sudo systemctl enable --now docker
```

Verify:

```bash
sudo docker run hello-world
docker compose version
```

### Configure Docker Permissions

```bash
sudo usermod -aG docker $USER
```

Restart WSL from PowerShell:

```powershell
wsl --shutdown
```

Open Ubuntu again:

```bash
groups
docker run hello-world
```

The `groups` output should include `docker`.

> Docker Desktop is not required. This setup uses Docker Engine directly inside Ubuntu on WSL2.

## 5. Database Setup (PostgreSQL)

Intern Assist requires PostgreSQL. A valid database connection is mandatory for backend startup.

### Neon Cloud (Recommended)

1. Create an account on Neon.
2. Create a PostgreSQL project.
3. Open **Dashboard → Connect → Connection string**.
4. Copy the connection string.

Example:

```text
postgresql://USER:PASSWORD@HOST/neondb?sslmode=require
```

Other PostgreSQL instances can also be used.

### Configure Backend Environment

Navigate to the repository root in Ubuntu:

```bash
cd /path/to/intern_assist
```

Create the environment file:

```bash
cp backend/.env.example backend/.env
```

Configure `backend/.env`:

```env
DATABASE_URL=your_postgresql_connection_string
JWT_SECRET_KEY=your_strong_secret_key
```

Keep `.env` private. Never commit it to Git.

**Important:** Neon requires SSL. Its connection string should include `sslmode=require`. The backend also handles this automatically if it is missing.

### Database Schema Creation

Two schema-management options are available.

**Option A — Automatic (default)**

Set:

```env
DB_AUTO_CREATE=true
```

The backend creates missing database tables during startup using SQLAlchemy.

This is suitable for a fresh database.

**Option B — Alembic Migrations**

Use Alembic to manage schema changes, especially when working with an existing database.

First, start the backend container:

```bash
docker compose up -d --build
```

Run migrations:

```bash
docker compose exec backend alembic upgrade head
```

Check migration history:

```bash
docker compose exec backend alembic history
```

After changing database models, generate and apply a migration:

```bash
docker compose exec backend alembic revision --autogenerate -m "describe change"

docker compose exec backend alembic upgrade head
```

Migration `0003` converts the older JSONB profile/resume storage into structured relational tables, and migration `0004` drops the parsed-resume tables (`resume_infos` and `resume_*`) so only `resumes` (original PDF BYTEA) and `profile_*` (candidate profile) are stored. Use migrations carefully when working with an existing database.

> For an existing database, check its current schema and Alembic revision before applying migrations. Avoid mixing automatic schema creation and migration workflows without understanding the current database state.

## 6. Local AI Setup — Ollama on the User's Computer (Required)

**CHANGED — the AI now runs in the user's BROWSER.** The frontend page
calls the Ollama on the same machine directly, so:

* No "Expose Ollama to the network" is required for the primary path.
* No Windows firewall rule and no WSL2 gateway IP are required for the
  primary path.
* The model must simply be running and pulled **on the machine where
  the browser runs**.

### 6.1 Install and Pull the Models

On the user's computer (Windows CMD or any OS):

```cmd
ollama pull qwen3:4b-instruct-2507-q4_K_M
ollama pull qwen3.5:2b-q4_K_M
ollama pull llama3.2:1b-instruct-q4_K_M
```

You can choose which model to use for each task (**Resume Parsing**, **Eligibility Checking & Score Finding**, and **Form Field Matching**) in the **Models** tab using the attached benchmark tables defined in `frontend/src/lib/modelConfig.ts`, or enter any custom pulled Ollama model.

Verify in the local browser: `http://localhost:11434` must say
**"Ollama is running"**.

### 6.2 Frontend Environment

`frontend/.env` (see `frontend/.env.example`):

```env
VITE_API_URL=http://localhost:8000
VITE_OLLAMA_URL=http://localhost:11434
VITE_OLLAMA_MODEL=qwen3.5:2b-q4_K_M
```

The header AI chip probes Ollama **from the browser** every 15 s:
green ("AI: ready") = server up + model pulled; hover it for the exact
reason when it is red.

### 6.3 CORS — required when the frontend is hosted remotely

Ollama answers browser requests only from allowed origins. From
`http://localhost:5173` this works out of the box. When the frontend
is hosted on a remote origin (e.g. `https://your-app.example.com`),
set the environment variable on the machine running Ollama:

```cmd
setx OLLAMA_ORIGINS "*"
```

Then fully quit Ollama from the tray and start it again (the setting
only takes effect after a restart).

**Mixed-content note:** a page served over HTTPS may call
`http://localhost:11434` — Chrome and Edge allow loopback addresses
(Firefox/Safari differ by version). If the AI chip stays red only on
a hosted HTTPS frontend, open the app over HTTP locally or use a
browser that allows loopback requests; the rest of the app keeps
working (AI steps are skipped with a warning).

### 6.4 GPU model usage

The frontend serializes its Ollama chat requests across tabs on the same
origin and requests `keep_alive: 0` so the model can unload after each
response. Before each chat it checks `/api/ps` and waits for the user to
retry if a different GPU-loaded model is present. The Models tab shows
the GPU-loaded models reported by Ollama. A failed GPU check prevents the
chat request.

Web Locks coordinate tabs on the same origin; browsers without Web Locks
serialize requests within each tab only. Other applications can still
send requests to Ollama. For a server-wide limit, set
`OLLAMA_MAX_LOADED_MODELS=1` before starting Ollama and restart it. See
the [Ollama FAQ](https://docs.ollama.com/faq) for server settings and the
[running-models API](https://docs.ollama.com/api/ps) for reported fields.
Unloading after each request can increase model reload time.

### 6.5 How the run-time inference works (AI bridge)

During a run the backend builds the prompts exactly as before, but
parks them in the AI broker (`backend/app/services/ai_broker.py`) and
blocks the run thread:

1. The open frontend tab polls `GET /applications/{id}/ai/next`.
2. It runs the prompt on the user's local Ollama (`lib/localAI.ts`).
3. It posts the raw reply to `POST /applications/{id}/ai/answer`.
4. The run thread wakes up and parses the answer like any Ollama
   response.

The tab serves **two targets at once**: the active Application Queue
run AND the currently running Job Queue eligibility check — after the
first eligible job is forwarded, application runs and job checks
overlap, so both need their prompts answered while they are live. The
Application-Queue target falls back to the first still-running queued
run when the user is viewing a finished one, so a live run's prompts
never lose their consumer.

### Queue robustness notes (recent fixes)

* Job eligibility checks and Application Queue runs use separate
  one-at-a-time workers. An eligible job can start applying while the Job
  Queue continues filtering the remaining jobs; Ollama requests are
  serialized in the browser across both workers.
* `POST /applications` (single run) goes through the same one-at-a-time
  Application Queue worker as `/applications/batch`.
* Live sessions are ownership-checked in the API too (403 for anyone
  who is not the run's owner), not only the persisted history rows.
* Cancelling a run is honoured while the form is actively being filled
  (checked on every form page, not just between stages).
* Eligibility checks that could NOT run (local AI unavailable) are
  persisted as `eligible = NULL` in `ai_evaluations` — never as a pass.
  Their session summary uses `stopped: "skipped"` and the UI displays
  them as **skipped** rather than "not eligible".
* Profile saves prioritize canonical personal-info keys (e.g.
  `full_name`, `phone`, `location`) over echoed alias duplicates
  (`name`, `phone_number`, `address`), store `city` and address fields
  in `profile_extras` without overwriting `location`, and keep
  top-level `summary` in sync with `profile_infos.summary`.
* Resume uploads accept PDFs up to 10 MB (`POST /me/resume`). During
  form filling, the backend uses the portal's advertised max file size
  when detected, keeps a 1 MB default for `.resume-section` widgets,
  and allows up to 10 MB on generic ATS portals with no stated limit.
* Resume uploads target the exact scraped file-input of the resume
  widget (not the first `input[type=file]` on the page), and a REQUIRED
  resume that cannot be uploaded pauses the run for the user instead of
  silently continuing.
* The frontend auto-advance between queued runs no longer stalls when a
  new forward lands at the wrong moment, failed forwards are retried on
  the next poll (and surfaced as an error card), and starting a new
  batch MERGES into the tracked queue instead of dropping still-running
  sessions from tracking.
* A run is only marked completed after the final Submit click is observed
  and the portal leaves the application form. Refreshes and page changes
  trigger a fresh scrape/parse/fill iteration; a delayed Apply popup is
  awaited instead of filling the original job listing.

If the tab is closed or the local AI is down, the task times out
(`AI_BRIDGE_TIMEOUT_SECONDS`, default 180 s) and the run skips the AI
step — the run never hangs. **Keep the app tab open during runs** so
the bridge can answer.

## 7. Run the Backend

Run all Docker Compose commands from the repository root (`intern_assist/`).

Build and start:

```bash
docker compose up --build -d
```

For subsequent starts:

```bash
docker compose up -d
```

Check container status:

```bash
docker compose ps
```

View backend logs:

```bash
docker compose logs -f backend
```

Stop containers:

```bash
docker compose down
```

### Verify Database Connection

Open:

```text
http://localhost:8000/health
```

Check that the database status is:

```json
{
  "database": "connected"
}
```

## 8. Run the Frontend

Open a separate Windows PowerShell terminal.

Navigate to the frontend directory:

```powershell
cd path\to\intern_assist\frontend
```

Install dependencies (first time only):

```powershell
npm.cmd install
```

Start the Vite development server:

```powershell
npm.cmd run dev
```

`npm.cmd` avoids PowerShell execution-policy issues with `npm.ps1`.

## 9. Access the Application

| Service | URL |
|---|---|
| Frontend | http://localhost:5173 |
| Backend API | http://localhost:8000 |
| Swagger Docs | http://localhost:8000/docs |
| Health Check | http://localhost:8000/health |

The frontend header shows the AI status, probed DIRECTLY against the
user's Ollama from the browser (15 s cadence) — it turns green as soon
as Ollama on this computer answers and the model is pulled. It does
not depend on the backend for the AI status any more.

## 10. Database Storage Overview

Intern Assist uses structured PostgreSQL tables instead of storing the complete profile and resume as JSON documents.

| Data | Storage |
|---|---|
| User accounts | `users` |
| Candidate personal information | `profile_infos` |
| Extra profile fields (`address_line1`, `address_line2`, `city`, `state`, `postal_code`, `country`, custom keys) | `profile_extras` |
| Candidate skills | `profile_skills` |
| Education | `profile_educations` |
| Experience | `profile_experiences` |
| Projects | `profile_projects` |
| Project technologies | `profile_project_technologies` |
| Certifications | `profile_certifications` |
| Saved application answers | `profile_answers` |
| Original resume PDF | `resumes` |
| AI eligibility results | `ai_evaluations` |
| Application history | `application_history` |

### Important Database Behaviour

- Original resume PDFs are stored in PostgreSQL (`resumes` table).
- Candidate profile data is stored in structured `profile_*` tables and used by eligibility checking, rule-based matching, and AI field matching.
- Application history survives backend restarts.
- User data is isolated by authenticated account.
- Every application run requires authentication.

## 11. Troubleshooting — Local AI Unreachable

The AI chip (header) is the fastest diagnosis — it probes the user's
Ollama directly from the browser and shows the exact reason in its
tooltip.

### The AI chip says "unavailable"

| Check | How | Expected |
|---|---|---|
| Ollama running on the user's computer | open `http://localhost:11434` in the local browser | "Ollama is running" |
| Model pulled | `ollama list` | `qwen3.5:2b-q4_K_M` (or your selected model) present |
| Frontend env | `frontend/.env` | `VITE_OLLAMA_URL` / `VITE_OLLAMA_MODEL` correct |
| CORS (remote frontend only) | browser DevTools console | no `Failed to fetch` CORS error — else set `OLLAMA_ORIGINS="*"` on the Ollama machine and restart it |
| Mixed content (HTTPS frontend) | browser DevTools console | no mixed-content block — Chrome/Edge allow `http://localhost` from HTTPS pages; other browsers may not |

### Resume auto-fill says "Local AI parse failed"

The PDF is still stored in `resumes`. Fix the local AI per the table above (or pick another pulled model in the **Models** tab), then press **"Auto-fill profile (local AI)"** in **My data** — no re-upload needed.

### A run log says "no browser answer within 180 s"

The backend asked the AI bridge but no tab answered:

- Keep the frontend tab OPEN during runs (the bridge needs it).
- Check the chip is green (local Ollama reachable from this browser).
- Slow machines may need a larger `AI_BRIDGE_TIMEOUT_SECONDS` in
  `backend/.env`.

## 12. Important Notes

- The LOCAL AI (Ollama) runs **only** on the user's computer and the
  BROWSER does all inference — see the Architecture section and
  Section 6. There is no backend-side Ollama fallback.
- Backend runs inside a Linux Docker container through WSL2.
- Frontend runs natively on Windows.
- Docker provides Xvfb, x11vnc and noVNC for remote browser control.
- Windows `.venv` is not required inside Docker.
- Docker Compose commands must run from the repository root.
- The Dockerfile's Playwright version must remain compatible with the Playwright base image.
- Keep `DATABASE_URL`, `JWT_SECRET_KEY` and other secrets private.
- **Production security:** always set a strong random `JWT_SECRET_KEY`
  in `backend/.env` (never use the dev fallback) and restrict
  `CORSMiddleware` `allow_origins` in `backend/app/main.py` to your
  deployed frontend origin(s).

## 13. Development Checks

From the repository root, run the frontend checks in PowerShell.

```powershell
cd frontend
npm.cmd ci
npm.cmd test
npm.cmd run build
npm.cmd run lint
cd ..
```

Run the backend unit tests from the backend directory after installing
`requirements.txt`.

```powershell
cd backend
$env:PYTHONPATH = "."
python -m unittest discover -s tests -v
python -m compileall -q app alembic tests
```

The frontend must remain open to relay local AI requests. Queue tracking
continues when switching between the app's tabs. If forwarding an eligible
job fails, use **Retry forwarding** on the Run tab.
