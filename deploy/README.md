# Path to production

What is built and tested in this repository, what still needs UU, and how to deploy.

## Status

| Area | Status | How it was checked |
|---|---|---|
| Unsafe settings blocked in production | Done | `APP_ENV=production` refuses to start without HTTPS cookies, an https `BASE_URL`, a fixed `SECRET_KEY`, OIDC, a real contact address, and with the test login on. Tested. |
| Sign-in through an identity provider | Done in the app; **needs UU** | OIDC authorization code flow with PKCE, state and nonce, tested end to end against a mock provider. UU must register the client (see below). |
| Rate limiting | Done | Per IP in the app (`RATE_LIMIT_API`, `RATE_LIMIT_LOGIN`), plus a second layer in `nginx.conf`. App limits tested. |
| HTTPS headers | Done | HSTS sent when `HTTPS_ONLY_COOKIES=1`; CSP, nosniff, referrer and permissions policies always. Tested. |
| Database migrations | Done | Versioned with `PRAGMA user_version`; old databases upgrade without data loss; a database newer than the app is refused. Tested. |
| Backups | Done | `scripts/backup.py --verify` (online copy, integrity check, retention); daily systemd timer. Tested. |
| Osiris updates | Done in the app; **needs UU** | `OSIRIS_RELOAD_SECONDS` watches the file; a broken or truncated file (fewer than `OSIRIS_MIN_RATIO` of current courses) is rejected and the old data kept. Tested. UU must deliver the export (see below). |
| Audit log | Done | Sign-ins, failures, refused access, publications and reloads in the database; `/admin/audit` for admins. Tested. |
| Monitoring | Done | `/healthz` returns JSON, 503 when data cannot be served. Tested. |
| Privacy | Done | Staff account IDs hidden from public pages and search by default (`SHOW_STAFF_IDS`). Tested. |
| Accessibility | Automated check passed | axe-core, WCAG 2.0/2.1/2.2 A and AA plus best practice, 27 page states at desktop and phone width: 0 violations. **Manual screen-reader test not done.** |
| Dependency vulnerabilities | Clean | `pip-audit` on the locked production dependencies: no known vulnerabilities (1 Dec 2026). Re-run on every release. |
| Static security scan | Clean | `bandit`: 0 issues. |
| Load | Measured | One process, 20 concurrent clients, local machine: 330 req/s course list, 550 search, 720 course page, 830 OOAPI `/courses`; p95 under 90 ms; no server errors. |
| Independent security review | **Needs UU** | Not done. |
| SURF eduhub-validator | **Not run** | Needs Java. The in-app check uses the same official spec files. |
| Container image | **Not built** | `Containerfile` provided; no container runtime was available. |
| nginx config | **Not tested** | No nginx available; review before use. |

## What UU needs to do

1. **Register an OIDC client** with the UU identity provider (SURFconext or the UU IdP).
   Redirect URI: `https://<host>/admin/auth/callback`. Scopes: `openid profile email`.
   Agree which claim identifies staff (`OIDC_USERNAME_CLAIM`, default `preferred_username`)
   and add each coordinator with `scripts/manage_users.py add <name> --oidc-only ...`.
   Later: read roles from an IdP group claim instead of `users.json`.
2. **Deliver the Osiris export** as a scheduled file drop (e.g. nightly SFTP or a shared
   mount) to the path in `OSIRIS_CSV`, written atomically (write to a temporary name, then
   rename). Set `OSIRIS_RELOAD_SECONDS=300`. If Osiris can offer an API instead, replace
   `load_osiris_csv` with an API client; the rest of the app does not change.
3. **Decide the publishing policy**: whether a programme director must approve before
   information goes live (currently coordinators publish directly; history and the audit
   log record who did what).
4. **Privacy check (DPIA-light)**: the app stores staff usernames, IP addresses in the audit
   log, and the Osiris staff IDs. Agree a retention period for the audit log.
5. **Security review / penetration test** before real staff accounts are added.
6. **Hosting**: a VM or container platform UU controls, a DNS name and a TLS certificate.

## Deploy on a VM (systemd + nginx)

```bash
sudo useradd --system --home /var/lib/cursusinfo cursusinfo
sudo mkdir -p /opt/cursusinfo /var/lib/cursusinfo /etc/cursusinfo
sudo cp -r . /opt/cursusinfo && cd /opt/cursusinfo && sudo uv sync --frozen --no-dev
sudo cp .env.example /etc/cursusinfo/cursusinfo.env   # then fill it in, APP_ENV=production
sudo chown -R cursusinfo: /var/lib/cursusinfo && sudo chmod 600 /etc/cursusinfo/cursusinfo.env
sudo cp deploy/cursusinfo*.service deploy/cursusinfo-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cursusinfo cursusinfo-backup.timer
```

Then install `deploy/nginx.conf`, point monitoring at `https://<host>/healthz`, and copy
`/var/lib/cursusinfo/backups` off the server regularly.

**Restore a backup:** stop the service, copy `backups/<date>/cursusinfo.sqlite3` over
`DATABASE` (and `users.json` over `USERS_FILE`), start the service.

**Upgrade:** take a backup, replace the code, `uv sync --frozen --no-dev`, restart. Schema
migrations run automatically at start-up.

## Scaling

Run one process (`--workers 1`). The course catalogue, rate limits and login throttle are
held in memory, and SQLite has a single writer. Measured capacity is well above what a
course catalogue needs. To scale out later: move to PostgreSQL, keep rate limits in nginx
only, and store sessions server-side.
