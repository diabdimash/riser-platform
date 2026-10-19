-- The project config file, as last read from the project's Drive folder.
--
-- The desktop app kept each project's settings and joint dictionary in a
-- spreadsheet beside the joint folders (<name>_config.xlsx), and teams still
-- maintain it there. That file is the source of the serial numbers: it is
-- checked whenever the project is used, and re-read only when Drive reports
-- a new version — which is what drive_version is for.
--
-- The dictionary is kept, not just applied once, so a joint whose folder
-- appears after the file was read still gets its serial without the file
-- being fetched again.
create table project_config (
    project_id    uuid primary key references project(id) on delete cascade,
    drive_file_id text,
    file_name     text,
    drive_version text,
    read_at       timestamptz not null default now(),
    -- Why the file could not be used, if it could not: unreadable, two
    -- config files, a file for another riser model. The last good
    -- dictionary stays in force meanwhile.
    error         text,
    riser_model   text,
    -- The Merit site the file names. Applied only to a project with none;
    -- a different one is shown to an admin rather than switched to, since it
    -- decides where client-visible inspections are created.
    merit_site_id text,
    serials       jsonb not null default '{}'::jsonb
);

-- No policy: read and written by the service only, like system_admin.
alter table project_config enable row level security;
