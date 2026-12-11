# Hosted inspection platform — spec

Status: built. Phases 1 to 6 are done; see STATUS.md for what is left.
Decisions agreed 2026-07-31.

The next generation of the riser inspection system: a hosted service that
processes many projects, works largely on its own, and keeps a permanent
record of how every inspection came to be.

This is new development. The current system stays running where it is; this
does not have to migrate anyone, so there is no strangler and no dual-write
period.

## What carries over

The domain core is the product and is reused as-is:

- `notation.py` — the inspector-shorthand grammar
- `fill.py` — findings to spreadsheet cells, the routing rules
- `models/`, `sheet_configs/`, `routing/` — per-model vocabulary, layouts, matrices
- `domain.py`, `riser_model.py`, `joint.py`, `vision.py`, `writer.py`
- `merit/` — the Merit client, already well isolated

Recent work makes this reuse straightforward, and was the prerequisite for
it: `process_joint` is UI-free and returns data rather than messages,
`VisionExtractor` is an injectable seam, `RiserModel` is a single front
door for model configuration, and 41 tests run without a UI, a network or
an API key.

What does **not** carry over is `lib/ui/` (NiceGUI, built for a local
single-user app) and the filesystem-inference status layer, which the
database replaces.

## Decisions

Recorded as ADRs; summarised here for orientation.

| | Decision | ADR |
|---|---|---|
| Deployment | Hosted service, browser access, nothing installed | [0005](../adr/0005-the-system-is-hosted-not-installed.md) |
| Identity | Google sign-in for operators; service account for automation | [0006](../adr/0006-two-identities-people-sign-in-the-system-acts.md) |
| Drive | Drive API, never a mounted filesystem | [0007](../adr/0007-drive-is-reached-through-the-api-not-a-mounted-filesystem.md) |
| State | Database for state, Drive for files | [0008](../adr/0008-state-lives-in-the-database-files-live-in-drive.md) |
| Autonomy | System extracts and generates; humans gate the upload | [0009](../adr/0009-the-human-gate-sits-at-upload.md) |

Concurrency is **divided, not contended**: several operators work one
project at once but on different joints. A claim marks a joint as being
worked so effort isn't duplicated. Two people editing the same joint
simultaneously is out of scope — if it becomes real, it needs conflict
resolution, which is a much larger piece of work.

## Stack

**Render** (the web service and the scheduled worker) + **Supabase** (Postgres,
auth, realtime). Colocate both in the same region.

Chosen for how little bespoke infrastructure a successor has to understand,
since transferability is an explicit goal. Google sign-in is *configured*
through Supabase Auth rather than implemented — user sign-in is identity-only
because Drive access runs on a service account (ADR-0006), which is the case
Supabase Auth handles cleanly. Per-project access control is row-level security
in the database rather than rules remembered in application code. Render's cron
jobs and background workers are first-class primitives, which is what phase 5's
scheduler needs; Railway would mean wiring that up by hand.

Supabase realtime is a bonus worth using: status changes can be pushed to open
browsers instead of every client polling, which is most of what "react when
images change and display status correctly" needs.

Deliberately not chosen: Supabase cannot host the app (Edge Functions are Deno,
the domain core is Python), so compute is separate regardless. Neon is a better
pure Postgres but has no auth or realtime, putting back the OAuth work Supabase
removes. Cloud Run would mean cross-cloud database hops for no gain here.
Modal is a strong fit for the extraction fan-out specifically — worth revisiting
in phase 5 if the worker becomes the bottleneck, not worth adopting up front.

**This is the most reversible decision in this document.** The app is a
container and the data is Postgres; moving to Railway, Fly, or Cloud Run is a
redeploy, and moving the database is a dump and restore. It deliberately has no
ADR — it fails the "hard to reverse" test that the others meet.

Roughly $45–50/month. Note that past ~1,000 photos/month the vision API costs
more than the hosting does, which is why ADR-0010 matters more than this section.

## Shape

```
Browser (operators)
      │  Google sign-in (Supabase Auth)
      ▼
  Render web service ────► Supabase Postgres   state, claims, audit, project config
      │                                        (audit append-only + backed up;
      │                                         RLS for per-project access)
      │
      ├── domain core (reused unchanged)
      │
      ├── Drive API ────► photos in, spreadsheets out
      │                   (service account for automation,
      │                    operator identity for attribution)
      │
      ├── vision model ── API key held here only, never distributed
      │
      └── Merit client ── upload, credentials held here only

  Render cron ───────────► reconcile Drive vs database, then
                           extract → generate for anything new
```

## Audit

Three things must be reconstructable for any joint, indefinitely:

1. what the vision model originally reported
2. every subsequent change, and which operator made it
3. exactly which spreadsheet was uploaded to Merit

Append-only. Entries are never edited or deleted. Each names either an
operator or the system — those are different facts.

Note the current system already writes a per-joint trace but to a fixed
filename, so every generation overwrites the last and no history survives.
The content is right; only the retention is wrong.

## Phases

Each phase ends with something demonstrable.

**1 — Core service.** The domain core behind an HTTP API, with a database
for state. No Drive yet: upload photos directly, process, download sheets.
Proves the core works headless and the schema is right.

**2 — Drive.** Service-account access, project registration, the reconcile
pass. Replaces the filesystem-inference layer. This is where the
performance problem is either solved or not — measure it.

**3 — Operators.** Google sign-in, claims, the review interface,
attribution on every action. First point at which several people can use
it at once.

**4 — Audit.** The append-only trail, wired into every state change, with
backups. Deliberately after phase 3 because it must record operator
identity, but before autonomy, because unattended work is exactly what most
needs a trail.

**5 — Autonomy.** The scheduler: watch for new photos, extract, generate.
Assisted by default. Autonomous per project, once evidence justifies it.

**6 — Merit.** Upload from the hosted service, with credentials held
server-side.

## Open questions

Not blocking phase 1, but needed before the phase noted.

- **Backup policy for the audit trail** — phase 4. Supabase's own backups cover
  the database, but the audit trail is the one thing not rebuildable from Drive
  (ADR-0008), so it likely warrants an export of its own.
- **Photo access for operators** — phase 3. Serving images through the
  service is simplest and keeps Drive private, but proxies a lot of bytes;
  signed Drive links avoid that but expose Drive URLs.
- **Retention** — phase 4. "Indefinitely" needs a real number, and it
  determines storage cost and whether audit data is ever archived off.
- **What counts as a changed photo** — phase 5. Drive file IDs are stable
  across renames, so a replaced photo is detectable — but the decision of
  whether that invalidates an existing extraction, and whether it
  invalidates an already-uploaded joint, is a domain rule not yet settled.
- **Multi-project overview** — phase 3. What an operator sees across
  projects, and whether projects have access control between operators.

## Non-goals

- Offline operation. Hosted means connected; there is no local mode.
- Two operators editing the same joint at once.
- Rewriting the notation, fill or routing logic. It is reused unchanged.
- Migrating the existing deployment. It stays where it is.
