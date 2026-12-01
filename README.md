# Cursusinfo: course information outside Osiris

Prototype for the UU Osiris Hackathon. Course coordinators add course information in a
back office; an Integration combines it with the Osiris course export; students browse,
filter and compare courses; other applications read the same data through an
**OOAPI v5** endpoint that is validated against the official specification.

```
Osiris CSV ──► Integration ◄── Back-office input UI (sign-in: OIDC or test login)
                  │
                  ├──► Student UI   (no sign-in)
                  └──► OOAPI v5     /ooapi/v5  (read-only, open standard)
```

## Run it

Requires [uv](https://docs.astral.sh/uv/). From this folder:

```bash
uv sync
uv run python scripts/setup_demo.py --examples   # demo users (passwords printed once) + 3 example courses
uv run uvicorn cursusinfo.main:app --port 8000
```

Open <http://localhost:8000>. Staff sign in at <http://localhost:8000/admin>.

The Osiris file is read from `../Osiris Course data CSV.csv` by default (set `OSIRIS_CSV`
to change it). App data lives in `data/` (SQLite database and `users.json`); it is not
committed. Settings are environment variables, see `.env.example` (start with
`uv run --env-file .env uvicorn cursusinfo.main:app` to load them from a file).

### Sign in with OpenID Connect (bonus: SAML 2.0 / OIDC)

To show OIDC without the UU identity provider, run a local test provider:

```bash
uv run oidc-provider-mock --port 9400 \
  --user-claims '{"sub":"u-1001","preferred_username":"sociologie","name":"Sociologie Coordinator"}'

OIDC_ISSUER=http://localhost:9400 OIDC_CLIENT_ID=cursusinfo OIDC_CLIENT_SECRET=dev-secret \
BASE_URL=http://localhost:8000 uv run uvicorn cursusinfo.main:app --port 8000
```

"Sign in with your institution account" now appears on the login page. Click it, then
"u-1001": you are signed in as the Sociologie coordinator. Any other subject is
authenticated but refused, because rights come from `data/users.json`, not from the IdP.
To connect the UU IdP instead, register a client there and set the same four variables;
set `ENABLE_LOCAL_LOGIN=0` to switch off the test login.

### Manage users

```bash
uv run python scripts/manage_users.py add jdoe --role coordinator --departments SOCB,PSYB
uv run python scripts/manage_users.py add j.doe@uu.nl --role coordinator --faculties SW --oidc-only
uv run python scripts/manage_users.py list
```

### Tests

```bash
uv run pytest
```

101 tests, including one or more for every acceptance criterion in the briefing (see
[ACCEPTANCE.md](ACCEPTANCE.md); regenerate with `uv run pytest --acceptance-report=ACCEPTANCE.md`)
and real-browser checks at six screen widths (skipped without Chrome). Also covered: CSV parsing edge cases, the draft/publish flow, access rights, CSRF, login
throttling, OIDC sign-in end to end (against a real mock provider over HTTP), OOAPI
responses validated against the spec, and the production safeguards (start-up checks,
rate limits, safe Osiris reloads, health check, audit log, migrations, backups, privacy).

## How it meets the brief

| Story | Where | What to show in the demo |
|---|---|---|
| **US1** Enter information | `/admin` → a course | Pick by code or name; fill the fields from the data mapping; the **completeness meter** and "Still missing" list update as you type; **Preview** shows the student page before publishing. |
| **US2** Review and save | edit page | **Save draft** keeps half-finished work; **Publish** checks every required field and lists problems with links to each field. Published and draft versions are separate, so editing never breaks the live page. **History** shows every save with what changed. |
| **US3** Auth and rights | login, userbar | Coordinators only edit their own departments (try another department: 403 with explanation). Students never sign in. Passwords scrypt-hashed, no secrets in code, CSRF tokens, login throttling, session regenerated on sign-in. **OIDC** sign-in (bonus A5). |
| **US4** Process Osiris data | `/admin/integration` | 11,102 lines read: 6,302 blank lines skipped, 4,797 rows grouped into 1,996 offerings and 1,880 courses. Data problems are corrected and listed (placeholder names such as an English name of `0`, junk like `Hahahaha ??`, a dash lost in export, stray characters, extra spaces); two dummy test courses are left out; every odd row is listed with its line number (92 non-standard start blocks such as `JAAR`, `1-GS`, `BMS_24_B`). Admins can reload the file. `scripts/clean_osiris_csv.py` writes a cleaned copy of the CSV with the same rules. |
| **US5** Link and combine | student course page | Linked on the Osiris course code; input is only accepted for codes that exist in Osiris. Every value carries an **OSIRIS** or **COORDINATOR** label. Input that no longer matches Osiris is reported as unlinked. |
| **US6** OOAPI | `/ooapi/v5/`, `/admin/ooapi-check` | Courses, offerings, organisations (UU → faculties → departments) and academic sessions. The check page validates **every** response against the official v5.0 spec files (all of them pass). |
| **US7** Browse | `/` | Search and filters update instantly; filter state is in the URL, so a search can be shared. Works without JavaScript too. |
| **US8** Course details | `/course/{code}` | Osiris and coordinator data together, source labels, enrolment status (open / opens on / closed) computed from the Osiris enrolment dates. |
| **US9** Compare (bonus) | `/compare` | "+ Compare" on any course; up to 4 side by side; rows that differ are highlighted, "Show only differences"; the comparison has its own shareable link. |

**A1 Digital autonomy.** Open-source stack only: Python, FastAPI, Jinja, SQLite. No cloud
services, CDNs, external fonts, analytics or trackers (the Content-Security-Policy only
allows the app's own origin). Runs on any server UU controls; the data is one SQLite file.
Standard sign-in (OIDC) and a standard API (OOAPI) mean neither the identity provider nor
the consumers are tied to this application.

**A3 Usability.** UU yellow and black, responsive down to phone width, keyboard focus
styles, labels and error messages linked to fields, an error summary that receives
focus, and clear empty states ("No courses match", "not provided yet").

## Design decisions

- **OOAPI shows published courses only.** OOAPI requires a description, level and teaching
  language for a course, and those only exist once a coordinator publishes them. The
  Student UI shows all 1,880 courses; the API shows the ones that meet the standard.
- **Stable OOAPI ids.** OOAPI requires UUIDs; ids are UUIDv5 values derived from the
  Osiris codes, so they stay the same after restarts and re-imports.
- **No `/persons` endpoint.** The Osiris file has staff account IDs only. A Person object
  needs names and e-mail addresses, which we don't have and shouldn't invent.
- **Course name.** The data mapping assigns the name to the input application, but the
  CSV already contains it. We show the Osiris name by default and let coordinators
  override it; the label shows which one is used.
- **Spec quirk.** In the v5.0 spec, `GET /offerings/{id}` returns `oneOf` course, component
  or program offering. A course offering also satisfies the program-offering schema, so a
  strict `oneOf` can never pass. We validate it against `CourseOffering`.
- **Start blocks.** Values 1–4, `JAAR`, `SEM1` and `SEM2` are mapped; other codes are kept
  as-is and listed in the Integration report rather than guessed.

## Production

See **[deploy/README.md](deploy/README.md)** for the full status table, what UU still needs
to provide (IdP registration, the Osiris export feed, a security review), and deployment
files (systemd service and backup timer, nginx with TLS and rate limits, a Containerfile).

In short:
- `APP_ENV=production` refuses to start with unsafe settings (no HTTPS, no OIDC, test
  login on, generated secret, placeholder contact address).
- The OOAPI endpoint is read-only public course information: GET only, no sign-in, rate
  limited per IP (`RATE_LIMIT_API`). Login is rate limited per IP and per username.
- A broken or truncated Osiris export is rejected and the previous data kept.
- `/healthz` for monitoring; `/admin/audit` lists sign-ins, refusals, publications and reloads.
- `scripts/backup.py --verify` makes consistent backups with retention; schema migrations
  run automatically on start-up.
- Staff account IDs are hidden from public pages unless `SHOW_STAFF_IDS=1`.
- SAML 2.0 is not implemented; OIDC is.

## Independent OOAPI check

SURF's [eduhub-validator](https://github.com/SURFnet/eduhub-validator) can spider the
endpoint (`/ooapi/v5`) and produce an HTML report. It was not run during development (it
needs a Java runtime); the in-app check uses the same official spec files.

## Project layout

```
cursusinfo/
  osiris.py       read and check the Osiris CSV
  store.py        SQLite: drafts, published versions, history, audit log, migrations, backups
  integration.py  fields, validation, completeness, combining sources
  ooapi.py        OOAPI v5 objects and routes
  ops.py          rate limiting, safe Osiris reloads, file watcher
  spec.py         validation against the bundled OOAPI v5.0 spec
  auth.py         users, passwords, rights, CSRF, throttling
  main.py         web routes (student UI, back office, reports)
  templates/      HTML (Jinja)
  static/         CSS and two small scripts (the site works without them)
  spec/ooapi-v5/  unmodified OOAPI v5.0 specification (SURF licence included)
scripts/          user management, demo setup, backups
deploy/           systemd, nginx, Containerfile, path-to-production guide
tests/            pytest suite
```
