-- What the review of the Drive work found, in the schema.

-- When a Drive check last worked. It was read from the audit trail, which
-- meant every check, even one that found nothing, wrote an entry there: 288
-- a day per project once checks run every five minutes, all of them read by
-- every search for what is new. Kept on the project, the trail holds only
-- what happened.
alter table project add column last_succeeded_at timestamptz;
update project p set last_succeeded_at = (
    select max(a.occurred_at) from audit_entry a
    where a.project_id = p.id and a.event = 'project.reconciled'
);

-- What a person has seen, by the trail's own numbering rather than by time:
-- the page's clock and the database's never have to agree. The entry is the
-- last one the page showed; anything numbered after it is new for them.
-- seen_at stays, to say when: "since you last opened J18 (Tue 14:02)".
alter table joint_seen add column seen_entry bigint not null default 0;
update joint_seen s set seen_entry = coalesce(
    (select max(a.id) from audit_entry a where a.occurred_at <= s.seen_at), 0
);

alter table operator_notice add column cleared_entry bigint not null default 0;
update operator_notice o set cleared_entry = coalesce(
    (select max(a.id) from audit_entry a where a.occurred_at <= o.cleared_at), 0
);
alter table operator_notice drop column cleared_at;

-- For finding what is new: a project's entries after a number.
create index on audit_entry (project_id, id);

-- One Drive check at a time is now a Postgres advisory lock, held on the
-- check's own connection for exactly as long as it runs: it cannot expire
-- under a long check, and only its holder can release it.
alter table project drop column drive_check_until;

-- A number belongs to one joint in the project at a time, among those still
-- in it: a joint taken out of the project frees its number.
do $$
declare c text;
begin
    select conname into c from pg_constraint
    where conrelid = 'joint'::regclass and contype = 'u'
      and pg_get_constraintdef(oid) = 'UNIQUE (project_id, short_number)';
    if c is not null then
        execute format('alter table joint drop constraint %I', c);
    end if;
end $$;
create unique index joint_short_number_in_project
    on joint (project_id, short_number) where removed_at is null;

-- More than one folder in the project's folder with the joint's number. The
-- joint keeps the folder it had; a person sorts out the others.
alter table joint add column folder_twins integer not null default 0;
