-- Vision-model requests made from single test mode, by whom.
--
-- Test mode is a scratchpad: what it reads is never saved to a project and
-- never enters the audit trail, which records the inspection and nothing
-- else. Its cost is still real, so each run is logged here against the
-- operator who made it and the project it was made from.
create table vision_spend (
    id          bigint generated always as identity primary key,
    project_id  uuid not null references project(id) on delete cascade,
    operator_id uuid not null references auth.users(id) on delete cascade,
    photos      integer not null check (photos > 0),
    vision_model text,
    spent_at    timestamptz not null default now()
);

create index vision_spend_operator on vision_spend (operator_id, spent_at desc);

-- No policy: written by the service only.
alter table vision_spend enable row level security;
