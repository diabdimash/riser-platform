"""The Postgres repository against a real database. Skipped unless asked for.

    RISER_LIVE_DB=1 python -m pytest tests/test_postgres_live.py -q

Everything runs inside one transaction that is rolled back at the end, so it
can be pointed at a shared test database and leaves nothing behind. It needs
one Supabase auth user to exist, because memberships, claims and approvals
reference auth.users.

This is the check the rest of the suite cannot make: the fake is written to
mirror the schema, and this is where that claim is tested.
"""

import os
import pathlib

import pytest

if not os.environ.get("RISER_LIVE_DB"):
    pytest.skip("live database tests run only with RISER_LIVE_DB=1", allow_module_level=True)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(pathlib.Path(__file__).resolve().parent.parent / ".env")

from psycopg.errors import UniqueViolation  # noqa: E402

from app.adapters.postgres import PostgresRepository  # noqa: E402
from app.inspection.joint import JointRecord  # noqa: E402
from app.repository import UploadInProgress  # noqa: E402


class _Rollback(Exception):
    pass


@pytest.fixture
def repo():
    """A repository whose every write is undone when the test ends."""
    r = PostgresRepository.from_env()
    holder = {}

    def run(body):
        try:
            with r.transaction():
                holder["result"] = body(r)
                raise _Rollback
        except _Rollback:
            pass
        return holder.get("result")

    r.run_and_roll_back = run
    return r


def _a_user(repo):
    with repo._conn() as con:  # test-only reach-in
        row = con.execute("select id from auth.users limit 1").fetchone()
    if row is None:
        pytest.skip("needs one Supabase auth user")
    return str(row[0])


