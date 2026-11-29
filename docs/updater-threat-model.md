# مدل تهدید آپدیتر داخلی و اعتماد مبدأ افزونه‌ها

**خلاصه:** آپدیت داخل برنامه عمداً طوری طراحی شده که فقط با تأیید
سوپریوزر نصب شود، اما همان تأیید در ویندوز یک اسکریپت PowerShell را با
`ExecutionPolicy Bypass` اجرا می‌کند و کد تازه را مستقیم از ریموت گیت
می‌گیرد؛ پس امنیت آپدیت عملاً به امنیت نشست سوپریوزر، حساب GitHub و
خودِ ماشینی که سرور رویش اجراست گره خورده است. هیچ امضا یا هش مستقلی
روی کد دانلودشده بررسی نمی‌شود، اما از این نسخه `target_sha` کاملِ
ثبت‌شده در فایل تأیید توسط اسکریپت آپدیت enforce می‌شود و فقط همان
commit تأییدشده نصب می‌شود (بسته‌شدن شکاف G2). در مقابل، وب‌سوکت‌ها احراز هویت
درستی دارند (توکن JWT در ساب‌پروتکل، با بازبینی دوره‌ای مجوز) و
عریض‌بودن regex مبدأ `moz-extension://` در CORS انتخابی اجباری است —
فایرفاکس به هر نصب یک UUID تصادفی می‌دهد و نمی‌توان آن را به آی‌دی
ثابت افزونه پین کرد؛ CORS هم احراز هویت نیست و همهٔ اندپوینت‌ها همچنان
توکن می‌خواهند. از این نسخه، تأیید آپدیت در لاگ حسابرسی (AuditLog)
ثبت می‌شود.

# Updater threat model & extension-origin trust analysis

Scope: findings **H1** (web-triggerable self-update) and **M7**
(credentialed CORS trusts any Firefox extension origin) from the
2026-11-29 security audit, plus the previously unaudited WebSocket
authentication in `backend/api/consumers.py`. This document records
how these mechanisms actually work, where the trust boundaries are,
what is already mitigated, and what to do next — it is analysis, not
a redesign. Line references are to `main`/`beta` as of commit
`b125a67` plus the audit-logging change noted in §6 and the
approved-SHA enforcement (§1, §4 G2) from issue #36.

## 1. The updater flow (verified)

```
Browser (superuser)          Django backend                     Host / GitHub
───────────────────          ──────────────                     ─────────────
GET  /api/app-update/   ──►  AppUpdateViewSet.list()
                               get_update_status()  ── git fetch origin <branch>
                                                    ── rev-list HEAD..origin/<branch>
                                                    ── show origin/<branch>:VERSION
                                                    ── show origin/<branch>:CHANGELOG.md
POST /api/app-update/check/ ►  same, force=True (fresh fetch)
POST /api/app-update/apply/ ►  AppUpdateViewSet.apply()
                               approve_update(requested_by=<username>)
                                 1. get_update_status(force=True); refuse
                                    unless available and behind > 0
                                 2. write update-approved.flag (JSON:
                                    target_sha, latest_version,
                                    requested_by, at) at the repo root
                                 3. Windows only: subprocess.Popen([
                                      powershell -NoProfile
                                      -ExecutionPolicy Bypass
                                      -File apply_update.ps1
                                      -RepoRoot <root>], DETACHED)
                             apply_update.ps1: sleep 4s → stop this
                               install's server processes → run
                               update_project.ps1 -Force → relaunch
                               run_production.bat; log to
                               logs/update-apply.log
                             update_project.ps1: refuse a dirty tree →
                               git fetch → merge --ff-only the flag's
                               target commit (plain merge if local is
                               ahead; branch tip only for a manual
                               -Force run without a flag) →
                               backend setup/migrations →
                               npm ci && npm run build → delete the flag
```

Facts behind the diagram:

- The viewset is superuser-only: `backend/api/views/app_update.py`
  sets `permission_classes = [IsSuperuser]`, and
  `backend/api/tests/test_app_update.py::AppUpdateApiTests` verifies
  a non-superuser gets 403 on both read and `check`.
- `approve_update()` is `backend/api/app_update.py:258`; the flag is
  written at lines ~272–283 and the PowerShell spawn at lines
  289–298 (`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`).
