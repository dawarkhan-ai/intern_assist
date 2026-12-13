# Intern Assist — Setup Guide

## 1. Project Structure

```text
auto_job_apply/
│
├── docker-compose.yml
│
└── intern_assist/
    ├── backend/
    │   ├── Dockerfile
    │   ├── .dockerignore
    │   ├── .env.example
    │   ├── requirements.txt
    │   ├── alembic.ini
    │   ├── alembic/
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

Open Ubuntu (WSL2) and run:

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

Verify installation:

```bash
sudo docker run hello-world
docker compose version
```

### Configure Docker Permissions

Run Docker without `sudo`:

```bash
sudo usermod -aG docker $USER
```

Restart WSL from PowerShell:

```powershell
wsl --shutdown
```

Open Ubuntu again and verify:

```bash
groups
docker run hello-world
```

The `groups` output should include `docker`.

> Note: Docker Desktop is not required. This setup uses Docker Engine directly inside Ubuntu on WSL2.

## 5. Backend Configuration

From the repository root:

```bash
cp intern_assist/backend/.env.example intern_assist/backend/.env
```

Configure the required variables in `.env`, especially:

```env
DATABASE_URL=your_postgresql_connection_string
JWT_SECRET_KEY=your_secret_key
```

Keep `.env` private. Never commit it to Git.

## 6. Run the Backend

Open the Ubuntu/WSL2 terminal and navigate to the repository root:

```bash
cd /mnt/c/Users/HP/Downloads/auto_job_apply
```

Build and start the backend:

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

Stop the backend:

```bash
docker compose down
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

Start the development server:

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

## 9. Important Notes

- Backend runs inside a Linux Docker container through WSL2.
- Frontend runs natively on Windows.
- Docker provides the Linux environment required by Xvfb, x11vnc and noVNC for remote browser control.
- The Windows `.venv` is not required inside Docker. Dependencies are installed in the container.
- Docker Compose must be executed from the repository root, where `docker-compose.yml` exists.
- If Ollama runs on Windows, verify that the backend container can reach it through the configured `OLLAMA_HOST`.
- The Dockerfile's Playwright version must remain compatible with the Playwright base image.