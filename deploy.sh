#!/usr/bin/env bash
# SandboxFix deploy script — run on the Vultr VM (Ubuntu/Debian) from the
# project root. Idempotent: safe to re-run to redeploy.
set -euo pipefail
cd "$(dirname "$0")"

# 1. Docker (required by the production sandbox backend)
if ! command -v docker >/dev/null 2>&1; then
  echo "[deploy] installing Docker..."
  curl -fsSL https://get.docker.com | sh
fi

# 2. Build the sandbox image that generated code runs inside
echo "[deploy] building sandbox image..."
docker build -t sandboxfix-sandbox:latest sandbox/

# 3. App environment
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt

# 4. (Re)start the app with uvicorn (no systemd; nohup keeps it simple)
pkill -f "uvicorn app.main:app" 2>/dev/null || true
sleep 1
if [ -f .env ]; then
  set -a; . ./.env; set +a
fi
export SANDBOX_BACKEND="${SANDBOX_BACKEND:-docker}"
nohup .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8080 \
  > sandboxfix.log 2>&1 &
sleep 3

# 5. Status
echo "[deploy] health check:"
curl -s http://127.0.0.1:8080/healthz || true
echo
echo "[deploy] SandboxFix is up on port 8080 (logs: sandboxfix.log)"
docker images sandboxfix-sandbox:latest --format "[deploy] sandbox image: {{.Repository}}:{{.Tag}} {{.Size}}"
