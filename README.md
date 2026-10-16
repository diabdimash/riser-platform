# Riser inspection platform

Hosted service that reads photographs of riser joints, interprets the
inspector shorthand painted on them, produces the inspection spreadsheets, and
uploads them to Merit.

New development. The previous single-user application runs elsewhere and is not
migrated from; see `riser_extractor_v09` for that codebase.

## Layout

```
lib/            the domain core, carried over unchanged
  notation.py     inspector-shorthand grammar
  fill.py         findings to spreadsheet cells, routing rules
  riser_model.py  front door to a riser model (spec + configs + routing)
  joint.py        process_joint — a joint's extractions to written sheets
  vision.py       the seam to the vision model
  merit/          Merit API client
app/            the hosted service
  api.py          HTTP layer — signed-in operators only
  service.py      what the system does; both entry points call this
  upload.py       approval and upload to Merit — the gate
  worker.py       the unattended pass (python -m app.worker)
  reconcile.py    Drive -> database, by change token
  repository.py   persistence seam + in-memory fake
  postgres.py     the real repository (Supabase Postgres)
  drive.py        Drive seam + fake;  google_drive.py the real one
  auth.py         operator identity (Supabase Auth)
  merit.py        Merit seam + fake, signed in as the system
  deps.py         the seams every request depends on (API and pages)
  web/            the pages (server-rendered); the API is under /api
    pages.py        sign-in, sessions, guards, projects, dashboard
    review.py       the joint review page: photos, corrections, sheets
  admin.py        python -m app.admin — migrate, projects, roles, checks
db/migrations/  database schema
docs/adr/       architectural decisions
tests/          no UI, no network, no database, no API key required
scripts/        run_local.py — the service on this machine, for testing
render.yaml     deployment: web service + hourly worker
CONTEXT.md      domain glossary — read this first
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

1. `CONTEXT.md` — the vocabulary. Terms are used precisely and the glossary
   wins over any code that disagrees with it.
2. `docs/adr/` — why the system is shaped the way it is. `0005`–`0015` cover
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
runs lint, format and tests on every push to `main`.