def test_the_whole_repository_round_trips(repo):
    user = _a_user(repo)
    seen = {}

    def body(r):
        # projects, members, joints
        p = r.create_project("live-test", "HMF", drive_folder_id="live-test-folder")
        assert r.get_project(p.id).riser_model == "HMF"
        assert p.id in {x.id for x in r.list_active_projects()}
        r.add_member(p.id, user, "editor")
        assert r.member_role(p.id, user) == "editor"
        r.add_member(p.id, user, "reviewer")  # changes the role
        assert r.member_role(p.id, user) == "reviewer"
        assert (p.id, "reviewer") in {(x.id, role) for x, role in r.projects_for(user)}
        r.add_system_admin(user)
        assert r.is_system_admin(user)
        assert r.find_joint(p.id, "J17") is None  # reads never create
        j = r.get_or_create_joint(p.id, "J17")
        assert r.get_or_create_joint(p.id, "J17").id == j.id
        assert r.find_joint(p.id, "J17").id == j.id
        assert r.get_joint(j.id).short_number == "J17"
        r.set_joint_serial(j.id, "SER-17")
        assert r.list_joints(p.id)[0].serial_number == "SER-17"

        # reconcile state
        assert r.get_project_sync(p.id) is None
        assert r.project_sync_status(p.id).succeeded_at is None
        r.set_project_sync(p.id, "token-1")
        assert r.get_project_sync(p.id) == "token-1"
        r.set_project_sync(p.id, "token-1", error="folder gone")
        status = r.project_sync_status(p.id)
        assert status.tried_at is not None and status.error == "folder gone"
        assert status.succeeded_at is not None  # kept from the check that worked
        r.set_project_sync(p.id, "token-1")
        assert r.project_sync_status(p.id).error is None
        ph = r.add_photo(j.id, filename="box.jpg", drive_file_id="drive-file-1")
        assert r.add_photo(j.id, filename="box.jpg", drive_file_id="drive-file-1").id == ph.id
        r.set_photo_drive_state(ph.id, drive_version="md5-a", filename="box.jpg")
        assert r.get_photo_drive_version(ph.id) == "md5-a"
        assert r.get_photo_by_drive_id("drive-file-1").id == ph.id
        assert r.get_photo(ph.id).joint_id == j.id
        assert [x.id for x in r.photos_for(j.id)] == [ph.id]
        assert r.photos_for(j.id)[0].drive_version == "md5-a"
        project, role = r.project_access(p.id, user)
        assert project.id == p.id and role == "reviewer"
        assert r.project_access(p.id, "00000000-0000-0000-0000-000000000000")[1] is None
        assert r.pending_extraction(p.id) == [ph.id]

        # extraction: versions from the trigger, enum spelling, the queue rule
        e1 = r.add_extraction(
            ph.id,
            "vision_model",
            {"findings": [], "warnings": []},
            photo_type="RH BOX",
            raw_response="{}",
            vision_model="m",
            drive_version="md5-a",
        )
        assert e1.version == 1
        assert r.pending_extraction(p.id) == []
        e2 = r.add_extraction(
            ph.id,
            "operator",
            {"findings": [], "warnings": []},
            photo_type="RH BOX",
            operator_id=user,
        )
        assert e2.version == 2
        assert r.latest_extractions(j.id)["RH BOX"].id == e2.id
        # An operator retyping the photo moves it to the other type.
        e3 = r.add_extraction(
            ph.id,
            "operator",
            {"findings": [], "warnings": []},
            photo_type="RH PIN",
            operator_id=user,
        )
        assert set(r.latest_extractions(j.id)) == {"RH PIN"}
        assert r.latest_extractions(j.id)["RH PIN"].id == e3.id
        assert r.get_photo(ph.id).type == "RH PIN"
        assert [x.version for x in r.extraction_history(j.id)] == [1, 2, 3]
        r.set_photo_drive_state(ph.id, drive_version="md5-b")
        assert r.pending_extraction(p.id) == [ph.id]  # replaced -> owed a read
        # The operator versions above recorded no Drive version: they describe
        # what the reading they corrected did, so the photo counts as replaced.
        assert r.joint_overview(p.id)[0].photos_replaced == 1
        # A person keeping the findings for the new photo settles it.
        e4 = r.add_extraction(
            ph.id,
            "operator",
            {"findings": [], "warnings": []},
            photo_type="RH PIN",
            operator_id=user,
            drive_version="md5-b",
        )
        assert r.latest_extractions(j.id)["RH PIN"].drive_version == "md5-b"
        assert r.extraction_history(j.id)[-1].id == e4.id
        assert r.extraction_history(j.id)[-1].drive_version == "md5-b"
        assert r.project_latest_extractions(p.id)[j.id]["RH PIN"].drive_version == "md5-b"
        assert r.pending_extraction(p.id) == []
        assert r.joint_overview(p.id)[0].photos_replaced == 0
        assert JointRecord(r, j).replaced_types == []

        # sheets and approval by id
        s = r.add_sheet(
            j.id,
            "BOX",
            "a" * 64,
            [{"photo_type": "RH BOX", "extraction_id": e2.id, "version": 2}],
            drive_file_id="drive-sheet-1",
        )
        assert r.approve_sheets([s.id], user) == 1
        assert r.approve_sheets([s.id], user) == 0  # already approved
        [stored] = r.sheets_for(j.id)
        assert stored.approved_by == user and stored.approved_at is not None
        assert JointRecord(r, j).sheets["BOX"].id == s.id
        r.set_project_output_folder(p.id, "out-folder")
        assert r.get_project(p.id).output_drive_folder_id == "out-folder"

        # claims
        assert r.set_claim(j.id, user)["operator_id"] == user
        assert r.get_claim(j.id)["operator_id"] == user
        r.release_claim(j.id, user)
        assert r.get_claim(j.id) is None

        # Merit
        r.set_project_merit_site(p.id, "site-1")
        assert r.get_project(p.id).merit_site_id == "site-1"
        u = r.start_merit_upload(j.id, "riser-1", [{"sheet_id": s.id}], user)
        assert u.status == "pending"
        r.set_merit_inspection(u.id, "insp-1")
        r.finish_merit_upload(u.id, "saved", payload={"data": {}})
        [done] = r.merit_uploads_for(j.id)
        assert (done.status, done.inspection_id, done.payload) == ("saved", "insp-1", {"data": {}})

        # audit
        r.add_audit(
            "live.test",
            "operator",
            project_id=p.id,
            joint_id=j.id,
            operator_id=user,
            detail={"ok": True},
        )
        assert r.audit_for(j.id)[-1]["event"] == "live.test"
        since = r.audit_for(j.id)[-1]["occurred_at"]
        assert [e["event"] for e in r.audit_since(p.id, since, events=("live.test",))] == [
            "live.test"
        ]
        assert r.audit_since(p.id, since, events=("no.such.event",)) == []
        assert "live.test" in {e["event"] for e in r.audit_since(p.id, since)}
        assert r.joint_last_change(p.id)[j.id] >= since
        assert j.id not in r.joint_last_change(p.id, skip=("live.test",)) or (
            r.joint_last_change(p.id, skip=("live.test",))[j.id] <= since
        )
        assert r.audit_for_project(p.id)[-1]["detail"] == {"ok": True}
        assert r.operator_id_for_email("nobody-at-all@example.invalid") is None
        assert set(r.emails_for([user])) == {user}
        assert r.emails_for([]) == {}

        # A photo moved to another joint's folder, then trashed and restored.
        assert r.get_photo_by_drive_id("drive-file-1").removed is False
        j18 = r.get_or_create_joint(p.id, "J18")
        r.place_photo(ph.id, j18.id)
        assert r.get_photo(ph.id).joint_id == j18.id
        assert set(r.latest_extractions(j18.id)) == {"RH PIN"}
        assert r.latest_extractions(j.id) == {}
        r.set_photo_drive_state(ph.id, removed=True)
        assert r.get_photo_by_drive_id("drive-file-1").removed is True
        assert r.photos_for(j18.id) == []
        r.place_photo(ph.id, j18.id)
        assert r.get_photo_by_drive_id("drive-file-1").removed is False
        assert [x.id for x in r.photos_for(j18.id)] == [ph.id]

        # Pointed at another folder: the old folder's token and error go.
        r.set_project_sync(p.id, "token-9", error="folder gone")
        r.set_project_folder(p.id, "live-test-new-folder", None)
        moved = r.get_project(p.id)
        assert (moved.drive_folder_id, moved.output_drive_folder_id) == (
            "live-test-new-folder",
            None,
        )
        assert r.get_project_sync(p.id) is None
        assert r.project_sync_status(p.id).error is None

        # One Drive check at a time, held for the block; one moments after
        # another is skipped.
        with r.drive_check_lock(p.id) as first:
            assert first is True
            with r.drive_check_lock(p.id) as second:
                assert second is False
        with r.drive_check_lock(p.id) as again:
            assert again is True  # released when the block left
        r.set_project_sync(p.id, None)  # a check just finished
        with r.drive_check_lock(p.id, 60) as recent:
            assert recent is False
        with r.drive_check_lock(p.id, 0) as anyway:
            assert anyway is True

        # A joint linked to its folder, and renamed with it.
        r.set_joint_folder(j18.id, "live-test-folder-18")
        assert r.get_joint(j18.id).drive_folder_id == "live-test-folder-18"
        r.rename_joint(j18.id, "J18-renamed")
        assert r.find_joint(p.id, "J18-renamed").id == j18.id
        r.set_joint_folder(j18.id, "live-test-folder-18", "J18-renamed")
        assert r.get_joint(j18.id).drive_folder_name == "J18-renamed"
        r.add_audit(
            "joint.renamed",
            "system",
            project_id=p.id,
            joint_id=j18.id,
            detail={"from": "J18", "to": "J18-renamed"},
        )
        assert r.joint_renamed_from(p.id, "J18") == j18.id
        assert r.joint_renamed_from(p.id, "J404") is None
        r.set_joint_serial(j18.id, None)
        assert r.get_joint(j18.id).serial_number is None
        built = r.add_sheet(j.id, "PIN", "b" * 64, [], short_number="J17")
        assert built.short_number == "J17"
        assert r.sheets_for(j.id)[-1].short_number == "J17"

        # What is new for whom: after joining, until the joint is opened.
        # One transaction has one now(), so joining is moved back first.
        with r._conn() as con:  # test-only reach-in
            con.execute(
                "update project_member set added_at = added_at - interval '1 hour' "
                "where project_id = %s",
                (p.id,),
            )
        r.add_audit("photo.replaced", "system", project_id=p.id, joint_id=j18.id, detail={"x": 1})
        events = ("photo.replaced",)
        [fresh] = r.unseen_changes(user, events, project_id=p.id)
        assert (fresh["short_number"], fresh["project_name"]) == ("J18-renamed", p.name)
        assert r.unseen_changes(user, events, joint_id=j.id) == []
        assert r.latest_entry(p.id) == fresh["id"] <= r.latest_entry()
        assert [e["id"] for e in r.audit_after(p.id, fresh["id"] - 1, events)] == [fresh["id"]]
        assert r.audit_after(p.id, fresh["id"] - 1, events, joint_id=j.id) == []
        assert r.audit_for(j18.id)[-1]["id"] == fresh["id"]
        r.mark_joint_seen(user, j18.id, fresh["id"])
        assert r.joint_seen_at(user, j18.id) is not None
        assert r.unseen_changes(user, events, project_id=p.id) == []
        r.mark_joint_seen(user, j18.id, fresh["id"] - 1)
        assert r.unseen_changes(user, events, project_id=p.id) == []  # never back
        r.mark_all_seen(user, fresh["id"])
        r.mark_all_seen(user, 0)  # never back either
        r.add_audit("photo.replaced", "system", project_id=p.id, joint_id=j.id, detail={})
        [later] = r.unseen_changes(user, events)
        assert later["id"] > fresh["id"] and later["short_number"] == "J17"
        r.set_project_sync(p.id, None, error="folder gone")
        assert (p.id, p.name, "folder gone") in [row[:3] for row in r.sync_errors_for(user)]

        # A joint taken out frees its number; folders with one number.
        assert r.known_drive_ids(["drive-file-1", "no-such-file"]) == {"drive-file-1"}
        assert r.known_drive_ids([]) == set()
        r.set_joint_removed(j.id, True)
        assert r.find_joint(p.id, "J17") is None
        anew = r.get_or_create_joint(p.id, "J17")
        assert anew.id != j.id and r.get_or_create_joint(p.id, "J17").id == anew.id
        # Back in the project while the new joint has the number: refused,
        # inside a savepoint so the test transaction carries on.
        with pytest.raises(UniqueViolation), r._conn() as con, con.transaction():
            r.set_joint_removed(j.id, False)
        r.set_joint_folder_twins(anew.id, 2)
        assert r.get_joint(anew.id).folder_twins == 2
        assert {o.short_number: o.folder_twins for o in r.joint_overview(p.id)}["J17"] == 2

        seen["project"] = p.id
        return True

    assert repo.run_and_roll_back(body) is True
    # ...and nothing survived the rollback.
    assert repo.get_project(seen["project"]) is None


