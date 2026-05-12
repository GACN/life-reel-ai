#!/data/data/com.termux/files/usr/bin/sh
set -eu

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PID_FILE="$ROOT/server.pid"
LOG_FILE="$ROOT/server.log"

cd "$ROOT"

if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock >/dev/null 2>&1 || true
fi

if [ -f "$PID_FILE" ]; then
  PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
    echo "already running: http://127.0.0.1:8765 pid=$PID"
    exit 0
  fi
fi

if command -v setsid >/dev/null 2>&1; then
  nohup setsid python3 backend/server.py </dev/null > "$LOG_FILE" 2>&1 &
else
  nohup python3 backend/server.py </dev/null > "$LOG_FILE" 2>&1 &
fi
PID="$!"
echo "$PID" > "$PID_FILE"
echo "started: http://127.0.0.1:8765 pid=$PID log=$LOG_FILE"
