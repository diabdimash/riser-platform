"""Tests for the admin commands, against the in-memory repository."""

import pytest

from app import admin

from fakes import InMemoryRepository


@pytest.fixture(autouse=True)
def no_local_env(monkeypatch):
    """main() reads .env; the tests must not pick up a developer's secrets."""
    monkeypatch.setattr(admin, "load_local_env", lambda: None)


@pytest.fixture
def repo(monkeypatch):
    r = InMemoryRepository()
    monkeypatch.setattr(admin, "_repo", lambda: r)
    return r


def test_creating_a_project_records_it(repo, capsys):
    assert (
        admin.main(
            ["create-project", "--name", "Rig A", "--model", "ft-h", "--drive-folder", "folder-1"]
        )
        == 0
    )

    project_id = capsys.readouterr().out.strip()
    project = repo.get_project(project_id)
    assert project.riser_model == "FTH"  # stored by canonical name
    assert project.autonomy == "assisted"  # the default (ADR-0009)
    assert [e["event"] for e in repo.audit] == ["project.created"]


def test_an_unknown_riser_model_is_refused(repo):
    with pytest.raises(Exception, match="Unknown riser model"):
        admin.main(
            ["create-project", "--name", "Rig A", "--model", "XYZ", "--drive-folder", "folder-1"]
        )
    assert repo.projects == {}


def test_adding_a_member_by_email(repo):
    project = repo.create_project("Rig A", "HMF")
    repo.operators["di@example.com"] = "user-123"

    assert (
        admin.main(
            [
                "add-member",
                "--project",
                project.id,
                "--email",
                "Di@Example.com ",
                "--role",
                "reviewer",
            ]
        )
        == 0
    )

    assert repo.member_role(project.id, "user-123") == "reviewer"
    assert repo.audit[-1]["event"] == "project.member_added"


def test_a_person_supabase_does_not_know_is_not_added(repo, capsys):
    project = repo.create_project("Rig A", "HMF")

    assert (
        admin.main(
            [
                "add-member",
                "--project",
                project.id,
                "--email",
                "nobody@example.com",
                "--role",
                "viewer",
            ]
        )
        == 1
    )

    assert repo.members == {}
    assert "Create the user in Supabase" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Drive identity (ADR-0013)
# ---------------------------------------------------------------------------


def test_configuring_both_drive_identities_is_refused(monkeypatch):
    from app.adapters.google_drive import credentials_from_env

    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_FILE", "a.json")
    monkeypatch.setenv("GOOGLE_USER_TOKEN_FILE", "b.json")

    with pytest.raises(RuntimeError, match="not both"):
        credentials_from_env()


def test_configuring_no_drive_identity_says_what_to_set(monkeypatch):
    from app.adapters.google_drive import credentials_from_env

    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_FILE", raising=False)
    monkeypatch.delenv("GOOGLE_USER_TOKEN_FILE", raising=False)

    with pytest.raises(RuntimeError, match="GOOGLE_SERVICE_ACCOUNT_FILE"):
        credentials_from_env()


def test_the_google_credential_is_never_saved_inside_the_repository(capsys):
    inside = admin.MIGRATIONS.parent.parent / "google-user-token.json"

    assert admin.main(["google-login", "--client-file", "client.json", "--out", str(inside)]) == 1

    assert not inside.exists()
    assert "Refusing" in capsys.readouterr().err
