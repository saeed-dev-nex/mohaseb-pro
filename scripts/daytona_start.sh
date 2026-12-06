#!/usr/bin/env bash
# Mohaseb Pro on Daytona — one-command setup and run inside a Daytona sandbox.
#
#   bash scripts/daytona_start.sh
#
# First run: creates .venv, installs the backend requirements, builds the
# frontend (only when frontend/dist is missing), prepares the database and
# the first admin user, then serves everything (API + WebSocket + the built
# frontend) on a single port through Daphne — the same single-process layout
# as the Windows production launcher.
#
# Afterwards, expose the port in Daytona as a *public* preview port and open
# its preview URL. See docs/daytona.md for the full walkthrough.
#
# Environment overrides:
#   MOHASEB_PORT          Port to serve on (default 8000).
#   DJANGO_SECRET_KEY     Stable secret key. When unset, one is generated once
#                         and kept in backend/.secret_key (gitignored) — the
#                         same file the Windows production launcher maintains —
#                         so restarts do not invalidate sessions or stored
#                         secrets.
#   DJANGO_ALLOWED_HOSTS  Defaults to "*" *inside the sandbox only*: a Daytona
#                         preview hostname embeds the sandbox id, so it cannot
#                         be known before the sandbox exists. Pin it to the
#                         exact preview host afterwards to harden the demo.
#   FORCE_FRONTEND_BUILD  Set to 1 to rebuild the frontend even when a build
#                         already exists.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$REPO_ROOT/backend"
PORT="${MOHASEB_PORT:-8000}"

# --- Python environment ------------------------------------------------------
VENV="$REPO_ROOT/.venv"
if [ ! -x "$VENV/bin/python" ]; then
  python3 -m venv "$VENV"
fi
# shellcheck disable=SC1091
source "$VENV/bin/activate"
pip install -q -r "$BACKEND/requirements.txt"

# --- Frontend build ------------------------------------------------------------
if [ "${FORCE_FRONTEND_BUILD:-}" = "1" ] || [ ! -f "$REPO_ROOT/frontend/dist/index.html" ]; then
  (cd "$REPO_ROOT/frontend" && npm ci && npm run build)
fi

# --- Environment ---------------------------------------------------------------
export DJANGO_DEBUG=false
export DJANGO_ALLOWED_HOSTS="${DJANGO_ALLOWED_HOSTS:-*}"
# Daytona's preview proxy terminates TLS and forwards X-Forwarded-Proto/Host;
# these two flags are the project's documented reverse-proxy mode (the same
# pair docs/production-windows.md prescribes behind a TLS proxy), so secure
# cookies and CSRF origin checks see the real https origin.
export DJANGO_HTTPS="${DJANGO_HTTPS:-true}"
export DJANGO_BEHIND_PROXY="${DJANGO_BEHIND_PROXY:-true}"
# Serve the built frontend (and media) from this same process/port, like
# run_production.bat does on Windows — one port is all Daytona must expose.
export DJANGO_SERVE_FRONTEND="${DJANGO_SERVE_FRONTEND:-true}"

if [ -z "${DJANGO_SECRET_KEY:-}" ]; then
  SECRET_FILE="$BACKEND/.secret_key"
  if [ ! -s "$SECRET_FILE" ]; then
    python -c "import secrets; print(secrets.token_urlsafe(50))" > "$SECRET_FILE"
    chmod 600 "$SECRET_FILE" || true
  fi
  DJANGO_SECRET_KEY="$(cat "$SECRET_FILE")"
  export DJANGO_SECRET_KEY
fi

# --- Database + first admin ------------------------------------------------------
cd "$BACKEND"
python manage.py migrate --noinput
# Creates the first superuser only when none exists; the initial password is
# printed exactly once — copy it from this terminal output before closing it.
python manage.py ensure_admin || true

echo
echo "Mohaseb Pro is starting on port $PORT."
echo "In Daytona, expose port $PORT as a public preview port and open its URL."
exec python -m daphne -b 0.0.0.0 -p "$PORT" core.asgi:application
