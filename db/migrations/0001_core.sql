-- Core schema for the hosted riser inspection platform.
--
-- The database is the source of truth for STATE; Drive holds the FILES
-- (ADR-0008). Anything derived here can be rebuilt by reconciling against
-- Drive — with one exception, called out below: the audit trail cannot, and
-- is the only thing that genuinely needs backing up.
--
-- Vocabulary follows CONTEXT.md. Where a column name and the glossary
-- disagree, the glossary wins and the column is wrong.

-- ---------------------------------------------------------------------------
-- Enumerations
-- ---------------------------------------------------------------------------

-- The four angles a joint is photographed from.
--
-- Spelled exactly as the domain core spells them, spaces included. An earlier
-- draft used RH_BOX / RH_PIN, which Postgres would have rejected for every RH
-- photo the vision model reported — and had they been stored, process_joint
-- looks up "RH BOX" and would have silently produced no RH rows and no
-- MAIN_TUBE sheet. One spelling, everywhere.
create type photo_type as enum ('BOX', 'PIN', 'RH BOX', 'RH PIN');

-- The three spreadsheets a joint can produce.
create type sheet_type as enum ('BOX', 'PIN', 'MAIN_TUBE');

-- How much of a project's work the system completes without a person.
-- Assisted is the default and Autonomous is earned per project (ADR-0009).
create type autonomy as enum ('assisted', 'autonomous');

-- Who or what produced a set of findings. An operator edit is recorded as a
-- new version rather than a mutation, so both are sources of the same kind.
create type extraction_source as enum ('vision_model', 'operator');

-- Every action is attributed either to a named person or to the system
-- running unattended. These are different facts (ADR-0006).
create type actor_type as enum ('operator', 'system');


-- ---------------------------------------------------------------------------
-- Projects
-- ---------------------------------------------------------------------------

create table project (
    id              uuid primary key default gen_random_uuid(),
    name            text        not null,

    -- The Drive folder this project's joints live under. The service account
    -- must be able to see it; a project whose folder was never shared with it
    -- is invisible to automation while still visible to an operator with
    -- their own access, so the reconcile pass reports that rather than
    -- silently skipping the project (ADR-0006).
    drive_folder_id text        not null unique,

    -- Where generated spreadsheets are written: a subfolder of the folder
    -- above, created on first use. A subfolder rather than a separate folder
    -- because a separate one is a second grant to remember, and forgetting it
    -- produces exactly the half-visible state ADR-0006 warns about — the
    -- subfolder inherits access. Stored by ID, not name, for the same reason
    -- photos are (ADR-0007): names change, IDs don't.
    output_drive_folder_id text,

    -- "HMF" / "FTH" / "MR6" — the canonical key from lib.riser_model.
    -- Deliberately text, not an enum: riser models are registered in code and
    -- adding one should not require a migration.
    riser_model     text        not null,

    autonomy        autonomy    not null default 'assisted',

    -- The Merit site this project uploads to. Nothing is uploaded until it
    -- is set; joints are matched within it by serial number.
    merit_site_id   text,

    -- Reconcile bookkeeping. The change token is the load-bearing one: it
    -- lets a pass ask Drive "what changed since?" instead of re-listing the
    -- project. Without it we rebuild the O(everything) scan ADR-0007 exists
    -- to eliminate, just over HTTP instead of syscalls.
    last_reconciled_at timestamptz,
    drive_change_token text,
    reconcile_error    text,

    created_at      timestamptz not null default now(),
    archived_at     timestamptz
);

-- Which operators can see which projects. Operators are Supabase auth users;
-- authentication is Google's, authorisation is ours (ADR-0006).
create table project_member (
    project_id  uuid        not null references project(id) on delete cascade,
    operator_id uuid        not null references auth.users(id) on delete cascade,
    added_at    timestamptz not null default now(),
    primary key (project_id, operator_id)
);


-- ---------------------------------------------------------------------------
-- Joints
-- ---------------------------------------------------------------------------

create table joint (
    id            uuid primary key default gen_random_uuid(),
    project_id    uuid not null references project(id) on delete cascade,

    -- The number painted on the joint. Names its Drive folder and appears in
    -- every generated filename.
    short_number  text not null,

    -- The manufacturer's full identifier, from the project's joint dictionary.
    -- Nullable: a joint can be photographed before anyone has mapped it, and
    -- in practice the short number is what ends up in a sheet's serial field
    -- anyway (see CONTEXT.md). Merit matching needs the real one.
    serial_number text,

    drive_folder_id text,

    created_at    timestamptz not null default now(),

    unique (project_id, short_number)
);