- On non-Windows platforms only the flag is written; the next
  launcher start applies it (`update_project.ps1` refuses to pull
  anything when neither `-Force` nor the flag is present). Updates
  are therefore never silent — a deliberate change from the
  historical "update on every start" behaviour described in the
  `app_update.py` module docstring.
- The updater installs **exactly the commit the superuser
  approved**. `approve_update()` writes the full `target_sha` into
  the flag, and `update_project.ps1` reads and enforces it: when a
  flag is present it merges that commit — never the branch tip —
  and fails closed (merging nothing, keeping the flag) if the flag
  is unreadable, the SHA is malformed, or the commit no longer
  exists after fetch. Only a manual `-Force` run with **no** flag
  still updates to the branch tip, on the console operator's own
  authority. This closes gap G2 (§4).

## 2. Trust boundaries

| Boundary | What crosses it | Who/what is trusted |
|---|---|---|
| Browser → API | Superuser session: 30-minute JWT access token (JS-readable cookie, `frontend/src/services/api.ts`) + httpOnly refresh cookie | Anyone holding the access token *is* the superuser until it expires |
| API process → filesystem | `update-approved.flag` in the repo root | Any local process/OS user who can write the repo root can stage an "approved" update |
| API process → OS | Detached `powershell -ExecutionPolicy Bypass` running repo scripts | The scripts in the checkout, running as the server's OS user, with that user's full privileges |
| GitHub origin → checkout | `git fetch` + merge of the approved commit (branch tip only for manual `-Force` without a flag) | The GitHub account/repo, its branch protection, and TLS transport. The approved commit SHA is enforced on the in-app path; no signature or tag is verified in code |
| Update → itself | The update replaces `apply_update.ps1`, `update_project.ps1` and the backend that spawns them | An update is fully self-modifying: a bad update controls the mechanism that would install the next one |

The server process's OS user is the effective security principal:
the app is designed for a single-shop Windows machine, and host
compromise and app compromise are separated by exactly one step —
the `apply` call.

## 3. What a compromised superuser session can do

With a stolen access token (30-minute window; the token lives in a
JS-readable cookie, so any XSS in the web client is one route —
finding M3) or a hijacked superuser browser session, an attacker
can already do everything a superuser can through the API. The
updater adds one qualitatively different capability:

1. **Host code execution, deferred and laundered through git.**
   `POST /api/app-update/apply/` requires a genuinely pending
   update (`behind > 0` against origin), so the token alone does
   not let an attacker run *arbitrary* code — they can only trigger
   installation of whatever origin already serves. But combined
   with any way of influencing origin (compromised maintainer
   GitHub credentials, a malicious or careless merge to the served
   branch), one click — or one stolen token — converts it into
   code executing on the host as the server user, outside the
   browser sandbox, persistent across restarts.
2. **Availability attacks.** Approving an update stops the server
   processes of the install (`apply_update.ps1` kills processes
   whose command line matches the repo path and a server marker).
   Even a benign pending update can be weaponised for downtime at
   the worst moment.
3. **Covering tracks (partially closed).** Before this change, the
   flag's `requested_by` field was the only record of who approved
   an update, and the flag is deleted after a successful apply.
   Approvals are now also written to `AuditLog` (§6).

A compromised *maintainer GitHub account* is the mirror-image
threat: it needs no access to the shop machine at all. It only
needs a legitimate superuser to approve what looks like a normal
update — the UI shows versions and CHANGELOG entries, both of
which are attacker-controlled text in that scenario. This is why
§5 prioritises verifying *what* is installed, not just *who
approved it*.

## 4. Gaps found during this analysis

- **G1 — No integrity verification of fetched code.** The merge
  trusts git transport security and the origin account only. No
  signed tags/commits and no release hash. (The approved-SHA pin
  added for G2 binds *which* commit installs, but does not
  authenticate *who produced it*.)
