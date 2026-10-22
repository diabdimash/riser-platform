-- What each person has seen, so the app can say what changed since.
--
-- Nothing about the changes themselves is stored here: they are the audit
-- trail's entries already. A change is new for a person when it happened
-- after the latest of: their joining the project, their last opening the
-- joint, and their last "Mark all seen".
create table joint_seen (
    operator_id uuid        not null references auth.users(id) on delete cascade,
    joint_id    uuid        not null references joint(id) on delete cascade,
    seen_at     timestamptz not null,
    primary key (operator_id, joint_id)
);

create table operator_notice (
    operator_id uuid        primary key references auth.users(id) on delete cascade,
    cleared_at  timestamptz not null
);

-- No policy: written and read by the service only.
alter table joint_seen      enable row level security;
alter table operator_notice enable row level security;

-- One Drive check per project at a time. The scheduled check and someone
-- opening the dashboard can start together; both are safe to repeat, but
-- they would race on the stored change token. A check claims the project
-- until this time and releases it when done; a crashed one expires.
alter table project add column drive_check_until timestamptz;
