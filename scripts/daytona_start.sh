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
# The pinned backend requirements need Python 3.12+ (e.g. Pillow 13 has no
# builds for older Pythons, and pip then fails with a misleading
# "No matching distribution found"). Prefer the newest python3.x >= 3.12 on
# PATH, and recreate a .venv that an older Python built.
VENV="$REPO_ROOT/.venv"
venv_python_ok() {
  [ -x "$VENV/bin/python" ] &&
    "$VENV/bin/python" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null
}
if [ -x "$VENV/bin/python" ] && ! venv_python_ok; then
  rm -rf "$VENV"
fi
if [ ! -x "$VENV/bin/python" ]; then
  PYTHON_BIN=""
  for candidate in python3.13 python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1 &&
      "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
  if [ -z "$PYTHON_BIN" ]; then
    echo "ERROR: Python 3.12+ not found on this system." >&2
    echo "On a bare Ubuntu 22.04 image (whose stock python3 is 3.10) the quickest fix is uv:" >&2
    echo "  apt-get install -y curl && curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
    echo "  export PATH=\"\$HOME/.local/bin:\$PATH\" && uv python install 3.12" >&2
    echo "  uv venv --seed --python 3.12 .venv   # then re-run this script" >&2
    echo "Or use the deadsnakes PPA: add-apt-repository -y ppa:deadsnakes/ppa && apt-get update && apt-get install -y python3.12 python3.12-venv" >&2
    exit 1
  fi
  "$PYTHON_BIN" -m venv "$VENV"
fi
# shellcheck disable=SC1091
source "$VENV/bin/activate"
pip install -q -r "$BACKEND/requirements.txt"

# Minimal images may ship no time-zone database (/usr/share/zoneinfo); the
# app loads ZoneInfo(settings.TIME_ZONE) at boot and crashes without one.
# The tzdata wheel is zoneinfo's official fallback — install it only when
# the system database is actually missing.
if ! python -c "from zoneinfo import ZoneInfo; ZoneInfo('Asia/Tehran')" 2>/dev/null; then
  echo "No system time-zone database found; installing the tzdata fallback..."
  pip install -q tzdata
fi

# --- Frontend build ------------------------------------------------------------
if [ "${FORCE_FRONTEND_BUILD:-}" = "1" ] || [ ! -f "$REPO_ROOT/frontend/dist/index.html" ]; then
  NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)"
  if [ "$NODE_MAJOR" -lt 20 ]; then
    echo "ERROR: Node.js 20+ is required to build the frontend (found: $(node --version 2>/dev/null || echo none))." >&2
    echo "The official tarball works on any image — extract it over /usr/local:" >&2
    echo "  curl -fsSLO https://nodejs.org/dist/latest-v20.x/node-v20.20.2-linux-x64.tar.xz" >&2
    echo "  tar -xJf node-v20.20.2-linux-x64.tar.xz -C /usr/local --strip-components=1" >&2
    exit 1
  fi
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
