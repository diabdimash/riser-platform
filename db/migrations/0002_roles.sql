-- Roles (ADR-0014).
--
-- Per project, because one person can review on one rig and only edit on
-- another. Each role includes the ones before it:
--
--   viewer    sees everything, changes nothing
--   editor    claims joints, corrects findings, rebuilds sheets
--   reviewer  approves joints, uploads to Merit
--   admin     project settings, members and their roles
--
-- Enforced in the service layer, like membership: the backend connects as the
-- service role and row-level security does not apply to it (ADR-0006).

create type project_role as enum ('viewer', 'editor', 'reviewer', 'admin');

-- Existing members keep the access they had, which was everything; new
-- memberships must name a role, and the application always does.
alter table project_member add column role project_role not null default 'admin';
alter table project_member alter column role drop default;


-- Company-wide: creates projects and appoints their admins. Deliberately a
-- table of its own rather than a role on a project, because it is not about
-- any one project.
create table system_admin (
    operator_id uuid primary key references auth.users(id) on delete cascade,
    granted_at  timestamptz not null default now()
);

-- No policy: nothing in a browser may read or change who the system admins
-- are. The service role is unaffected.
alter table system_admin enable row level security;