-- ---------------------------------------------------------------------------
-- Photos
-- ---------------------------------------------------------------------------

create table photo (
    id            uuid primary key default gen_random_uuid(),
    joint_id      uuid not null references joint(id) on delete cascade,

    -- IDENTITY DECISION: a photo that came from Drive is identified by its
    -- Drive file ID, not by path or filename. Drive IDs are stable across
    -- renames and moves, so a renamed photo stays the same photo and a
    -- replaced one is genuinely new. Path-and-mtime cannot tell those apart,
    -- and getting this wrong is only discoverable long after the old Drive
    -- state is gone (ADR-0007).
    --
    -- Nullable, because not every photo comes from Drive: one uploaded
    -- directly has no Drive identity until it is filed there, and may never
    -- acquire one. Uniqueness still holds for the rows that have a value —
    -- Postgres does not treat NULLs as equal.
    drive_file_id text unique,

    filename      text,

    -- Drive's own change marker. Compared during reconcile to decide whether
    -- a photo's content changed — cheaper and more reliable than re-reading
    -- the bytes.
    drive_version text,
    drive_modified_at timestamptz,

    -- Which angle this is. Null until an extraction determines it — the type
    -- is read off the photo, not off the filename.
    type          photo_type,

    -- Rotation applied on the way in, for the trace.
    rotation_degrees int not null default 0,

    first_seen_at timestamptz not null default now(),

    -- Set when reconcile finds the file gone from Drive. Rows are kept rather
    -- than deleted so the audit trail keeps referring to something real.
    removed_at    timestamptz
);

create index on photo (joint_id) where removed_at is null;


-- ---------------------------------------------------------------------------
-- Extractions — append-only version history of a photo's findings
-- ---------------------------------------------------------------------------
--
-- This table answers two of the three audit requirements on its own:
-- what the vision model originally reported (the earliest 'vision_model' row),
-- and every subsequent change with its author ('operator' rows).
--
-- Rows are NEVER updated. An operator editing findings writes a new version;
-- the previous one stays exactly as it was. The current findings for a photo
-- are simply its highest version.

create table extraction (
    id            uuid primary key default gen_random_uuid(),
    photo_id      uuid not null references photo(id) on delete cascade,

    version       int  not null,
    source        extraction_source not null,

    -- Null for vision_model rows; the editing operator for operator rows.
    operator_id   uuid references auth.users(id),

    -- The findings themselves, as the domain layer produces them. JSONB
    -- rather than tables for finding/clause/zone: the shape is a nested
    -- domain structure that is always read as a whole, the code that
    -- interprets it already exists and is well tested, and normalising it
    -- would duplicate lib/domain.py in DDL where the two could drift.
    -- The summary columns below carry what actually gets queried.
    findings      jsonb not null,

    -- What the model returned verbatim, before interpretation. Kept only on
    -- vision_model rows; this is the evidence for "what did it originally
    -- say" when a finding is disputed.
    raw_response  text,

    -- Denormalised for dashboards and the review queue, so listing joints
    -- never has to open the JSON.
    finding_count int  not null default 0,
    max_condition int,
    warning_count int  not null default 0,

    -- Which vision model produced this, for vision_model rows. Recorded per
    -- extraction because the configured model changes over time and a finding
    -- from two models ago should say so (ADR-0010).
    vision_model  text,

    -- The photo's Drive content marker at the time it was read, for
    -- vision_model rows. This is what makes a replaced photo owe a new
    -- reading: the work queue is "photos with no reading of their current
    -- content", and without this column it could only ask "photos with no
    -- reading at all" -- so a photo replaced on Drive kept its old findings
    -- forever. Null for operator rows and for photos uploaded directly.
    drive_version text,

    created_at    timestamptz not null default now(),

    unique (photo_id, version)
);

create index on extraction (photo_id, version desc);

