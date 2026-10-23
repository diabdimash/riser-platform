# Code is organised by area of the business

`app/` is one deployable service: a modular monolith. Its modules follow the
areas of the business, the bounded contexts in `CONTEXT.md`, rather than
technical layers. Ports and adapters sit at the edges.

```
inspection/   the core: a joint, its photos, readings, corrections, sheets
merit.py      the gate: approval, then upload to Merit
drive_sync.py keeping the record in step with Drive, and the words for what it changed
notices.py    what each person has not seen yet: the audit trail, filtered
projects.py   projects: creating them, settings, members
reports/      alerts and the daily report
scratch.py    single test mode: nothing kept but its cost
access.py     operators and their roles
worker/       the unattended pass
api.py, web/  two thin front doors onto the same functions
adapters/     Postgres, Google Drive, Supabase Auth, Merit
```

## Why by area

A question about the system is usually about one area: "what happens when an
operator corrects a photo?", or "when does a joint go to Merit?". With the
code laid out by area, the answer is in one place under the name the glossary
uses. With layers (`services/`, `models/`, `controllers/`), every such answer
is spread across all of them.

It replaces a single `service.py` of 1,300 lines that held all five areas.

## Why not full domain-driven design

Its heavier tools are built for large domains and large teams: layers inside
every module, domain events between contexts, separate read and write models.
At this size they would add classes and translation, not clarity. What is
kept:

- the glossary's language, used in module and function names;
- one area per module;
- the rules that protect a joint's record (an uploaded joint is locked; an
  edit to a version that has moved on is refused; a side's sheet needs both
  of that side's photos and approval needs every sheet, ADR-0018) and what a
  joint asks of a person (`joint_flags`) live with the joint in
  `inspection/joint.py`, not in whichever function needed them first;
- ports (`repository.py`, `drive.py`, `merit.Merit`, `access.Authenticator`)
  with the real implementations in `adapters/` and stand-ins in
  `tests/fakes/`. Production code cannot import a fake.

## Sheets belong to the inspection record

Sheets are built from a joint's findings, rebuilt on every correction, and
approved as part of its record. As a separate area they would depend on
inspection, and inspection on them. So they are a module inside it.

## The front doors hold no rules

The API and the pages call the same functions. Neither decides who may do
what, or what a status means. A check that exists in only one door has
already drifted. `tests/test_endpoint_guards.py` and `tests/test_audit.py`
check this from the source.
