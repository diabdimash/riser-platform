# Web interface for the hosted platform

Status: built. All six phases are done; see STATUS.md for what is left.

The hosted platform (`riser_platform`) has every operation an operator needs
behind its HTTP API — review queue, claims, corrections, approval, Merit upload,
history — but no screens. This spec is the interface: desktop browsers, the
same team that used the old NiceGUI app, the same work surface where it worked.

First real run (2026-10-15, FT-H `Test` folder, 4 joints): Drive → vision model
→ database → three sheets per joint back into Drive, no errors. The interface
is the next thing standing between the platform and its users.

## Decisions

| # | Decision | Why |
|---|---|---|
| 1 | **Server-rendered pages** from the FastAPI app (Jinja2 templates + HTMX), a little plain JavaScript for photo zoom/pan. No separate front-end app. | The browser receives finished pages, not application code (the "code not exposed" requirement). One deployable, one place to secure. |
| 2 | **Findings are corrected in an editable table**, one row per finding — as in the old Review tab. | Operators already know it. |
| 3 | **Roles, per project**: Viewer < Editor < Reviewer < Project admin, plus company-wide **System admin**. | Someone can lead one rig and edit on another. *Editor*, not *Operator*: in CONTEXT.md an Operator is anyone using the system, whatever their role. |
| 4 | **A Reviewer may approve a joint they corrected themselves.** No four-eyes rule enforced. | The team's practice; the audit trail still records who corrected and who approved. |
| 5 | **Single test mode is kept**, as a scratchpad: results downloadable, never saved to a project, never in the audit trail, never sent to Merit. Vision spend is logged against who ran it. | Useful for trying a photo without creating an inspection record. |
| 6 | **Reports are kept**: daily Excel report filed to Drive automatically at 18:00 in the project's time zone (a per-project setting, default UTC−5 to match Merit's date convention) and on demand; condition 4/5 alerts with photos; activity feed. | Parity with the old Reports tab. |
| 7 | **Desktop only** for now. | Where the work is done today. |
| 8 | **Photos are served through the platform**, not as Drive links. | Every view is permission-checked by project role; operators need no Drive access of their own; thumbnails can be cached. Closes the spec's open "photo access" question. |
| 9 | **Sign-in is Google via Supabase, completed on the server.** The server exchanges the sign-in code and keeps the session in an httpOnly cookie; tokens never reach page JavaScript. | Same reasoning as decision 1. Email/password stays for test accounts only. |
| 10 | **No live push.** The dashboard refreshes its table every 30 s; other pages on navigation. | The worker runs hourly; seconds-level freshness buys nothing. |

## Roles

Each role includes everything above it.

| Role | Can |
|---|---|
| **Viewer** | See dashboard, joints, photos, findings, history, reports, uploads. Download sheets and reports. Change nothing. |
| **Editor** | Claim joints; correct findings (which rebuilds the joint's sheets at once); add photos to a joint; use Single test mode. |
| **Reviewer** | Approve joints; upload to Merit; force a re-upload. |
| **Project admin** | Project settings — Merit site, serial import, Assisted/Autonomous; members and their roles. |
| **System admin** (company-wide) | Create and archive projects; appoint project admins. |

Enforced in the service layer, like membership is today: `require_member`
becomes `require_role(minimum)`. A non-member still gets 404; a member without
the role gets 403 (they already know the project exists). The structural guard
test extends to roles: every state-changing endpoint names its minimum role.

## Screens

1. **Sign in** — "Continue with Google".
2. **Projects** — projects you belong to, with your role and a one-line status
   (joints found / approved / uploaded). System admins also see *New project*.
3. **Project dashboard** — counts, then the joints table: short number, serial,
   status (found → read → sheets ready → approved → uploaded / upload failed),
   warnings, worst condition, claimed by. Filter by status, search, natural sort.
4. **Joint review** — the main work surface, after the old Review tab:
   - joint list on the left (filters, search), current joint in the middle;
   - the four photos with a filmstrip and full-screen zoom/pan;
   - findings per photo type as an editable table, warnings highlighted;
   - sheet preview (BOX / PIN / MAIN_TUBE tabs, rendered from the filed sheet);
   - actions by role: Claim · Save corrections · Approve · Upload now;
   - **History** tab: what the model read, every correction and who made it,
     every sheet with its hash, every upload attempt (ADR-0008's three questions).
5. **Merit uploads** — waiting (approved, not yet sent), uploaded (with
   inspection ids), failed or unresolved (with any inspection left behind, and
   *Force upload* for Reviewers).
6. **Reports** — condition 4/5 alerts with their photos; activity feed from the
   audit trail; daily reports list; *Generate now*.
7. **Single test mode** — drop 1–4 photos, extract, edit, generate, download.
   Scratch only (decision 5).
8. **Project settings** (Project admin) — Merit site; serial import (the same
   project config file as the old app, uploaded); time zone; autonomy; members
   and roles.
9. **New project** (System admin) — name, riser model, Drive folder (checked
   for visibility before saving, as `admin check-drive` does).

## Phases

Each ends with something a person can use.

1. **Foundation** — Google sign-in and server-side session; roles in the
   schema and enforced; page shell; Projects; Project dashboard (read-only).
2. **Joint review** — photo serving with thumbnails, viewer and zoom; findings
   table and Save corrections (rebuilds sheets); sheet preview; Claim; History.
3. **The gate** — Approve; Merit uploads screen; Upload now / Force.
4. **Settings and administration** — project settings, serial import, members
   and roles; New project for system admins.
5. **Reports** — alerts, activity, daily report (worker job at 18:00 + button),
   report list.
6. **Single test mode.**

## Not in scope

Phone and tablet layouts. Live push. Editing the inspector's shorthand as text
(the table is the editor). A separate front-end application.

## Resolved

- Role named **Editor**, not Operator (glossary clash).
- Report time zone: per project, default UTC−5.
- Serial import: the old project config file, uploaded on the settings page.

## Open questions

- **Google sign-in setup** — needs a *Web application* OAuth client (separate
  from the Desktop client used for Drive in testing) and the Google provider
  switched on in Supabase. Steps for the user at the start of phase 1.
- **Warnings on the first run** — deferred; see
  [extraction-warnings.md](extraction-warnings.md). The joint page must show them
  clearly whatever is decided there.