-- Version numbers are assigned here rather than by callers. Every caller
-- computing max(version)+1 correctly is N chances to get it wrong; doing it
-- once is one. The unique constraint above remains the backstop — two
-- concurrent inserts can still collide, and the application should retry that
-- rather than assume it cannot happen.
create or replace function assign_extraction_version()
returns trigger
language plpgsql
as $$
begin
    if new.version is null then
        select coalesce(max(version), 0) + 1 into new.version
        from extraction where photo_id = new.photo_id;
    end if;
    return new;
end;
$$;

create trigger extraction_version
    before insert on extraction
    for each row execute function assign_extraction_version();

-- Append-only. Findings are an inspection record; correcting one means adding
-- a version, never rewriting history.
create rule extraction_no_update as on update to extraction do instead nothing;
create rule extraction_no_delete as on delete to extraction do instead nothing;


-- ---------------------------------------------------------------------------
-- Sheets
-- ---------------------------------------------------------------------------

create table sheet (
    id             uuid not null default gen_random_uuid() primary key,
    joint_id       uuid not null references joint(id) on delete cascade,
    type           sheet_type not null,

    drive_file_id  text,

    -- Hash of the bytes written. This is what makes "exactly which sheet went
    -- to Merit" answerable later: the upload records the hash it sent, and a
    -- file that has since been edited in Drive no longer matches.
    content_hash   text not null,

    -- The extraction versions this sheet was built from, so a sheet can be
    -- traced back to the findings that produced it.
    built_from     jsonb not null default '[]'::jsonb,

    generated_at   timestamptz not null default now(),
    generated_by   actor_type  not null,
    generator_id   uuid references auth.users(id),

    -- A generated sheet is NOT evidence that a person accepted it — sheets
    -- are produced unattended (ADR-0009). Approval is recorded separately.
    approved_at    timestamptz,
    approved_by    uuid references auth.users(id)
);

create index on sheet (joint_id, type, generated_at desc);


-- One row per attempt, written BEFORE anything is sent to Merit.
--
-- Merit's API creates a blank inspection first and fills it second, and
-- neither step can be undone from here. Recording the attempt first means a
-- crash at any point leaves a row saying so -- 'pending' with or without an
-- inspection id -- rather than an inspection in Merit that this system has
-- no memory of making, and that a retry would then duplicate.
--
--   pending    recorded; Merit may or may not have been written to yet
--   saved      Merit accepted the inspection
--   failed     Merit refused or could not be reached; inspection_id, if
--              set, names a blank inspection left behind in Merit
--   abandoned  an operator overrode a pending attempt whose outcome was
--              never learned
create type merit_upload_status as enum ('pending', 'saved', 'failed', 'abandoned');

create table merit_upload (
    id             uuid primary key default gen_random_uuid(),
    joint_id       uuid not null references joint(id) on delete cascade,
    status         merit_upload_status not null default 'pending',

    riser_id       text not null,
    -- Assigned by Merit when the blank inspection is created; null until
    -- then, and recorded the moment it is known.
    inspection_id  text,

    -- The exact sheets sent, by id and by hash at the time of sending.
    sheets         jsonb not null,
    -- The exact payload sent. With the hashes above, this is the answer to
    -- "what did Merit receive" without asking Merit.
    payload        jsonb,
    error          text,

    started_at     timestamptz not null default now(),
    finished_at    timestamptz,
    -- Null when the system uploaded unattended (ADR-0006).
    uploaded_by    uuid references auth.users(id)
);

create index on merit_upload (joint_id, started_at);

-- At most one attempt in flight per joint. Two operators pressing upload at
-- the same moment would otherwise both create an inspection in Merit.
create unique index merit_upload_one_pending
    on merit_upload (joint_id) where status = 'pending';


-- ---------------------------------------------------------------------------
-- Claims — advisory, not locks
-- ---------------------------------------------------------------------------
--
-- Several operators work one project at once but on different joints. A claim
-- says "I am working this one" so effort isn't duplicated. It is deliberately
-- not a lock: contended editing of the same joint is out of scope, and
-- enforcing exclusivity would imply a conflict-resolution story we don't have.

create table claim (
    joint_id    uuid primary key references joint(id) on delete cascade,
    operator_id uuid not null references auth.users(id) on delete cascade,
    claimed_at  timestamptz not null default now(),

    -- A shift, refreshed while the operator is active. Some TTL is required
    -- or an abandoned claim blocks a joint indefinitely; a shift is the
    -- domain-natural unit for work that is organised in shifts.
    expires_at  timestamptz not null default (now() + interval '8 hours')
);


