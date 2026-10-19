-- A project is completed, not archived: the work on the rig is done.
--
-- A completed project stays readable in full — its joints, sheets, reports
-- and history are the record of an inspection — but the unattended pass no
-- longer works on it. Reopening it clears the date. Nothing set the old
-- column, so nothing changes for existing projects.
alter table project rename column archived_at to completed_at;