def test_the_enum_refuses_a_misspelled_photo_type(repo):
    """The bug the fake now mirrors: Postgres rejects RH_BOX outright."""
    import psycopg

    def body(r):
        p = r.create_project("live-test", "HMF", drive_folder_id="live-test-folder-2")
        ph = r.add_photo(r.get_or_create_joint(p.id, "J1").id, filename="x.jpg")
        r.add_extraction(ph.id, "vision_model", {"findings": []}, photo_type="RH_BOX")

    with pytest.raises(psycopg.errors.InvalidTextRepresentation):
        repo.run_and_roll_back(body)


def test_two_pending_uploads_for_one_joint_are_refused(repo):
    """The partial unique index two simultaneous clicks run into."""

    def body(r):
        p = r.create_project("live-test", "HMF", drive_folder_id="live-test-folder-3")
        j = r.get_or_create_joint(p.id, "J1")
        r.start_merit_upload(j.id, "riser-1", [])
        r.start_merit_upload(j.id, "riser-1", [])

    with pytest.raises(UploadInProgress):
        repo.run_and_roll_back(body)


def test_extractions_cannot_be_rewritten(repo):
    """Append-only is enforced by the database, not by politeness."""

    def body(r):
        p = r.create_project("live-test", "HMF", drive_folder_id="live-test-folder-4")
        ph = r.add_photo(r.get_or_create_joint(p.id, "J1").id, filename="x.jpg")
        e = r.add_extraction(ph.id, "vision_model", {"findings": []}, photo_type="BOX")
        with r._conn() as con:  # test-only reach-in
            con.execute("update extraction set findings = '{}'::jsonb where id = %s", (e.id,))
            con.execute("delete from extraction where id = %s", (e.id,))
        return r.extraction_history(r.get_or_create_joint(p.id, "J1").id)[0].findings

    assert repo.run_and_roll_back(body) == {"findings": []}


