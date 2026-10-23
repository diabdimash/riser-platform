"""The seam to the database.

Same shape as the vision-model seam in ``lib/vision.py`` and for the same
reason: the core should be exercisable without the real thing behind
it. There, the real adapter talks to the vision API and a fake returns canned text.
Here, the real adapter talks to Postgres (``app/adapters/postgres.py``) and
a fake keeps rows in dictionaries (``tests/fakes/repository.py``).

What lives behind this interface is *persistence only*. Decisions — which
sheets a joint should produce, whether findings are complete, what counts as a
change — belong in the domain layer, not here. A repository method that starts
making judgements is a sign the judgement is in the wrong place.

The records below are deliberately plain: they carry what the service needs to
make decisions, not every column in the schema. A row's full shape is the
schema's business.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol

# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    riser_model: str
    autonomy: str = "assisted"

    # Where the project's joint folders live, and where generated
    # spreadsheets are filed. The second is resolved on first use — a
    # subfolder of the first, so access is inherited rather than granted
    # separately (see the schema).
    drive_folder_id: str | None = None
    output_drive_folder_id: str | None = None

    # The Merit site this project's joints are uploaded to. Nothing is
    # uploaded until it is set.
    merit_site_id: str | None = None

    # The project's own day: what a daily report covers, and when it is filed.
    report_timezone: str = "Etc/GMT+5"

    # Set when the work is done. A completed project stays readable; the
    # unattended pass leaves it alone.
    completed_at: datetime | None = None


@dataclass(frozen=True)
class Joint:
    id: str
    project_id: str
    short_number: str
    serial_number: str | None = None
    # The joint's Drive folder, once a pass has linked it. Joints are named
    # after their folders, but a folder keeps its id when renamed: this is
    # how a renamed folder is told from a new one.
    drive_folder_id: str | None = None
    # The folder's name as Drive last gave it. The joint's own number,
    # except while a rename waits for a person (in Merit, or the number is
    # another joint's).
    drive_folder_name: str | None = None
    # The folder is no longer in the project's folder (deleted, trashed,
    # moved away): the joint is kept and flagged.
    folder_missing: bool = False
    # Taken out of the project by an admin after its folder was removed on
    # purpose. Kept for its history; found by nothing but the Drive check.
    removed: bool = False
    # Other folders in the project's folder with the joint's number. The
    # joint keeps the folder it has; a person sorts out the others.
    folder_twins: int = 0


@dataclass(frozen=True)
class Photo:
    id: str
    joint_id: str
    filename: str | None = None
    drive_file_id: str | None = None
    type: str | None = None
    # Drive's content marker when last seen; what cached images are keyed on.
    drive_version: str | None = None
    # Gone from Drive when last looked. Only the Drive-id lookup reads it:
    # reconcile needs it to notice a photo coming back.
    removed: bool = False
    # Another photo of its type was chosen to count. Still in Drive and on
    # record; left out of findings, sheets and reading.
    set_aside: bool = False


@dataclass(frozen=True)
class ExtractionRecord:
    """One version of a photo's findings.

    ``source`` is 'vision_model' or 'operator'. Versions are assigned by the
    database, so this carries whatever came back rather than what was asked
    for.
    """

    id: str
    photo_id: str
    version: int
    source: str
    findings: dict
    photo_type: str | None = None
    raw_response: str | None = None
    operator_id: str | None = None
    vision_model: str | None = None
    created_at: datetime | None = None
    # The Drive content this describes: what the model read, or what the
    # operator was looking at. None on operator versions written before
    # they recorded it; JointRecord.read_from fills those in.
    drive_version: str | None = None


@dataclass(frozen=True)
class SheetRecord:
    id: str
    joint_id: str
    type: str
    content_hash: str
    built_from: list = field(default_factory=list)
    generated_by: str = "system"
    drive_file_id: str | None = None
    # Approval is recorded on the sheet, not inferred from anything else. A
    # null approver on an approved sheet means the system approved it
    # (Autonomous, no warnings); an unapproved sheet has no approved_at.
    approved_at: datetime | None = None
    approved_by: str | None = None
    # The joint number the sheet was built for: printed on it and in its file
    # name. Built for another number, it is out of date whatever it says.
    short_number: str | None = None


@dataclass(frozen=True)
class MeritUpload:
    """One attempt to send a joint to Merit.

    Written *before* anything is sent, and moved on as the attempt proceeds:

      pending    recorded; Merit may or may not have been written to yet
      saved      Merit accepted the inspection
      failed     Merit refused or could not be reached; ``inspection_id``,
                 if set, names a blank inspection left behind in Merit
      abandoned  an operator overrode a pending attempt whose outcome was
                 never learned (a crash mid-upload)

    The record exists before the send so that a crash cannot leave Merit
    holding an inspection this system has no memory of making.
    """

    id: str
    joint_id: str
    status: str
    riser_id: str
    sheets: list
    inspection_id: str | None = None
    payload: dict | None = None
    error: str | None = None
    uploaded_by: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class JointOverview:
    """One row of a project's dashboard: everything about a joint at a glance.

    Read in one query for the whole project. The dashboard refreshes every
    thirty seconds and a project can hold hundreds of joints; assembling this
    from per-joint reads would be thousands of round trips per refresh.
    """

    joint_id: str
    short_number: str
    serial_number: str | None
    photos: int  # photos on record, not removed
    photos_read: int  # of those, read at their current content
    photo_types: tuple  # types with findings, sorted
    edited: bool  # an operator has corrected something
    finding_count: int
    warning_count: int  # top-level and per-finding, as the gate counts
    max_condition: int | None
    sheet_types: tuple  # current sheet types, sorted
    all_approved: bool  # every current sheet approved
    merit_status: str | None  # latest upload attempt, if any
    claimed_by: str | None
    claimed_by_email: str | None = None
    # Of those, read at an earlier content: the photo was replaced in Drive
    # and its findings describe the one that was there before.
    photos_replaced: int = 0
    # The joint's Drive folder's name; another than the joint's number while
    # a rename waits for a person.
    folder_name: str | None = None
    # A current sheet still carries the number from before a rename.
    sheets_old_number: bool = False
    # Types with two or more photos counting: a person picks one.
    duplicate_types: tuple = ()
    # Photos read without a type being found.
    untyped: int = 0
    folder_twins: int = 0
    # The joint's Drive folder is gone from the project's folder.
    folder_missing: bool = False


@dataclass(frozen=True)
class ProjectConfig:
    """The project config file as last read from Drive (``<name>_config.xlsx``).

    ``serials`` is the joint dictionary with short numbers as written in the
    file. ``read_at`` is when the file was last downloaded and read,
    ``checked_at`` when Drive was last asked whether it had changed.
    ``error`` says why the file could not be used, while the last good
    dictionary stays in force.
    """

    project_id: str
    drive_file_id: str | None = None
    file_name: str | None = None
    drive_version: str | None = None
    read_at: datetime | None = None
    error: str | None = None
    riser_model: str | None = None
    merit_site_id: str | None = None
    serials: dict = field(default_factory=dict)
    checked_at: datetime | None = None
    # The header block: project code, client, rig, inspectors.
    header: dict = field(default_factory=dict)


@dataclass(frozen=True)
class DailyReport:
    """A daily report filed in the project's Drive folder.

    ``generated_by`` None: the automatic report at 18:00 project time.
    """

    id: str
    project_id: str
    report_date: date
    drive_file_id: str
    file_name: str
    content_hash: str
    generated_at: datetime | None = None
    generated_by: str | None = None


@dataclass(frozen=True)
class ProjectSync:
    """How the automatic pass last got on with the project's Drive folder.

    ``tried_at`` is the last pass, whether or not it worked; ``error`` why
    it did not, None when it did. ``succeeded_at`` is the last pass that
    worked, so a failing project can say how stale its picture is.
    """

    tried_at: datetime | None = None
    error: str | None = None
    succeeded_at: datetime | None = None
    # Photo file names in the project's own folder, outside any joint
    # folder, as the last check found them. Not read.
    loose_photos: tuple = ()


class UploadInProgress(Exception):
    """Another upload of this joint is pending. Raised by the repository,
    which is the only place that can see it atomically."""


class Repository(Protocol):
    """Everything the core needs to persist or read back."""

    def transaction(self):
        """Group writes so they land together or not at all.

        This exists for the audit trail. ADR-0008 makes it the one thing in
        the database that cannot be rebuilt from Drive — so a change that
        happens without its audit entry is unrecoverable, and a crash between
        the two writes is enough to cause that. Inside a transaction the pair
        either both commit or both roll back.

        Re-entrant: a nested call joins the transaction already in progress
        rather than starting a second one, so a service function can be called
        from another without either having to know.
        """
        ...

    # -- projects and joints ------------------------------------------------

    def get_project(self, project_id: str) -> Project | None: ...

    def get_or_create_joint(self, project_id: str, short_number: str) -> Joint:
        """Joints appear when their first photo does, so this is upsert-shaped.

        A joint may also be created ahead of time by loading a project's joint
        dictionary — in which case this finds the existing row and leaves its
        serial number alone.
        """
        ...

    def project_access(self, project_id: str, operator_id: str):
        """``(project, role)`` in one read; ``None`` if no such project.

        ``role`` is None when the operator is not a member. Every guarded
        request asks this first, so it is one round trip, not two.
        """
        ...

    def member_role(self, project_id: str, operator_id: str) -> str | None:
        """This operator's role in this project, or None if not a member.

        The backend connects as the service role and therefore bypasses
        row-level security, so this is the only thing standing between one
        customer's inspection records and another's. See app/access.py.
        """
        ...

    def project_members(self, project_id: str) -> list:
        """``[{"operator_id", "email", "role"}]`` for everyone in the project."""
        ...

    def remove_member(self, project_id: str, operator_id: str) -> None: ...

    def project_for_folder(self, drive_folder_id: str) -> Project | None:
        """The project whose Drive folder this is, completed or not."""
        ...

    def set_project_autonomy(self, project_id: str, autonomy: str) -> None: ...

    def set_project_timezone(self, project_id: str, timezone: str) -> None: ...

    def set_project_completed(self, project_id: str, completed_at: datetime | None) -> None:
        """Mark the project completed at that moment, or reopen it with None."""
        ...

    def project_latest_extractions(self, project_id: str) -> dict:
        """``{joint_id: {photo_type: ExtractionRecord}}`` for the whole project,
        in one read: what :meth:`latest_extractions` gives one joint."""
        ...

    def recent_audit(self, project_id: str, limit: int, skip: tuple = ()) -> list:
        """The project's newest audit entries first, leaving out ``skip`` events."""
        ...

    def latest_entry(self, project_id: str | None = None) -> int:
        """The number of the newest audit entry, in the project or at all; 0
        when there is none. Entries are numbered in the order they were made,
        so this is where "after what this page showed" starts."""
        ...

    def audit_after(
        self, project_id: str, after: int, events: tuple, joint_id: str | None = None
    ) -> list:
        """The project's entries of these kinds numbered after ``after``,
        oldest first; on one joint when given."""
        ...

    def audit_since(self, project_id: str, since: datetime, events: tuple | None = None) -> list:
        """The project's audit entries from ``since`` on, oldest first; only
        ``events`` when given. What a day or a fortnight of work is counted from."""
        ...

    def joint_last_change(self, project_id: str, skip: tuple = ()) -> dict:
        """``{joint_id: when}``: each joint's newest audit entry, leaving out
        ``skip`` events."""
        ...

    def add_daily_report(
        self,
        project_id: str,
        report_date: date,
        drive_file_id: str,
        file_name: str,
        content_hash: str,
        generated_by: str | None = None,
    ) -> DailyReport: ...

    def log_vision_spend(
        self, project_id: str, operator_id: str, photos: int, vision_model: str | None
    ) -> None:
        """Record vision requests made outside the inspection record (test mode).
        Bookkeeping of cost, not part of the audit trail."""
        ...

    def daily_reports(self, project_id: str, limit: int = 60) -> list:
        """The project's daily reports, newest first."""
        ...

    def get_project_config(self, project_id: str) -> ProjectConfig | None:
        """What was last read from the project's config file, if anything."""
        ...

    def save_project_config(self, config: ProjectConfig) -> None:
        """Replace what is known of the project's config file. Bookkeeping, like
        the reconcile token: the changes it leads to are audited where made."""
        ...

    def add_member(self, project_id: str, operator_id: str, role: str) -> None:
        """Make the operator a member with this role, or change their role.

        The role is required: there is no safe default to fall back on, and
        a membership created without a decision about it is the kind of
        access nobody remembers granting.
        """
        ...

    def is_system_admin(self, operator_id: str) -> bool: ...

    def add_system_admin(self, operator_id: str) -> None: ...

    def projects_for(self, operator_id: str) -> list:
        """``[(Project, role)]`` — every active project this operator is in."""
        ...

    def joint_overview(self, project_id: str) -> list:
        """A :class:`JointOverview` per joint, ordered by short number."""
        ...

    def create_project(
        self,
        name: str,
        riser_model: str,
        autonomy: str = "assisted",
        drive_folder_id: str | None = None,
        output_drive_folder_id: str | None = None,
        merit_site_id: str | None = None,
    ) -> Project: ...

    def emails_for(self, operator_ids: list) -> dict:
        """``{operator_id: email}`` for showing people by name, not id."""
        ...

    def operator_id_for_email(self, email: str) -> str | None:
        """The Supabase auth user with this email, if there is one.

        Operators are created by Supabase Auth, not by this system; this is
        how an administrator names one without knowing their id.
        """
        ...

    def list_joints(self, project_id: str, include_removed: bool = False) -> list:
        """Every joint in the project, for the review queue. With
        ``include_removed``, also the ones taken out of it: the Drive check
        needs them, to bring one back when its folder returns."""
        ...

    def set_joint_folder_missing(self, joint_id: str, missing: bool) -> None:
        """The joint's folder has gone from the project's folder, or is back."""
        ...

    def set_joint_folder_twins(self, joint_id: str, twins: int) -> None:
        """How many other folders in the project's folder have its number."""
        ...

    def set_joint_removed(self, joint_id: str, removed: bool) -> None:
        """Take the joint out of the project, or bring it back. Nothing is
        deleted: its history is the one record Drive cannot give back."""
        ...

    def set_photo_aside(self, photo_id: str, aside: bool) -> None:
        """Set a photo aside, or count it again."""
        ...

    def find_joint(self, project_id: str, short_number: str) -> Joint | None:
        """The joint, if it exists. Never creates one.

        Reads must not create: a page asked about a joint that does not exist
        answers "not found" rather than leaving an empty joint behind.
        """
        ...

    def get_joint(self, joint_id: str) -> Joint | None: ...

    def photos_for(self, joint_id: str) -> list:
        """The joint's photos still in Drive, oldest first."""
        ...

    def set_joint_folder(
        self, joint_id: str, folder_id: str | None, folder_name: str | None = None
    ) -> None:
        """Link the joint to its Drive folder, with the folder's name, or unlink it."""
        ...

    def joint_renamed_from(self, project_id: str, short_number: str) -> str | None:
        """The id of the joint last renamed away from this number, if any:
        where a link or a bookmark to the old number should go."""
        ...

    def rename_joint(self, joint_id: str, short_number: str) -> None:
        """The joint's folder was renamed in Drive; the joint follows it.

        Everything hangs off the joint's id, so photos, findings, sheets and
        uploads stay with it. The caller makes sure no other joint in the
        project has the name already.
        """
        ...

    # -- claims -------------------------------------------------------------

    def get_claim(self, joint_id: str):
        """The live claim on a joint, or None. Expired claims read as None."""
        ...

    def set_claim(self, joint_id: str, operator_id: str, hours: int = 8):
        """Claim a joint for an operator, replacing any expired claim.

        Returns the claim now in force — which may belong to somebody else, in
        which case the caller did not get it. Advisory, not a lock: two people
        working one joint is out of scope, and refusing outright would imply a
        conflict story this system does not have.
        """
        ...

    def release_claim(self, joint_id: str, operator_id: str) -> bool:
        """Give up a claim. False if it was not this operator's to release."""
        ...

    # -- photos and findings ------------------------------------------------

    def add_photo(
        self,
        joint_id: str,
        filename: str | None = None,
        drive_file_id: str | None = None,
    ) -> Photo: ...

    def add_extraction(
        self,
        photo_id: str,
        source: str,
        findings: dict,
        photo_type: str | None = None,
        raw_response: str | None = None,
        operator_id: str | None = None,
        vision_model: str | None = None,
        drive_version: str | None = None,
    ) -> ExtractionRecord:
        """Append a version. Never updates an existing one — see ADR-0008.

        ``drive_version`` is the content marker of the file that was read, and
        is what takes a replaced photo back into the work queue.
        """
        ...

    # -- reconcile ----------------------------------------------------------

    def known_drive_ids(self, drive_file_ids: list) -> set:
        """Which of these Drive files are photos on record, in one read."""
        ...

    def get_photo_by_drive_id(self, drive_file_id: str) -> Photo | None:
        """The photo a Drive file corresponds to, if we have seen it.

        This is the lookup that makes the identity decision pay: a renamed
        file still finds its row, because the id did not change.
        """
        ...

    def set_photo_drive_state(
        self,
        photo_id: str,
        drive_version: str | None = None,
        filename: str | None = None,
        removed: bool = False,
    ) -> None:
        """Record what Drive now says about a photo we already know."""
        ...

    def place_photo(self, photo_id: str, joint_id: str) -> None:
        """The photo is in this joint's Drive folder now: on this joint, and
        not removed. For a photo moved between joint folders, or back from
        the trash."""
        ...

    def drive_check_lock(self, project_id: str, min_age_seconds: int = 0):
        """A context manager: whether this caller has the project for one
        Drive check, held until the block leaves.

        False when another check holds it, or when one finished less than
        ``min_age_seconds`` ago: a dashboard opened by five people at once
        needs one check, not five. Held for exactly as long as the check
        runs, however long that is, and gone with it if it crashes.
        """
        ...

    def set_project_sync(
        self,
        project_id: str,
        drive_change_token: str | None,
        error: str | None = None,
    ) -> None: ...

    def list_active_projects(self) -> list:
        """Every project not completed. What the unattended pass iterates."""
        ...

    def audit_for_project(self, project_id: str) -> list:
        """The project's whole trail, oldest first. Feeds the off-site copy."""
        ...

    def get_project_sync(self, project_id: str) -> str | None:
        """The Drive change token stored by the last reconcile, or None.

        None means the project has never been reconciled, which is what sends
        a pass down the full-walk path. Reading this through anything but the
        protocol is how a pass ends up walking every project every night.
        """
        ...

    def project_sync_status(self, project_id: str) -> ProjectSync:
        """The last pass's time and error, and when one last worked."""
        ...

    def set_project_loose_photos(self, project_id: str, names: list) -> None:
        """Photos found in the project's own folder, outside any joint folder."""
        ...

    def get_photo(self, photo_id: str) -> Photo | None: ...

    def get_photo_drive_version(self, photo_id: str) -> str | None:
        """The content checksum recorded for a photo when last seen in Drive.

        Comparing against this is what tells a replaced photo from an untouched
        one. If it reads as None for a photo that has one, every photo looks
        replaced and the vision model is paid to re-read all of them.
        """
        ...

    def approve_sheets(self, sheet_ids: list, approver_id: str | None = None) -> int:
        """Mark exactly these sheets approved. Returns how many changed.

        By id, not "the joint's current sheets": the unattended pass can
        regenerate a joint while an operator is looking at it, and approving
        whatever is newest at that moment would approve sheets nobody saw.

        ``approver_id`` None means the system approved them unattended, which
        only happens in an Autonomous project for a joint with no warnings
        (ADR-0009). That distinction is recorded, not inferred.
        """
        ...

    # -- Merit --------------------------------------------------------------

    def set_project_merit_site(self, project_id: str, site_id: str) -> None: ...

    def set_joint_serial(self, joint_id: str, serial_number: str | None) -> None:
        """The manufacturer's serial — what Merit matches the joint on. None
        when nothing gives one for the joint's number."""
        ...

    def merit_uploads_for(self, joint_id: str) -> list:
        """Every upload attempt for the joint, oldest first."""
        ...

    def project_merit_uploads(self, project_id: str) -> list:
        """Every upload attempt in the project, oldest first, without payloads.

        For listing; a joint's own attempts, payload included, come from
        :meth:`merit_uploads_for`.
        """
        ...

    def start_merit_upload(
        self, joint_id: str, riser_id: str, sheets: list, uploaded_by: str | None = None
    ) -> MeritUpload:
        """Record an attempt as pending, before anything is sent.

        Raises :class:`UploadInProgress` if one is already pending for the
        joint. Postgres enforces that with a partial unique index, so two
        operators pressing upload at once cannot both get through.
        """
        ...

    def set_merit_inspection(self, upload_id: str, inspection_id: str) -> None:
        """The id Merit assigned, recorded the moment it is known."""
        ...

    def finish_merit_upload(
        self, upload_id: str, status: str, payload: dict | None = None, error: str | None = None
    ) -> None:
        """Move a pending attempt to saved, failed or abandoned."""
        ...

    def set_project_folder(
        self, project_id: str, drive_folder_id: str, output_drive_folder_id: str | None
    ) -> None:
        """Point the project at another Drive folder.

        Its change token and reconcile error belong to the old folder, so
        both go: the next pass walks the new folder in full.
        """
        ...

    def set_project_output_folder(self, project_id: str, folder_id: str) -> None:
        """Remember the output subfolder once it has been resolved.

        Stored rather than looked up each time so a rename cannot split
        output across two folders, and so the id survives the name.
        """
        ...

    def pending_extraction(self, project_id: str) -> list:
        """Photo ids in this project with no reading of their current content.

        The work queue, and deliberately a question about *state* rather than
        about recent events. A queue accumulated from reconcile results would
        lose any photo whose discovery pass crashed, or whose extraction failed
        after being dequeued — and nothing would ever mention it again, because
        an unchanged file produces no further change events.

        Asking what lacks findings has no such gap: a photo stays in the answer
        until it actually has some.

        "Current content" is the other half. A photo replaced on Drive keeps
        its id, so "has it ever been read" would answer yes forever and the
        old findings would stand. A photo is owed a reading until the vision
        model has read the Drive version it has now. An operator's edit does
        not count — it revises a reading, it is not one.
        """
        ...

    def latest_extractions(self, joint_id: str) -> dict:
        """``{photo_type: ExtractionRecord}`` — the current findings per photo type.

        Only the highest version of each photo, and only photos whose type is
        known. A joint with two BOX photos keeps the most recently extracted
        one, which matches what the old application did.
        """
        ...

    # -- output -------------------------------------------------------------

    def add_sheet(
        self,
        joint_id: str,
        sheet_type: str,
        content_hash: str,
        built_from: list,
        generated_by: str = "system",
        generator_id: str | None = None,
        drive_file_id: str | None = None,
        short_number: str | None = None,
    ) -> SheetRecord:
        """Record a spreadsheet that was produced.

        ``drive_file_id`` is where it was filed, and is written only after the
        upload succeeds — a row claiming a file that does not exist is worse
        than a file nothing points at, because the audit trail repeats the
        claim (ADR-0011). ``short_number`` is the joint number it was built
        for.
        """
        ...

    # -- reading the trail back ---------------------------------------------

    def extraction_history(self, joint_id: str) -> list:
        """Every version of every photo's findings, oldest first.

        The answer to "what did the model originally say, and who changed it"
        — not a summary of it. Nothing here is ever rewritten, so this is a
        complete account rather than a best effort.
        """
        ...

    def sheets_for(self, joint_id: str) -> list: ...

    def audit_for(self, joint_id: str) -> list: ...

    # -- what each person has seen ------------------------------------------
    #
    # A change is new for a person when it happened after their joining the
    # project, and is numbered after the last entry they were shown on the
    # joint and after their last "Mark all seen". The changes themselves are
    # audit entries; numbers, not times, so no two clocks need to agree.

    def mark_joint_seen(self, operator_id: str, joint_id: str, entry: int) -> None:
        """They opened the joint and were shown it up to audit entry
        ``entry``, now. Never moves back."""
        ...

    def mark_all_seen(self, operator_id: str, entry: int) -> None:
        """Everything up to audit entry ``entry`` is seen. Never moves back."""
        ...

    def joint_seen_at(self, operator_id: str, joint_id: str) -> datetime | None:
        """When they last opened the joint, if ever."""
        ...

    def unseen_changes(
        self,
        operator_id: str,
        events: tuple,
        project_id: str | None = None,
        joint_id: str | None = None,
        limit: int = 100,
    ) -> list:
        """Audit entries of these kinds new for the person, newest first.

        From their projects not completed, each with ``project_name``, the
        project's ``report_timezone`` and the joint's ``short_number`` beside
        the entry's own fields.
        """
        ...

    def sync_errors_for(self, operator_id: str) -> list:
        """``(project_id, project_name, error, tried_at)`` for each of their
        projects not completed whose last Drive check failed."""
        ...

    def add_audit(
        self,
        event: str,
        actor: str,
        project_id: str | None = None,
        joint_id: str | None = None,
        operator_id: str | None = None,
        detail: dict | None = None,
    ) -> None:
        """Record something that happened. Append-only; never fails silently
        in a way that loses the entry — see ADR-0008."""
        ...
