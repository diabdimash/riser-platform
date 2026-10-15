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
    pytest.skip("live database tests run only with RISER_LIVE_DB=1",
                allow_module_level=True)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(pathlib.Path(__file__).resolve().parent.parent / ".env")

from app import service, upload  # noqa: E402
from app.postgres import PostgresRepository  # noqa: E402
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
    with repo._conn() as con:                       # test-only reach-in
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
        r.add_member(p.id, user)
        r.add_member(p.id, user)                       # idempotent
        assert r.is_member(p.id, user)
        j = r.get_or_create_joint(p.id, "J17")
        assert r.get_or_create_joint(p.id, "J17").id == j.id
        r.set_joint_serial(j.id, "SER-17")
        assert r.list_joints(p.id)[0].serial_number == "SER-17"

        # reconcile state
        assert r.get_project_sync(p.id) is None
        r.set_project_sync(p.id, "token-1")
        assert r.get_project_sync(p.id) == "token-1"
        ph = r.add_photo(j.id, filename="box.jpg", drive_file_id="drive-file-1")
        assert r.add_photo(j.id, filename="box.jpg", drive_file_id="drive-file-1").id == ph.id
        r.set_photo_drive_state(ph.id, drive_version="md5-a", filename="box.jpg")
        assert r.get_photo_drive_version(ph.id) == "md5-a"
        assert r.get_photo_by_drive_id("drive-file-1").id == ph.id
        assert r.get_photo(ph.id).joint_id == j.id
        assert r.pending_extraction(p.id) == [ph.id]

        # extraction: versions from the trigger, enum spelling, the queue rule
        e1 = r.add_extraction(ph.id, "vision_model", {"findings": [], "warnings": []},
                              photo_type="RH BOX", raw_response="{}",
                              vision_model="m", drive_version="md5-a")
        assert e1.version == 1
        assert r.pending_extraction(p.id) == []
        e2 = r.add_extraction(ph.id, "operator", {"findings": [], "warnings": []},
                              photo_type="RH BOX", operator_id=user)
        assert e2.version == 2
        assert r.latest_extractions(j.id)["RH BOX"].id == e2.id
        assert [x.version for x in r.extraction_history(j.id)] == [1, 2]
        r.set_photo_drive_state(ph.id, drive_version="md5-b")
        assert r.pending_extraction(p.id) == [ph.id]       # replaced -> owed a read

        # sheets and approval by id
        s = r.add_sheet(j.id, "BOX", "a" * 64, [{"photo_type": "RH BOX",
                        "extraction_id": e2.id, "version": 2}],
                        drive_file_id="drive-sheet-1")
        assert r.approve_sheets([s.id], user) == 1
        assert r.approve_sheets([s.id], user) == 0          # already approved
        [stored] = r.sheets_for(j.id)
        assert stored.approved_by == user and stored.approved_at is not None
        assert service.current_sheets(r, j.id)["BOX"].id == s.id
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
        r.add_audit("live.test", "operator", project_id=p.id, joint_id=j.id,
                    operator_id=user, detail={"ok": True})
        assert r.audit_for(j.id)[-1]["event"] == "live.test"
        assert r.audit_for_project(p.id)[-1]["detail"] == {"ok": True}
        assert r.operator_id_for_email("nobody-at-all@example.invalid") is None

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
        with r._conn() as con:                     # test-only reach-in
            con.execute("update extraction set findings = '{}'::jsonb where id = %s", (e.id,))
            con.execute("delete from extraction where id = %s", (e.id,))
        return r.extraction_history(r.get_or_create_joint(p.id, "J1").id)[0].findings

    assert repo.run_and_roll_back(body) == {"findings": []}
