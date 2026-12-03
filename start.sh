#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo ">>> Creating Python virtualenv..."
  python3 -m venv .venv
  NO_PROXY='*' no_proxy='*' .venv/bin/pip install -q -r requirements.txt
fi

if [ ! -d "frontend/dist" ]; then
  echo ">>> Building React dashboard..."
  (cd frontend && npm install --silent && npm run build)
fi

echo ">>> Starting Design Ops Copilot at http://127.0.0.1:8787"
exec .venv/bin/uvicorn backend.api:app --host 127.0.0.1 --port 8787
