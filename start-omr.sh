#!/usr/bin/env bash

# Project folder = the folder this script lives in (works wherever you move it)
PROJECT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
BACKEND_DIR="$PROJECT_DIR/backend"
FRONTEND_DIR="$PROJECT_DIR/frontend"

# Load NVM / Node PATH for non-interactive desktop launchers
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && \. "$NVM_DIR/nvm.sh"
export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"
export NEXT_TELEMETRY_DISABLED=1

BACKEND_PID=""
FRONTEND_PID=""

pause_exit() { read -p "Press Enter to exit..."; exit 1; }

cleanup() {
    echo ""
    echo "[*] Shutting down Backend and Frontend..."
    [ -n "$BACKEND_PID" ] && kill "$BACKEND_PID" 2>/dev/null
    [ -n "$FRONTEND_PID" ] && kill "$FRONTEND_PID" 2>/dev/null
    exit 0
}
trap cleanup SIGINT SIGTERM EXIT

echo "=========================================="
echo "   Starting AI OMR Evaluation System..."
echo "   Project: $PROJECT_DIR"
echo "=========================================="

[ -d "$BACKEND_DIR" ]  || { echo "[ERROR] Backend directory not found: $BACKEND_DIR"; pause_exit; }
[ -d "$FRONTEND_DIR" ] || { echo "[ERROR] Frontend directory not found: $FRONTEND_DIR"; pause_exit; }
command -v npm &>/dev/null || { echo "[ERROR] npm not found in PATH! Check your Node.js installation."; pause_exit; }

# 1. MongoDB
if systemctl is-active --quiet mongod 2>/dev/null; then
    echo "[OK] MongoDB service is already running."
elif command -v systemctl &>/dev/null && systemctl list-unit-files 2>/dev/null | grep -q mongod; then
    echo "[*] Starting local MongoDB service..."
    sudo systemctl start mongod
elif command -v docker &>/dev/null; then
    echo "[*] Starting MongoDB via Docker..."
    docker start omr_mongodb 2>/dev/null || docker run -d --name omr_mongodb -p 27017:27017 mongo:7
fi

# 2. Free ports if leftover processes exist
fuser -k 8000/tcp >/dev/null 2>&1
fuser -k 3000/tcp >/dev/null 2>&1

# 3. Start Backend in the background (it boots while the frontend builds)
echo "[*] Starting FastAPI Backend on http://localhost:8000 ..."
cd "$BACKEND_DIR" || pause_exit
if   [ -f .venv/bin/activate ]; then source .venv/bin/activate
elif [ -f venv/bin/activate ];  then source venv/bin/activate
fi
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 &
BACKEND_PID=$!

# 4. Frontend: install only if missing, build only if code changed
cd "$FRONTEND_DIR" || pause_exit

if [ ! -d node_modules ]; then
    echo "[*] Installing frontend packages (first run only)..."
    npm install --no-audit --no-fund || { echo "[ERROR] npm install failed."; pause_exit; }
fi

NEEDS_BUILD=0
if [ ! -f .next/BUILD_ID ]; then
    NEEDS_BUILD=1
elif [ -n "$(find . \( -path ./node_modules -o -path ./.next -o -path ./.git \) -prune -o -type f -newer .next/BUILD_ID -print -quit)" ]; then
    NEEDS_BUILD=1
fi

if [ "$NEEDS_BUILD" -eq 1 ]; then
    echo "[*] Building frontend (only when code changed)..."
    npm run build || { echo "[ERROR] Frontend build failed."; pause_exit; }
else
    echo "[OK] Frontend build is up to date, skipping build."
fi

# 5. Start production frontend
echo "[*] Starting Next.js Frontend on http://localhost:3000 ..."
npm run start &
FRONTEND_PID=$!

# 6. Open the browser as soon as the frontend responds
echo "[*] Waiting for Next.js frontend to become ready..."
for i in $(seq 1 150); do
    if curl -s http://localhost:3000 >/dev/null; then
        echo "[OK] Frontend is ready! Opening browser..."
        xdg-open "http://localhost:3000" >/dev/null 2>&1 &
        break
    fi
    sleep 0.2
done

echo ""
echo "=========================================="
echo "  App is LIVE! Keep this window open."
echo "  Press Ctrl+C or close window to stop."
echo "=========================================="

wait