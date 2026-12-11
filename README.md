# Riser inspection platform

Hosted service that reads photographs of riser joints, interprets the
inspector shorthand painted on them, produces the inspection spreadsheets, and
uploads them to Merit.

New development. The previous single-user desktop application keeps running on
its own and is not migrated from; its code is in
[riser-inspection-desktop](https://github.com/diabdimash/riser-inspection-desktop).

## Status (December 2026)

Built, and runs locally against the test database. **Not deployed yet, and
nothing has been uploaded to Merit for real.**

Left to finish, in order:

1. Deploy to Render.
2. Switch Drive to the service account.
3. Make the first real Merit upload, carefully.
4. Settle the extraction warnings before any project runs Autonomous.
5. Set up audit-trail backup and retention.

Step-by-step instructions for each, and the full plan, are in
**[STATUS.md](STATUS.md)**.

## Layout

```
lib/            the domain core, carried over unchanged
  notation.py     inspector-shorthand grammar
  fill.py         findings to spreadsheet cells, routing rules
  riser_model.py  front door to a riser model (spec + configs + routing)
  joint.py        process_joint — a joint's extractions to written sheets
  vision.py       the seam to the vision model
  merit/          Merit API client
app/            the hosted service, one module or package per area (ADR-0016)
  inspection/     the core: a joint and its record
    joint.py        photo types, status, the rules that protect the record
    extraction.py   reading photos with the vision model
    corrections.py  operators' corrections, type changes, restores
    findings.py     what findings mean, for showing beside them
    sheets.py       building a joint's sheets and filing them in Drive
    review.py       the queue, a joint's page data, history, claims
  merit.py        approval and upload to Merit: the gate
  projects.py     creating projects, settings, members, the config file in Drive
  reports/        alerts, the daily Excel report, filing it at 18:00 project time
  scratch.py      single test mode: read and correct photos, keep nothing
  drive_sync.py   Drive -> database: the change stream, one joint on demand
  access.py       who is asking (operators) and what they may do (roles)
  worker/         the unattended pass (python -m app.worker), and Process now
  api.py          the JSON API under /api: a thin front door
  web/            the pages: a thin front door onto the same functions
  main.py         the web service: API + pages (uvicorn app.main:app)
  repository.py   the persistence port and its records
  drive.py        the Drive port
  deps.py         which adapter backs each port, per request
  adapters/       Postgres, Google Drive, Supabase Auth, Merit
  admin.py        python -m app.admin: migrate, projects, roles, checks
db/migrations/  database schema
docs/adr/       architectural decisions
docs/plan/      the plans the platform was built from
tests/          no UI, no network, no database, no API key required
  fakes/          a stand-in for every port
scripts/        run_local.py — the service on this machine, for testing
render.yaml     deployment: web service + hourly worker
CONTEXT.md      domain glossary — read this first
STATUS.md       what is done, what is left
```

## What carried over, and what did not

The domain core is the product and is reused as-is: the notation grammar, the
routing rules, the per-model vocabulary and cell layouts, and the Merit client.
It is portable because it was made UI-free and injectable first — `process_joint`
returns data rather than messages, and the vision model sits behind a seam.

Left behind deliberately: the NiceGUI interface (built for a local single-user
app) and the filesystem-inference status layer, which derived state by walking
Drive folders. The database replaces the latter — that walk is the reason
loading a project used to stall for minutes (ADR-0007).

## Start here

0. `STATUS.md` — what is done and what is left.
1. `CONTEXT.md` — the vocabulary. Terms are used precisely and the glossary
   wins over any code that disagrees with it.
2. `docs/adr/` — why the system is shaped the way it is. `0005`–`0018` cover
   this platform; `0001`–`0004` cover the domain and predate it.
3. `db/migrations/0001_core.sql` — the schema, which encodes most of the
   domain decisions in one readable place.

## Development

The project has its own environment, so its packages never touch any other
Python program on the machine:

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows; on Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

Everyday commands:

```bash
pytest                               # the whole suite: no database, network or API key
ruff check . && ruff format .        # lint, then format (CI checks both)
mypy                                 # type-check app/ (CI checks it too)
python scripts/run_local.py          # the app on http://localhost:8000, settings from .env
python -m app.admin --help           # migrations, projects, members, checks
```

Live checks against the real Supabase database (read `.env`, change nothing):

```bash
RISER_LIVE_DB=1 pytest tests/test_postgres_live.py
```

Dependencies are pinned. To add or upgrade one, edit `requirements.in` (or
`requirements-dev.in` for tools), then:

```bash
pip-compile requirements.in
pip-compile requirements-dev.in
```

and run the suite before committing the new pins. CI (`.github/workflows/ci.yml`)
runs lint, format, type checks and tests on every push to `main`.
