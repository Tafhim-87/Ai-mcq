#!/bin/sh
# Start FastAPI backend.
# If using MongoDB Atlas (mongodb+srv:// or mongodb.net), skip the local wait
# since Atlas is always available. If using local Docker MongoDB, wait for it.

MONGO_URI="${MONGO_URI:-mongodb://mongodb:27017}"

case "$MONGO_URI" in
  *mongodb+srv://*|*mongodb.net*)
    echo "[backend] MongoDB Atlas detected - skipping local wait, starting uvicorn..."
    exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-10000}"
    ;;
  *)
    echo "[backend] Waiting for local MongoDB at ${MONGO_URI} ..."
    MONGO_HOST="mongodb"
    MONGO_PORT="27017"
    until python3 -c "
import socket, sys
s = socket.socket()
s.settimeout(2)
try:
    s.connect(('${MONGO_HOST}', ${MONGO_PORT}))
    sys.exit(0)
except Exception:
    sys.exit(1)
" 2>/dev/null; do
      echo "[backend] MongoDB not ready yet, retrying in 2s..."
      sleep 2
    done
    echo "[backend] MongoDB is ready. Starting uvicorn..."
    exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-10000}"
    ;;
esac