def test_the_overview_agrees_with_the_per_joint_reads(repo):
    """The dashboard's one query must say what the per-joint reads say.

    Read-only, against whatever projects the database holds. The per-joint
    methods were verified first; this checks the aggregate against them,
    field by field, so the two cannot drift apart silently.
    """
    projects = repo.list_active_projects()
    if not projects:
        pytest.skip("no projects to compare")
    for project in projects:
        pending = set(repo.pending_extraction(project.id))
        for o in repo.joint_overview(project.id):
            latest = repo.latest_extractions(o.joint_id)
            sheets = JointRecord(repo, repo.get_joint(o.joint_id)).sheets
            uploads = repo.merit_uploads_for(o.joint_id)
            conditions = [
                f.get("condition")
                for r in latest.values()
                for f in (r.findings.get("findings") or [])
                if isinstance(f.get("condition"), int)
            ]
            warnings = sum(
                len(r.findings.get("warnings") or [])
                + sum(len(f.get("warnings") or []) for f in (r.findings.get("findings") or []))
                for r in latest.values()
            )
            with repo._conn() as con:  # test-only reach-in
                photo_ids = {
                    str(r[0])
                    for r in con.execute(
                        "select id from photo where joint_id = %s and removed_at is null",
                        (o.joint_id,),
                    )
                }
                ever_read = {
                    str(r[0])
                    for r in con.execute(
                        "select distinct photo_id from extraction e join photo p "
                        "on p.id = e.photo_id where p.joint_id = %s",
                        (o.joint_id,),
                    )
                }

            where = f"{project.name}/{o.short_number}"
            assert o.photos == len(photo_ids), where
            assert o.photos_read == len(photo_ids - pending), where
            assert o.photos_replaced == len(photo_ids & pending & ever_read), where
            assert {t for t in JointRecord(repo, repo.get_joint(o.joint_id)).replaced_types} <= set(
                o.photo_types
            ), where
            assert o.photo_types == tuple(sorted(latest)), where
            assert o.finding_count == sum(
                len(r.findings.get("findings") or []) for r in latest.values()
            ), where
            assert o.warning_count == warnings, where
            assert o.max_condition == (max(conditions) if conditions else None), where
            assert o.edited == any(r.source == "operator" for r in latest.values()), where
            assert o.sheet_types == tuple(sorted(sheets)), where
            assert o.all_approved == (
                bool(sheets) and all(s.approved_at is not None for s in sheets.values())
            ), where
            assert o.merit_status == (uploads[-1].status if uploads else None), where


