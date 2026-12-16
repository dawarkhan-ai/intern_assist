# Intern Assist — Setup Guide

## 1. Project Structure

```text
intern_assist/                 # Repository root
│
├── .gitignore
├── README.md
├── docker-compose.yml
│
├── backend/
|    |--
│
└── frontend/
    |---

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
OLLAMA_HOST=http://<windows-ip>:11434
```

See Section 6 for how to find `<windows-ip>`. Keep `.env` private. Never commit it to Git.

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

Migration `0003` converts the older JSONB profile/resume storage into structured relational tables. Use migrations carefully when working with an existing database.

> For an existing database, check its current schema and Alembic revision before applying migrations. Avoid mixing automatic schema creation and migration workflows without understanding the current database state.

## 6. Local AI Setup — Ollama on Windows (Required for Automatic Resume Parsing)

The backend runs inside a Docker container in WSL2. For the container to reach Ollama on Windows, all four steps below are required. Without them, resume upload shows **"Automatic parse failed — Local AI could not structure this resume"** and the AI chip in the header stays red.

### 6.1 Expose Ollama to the Network

Ollama listens on `127.0.0.1` by default, which is unreachable from Docker.

- Ollama tray icon → **Settings → turn ON "Expose Ollama to the network"**
- Or set the Windows environment variable `OLLAMA_HOST=0.0.0.0`

Then **fully quit Ollama from the tray and start it again** — the setting only takes effect after a restart.

Verify on the host (Windows CMD):

```cmd
netstat -ano | findstr 11434
```

Expected output:

```text
TCP    0.0.0.0:11434          0.0.0.0:0              LISTENING       <pid>
TCP    [::]:11434             [::]:0                 LISTENING       <pid>
```

If it shows `127.0.0.1:11434` instead, Ollama was not restarted after the settings change.

### 6.2 Pull the Model

In Windows CMD:

```cmd
ollama pull phi4-mini:3.8b-q4_K_M
```

Verify in the browser: `http://localhost:11434` must say **"Ollama is running"**.

### 6.3 Allow Port 11434 in Windows Firewall

Open CMD as Administrator:

```cmd
netsh advfirewall firewall add rule name="Ollama 11434" dir=in action=allow protocol=TCP localport=11434
```

Verify the rule exists (normal CMD):

```cmd
netsh advfirewall firewall show rule name="Ollama 11434"
```

### 6.4 Point the Backend at Windows

Because Docker Engine runs directly inside WSL2, `host.docker.internal` does not reliably reach Windows. Instead, find the Windows-side gateway IP from Ubuntu:

```bash
ip route | grep default
```

Output example:

```text
default via 172.21.208.1 dev eth0 proto kernel onlink
```

Use that IP in `backend/.env`:

```env
OLLAMA_HOST=http://172.21.208.1:11434
```

Then restart the backend:

```bash
docker compose down
docker compose up -d
```

Verify from inside the container:

```bash
docker compose exec backend sh -c "curl -s --max-time 3 http://172.21.208.1:11434"
```

Expected output: **Ollama is running**.

> **Note:** The gateway IP can change after a Windows restart. If resume parsing suddenly stops working, re-run `ip route | grep default`, update `OLLAMA_HOST` in `backend/.env`, and run `docker compose up -d` again.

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

The frontend header shows the AI status. After a correct Ollama setup, the AI chip turns green within ~15 seconds of the backend starting.

## 10. Database Storage Overview

Intern Assist uses structured PostgreSQL tables instead of storing the complete profile and resume as JSON documents.

| Data | Storage |
|---|---|
| User accounts | `users` |
| Candidate personal information | `profile_infos` |
| Candidate skills | `profile_skills` |
| Education | `profile_educations` |
| Experience | `profile_experiences` |
| Projects | `profile_projects` |
| Project technologies | `profile_project_technologies` |
| Certifications | `profile_certifications` |
| Saved application answers | `profile_answers` |
| Parsed resume information | `resume_infos` and `resume_*` tables |
| Original resume PDF | `resumes` |
| AI eligibility results | `ai_evaluations` |
| Application history | `application_history` |

### Important Database Behaviour

- Resume PDFs are stored in PostgreSQL.
- Resume parsing extracts information into structured tables.
- Application history survives backend restarts.
- User data is isolated by authenticated account.
- Every application run requires authentication.

## 11. Troubleshooting — Local AI Unreachable

### "Automatic parse failed — Ollama is not reachable"

Check each step in order:

| Check | Command | Expected |
|---|---|---|
| Ollama running on Windows | `netstat -ano \| findstr 11434` | `0.0.0.0:11434 LISTENING` |
| Model pulled | Windows CMD: `ollama list` | `phi4-mini:3.8b-q4_K_M` present |
| Firewall rule exists | `netsh advfirewall firewall show rule name="Ollama 11434"` | Rule details shown |
| Windows IP unchanged | Ubuntu: `ip route \| grep default` | Same IP as in `backend/.env` |
| Container → Ollama | `docker compose exec backend sh -c "curl -s --max-time 3 http://<windows-ip>:11434"` | `Ollama is running` |

- If the error message says **"model … is not pulled yet"**, the network is fine — only run `ollama pull phi4-mini:3.8b-q4_K_M` again.
- If `netstat` shows `127.0.0.1:11434` instead of `0.0.0.0:11434`, Ollama was not restarted after enabling "Expose Ollama to the network" — quit it from the tray and start it again.

## 12. Important Notes

- Backend runs inside a Linux Docker container through WSL2.
- Frontend runs natively on Windows.
- Docker provides Xvfb, x11vnc and noVNC for remote browser control.
- Windows `.venv` is not required inside Docker.
- Docker Compose commands must run from the repository root.
- If Ollama runs on Windows, verify that the backend container can reach it through the configured `OLLAMA_HOST`.
- The Dockerfile's Playwright version must remain compatible with the Playwright base image.
- Keep `DATABASE_URL`, `JWT_SECRET_KEY` and other secrets private.
