#!/usr/bin/env bash
# One-command demo start: build the frontend and start the server with its saved ledger.
#
#   scripts/demo.sh                 # from any directory
#   GUARD_PORT=8080 scripts/demo.sh # another port (default: GUARD_PORT from .env, else 8000)
#   SKIP_WEB=1 scripts/demo.sh      # backend only: do not touch node / web/
#
# Startup may contact the providers configured in the backend environment.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
if [ ! -x "$PY" ] && [ -x "$ROOT/.venv/Scripts/python.exe" ]; then PY="$ROOT/.venv/Scripts/python.exe"; fi

fail() { echo "demo.sh: $*" >&2; exit 1; }

# 1) tools
[ -x "$PY" ] || fail ".venv is missing. Create it:  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
if [ "${SKIP_WEB:-0}" != "1" ]; then
  command -v node >/dev/null || fail "node is not installed. Install Node.js 20+ (https://nodejs.org) or run with SKIP_WEB=1"
  command -v npm  >/dev/null || fail "npm is not installed. Install Node.js 20+ (https://nodejs.org) or run with SKIP_WEB=1"

  # 2) frontend
  [ -f web/package.json ] || fail "web/package.json not found: the frontend is not in this checkout. Run with SKIP_WEB=1 for the API only."
  (
    cd web
    [ -d node_modules ] || npm ci
    # Override any frontend-only demo setting when serving the dashboard from FastAPI.
    VITE_USE_MOCK=false npm run build
  )
fi

# 3) demo mode
export GUARD_MODE=demo

# 4) port check
PORT="$("$PY" -c 'from guard.settings import load_settings; print(load_settings().port)')"
"$PY" - "$PORT" <<'PYEOF' || fail "port $PORT is already in use. Stop the other process or set GUARD_PORT=<free port>."
import socket, sys
s = socket.socket()
# Like uvicorn: SO_REUSEADDR lets a fresh restart bind over TIME_WAIT leftovers of the previous
# server, while a server that is still listening on the port is detected all the same.
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    s.bind(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)
finally:
    s.close()
PYEOF

# 5) start
echo "Jinius Guard: http://localhost:$PORT"
exec "$PY" -m guard.server
