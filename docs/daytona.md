# Running Mohaseb Pro on Daytona

Daytona sandboxes are Linux development environments with a built-in preview
proxy, which makes them a quick way to put a **demo** of Mohaseb Pro on the
public internet — for evaluation, a customer walkthrough, or support
reproduction. A sandbox is not production hosting: for a real deployment with
customer data, use the Windows production setup
([production-windows.md](production-windows.md)) or the Docker Compose setup
in the repository root.

## Prerequisites

- A Daytona account (cloud or self-hosted).
- A sandbox whose image provides **Python 3.12+** and **Node.js 20+** (the
  standard Daytona snapshots do). Beware stock Ubuntu 22.04 images: their
  `python3` is 3.10 and their `nodejs` is 12, both too old — the start script
  stops with the exact install commands (a standalone Python 3.12 via `uv`,
  Node 20 from the official nodejs.org tarball), or pick a newer base image.

## Steps

1. **Create a sandbox from this repository** (Daytona dashboard → create a
   sandbox from the Git repository URL; pick the `main` or `beta` branch).
2. **Run the start script** in the sandbox terminal:

   ```bash
   bash scripts/daytona_start.sh
   ```

   The first run takes a few minutes: it creates `.venv`, installs the
   backend requirements, builds the frontend, runs the migrations, and
   creates the first admin user. **Copy the admin password it prints** — it
   is shown exactly once. Later runs reuse everything and start in seconds.
3. **Expose the port publicly.** The app serves on port **8000**. In the
   Daytona dashboard open the sandbox's port preview for 8000 and set its
   visibility to public, or from the CLI:

   ```bash
   daytona sandbox port expose <sandbox-id> 8000 --public
   ```

4. **Open the preview URL** (it looks like
   `https://8000-<sandbox-id>.<region-proxy-domain>`), sign in with the admin
   password from step 2, and change it immediately under your profile.

## What the script configures

No code changes are involved; the script only sets the environment variables
the project already supports:

| Variable | Value | Why |
| --- | --- | --- |
| `DJANGO_DEBUG` | `false` | Production mode; also makes `DJANGO_SECRET_KEY` mandatory. |
| `DJANGO_SECRET_KEY` | generated once into `backend/.secret_key` | Stable across restarts, so sessions and stored secrets survive. The file is gitignored; you can also supply your own key. |
| `DJANGO_ALLOWED_HOSTS` | `*` | A preview hostname embeds the sandbox id and cannot be known in advance. Once your URL exists, restart with `DJANGO_ALLOWED_HOSTS=<your preview host>` to pin it. |
| `DJANGO_HTTPS` / `DJANGO_BEHIND_PROXY` | `true` | The preview proxy terminates TLS. This is the project's documented reverse-proxy mode: Django trusts `X-Forwarded-Proto`/`Host`, so secure cookies and CSRF origin checks see the real `https` origin. |
| `DJANGO_SERVE_FRONTEND` | `true` | The same single-process mode as `run_production.bat`: Daphne serves the built frontend and media on the same port as the API, so port 8000 is the only one to expose. |

## Keeping it up, and updating it

- **Auto-stop:** sandboxes stop when idle by default. For an always-on demo,
  disable the auto-stop interval in the sandbox settings (and note the
  sandbox keeps consuming quota while it runs).
- **Data:** the SQLite database, uploaded media, and the secret-key file live
  in the sandbox filesystem. They survive stop/start but **not sandbox
  deletion**. For a longer-lived demo, mount a Daytona volume and point
  `DJANGO_DB_PATH` and `DJANGO_MEDIA_ROOT` at it.
- **Updates:** the Windows in-app updater does not apply here. Update with
  `git pull` and re-run `scripts/daytona_start.sh` (set
  `FORCE_FRONTEND_BUILD=1` if the frontend changed).

## Security notes

- A **public** preview port means anyone who has the link reaches the login
  page. The application's own authentication still protects the data, but
  treat the sandbox as a demo: use a fresh database (never a copy of a real
  customer's), and change the printed admin password right away.
- For a stricter demo you can keep the port private and share short-lived
  signed preview links instead (Daytona caps them at 7 days).
- The Content-Security-Policy currently ships in Report-Only mode
  (issue #44). Before exposing a sandbox publicly for a longer period you
  can switch it on with `DJANGO_CSP_MODE=enforce`.
