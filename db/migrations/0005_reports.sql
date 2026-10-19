-- Reports (interface phase 5).

-- The day a daily report covers, and the 18:00 it is filed at, are the
-- project's own. The default is UTC-5 all year (no daylight saving), the
-- convention Merit dates inspections by. An IANA zone name; note the
-- inverted sign of the Etc/ zones: Etc/GMT+5 is five hours behind UTC.
alter table project add column report_timezone text not null default 'Etc/GMT+5';

-- The config file's header block (project code, client, rig, inspectors),
-- which heads the daily report as it did the desktop app's.
alter table project_config add column header jsonb not null default '{}'::jsonb;

-- Every daily report filed. The file is in the project's Drive folder
-- (_reports); this is the index the Reports page lists, and what the hourly
-- pass asks to know whether today's report is still to be filed.
create table daily_report (
    id            uuid primary key default gen_random_uuid(),
    project_id    uuid not null references project(id) on delete cascade,
    -- The project-local day it covers.
    report_date   date not null,
    drive_file_id text not null,
    file_name     text not null,
    content_hash  text not null,
    generated_at  timestamptz not null default now(),
    -- Null: the automatic 18:00 report. Otherwise who pressed Generate now.
    generated_by  uuid references auth.users(id)
);

create index daily_report_project on daily_report (project_id, generated_at desc);

-- No policy: read and written by the service only.
alter table daily_report enable row level security;
