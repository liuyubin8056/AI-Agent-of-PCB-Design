#!/usr/bin/env bash
# One-click launcher for macOS / Linux / Git-Bash.
#
# The web app is one process: the stdlib backend serves the static single page,
# so this script starts the "backend + frontend" together and opens the browser.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

PORT="${PORT:-8765}"

if [ ! -f ".env" ]; then
  if [ -f ".env.example" ]; then
    cp ".env.example" ".env"
  fi
  echo "[!!] .env created from .env.example - fill LLM_API_KEY and rerun." >&2
  exit 1
fi

PY=python3
command -v python3 >/dev/null 2>&1 || PY=python
export PYTHONPATH="$ROOT/src"
export PYTHONIOENCODING=utf-8

echo "==> doctor"
"$PY" -m kicad_pcb_agent.cli doctor || { echo "[error] doctor failed" >&2; exit 1; }

port_busy() {
  "$PY" - "$1" <<'PY'
import socket, sys
sock = socket.socket()
sock.settimeout(0.3)
sys.exit(0 if sock.connect_ex(("127.0.0.1", int(sys.argv[1]))) == 0 else 1)
PY
}

while port_busy "$PORT"; do
  PORT=$((PORT + 1))
done

URL="http://127.0.0.1:$PORT"
echo "==> serving $URL"
"$PY" -m kicad_pcb_agent.cli web --host 127.0.0.1 --port "$PORT" --no-browser &
PID=$!
trap 'kill "$PID" 2>/dev/null; exit 0' INT TERM

healthy=0
for _ in $(seq 1 40); do
  sleep 0.5
  if "$PY" - "$URL" <<'PY'
import sys, urllib.request
try:
    urllib.request.urlopen(sys.argv[1] + "/api/runs", timeout=2).read()
except Exception:
    sys.exit(1)
PY
  then
    healthy=1
    break
  fi
done

if [ "$healthy" -ne 1 ]; then
  echo "[error] server did not become healthy at $URL" >&2
  kill "$PID" 2>/dev/null
  exit 1
fi

if command -v open >/dev/null 2>&1; then
  open "$URL"
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$URL"
fi

echo "KiCad-PCB-Agent running at $URL  (Ctrl+C to stop)"
wait "$PID"