def test_project_settings_and_members_round_trip(repo):
    user = _a_user(repo)

    def body(r):
        p = r.create_project("live-settings", "FTH", drive_folder_id="live-settings-folder")
        assert r.project_for_folder("live-settings-folder").id == p.id
        assert r.project_for_folder("no-such-folder") is None
        r.set_project_autonomy(p.id, "autonomous")
        assert r.get_project(p.id).autonomy == "autonomous"
        r.add_member(p.id, user, "reviewer")
        [member] = r.project_members(p.id)
        assert member["operator_id"] == user and member["role"] == "reviewer"
        assert member["email"]
        r.remove_member(p.id, user)
        assert r.project_members(p.id) == []
        return True

    assert repo.run_and_roll_back(body)


def test_the_config_file_record_round_trips(repo):
    from datetime import UTC, datetime

    from app.repository import ProjectConfig

    read, checked = (
        datetime(2026, 10, 19, 12, 0, tzinfo=UTC),
        datetime(2026, 10, 19, 12, 5, tzinfo=UTC),
    )

    def body(r):
        p = r.create_project("live-config", "FTH", drive_folder_id="live-config-folder")
        assert r.get_project_config(p.id) is None
        r.save_project_config(
            ProjectConfig(
                p.id,
                "file-1",
                "x_config.xlsx",
                "7",
                read_at=read,
                serials={"PAR-1": "S-1"},
                checked_at=checked,
            )
        )
        first = r.get_project_config(p.id)
        assert (first.drive_version, first.serials, first.read_at, first.checked_at) == (
            "7",
            {"PAR-1": "S-1"},
            read,
            checked,
        )
        # Checked, nothing found: no read time, no file.
        r.save_project_config(ProjectConfig(p.id, checked_at=checked))
        second = r.get_project_config(p.id)
        assert (second.drive_file_id, second.read_at, second.serials) == (None, None, {})
        return True

    assert repo.run_and_roll_back(body)


