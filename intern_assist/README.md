# Intern Assist — Setup Guide

## 1. Project Structure

```text
auto_job_apply/
│
└── intern_assist/
    ├── docker-compose.yml
    │
    ├── backend/
    │   ├── Dockerfile
    │   ├── .dockerignore
    │   ├── .env.example
    │   ├── requirements.txt
    │   ├── alembic.ini
    │   ├── alembic/
    │   │   └── versions/
    │   └── app/
    │       ├── main.py
    │       ├── schemas.py
    │       ├── core/
    │       ├── db/
    │       ├── services/
    │       ├── routers/
    │       └── automation/
    │
    └── frontend/
        ├── .env.example
        ├── package.json
        └── src/
            ├── components/
            ├── hooks/
            ├── App.tsx
            └── api.ts
```

## 2. Prerequisites

- Windows 10/11 (64-bit)
- Hardware virtualization enabled in BIOS
- WSL2 with Ubuntu
- Docker Engine and Docker Compose
- Node.js and npm
- PostgreSQL database (Neon Cloud or another PostgreSQL instance)
- Ollama running locally

## 3. Windows Setup (WSL2)

Open PowerShell as Administrator.

Enable required Windows features:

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

Intern Assist requires PostgreSQL. There is no legacy or database-free mode.

### Neon Cloud (Recommended)

1. Create an account on [Neon](https://neon.tech).
2. Create a PostgreSQL project.
3. Open **Dashboard → Connect → Connection string**.
4. Copy the connection string.

Example:

```text
postgresql://USER:PASSWORD@HOST/neondb?sslmode=require
```



### Configure Backend Environment

Navigate to `intern_assist`:

```bash
cd /mnt/c/Users/HP/Downloads/auto_job_apply/intern_assist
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

**Important:** Neon requires SSL. Its connection string should include `sslmode=require`. The backend also handles this automatically.

### Database Schema Creation

Two options are available.

**Option A — Automatic (default)**

With:

```env
DB_AUTO_CREATE=true
```

The backend automatically creates the database tables during startup.

Recommended for a fresh database.

**Option B — Alembic Migrations**

For existing databases and future schema changes, use Alembic.

Run migrations inside the backend container:

```bash
docker compose exec backend alembic upgrade head
```

Check migration history:

```bash
docker compose exec backend alembic history
```

After changing database models:

```bash
docker compose exec backend alembic revision --autogenerate -m "describe change"

docker compose exec backend alembic upgrade head
```

Migration `0003` converts the older JSONB profile/resume storage into structured relational tables. Use migrations carefully when working with an existing database.

## 6. Run the Backend

Run commands from the `intern_assist` directory.

First build and start:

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

View logs:

```bash
docker compose logs -f backend
```

Stop:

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

## 7. Run the Frontend

Open a separate Windows PowerShell terminal:

```powershell
cd C:\Users\HP\Downloads\auto_job_apply\intern_assist\frontend
```

Install dependencies (first time only):

```powershell
npm install
```

Start Vite:

```powershell
npm.cmd run dev
```

`npm.cmd` avoids PowerShell execution-policy issues with `npm.ps1`.

## 8. Access the Application

| Service | URL |
|---|---|
| Frontend | http://localhost:5173 |
| Backend API | http://localhost:8000 |
| Swagger Docs | http://localhost:8000/docs |
| Health Check | http://localhost:8000/health |

## 9. Database Storage Overview

Intern Assist uses structured PostgreSQL tables instead of storing the complete profile and resume as JSON documents.

| Data | Storage |
|---|---|
| User accounts | `users` |
| Candidate personal information | `profile_infos` |
| Candidate skills | `profile_skills` |
| Education | `profile_educations` |
| Experience | `profile_experiences` |
| Projects | `profile_projects` |
| Certifications | `profile_certifications` |
| Saved application answers | `profile_answers` |
| Parsed resume information | `resume_infos` and `resume_*` tables |
| Original resume PDF | `resumes` |
| AI eligibility results | `ai_evaluations` |
| Application history | `application_history` |

Important database behaviour:

- Resume PDFs are stored in PostgreSQL.
- Resume parsing extracts information into structured tables.
- Application history survives backend restarts.
- User data is isolated by authenticated account.
- Every application run requires authentication.

## 10. Important Notes

- Backend runs inside a Linux Docker container through WSL2.
- Frontend runs natively on Windows.
- Docker provides Xvfb, x11vnc and noVNC for remote browser control.
- Windows `.venv` is not required inside Docker.
- Docker Compose commands must run from `intern_assist/`.
- If Ollama runs on Windows, verify that the backend container can reach it through `OLLAMA_HOST`.
- The Dockerfile's Playwright version must remain compatible with the Playwright base image.
- Keep `DATABASE_URL`, `JWT_SECRET_KEY` and other secrets private.