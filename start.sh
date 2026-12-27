#!/bin/sh
# Installs what is missing, builds the website if it changed, and runs everything on one port.
set -e
cd "$(dirname "$0")"
command -v uv >/dev/null || { echo "Install uv first: https://docs.astral.sh/uv/"; exit 1; }
command -v npm >/dev/null || { echo "Install Node.js 22 or newer first: https://nodejs.org"; exit 1; }
[ -f .env ] && { set -a; . ./.env; set +a; }
[ -d frontend/node_modules ] || (cd frontend && npm ci)
if [ ! -f frontend/dist/index.html ] || [ -n "$(find frontend/src frontend/index.html frontend/package.json -newer frontend/dist/index.html)" ]; then
  (cd frontend && npm run build)
fi
cd backend
uv sync --quiet --no-dev --inexact
.venv/bin/python -m app.models || echo "A model could not be downloaded. Starting without it; run ./start.sh again to retry."
echo "Open http://${HOST:-127.0.0.1}:${PORT:-8000}"
exec .venv/bin/python -m app
