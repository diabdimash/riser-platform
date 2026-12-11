# Where things stand

Last updated December 2026.

The hosted platform is built. It runs on a laptop against the Supabase test
database, reading real project folders in Drive and real photos through the
vision model. Two things have not happened yet:

- it has never been deployed;
- it has never uploaded to Merit for real.

This page covers four things:

1. what was planned and why;
2. what was built against that plan;
3. what is left, with step-by-step instructions for each piece;
4. what was deliberately left out.

The original plans are in [docs/plan/](docs/plan/). The reasoning behind
each big decision is in [docs/adr/](docs/adr/). The words used throughout
(joint, extraction, finding, gate, and so on) are defined in
[CONTEXT.md](CONTEXT.md).

Contents:

1. [What was planned](#1-what-was-planned)
2. [What was built](#2-what-was-built)
3. [What is left, and how to finish it](#3-what-is-left-and-how-to-finish-it)
4. [Deliberately not built](#4-deliberately-not-built)
5. [Handover notes](#5-handover-notes)

---

## 1. What was planned

### Why a new system

The desktop app ([riser-inspection-desktop](https://github.com/diabdimash/riser-inspection-desktop))
has three main problems:

- **One person, one machine.** Each person installs it, with their own API
  key. Two people can't work on the same project without stepping on each
  other.
- **It works out its state from the files.** It works out what state each
  joint is in by walking the Drive folders through Google Drive for desktop.
  On a big project that walk takes minutes, and it can hang.
- **Nothing keeps a history.** The trace file is overwritten every time the
  sheets are built. Afterwards nobody can say what the vision model read,
  who changed it, or exactly what went to Merit.

The goal was a hosted service that:

- many people can use at once from a browser;
- does the routine work on its own;
- keeps a permanent record of how every inspection came to be;
- is simple enough for someone else to take over.

### What was reused

The parts that know about risers were carried over unchanged:

- the notation grammar: `lib/notation.py`;
- the routing rules: `lib/fill.py`;
- the per-model vocabulary and cell layouts: `lib/models/`,
  `lib/sheet_configs/` and `lib/routing/`;
- the sheet writer;
- the Merit client: `lib/merit/`.

Only the desktop interface and the folder-walking status code were left
behind.

### The big decisions

| Decision | ADR |
|---|---|
| Hosted, opened in a browser, nothing to install | [0005](docs/adr/0005-the-system-is-hosted-not-installed.md) |
| People sign in with Google; the system acts with its own Drive identity | [0006](docs/adr/0006-two-identities-people-sign-in-the-system-acts.md) |
| Drive is reached through its API, never a mounted folder | [0007](docs/adr/0007-drive-is-reached-through-the-api-not-a-mounted-filesystem.md) |
| State lives in the database, files live in Drive | [0008](docs/adr/0008-state-lives-in-the-database-files-live-in-drive.md) |
| The system reads and builds on its own; a person approves before Merit | [0009](docs/adr/0009-the-human-gate-sits-at-upload.md) |
| How vision requests are shaped, limited and paid for | [0010](docs/adr/0010-how-vision-requests-are-shaped-and-scheduled.md) |
| Built sheets are kept, not rebuilt on the fly | [0011](docs/adr/0011-generated-sheets-are-kept-not-regenerated.md) |
| Every Merit upload is recorded before it is sent | [0012](docs/adr/0012-merit-uploads-are-recorded-before-they-are-sent.md) |
| Testing may use a person's Google account for Drive | [0013](docs/adr/0013-testing-may-use-a-persons-google-account-for-drive.md) |
| Roles are per project | [0014](docs/adr/0014-roles-are-per-project.md) |
| Pages are rendered on the server; no code ships to the browser | [0015](docs/adr/0015-the-interface-is-rendered-on-the-server.md) |
| Code is organised by area of the business | [0016](docs/adr/0016-code-is-organised-by-area-of-the-business.md) |
| The config file in Drive is the joint dictionary | [0017](docs/adr/0017-the-config-file-in-drive-is-the-joint-dictionary.md) |
| A side's sheet is built when that side is done | [0018](docs/adr/0018-a-sides-sheet-is-built-when-the-side-is-done.md) |

Stack: **Render** runs the web service and the scheduled jobs. **Supabase**
provides Postgres and sign-in. Both are in US East. The plan estimated
roughly $45–50 a month for hosting. Above about 1,000 photos a month, the
vision model costs more than the hosting.

### The plan, in two parts

The work was split into two plans, each in six phases.

**[hosted-platform.md](docs/plan/hosted-platform.md)** is the service with
no screens:

1. Core service
2. Drive
3. Operators
4. Audit trail
5. Autonomy
6. Merit

**[web-interface.md](docs/plan/web-interface.md)** is the screens on top:

1. Foundation
2. Joint review
3. The gate
4. Settings and administration
5. Reports
6. Single test mode

A third note, [extraction-warnings.md](docs/plan/extraction-warnings.md), came
out of the first real run and is still open.

---

## 2. What was built

### The service

**Phase 1, core service.** The reused domain code is wrapped in a service
layer and a JSON API (`app/api.py`), with a Postgres database for state.
There are 11 migrations in `db/migrations/`; `0001_core.sql` is the
readable centre.

**Phase 2, Drive.** This is `app/drive_sync.py` and
`app/adapters/google_drive.py`. It replaces the folder walk with Drive's own
change stream, so a check with nothing new costs one or two Drive calls. It
follows these changes:

- new photos;
- photos replaced with a new version;
- photos moved between joints;
- photos trashed;
- joint folders renamed (the joint's number follows the new name, or waits
  for a person if the new name is unclear);
- joint folders deleted;
- loose photos outside any joint folder;
- one-side joints;
- two photos of the same type.

A project folder that disappears is reported, not treated as empty. A
project admin can point the project at its new folder from Settings.

**Phase 3, operators.** Sign-in is Google through Supabase. The server
completes the sign-in and keeps the session in httpOnly cookies, so tokens
never reach page scripts (`app/web/session.py`). There are five roles: four
per project (Viewer < Editor < Reviewer < Project admin) and System admin,
which is company-wide. Each role can do everything the roles before it can.

- The roles are checked in `app/access.py`.
- Every state-changing endpoint names its minimum role, and a test checks
  that none is missing.
- Someone who isn't a member of a project gets 404 on its pages; a member
  without the needed role gets 403.
- Opening a joint claims it, so two people don't work the same one.

**Phase 4, audit trail.** Every change writes an entry that is never edited
or deleted. Database rules turn any update or delete on it into nothing. Each entry names
either a person or the system. For any joint, the history answers three
questions:

- what the vision model read;
- every correction, and who made it;
- exactly which sheet (by hash) went to Merit.

Each automatic pass also copies a project's trail to `_audit/audit.jsonl`
in that project's Drive folder.

**Phase 5, autonomy.** The automatic pass is `app/worker/run.py`. It does
these steps for each project, in this order:

1. Check Drive for changes.
2. Read photos that haven't been read yet. The number of reads per project
   per pass is capped.
3. Build the sheets of every joint side that is complete and out of date.
4. In **Autonomous** projects only, approve the joints that have no
   warnings and flag the rest.
5. Upload approved joints that have never been sent to Merit.
6. File the daily report, once it is 18:00 in the project's time zone.
7. Copy the audit trail to Drive.

Each step asks the database what still needs doing, so a run can be killed
or repeated without doing anything twice. On Render the full pass runs every
hour; the Drive check alone runs every five minutes. In the app, *Process
now* runs the same pass for one project, capped at 40 reads. If a pass
fails, the dashboard says so.

**Phase 6, Merit.** This is `app/merit.py`. A joint can only be uploaded
when four things are true:

- it is approved;
- the project has a Merit site;
- the joint has a serial number from the config file;
- the riser model is HMF or FT-H.

The upload sends what is in the sheets filed in Drive. If someone edited a
filed sheet by hand, the upload is refused. Each attempt is written to the
database before the request goes out, so a crash halfway can't leave an
unrecorded inspection behind in Merit. A Reviewer can *Force upload* to send
a joint again.

### The screens

All six interface phases are done. Pages are rendered on the server
(Jinja, plus small bits of plain JavaScript in `app/web/static/`).

| Screen | What it does |
|---|---|
| Sign in | Google, through Supabase. Email and password stay for test accounts only. |
| Projects | The projects you belong to, your role, and progress. System admins can create projects; project admins complete and reopen them. |
| Dashboard | What needs doing now: counts by stage, a panel listing problems with the most urgent first, the joints table with filters and search, and bulk read, rebuild, approve and upload. |
| Joint review | Photos with zoom and a filmstrip, findings as an editable table, and every sheet field below. Actions: claim, save corrections, re-read a photo, change a photo's type, approve, upload. |
| History tab | One timeline for the joint: reads, corrections, sheets, approvals and uploads, with what changed. |
| Replaced photos | If a photo is replaced in Drive after it was read, the joint is marked and approval is blocked. Someone then either re-reads the photo or keeps the old findings on purpose. |
| Merit uploads | Waiting, uploaded (with Merit inspection ids), and failed or unresolved. |
| Reports | Condition 4/5 alerts with their photos, the activity feed, and daily Excel reports (filed automatically, or made now). |
| Settings | Merit site, config file check, time zone, Assisted or Autonomous, members and roles, moving the project to another Drive folder, completing the project. |
| New project | Name, riser model, and Drive folder. The folder is checked before saving. |
| Test mode | Read and correct a few photos and download the sheets. Nothing is saved to a project, the audit trail or Merit. |
| Notices | Tells each person what changed since they last looked. |

The vision model is never named anywhere on the pages. A test checks this.

### Built beyond the plan

The first real run (2026-10-15, FT-H `Test` folder) and the review sessions
afterwards added a few things that weren't in the original plan:

- the interface redesign (one action per page, a sidebar, a consistent
  look);
- the replaced-photo marker;
- following Drive renames and moves;
- the notices panel;
- bulk actions;
- completing and reopening projects;
- the five-minute Drive check.

### Quality checks

The test suite needs no database, network or API key: every outside service
has a fake in `tests/fakes/`. Live database checks are kept separate
(`RISER_LIVE_DB=1 pytest tests/test_postgres_live.py`). CI runs these on
every push to `main`:

- ruff (lint and format);
- mypy (types);
- the test suite.

---

## 3. What is left, and how to finish it

Do these in order. Items 1 and 2 put the system online. Item 3 is the first
real Merit upload. Items 4 and 5 are needed before anyone trusts it to run on
its own.

### 3.1 Deploy to Render

`render.yaml` already describes three services that share one group of
settings:

| Service | Runs | When |
|---|---|---|
| `riser-platform-api` | the web pages and API | always on |
| `riser-platform-worker` | the full automatic pass | every hour |
| `riser-platform-drive-check` | the Drive check only | every 5 minutes |

Auto-deploy is off, so a push to GitHub doesn't change production. Deploys
are started by hand.

**Decide first: which database.** The current Supabase project holds test
data from development. Either make a new Supabase project for production
(recommended), or clear the test projects out of the current one. A new
project means repeating the sign-in setup below for it.

**Steps:**

1. **Database.** Put the production `DATABASE_URL` in your local `.env`.
   Use the *Session pooler* string from Supabase under *Connect*. Then run:

   ```bash
   python -m app.admin migrate
   ```

   This applies all 11 migrations and is safe to run again.

2. **Google sign-in.** This needs a *Web application* OAuth client. The
   Desktop client used for Drive in testing won't work for this.
   1. In Google Cloud, open *APIs & Services → Credentials → Create
      credentials → OAuth client ID → Web application*.
   2. Add the authorised redirect URI
      `https://<supabase-project-ref>.supabase.co/auth/v1/callback`.
   3. In Supabase, open *Authentication → Providers → Google*. Turn it on
      and paste in the client ID and secret.
   4. In Supabase, open *Authentication → URL Configuration*:
      - set *Site URL* to the production address;
      - add `https://<production-address>/auth/callback**` to *Redirect
        URLs*.

3. **Render.** Open *New → Blueprint*, choose the `riser-platform`
   repository, and apply it. Render then asks for each secret:

   | Setting | Where it comes from |
   |---|---|
   | `DATABASE_URL` | Supabase → Connect → Session pooler |
   | `SUPABASE_URL` | Supabase → Project Settings → API |
   | `SUPABASE_PUBLISHABLE_KEY` | Supabase → Project Settings → API keys |
   | `PUBLIC_BASE_URL` | the address people will open, `https://...` with no trailing slash |
   | `ANTHROPIC_API_KEY` | the vision API account; use a key for production only |
   | `GOOGLE_SHARED_DRIVE_ID` | the shared drive the projects live in, or empty for My Drive |
   | `MERIT_EMAIL`, `MERIT_PASSWORD` | **leave empty for now** (see 3.3) |

   Next, upload the service-account key as a *secret file* named
   `service-account.json` (see 3.2). Finally, deploy all three services.

4. **First people.** Sign in once with Google, so your account exists. Then
   make yourself a System admin:

   ```bash
   python -m app.admin grant-system-admin --email you@company.com
   ```

   From there, use *New project* and *Settings → Members* in the app.
   `python -m app.admin create-project --help` and `add-member --help` do the
   same from the command line.

5. **Check it.**
   - `https://<address>/health` should answer.
   - Sign in, open a project, and press *Process now* on a small folder.
   - The Render log for the worker should show one clean hourly pass.

6. **Alerts.** In Render, turn on failure notifications for the two cron
   jobs, so a failing pass is noticed even when nobody opens the dashboard.

Done when people can sign in at the production address, open a project, see
their joints, and the hourly pass runs without errors.

### 3.2 Drive access for production

During testing, the system acted in Drive as a person's Google account
(ADR-0013, `GOOGLE_USER_TOKEN_FILE`). Production should use a service
account (ADR-0006), so nothing depends on one person's login.

1. In Google Cloud, open *IAM & Admin → Service accounts → Create*. Name it,
   for example, `riser-platform`. It needs no project roles.
2. Turn on the **Google Drive API** for the same Google Cloud project.
3. On the service account, open *Keys → Add key → JSON*. Download the key
   and upload it to Render as the secret file `service-account.json`. Don't
   commit it: `*service-account*.json` is git-ignored.
4. In Drive, add the service account's email address to the shared drive as
   **Content manager**. It needs write access, because it files sheets,
   daily reports and the `_audit/` copy.
5. On Render, set only `GOOGLE_SERVICE_ACCOUNT_FILE`, which `render.yaml`
   already does. Setting it together with `GOOGLE_USER_TOKEN_FILE` is
   refused on purpose.
6. Check what the system can see:

   ```bash
   python -m app.admin check-drive --folder <drive-folder-id>
   python -m app.admin reconcile --project <project>
   ```

   Neither command reads photos, so neither costs anything.

Done when `check-drive` lists the project folders while running as the
service account, and a pass files a sheet into Drive.

### 3.3 First real Merit upload

Merit has no sandbox. Every upload creates a record the client can see. Be
careful here:

> **Once `MERIT_EMAIL` and `MERIT_PASSWORD` are set, the next automatic
> pass uploads every approved joint that has never been sent**, in every
> project that has a Merit site set. It doesn't wait for anyone to press a
> button.

So:

1. Before setting the credentials, open *Uploads* in every project.
   - Anything under *Waiting* will go at the next pass.
   - Clear the Merit site in Settings for any project that shouldn't upload
     yet.
2. Choose one joint you know is right. A Reviewer checks its findings and
   sheets and approves it.
3. Set `MERIT_EMAIL` and `MERIT_PASSWORD` on Render, on the production
   services only. Never put them in a local `.env`.
4. Press *Upload now* on that joint rather than waiting for the hour.
5. Find the inspection in Merit and check the fields against the sheet.
   The Merit inspection id is shown on the *Uploads* screen and in the
   joint's history.
6. If something is wrong, fix it in Merit by hand. Then find out why
   before uploading anything else.

Only HMF and FT-H can be uploaded. Another model needs its Merit riser type
added in `lib/merit/payload.py` first.

Done when one joint is in Merit with the right values, and the *Uploads*
screen and the history agree with Merit.

### 3.4 Extraction warnings

This must be settled before any project is switched to **Autonomous**.
The details are in [extraction-warnings.md](docs/plan/extraction-warnings.md).

In an Autonomous project, any warning sends the joint to a person. The first
real run gave 43 warnings on 16 photos, and only about 10 of them meant
anything. At that rate every joint gets flagged, and Autonomous does
nothing.

**Questions that need answers** (from someone who knows the inspections):

1. FT-H: is MT normally painted on the PIN photo, or only on BOX?
2. Plain "SG" with no IW or OW: does that normally mean both walls, or is
   something missing?
3. Who is inspector `JHD`? I need the full name.
4. Is a letter suffix on a joint folder (`PAR-101B`) normal? Should a
   painted number that differs from the folder name raise a warning?
5. Is it OK to change the vision prompt so the model leaves to the code
   what the code already checks? Testing that costs about $1–2.

**Then the work:**

1. **Stop double reporting.** The model and the code both warn about
   "SG without IW/OW" and "MT missing on PIN". Change the prompt in
   `lib/models/` so the model reports only what the code can't see.
2. **FT-H PIN.** If MT isn't expected on PIN, remove it from
   `expected_components["PIN"]` in `lib/models/fth.py`.
3. **Plain SG.** If it is normal practice, stop warning about it. The
   routing in `lib/notation.py` already sends it to every SG zone.
4. **Inspectors.** Add `JHD` and any other new initials to
   `lib/inspectors.json`.
5. **Number cross-check.** If the answer to question 4 is yes, compare the
   painted joint number with the folder name and warn when they differ.
6. **Two levels of warning.**
   - *Checks* block the Autonomous gate: a missing component, an unknown
     inspector, illegible notes, a number mismatch.
   - *Notes* are shown but don't block: wording kept as written, an
     unusual but valid zone.

   The gate is `_autonomous_gate` in `app/worker/run.py`. It currently
   flags a joint on any warning at all.
7. **Re-run the same 16 photos** in test mode and compare against the 43.

Done when a re-run of the `Test` folder shows only warnings a person would
actually want to look at.

### 3.5 Backup and retention for the audit trail

The audit trail is the one thing that can't be rebuilt from Drive
(ADR-0008). It is already copied to `_audit/audit.jsonl` in each project's
Drive folder on every pass. Three things still need doing:

1. **Supabase backups.** Check what the Supabase plan includes. Daily
   backups and point-in-time recovery depend on the plan. Pick a plan that
   keeps backups for long enough.
2. **Retention.** The plan says "indefinitely"; the company needs to give a
   real number of years. That decides whether old entries are ever archived
   out of the database. Nothing is deleted today; the database ignores deletes on the
   trail.
3. **Restore test.** Restore a backup into a spare Supabase project once.
   Check that a joint's history reads the same as in production.

Done when there is a written retention period, a backup that is known to
restore, and the Drive copy is confirmed in a real project folder.

### 3.6 Before handing it to the whole team

- **A big project.** Run the pass over a full project folder, not just
  `Test`. Phase 2 of the plan said to measure this.
  - Note how long the first pass takes.
  - Check that page loads stay quick.
  - The worker reads at most `WORKER_MAX_EXTRACTIONS_PER_PROJECT` photos
    per project per pass. That is 200 on Render and 20 in the local
    example, so a large folder is spread over several hours. Raise the
    limit only after checking cost.
- **Spend.** Each project read is stored as an extraction in the
  database. Test-mode reads are logged against the person who ran them.
  Watch the vision API account's usage page for the first month and
  compare it with the estimate.
- **Members.** Add people with the smallest role they need. Viewer is
  enough for anyone who only checks progress.

---

## 4. Deliberately not built

- Phone and tablet layouts. The work is done at desks.
- Two people editing the same joint at once. Claims prevent it in
  practice; real conflict handling would be a much larger job.
- Live push to open pages. The dashboard refreshes itself, and the other
  pages refresh when you open them.
- Offline use. Hosted means connected.
- Editing the inspector's shorthand as text. The findings table is the
  editor.
- Moving the desktop app's data over. The desktop app keeps working on its
  own.

## 5. Handover notes

- **Read in this order:** README.md, this page, CONTEXT.md, then
  `docs/adr/`.
- **Accounts the system depends on:**
  - Render
  - Supabase
  - Google Cloud (the OAuth client and the service account)
  - the vision API account
  - Merit

  Each should be owned by a company account, not by a person.
- **Secrets never go in the repository:**
  - Locally they live in `.env`, which is git-ignored.
  - Hosted, they live in Render's settings.
  - `.env.example` lists every name with placeholder values.
- **Running it locally:** see *Development* in the README.
  `python scripts/run_local.py` starts the app on `http://localhost:8000`,
  after applying any migrations that haven't been applied yet.
