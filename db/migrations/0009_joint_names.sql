-- A joint's number is its Drive folder's name. Two facts follow it around
-- when the folder is renamed.

-- The folder's name as Drive last gave it. Equal to the joint's number,
-- except while a rename is held for a person: the joint is already in
-- Merit, or another joint has the new number already.
alter table joint add column drive_folder_name text;
update joint set drive_folder_name = short_number where drive_folder_id is not null;

-- The joint number a sheet was built for: it is printed on the sheet and
-- in its file name. A sheet built for another number is out of date, even
-- from the same findings. Existing sheets were built for the number their
-- joint has now.
alter table sheet add column short_number text;
update sheet s set short_number = j.short_number from joint j where j.id = s.joint_id;
