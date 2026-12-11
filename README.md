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

## How it works

A project points at one folder in Drive. Inside it, each joint is a folder
named with the joint's short number, and that joint's photos sit in it. Files
only ever live in Drive; the database holds the state (ADR-0008).

From there the system works on its own — a full pass every hour, a Drive check
every five minutes — and an operator can run a pass for one project with
*Process now*:

1. **Notice.** Drive's change stream reports new photos, replaced or moved
   ones, trashed ones, and renamed or deleted joint folders. A check with
   nothing new costs one or two Drive calls (ADR-0007).
2. **Read.** Each photo not yet read goes to the vision model, which returns
   an extraction: the short number, the photo type (BOX, PIN, RH BOX or
   RH PIN), whether an RFID tag is present, the inspector's signature, and the
   findings. The type is read off the paint, never from the filename. Reads
   per project per pass are capped (ADR-0010).
3. **Correct.** Operators review the findings in the browser and fix whatever
   the vision model misread. Opening a joint claims it, so two people don't
   work the same one. Anything that needs a human eye — a missing photo, two
   photos read as the same type, a folder gone — is raised as a flag.
4. **Build.** Once both photos of a side are read, that side's sheet is built
   and filed in Drive (ADR-0018). A joint yields up to three sheets: box, pin,
   and main tube.
5. **Approve.** This is the gate (ADR-0009). An approval names the sheets by
   content hash, so a sheet rebuilt while someone was looking at it is never
   approved by accident. In an **Assisted** project — the default — an
   operator approves. In an **Autonomous** one the system approves the joints
   carrying no warnings and queues the rest for a person.
6. **Upload.** Approved joints go to Merit. Every attempt is written to the
   database before the request leaves, so a crash can never leave an
   inspection in Merit that the system has no record of (ADR-0012).

Alongside that: findings at condition 4 or 5 are raised as alerts, the daily
report is filed in the project's Drive folder at 18:00 project time, and the
audit trail — append-only, never edited — records what the vision model first
read, every correction and who made it, and exactly which sheet went to Merit.

**Single test mode** reads up to four photos just to see what the system makes
of them: nothing is saved against a project and nothing can reach Merit.

## Who uses it

An **operator** is a person using the system. An **inspector** is whoever
assessed the joint offshore and painted their initials on it. Both are
recorded, because "who assessed it" and "who approved the record" are
different questions.

Roles are held per project, so the same person can review on one rig and only
edit on another. Each role includes the ones above it:

| Role | May |
|---|---|
| Viewer | see everything, change nothing |
| Editor | claim joints, correct findings |
| Reviewer | approve, and upload to Merit |
| Project admin | set the project up, decide who holds which role |

**System admin** is company-wide rather than per project, and creates projects.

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
