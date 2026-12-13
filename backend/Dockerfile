# intern_assist backend — Remote Browser Control container.
#
# WHY a Linux container: the live browser view needs Xvfb + x11vnc,
# which are Unix/X11 tools with no native Windows binaries. Running the
# backend in this container (docker-compose.yml at the repo root) gives
# every application run its own virtual display + VNC server, and the
# frontend's noVNC panel works unchanged.
#
# The base image ships the Chromium/Chrome system dependencies; the
# playwright pip version is pinned in requirements.txt to MATCH this
# image tag (v1.49.1-jammy ⇄ playwright==1.49.1). Bump both together.
FROM mcr.microsoft.com/playwright/python:v1.49.1-jammy

ENV TZ=Asia/Kolkata
ARG DEBIAN_FRONTEND=noninteractive

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NOVNC_STATIC_DIR=/usr/share/novnc

# xvfb + x11vnc  → the per-session virtual display + VNC server pair
# novnc          → the static noVNC client the backend serves at /novnc/
# google-chrome  → the automation launches channel="chrome"; without it
#                  the code falls back to the bundled Chromium.
RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb x11vnc novnc gnupg wget \
    && wget -q -O - https://dl.google.com/linux/linux_signing_key.pub \
        | gpg --dearmor -o /usr/share/keyrings/google-chrome.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/google-chrome.gpg] http://dl.google.com/linux/chrome/deb/ stable main" \
        > /etc/apt/sources.list.d/google-chrome.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends google-chrome-stable \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

# Only the API port is published. The VNC servers bind to 127.0.0.1
# INSIDE the container — nothing but the backend's authenticated
# WebSocket bridge ever reaches them.
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
