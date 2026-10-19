-- When the config file was last checked, as distinct from last read.
--
-- A check lists the project folder; a read downloads the file, and happens
-- only when Drive reports a new version. Pages check at most once a minute
-- per project (ADR-0017), so opening joint after joint does not ask Drive
-- the same question each time; an upload always checks.
alter table project_config add column checked_at timestamptz;

-- read_at is now set only when the file is actually read.
alter table project_config alter column read_at drop default;
alter table project_config alter column read_at drop not null;
