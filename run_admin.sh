#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN="python"
else
  echo "Error: python3 (or python) is not installed or not on PATH." >&2
  exit 1
fi

VENV_DIR="$SCRIPT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"

if [ ! -x "$VENV_PYTHON" ]; then
  echo "Creating virtual environment in .venv..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
  "$VENV_PYTHON" -m pip install --upgrade pip >/dev/null
  "$VENV_PYTHON" -m pip install -r "$SCRIPT_DIR/requirements.txt"
else
  if ! "$VENV_PYTHON" -c "import fastapi, uvicorn, requests, PIL, cryptography" >/dev/null 2>&1; then
    "$VENV_PYTHON" -m pip install -r "$SCRIPT_DIR/requirements.txt"
  fi
fi

if [ ! -f "$SCRIPT_DIR/site/movies.json" ]; then
  "$VENV_PYTHON" "$SCRIPT_DIR/publish.py" --build-only
fi

ADMIN_PORT="${ADMIN_PORT:-8001}"
USE_TAILSCALE=0
if command -v tailscale >/dev/null 2>&1; then
  TS_HOST="$(tailscale status --json 2>/dev/null | "$VENV_PYTHON" -c "import sys,json; d=json.load(sys.stdin); s=d.get('Self',{}); print(s.get('DNSName','').rstrip('.') if s.get('Online') else '')" 2>/dev/null || true)"
  if [ -n "$TS_HOST" ] && tailscale serve --bg https / "http://127.0.0.1:${ADMIN_PORT}" >/dev/null 2>&1; then
    USE_TAILSCALE=1
    export TAILSCALE_SCAN_URL="https://${TS_HOST}/scan"
  fi
fi

if [ "$USE_TAILSCALE" -eq 1 ]; then
  BIND_HOST="${ADMIN_HOST:-127.0.0.1}"
  LOCAL_URL="http://127.0.0.1:${ADMIN_PORT}"
  echo "Tailscale Serve HTTPS enabled!"
  echo "  Local Admin:   $LOCAL_URL"
  echo "  Phone Scanner: $TAILSCALE_SCAN_URL"
  UVICORN_EXTRA=()
else
  LAN_IP="$("$VENV_PYTHON" "$SCRIPT_DIR/ensure_ssl_cert.py")"
  BIND_HOST="${ADMIN_HOST:-0.0.0.0}"
  LOCAL_URL="https://127.0.0.1:${ADMIN_PORT}"
  echo "Local LAN HTTPS enabled (self-signed cert in data/certs/)!"
  echo "  Local Admin:   $LOCAL_URL"
  echo "  Phone Scanner: https://${LAN_IP}:${ADMIN_PORT}/scan"
  UVICORN_EXTRA=(--ssl-certfile "$SCRIPT_DIR/data/certs/cert.pem" --ssl-keyfile "$SCRIPT_DIR/data/certs/key.pem")
fi

(
  for _ in $(seq 1 30); do
    sleep 0.3
    if "$VENV_PYTHON" -c "import socket; s=socket.create_connection(('127.0.0.1', int('$ADMIN_PORT')), 1); s.close()" >/dev/null 2>&1; then
      if command -v xdg-open >/dev/null 2>&1 && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }; then
        xdg-open "$LOCAL_URL" >/dev/null 2>&1 || true
      elif command -v open >/dev/null 2>&1; then
        open "$LOCAL_URL" >/dev/null 2>&1 || true
      fi
      break
    fi
  done
) &

exec "$VENV_PYTHON" -m uvicorn app:app --host "$BIND_HOST" --port "$ADMIN_PORT" "${UVICORN_EXTRA[@]}"
