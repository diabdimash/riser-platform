# Where things stand

Last updated December 2026.

The hosted platform is built and runs locally against the Supabase test
database, using Drive and the vision model. It is **not deployed yet**, and
it has **never uploaded to Merit for real**. Merit has no sandbox, so the
first real upload has to be done carefully, with production credentials.

The plans this was built from are in [docs/plan/](docs/plan/):

- [hosted-platform.md](docs/plan/hosted-platform.md): the service itself,
  in six phases
- [web-interface.md](docs/plan/web-interface.md): the screens, in six
  phases
- [extraction-warnings.md](docs/plan/extraction-warnings.md): still open,
  see below

The reasoning behind the bigger choices is in [docs/adr/](docs/adr/).

## Done

**The service (hosted-platform.md, phases 1 to 6)**

1. Core service: the domain core from the desktop app sits behind an HTTP
   API, with a Postgres database for state.
2. Drive: projects are read through the Drive API. A change stream picks
   up new, replaced, moved, renamed and trashed photos and folders. Joint
   numbers follow renamed folders. A vanished project folder is reported
   instead of being treated as empty.
3. Operators: Google sign-in through Supabase, per-project roles (Viewer,
   Editor, Reviewer, Project admin, plus System admin), claims on joints,
   and every change recorded against the person who made it.
4. Audit: an append-only trail. For any joint it shows what the vision
   model read, every correction and who made it, and exactly which sheet
   went to Merit.
5. Automatic pass: a worker runs every hour to read new photos and build
   sheets. A lighter Drive check runs every five minutes so pages stay
   current. If a pass fails, the dashboard says so.
6. Merit: approval, Upload now, Force upload, and a record of each upload
   attempt that is written before the request goes out (ADR-0012).

**The screens (web-interface.md, phases 1 to 6)**

- Sign-in, the projects list, and the project dashboard with bulk actions:
  read, rebuild, approve, upload.
- The joint review page:
  - photos, with zoom;
  - findings as an editable table;
  - the sheets, shown as fields or as Excel draws them;
  - claim, save, approve and upload;
  - a History tab with one timeline of what happened.
- Replaced photos: if a photo changes in Drive after it was read, the joint
  is marked. Approval is blocked until someone re-reads the photo or keeps
  the old findings.
- The Merit uploads screen: waiting, uploaded, and failed.
- Reports: condition 4/5 alerts with photos, the activity feed, and the
  daily Excel report. The report is filed to Drive at 18:00 project time,
  or made on demand.
- Project settings:
  - Merit site;
  - the config file in Drive (joint dictionary and serial numbers);
  - time zone and autonomy;
  - members and roles;
  - pointing the project at a different Drive folder;
  - completing or reopening the project.
- Single test mode: read and correct a few photos without saving anything
  to a project.
- A notices panel that tells each person what changed since they last
  looked.

Lint, formatting, type checks and the test suite run in CI on every push.

## Left to finish

**1. Deploy.** `render.yaml` describes three services: the web service,
the hourly worker and the five-minute Drive check. Deploying needs:

- the secrets filled in on Render;
- a Google *Web application* OAuth client, with the Google provider
  switched on in Supabase for the production address;
- `PUBLIC_BASE_URL` set to that address.

**2. Drive access for production.** Testing uses a person's Google account
(ADR-0013). Production should use the service account (ADR-0006), with
access to the shared drive the projects live in.

**3. First real Merit upload.** Set the Merit credentials on the production
service only. Then upload one joint, chosen and watched by a Reviewer.

**4. Extraction warnings.** The first real run gave 43 warnings on 16
photos, and most of them are noise. See
[extraction-warnings.md](docs/plan/extraction-warnings.md). This has to be
settled before any project runs **Autonomous**, or every joint will be sent
to a person. It needs answers to five questions:

- whether MT is painted on FT-H PIN photos;
- what plain "SG" means;
- who inspector `JHD` is;
- whether folder suffixes like `PAR-101B` are normal;
- whether to change the vision prompt.

After that, the likely change is two levels of warning: checks that block,
and notes that don't.

**5. Backup and retention for the audit trail.** Supabase backs up the
database, but the audit trail is the one thing that can't be rebuilt from
Drive. It probably needs its own export. It also needs a real retention
period instead of "indefinitely".

## Not planned

- Phone and tablet layouts.
- Two people editing the same joint at the same time.
- Offline use.
- Migrating the desktop app's data. The desktop app keeps running on its
  own: [riser-inspection-desktop](https://github.com/diabdimash/riser-inspection-desktop).