- **G2 — Approved SHA was not enforced (TOCTOU) — FIXED (issue
  #36).** Previously the flag recorded `target_sha`, but
  `update_project.ps1` merged the branch tip at apply time, so
  anything pushed between approval and apply (seconds on Windows,
  potentially days on the flag-only path) was installed without
  having been reviewed. Now the backend writes the full 40-char
  SHA, and whenever a flag is present the updater parses and
  validates it, verifies the commit exists after fetch, and merges
  exactly that commit; extra branch commits simply become the next
  update offer. An unreadable/invalid flag or a missing commit
  fails closed: nothing is merged and the flag is kept.
- **G3 — `-ExecutionPolicy Bypass` is required by design.** The
  helper scripts are unsigned, so the spawn must bypass the policy.
  This is normal for unsigned-script deployments, but it means
  script signing (§5) is a prerequisite for ever removing it.
- **G4 — The flag is a bearer capability on disk.** Any process
  running as a user with write access to the repo root can create
  `update-approved.flag` and get the next launcher start (or a
  `-Force` run) to install the commit named in it. On the intended
  single-operator machine this is a small set, but it should be a
  conscious decision, not an accident.

## 5. CORS and extension origins (M7) — why the regex stays

`backend/core/settings.py:174` sets `CORS_ALLOW_CREDENTIALS = True`
(required so the web client can send the httpOnly refresh cookie
cross-origin between the dev/LAN frontend and the API), and lines
192–197 add:

```python
CORS_ALLOWED_ORIGIN_REGEXES = [r'^moz-extension://[a-zA-Z0-9-]+$']
```

**Why it cannot simply be pinned to the extension:** the Firefox
manifest declares a stable gecko id,
`mohaseb-pro@invoice.local`
(`firefox-extension/manifest.json`, `browser_specific_settings.gecko.id`),
but that id never appears in an `Origin` header. Firefox assigns
each installed extension an opaque, per-install internal UUID, and
the runtime origin is `moz-extension://<that UUID>` — different on
every machine and profile, and not derivable from the gecko id.
Pinning the regex to the gecko id (or to any one UUID) would break
the extension for every other install. Chrome does not have this
problem: its extension id is deterministic, and the Chrome build
instead scopes itself with `host_permissions` for
`http://localhost:8000/*`.

**Why the broad regex is nevertheless a bounded risk:**

- CORS is a browser read-permission mechanism, **not
  authentication**. Every API endpoint still requires a valid
  bearer token (and, since H3, authentication is the global DRF
  default). A random other Firefox extension that can pass
  preflight still has no token: tokens are issued only after login
  and are kept in the extension's own storage
  (`firefox-extension/popup.js`), which other extensions cannot
  read.
- The realistic residual risk is defence-in-depth erosion: if a
  token ever leaks into a context another extension can reach
  (e.g. a user pasting credentials into a look-alike extension —
  a phishing problem, not a CORS one), credentialed CORS removes
  one obstacle to *using* it from an extension origin.
- The static allow-list for web origins
  (`DJANGO_CORS_ALLOWED_ORIGINS`, localhost dev ports by default)
  is unaffected and must never be widened to a wildcard while
  credentials are allowed — the comment at `settings.py:172-173`
  already states this.

**Deliberate decision:** keep the regex as-is. Narrowing it breaks
the Firefox extension; removing credentialed CORS breaks web
login. Revisit only if Firefox ever exposes a stable extension
origin, or if the extension moves to a native-messaging /
proxied design where CORS is no longer needed.

## 6. WebSocket authentication (audit gap — verified, no gap found)

Both consumers authenticate **themselves**, in the consumer, with
the JWT access token carried in the WebSocket **subprotocol** —
not in the URL query string, not via session/cookie, and not via
Channels auth middleware (`backend/core/asgi.py` wraps the router
only in `AllowedHostsOriginValidator`, a Host check). The frontend
builds these in `frontend/src/services/api.ts`
(`chatSocketProtocols()` / `alertsSocketProtocols()` return
`["mohaseb-chat", access]` / `["mohaseb-alerts", access]`).
Subprotocols are the standard workaround for browsers being unable
to set `Authorization` headers on WebSocket handshakes, and they
avoid putting the token in a URL, where it would be logged.

- `ChatConsumer` (`backend/api/consumers.py:18-40`): closes with
  code **4401** when the subprotocol token is missing or
  `AccessToken(token)` raises (`TokenError`/`KeyError`/…), then
  requires `ensure_authorized()`: token not expired **and** a
  fresh DB check that the user is active and still has the `chat`
  module (`user_can_chat`, line 107). Authorisation is re-checked
  on every event handler, on heartbeats, and by a background task
  every `permission_check_interval = 30`s (line 16), so revocation
  and expiry close live sockets.
- `AlertsConsumer` (`consumers.py:138-165`): same token handling
  (with the user_id claim normalised to `int`), an explicit expiry
  check, and a fresh DB check that the user exists and is active
  (`user_is_manager(...) is None` → close 4403). Per event it
  re-checks expiry and role, and filters delivery through
  `alert_should_deliver` (managers see edit requests; a requester
  sees only their own review outcome).

Coverage: `backend/api/tests/test_alerts_ws.py` (end-to-end
delivery filtering) and
`backend/api/tests/test_permission_regressions.py::ChatPermissionRegressionTests`
(disabled module cannot connect, revoked module stops broadcasts,
deactivated user is cut off, expired token closes the socket).
**Verdict: no unauthenticated path to chat or alert data was
found; no fix was made.**

## 7. Mitigations already present

- Superuser-only update endpoints, with API tests (403 for staff/
  operators).
- No silent updates: an approval flag (or explicit `-Force` after
  the same approval) is required before anything is pulled.
- The approval flag pins the full target SHA and the updater
  enforces it (G2 fix): with a flag present, only the approved
  commit can be installed, and a corrupt flag or rewritten history
  stops the update instead of substituting another commit.
- The superuser sees the target version, both SHAs and the parsed
  CHANGELOG *before* approving (`get_update_status`).
- `update_project.ps1` refuses to run on a dirty working tree, and
  fast-forwards when the local branch is not ahead.
- Git is invoked with a repo-scoped `safe.directory` and
  `GIT_TERMINAL_PROMPT=0`; failures degrade to a readable status
  instead of a 500.
- `apply_update.ps1` stops only this install's server processes
  (repo-path + server-marker match) and logs to
  `logs/update-apply.log`.
- Short access-token lifetime (30 min), rotating refresh tokens
  with blacklist-after-rotation, httpOnly refresh cookie
  (`backend/core/settings.py` `SIMPLE_JWT`).
- **New:** update approvals are audit-logged. `AppUpdateViewSet.apply`
  now calls `record_audit(..., action='approval',
  after={'event': 'app_update_approved', 'latest_version': …,
  'target_sha': …, 'spawned': …})` — the same pattern used for
  invoice edit approvals — so a successful approval survives the
  flag's deletion. Failed approvals log nothing. Covered by
  `AppUpdateApiTests.test_apply_records_an_audit_event` and
  `test_failed_apply_records_no_audit_event`.

## 8. Recommended future mitigations

| # | Mitigation | Addresses | Effort |
|---|---|---|---|
| R1 | ~~Enforce the approved SHA~~ — **Implemented** (issue #36): the flag now carries the full SHA, `update_project.ps1` merges exactly that commit whenever a flag is present (a moved tip becomes the next offer, not an abort), and an invalid flag or missing commit fails closed | G2 | Done |
| R2 | Step-up re-authentication for `apply`: require the superuser's password (or a fresh token) in the request, not just a live session | §3 token theft | **S–M** — one endpoint check + frontend prompt |
| R3 | Verify a signed release artefact: sign version tags (or a release manifest with file hashes) with a maintainer key and verify before merging/applying | G1, §3 GitHub compromise | **M–L** — key management is the hard part |
| R4 | Sign the PowerShell helpers and drop `-ExecutionPolicy Bypass` for `AllSigned`/`RemoteSigned` once R3's key exists | G3 | **M** — depends on R3 |
| R5 | Run the server under a dedicated low-privilege Windows account whose write access is limited to the repo, media and logs | §2 principal, G4 | **M** — operational change, needs install testing |
| R6 | Surface the audit event in the UI ("last update approved by X, target SHA") and alert on flag creation outside the API path where feasible | §3, G4 | **S–M** |
| R7 | Keep the moz-extension regex, but add a regression test asserting `CORS_ALLOWED_ORIGIN_REGEXES` never grows a wildcard and `CORS_ALLOW_CREDENTIALS` is never paired with `CORS_ALLOW_ALL_ORIGINS` | M7 regressions | **S** |

## 9. What was deliberately not changed

- **The PowerShell spawn / `-ExecutionPolicy Bypass`** — removing
  it breaks the updater on every existing Windows install; the
  fix path is R3 → R4, not a flag flip.
- **The `moz-extension://` regex** — pinning it to the gecko id
  would silently break the Firefox extension on every install
  (§5); the residual risk is bounded by bearer-token auth.
- **WebSocket auth** — verified sound (§6); no change made.
- **The flag mechanism itself** — it is the control that ended
  silent updates. R1 has since hardened it (SHA enforcement);
  replacing it is out of scope.
