"""Tests for the admin commands, against the in-memory repository."""

import pytest

from app import admin
from app.repository import InMemoryRepository


@pytest.fixture
def repo(monkeypatch):
    r = InMemoryRepository()
    monkeypatch.setattr(admin, "_repo", lambda: r)
    return r


def test_creating_a_project_records_it(repo, capsys):
    assert admin.main(["create-project", "--name", "Rig A", "--model", "ft-h",
                       "--drive-folder", "folder-1"]) == 0

    project_id = capsys.readouterr().out.strip()
    project = repo.get_project(project_id)
    assert project.riser_model == "FTH"          # stored by canonical name
    assert project.autonomy == "assisted"        # the default (ADR-0009)
    assert [e["event"] for e in repo.audit] == ["project.created"]


def test_an_unknown_riser_model_is_refused(repo):
    with pytest.raises(Exception, match="Unknown riser model"):
        admin.main(["create-project", "--name", "Rig A", "--model", "XYZ",
                    "--drive-folder", "folder-1"])
    assert repo.projects == {}


def test_adding_a_member_by_email(repo):
    project = repo.create_project("Rig A", "HMF")
    repo.operators["di@example.com"] = "user-123"

    assert admin.main(["add-member", "--project", project.id,
                       "--email", "Di@Example.com "]) == 0

    assert repo.is_member(project.id, "user-123")
    assert repo.audit[-1]["event"] == "project.member_added"


def test_a_person_supabase_does_not_know_is_not_added(repo, capsys):
    project = repo.create_project("Rig A", "HMF")

    assert admin.main(["add-member", "--project", project.id,
                       "--email", "nobody@example.com"]) == 1

    assert repo.members == set()
    assert "Create the user in Supabase" in capsys.readouterr().err
