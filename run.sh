#!/usr/bin/env bash
# DD Ledger launcher: creates .venv on first run, installs requirements, serves on this machine's LAN IP.
# Overrides:  LEDGER_HOST=127.0.0.1 ./run.sh   |   PORT=9000 ./run.sh   |   PYTHON=python3.11 ./run.sh
set -euo pipefail
cd "$(dirname "$0")"

PORT="${PORT:-8000}"
PY="${PYTHON:-python3}"

HOST="${LEDGER_HOST:-}"
[ -n "$HOST" ] || HOST="$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')"
[ -n "$HOST" ] || HOST="$(hostname -I 2>/dev/null | awk '{print $1}')"
[ -n "$HOST" ] || HOST="127.0.0.1"

"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || { echo "Python 3.10+ is required (found: $("$PY" -V 2>&1))." >&2; exit 1; }

if [ ! -d .venv ]; then
  echo "Creating virtual environment in .venv ..."
  "$PY" -m venv .venv || { echo "venv failed. On Pop!_OS run: sudo apt install python3-venv" >&2; rm -rf .venv; exit 1; }
fi
# shellcheck disable=SC1091
source .venv/bin/activate

if [ ! -f .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
  echo "Installing requirements ..."
  pip install -q --upgrade pip
  pip install -q -r requirements.txt
  touch .venv/.installed
fi

echo "DD Ledger running at http://$HOST:$PORT  (Ctrl+C to stop)"
exec uvicorn backend.main:app --host "$HOST" --port "$PORT"