-- ---------------------------------------------------------------------------
-- Audit trail — append-only, and the one thing not rebuildable from Drive
-- ---------------------------------------------------------------------------
--
-- Everything else in this schema is a projection of Drive and can be
-- reconstructed by re-reading it. This cannot (ADR-0008), which is why it is
-- append-only at the database level and why it needs backups of its own.

create table audit_entry (
    id          bigserial primary key,

    project_id  uuid references project(id) on delete set null,
    joint_id    uuid references joint(id) on delete set null,

    -- 'photo.extracted', 'findings.edited', 'sheets.generated',
    -- 'joint.approved', 'merit.uploaded', 'project.autonomy_changed', ...
    -- Text rather than an enum so recording a new kind of event is not a
    -- migration; the audit trail should never be the reason something can't
    -- be logged.
    event       text not null,

    -- A person, or the system acting on its own. Both are real answers to
    -- "who did this" and the distinction is the point (ADR-0006).
    actor       actor_type not null,
    operator_id uuid references auth.users(id),

    detail      jsonb not null default '{}'::jsonb,

    occurred_at timestamptz not null default now()
);

create index on audit_entry (joint_id, occurred_at desc);
create index on audit_entry (project_id, occurred_at desc);

create rule audit_no_update as on update to audit_entry do instead nothing;
create rule audit_no_delete as on delete to audit_entry do instead nothing;


-- ---------------------------------------------------------------------------
-- Row-level security
-- ---------------------------------------------------------------------------
--
-- Access follows project membership. Enforcing it here rather than in
-- application code means a missed check in a handler cannot leak another
-- project's inspection data.
--
-- EVERY POLICY BELOW IS SELECT-ONLY, DELIBERATELY. With row-level security
-- enabled and no insert/update/delete policy, those commands are denied to
-- signed-in users; all writes go through the backend, which holds the service
-- key and bypasses RLS.
--
-- This is not an omission to fill in later. Letting a browser write directly
-- through Supabase's client would bypass the audit trail — and ADR-0008 makes
-- that trail the one thing in this database that cannot be rebuilt from
-- Drive. Every write also carries domain logic (version assignment, audit
-- entries, sheet generation) that has to run somewhere the client can't skip.
-- Adding write policies here would quietly make the audit trail optional.

alter table project       enable row level security;
alter table project_member enable row level security;
alter table joint         enable row level security;
alter table photo         enable row level security;
alter table extraction    enable row level security;
alter table sheet         enable row level security;
alter table merit_upload  enable row level security;
alter table claim         enable row level security;
alter table audit_entry   enable row level security;

create or replace function is_project_member(p uuid)
returns boolean
language sql
security definer
stable
as $$
    select exists (
        select 1 from project_member
        where project_id = p and operator_id = auth.uid()
    );
$$;

create policy project_visible on project
    for select using (is_project_member(id));

create policy membership_visible on project_member
    for select using (operator_id = auth.uid() or is_project_member(project_id));

create policy joint_visible on joint
    for select using (is_project_member(project_id));

-- The remaining tables inherit visibility through their joint. The service
-- account runs as the service role, which bypasses RLS entirely — that is how
-- unattended work reaches every project it has been granted in Drive.
create policy photo_visible on photo
    for select using (exists (
        select 1 from joint j where j.id = photo.joint_id and is_project_member(j.project_id)
    ));

create policy extraction_visible on extraction
    for select using (exists (
        select 1 from photo p join joint j on j.id = p.joint_id
        where p.id = extraction.photo_id and is_project_member(j.project_id)
    ));

create policy sheet_visible on sheet
    for select using (exists (
        select 1 from joint j where j.id = sheet.joint_id and is_project_member(j.project_id)
    ));

create policy merit_upload_visible on merit_upload
    for select using (exists (
        select 1 from joint j where j.id = merit_upload.joint_id and is_project_member(j.project_id)
    ));

create policy claim_visible on claim
    for select using (exists (
        select 1 from joint j where j.id = claim.joint_id and is_project_member(j.project_id)
    ));

create policy audit_visible on audit_entry
    for select using (project_id is not null and is_project_member(project_id));