def test_report_queries_round_trip(repo):
    from datetime import date

    def body(r):
        p = r.create_project("live-reports", "FTH", drive_folder_id="live-reports-folder")
        assert r.get_project(p.id).report_timezone == "Etc/GMT+5"
        r.set_project_timezone(p.id, "America/Chicago")
        assert r.get_project(p.id).report_timezone == "America/Chicago"
        j = r.get_or_create_joint(p.id, "LIVE-1")
        photo = r.add_photo(j.id, filename="b.png", drive_file_id="live-photo-1")
        rec = r.add_extraction(
            photo_id=photo.id, source="vision_model", findings={"findings": []}, photo_type="BOX"
        )
        assert r.project_latest_extractions(p.id)[j.id]["BOX"].id == rec.id
        r.add_audit(event="project.reconciled", actor="system", project_id=p.id, detail={})
        r.add_audit(event="report.generated", actor="system", project_id=p.id, detail={})
        assert [e["event"] for e in r.recent_audit(p.id, 10, skip=("project.reconciled",))] == [
            "report.generated"
        ]
        first = r.add_daily_report(p.id, date(2026, 10, 19), "f1", "daily_a.xlsx", "h1")
        second = r.add_daily_report(p.id, date(2026, 10, 20), "f2", "daily_b.xlsx", "h2")
        assert [x.id for x in r.daily_reports(p.id)] == [second.id, first.id]
        assert first.generated_by is None and first.report_date == date(2026, 10, 19)
        return True

    assert repo.run_and_roll_back(body)


def test_test_mode_spend_is_logged(repo):
    user = _a_user(repo)

    def body(r):
        p = r.create_project("live-spend", "FTH", drive_folder_id="live-spend-folder")
        r.log_vision_spend(p.id, user, 3, "test-model")
        with r._conn() as con:  # test-only reach-in: nothing reads this table back yet
            row = con.execute(
                "select photos, vision_model from vision_spend where project_id = %s", (p.id,)
            ).fetchone()
        assert row == (3, "test-model")
        return True

    assert repo.run_and_roll_back(body)
