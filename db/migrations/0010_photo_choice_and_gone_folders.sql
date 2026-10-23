-- Two photos read as the same type: a person picks the one that counts, and
-- the other is set aside. It stays in Drive and on the record, and is left
-- out of the findings, the sheets and the reading queue.
alter table photo add column set_aside_at timestamptz;

-- The joint's Drive folder is no longer in the project's folder: deleted,
-- trashed, renamed to be skipped, or moved elsewhere. Kept, and flagged.
alter table joint add column folder_missing_at timestamptz;

-- Taken out of the project by a project admin, after its folder was removed
-- on purpose. Not deleted: its history is the one record that cannot be
-- rebuilt from Drive (ADR-0008). A folder of that name coming back brings
-- the joint back with it.
alter table joint add column removed_at timestamptz;

-- Photos lying in the project's own folder, outside any joint folder, as the
-- last Drive check found them. They are not read; the dashboard names them.
alter table project add column loose_photos text[] not null default '{}';
