"""Tests for the real Merit adapter, with Merit's HTTP replaced.

The adapter's own decisions are what is tested here — when it signs in, when
it signs in again, and what it refuses to repeat. Merit itself is not
reachable from the test suite and is not pretended to be.
"""

import os

import pytest

from app.merit import LiveMerit, MeritUnavailable
from lib.merit.client import MeritAPIError, MeritClient


class _Auth:
    """Stands in for MeritAuth: counts sign-ins, holds no session."""

    base_url = "https://merit.invalid"
    timeout = 1
    headers: dict = {}
    cookies: dict = {}

    def __init__(self, accept=True):
        self.accept = accept
        self.logins = 0
        self.is_authenticated = False

    def login(self, email, password):
        self.logins += 1
        self.is_authenticated = self.accept
        return self.accept

    def logout(self):
        self.is_authenticated = False


def _live(responses, accept=True):
    """A LiveMerit whose client answers from ``responses`` in order."""
    merit = LiveMerit("system@example.com", "secret")
    merit._auth = _Auth(accept)
    calls = []

    def build_riser_lookup(site_id):
        calls.append(site_id)
        outcome = responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    merit._client.build_riser_lookup = build_riser_lookup
    return merit, calls


def test_it_does_not_sign_in_until_it_is_used():
    """Constructing it — which every upload request does — costs nothing."""
    merit, _ = _live([])
    assert merit._auth.logins == 0


def test_an_expired_session_is_renewed_once():
    merit, calls = _live([MeritAPIError("expired", status_code=401),
                          {"SER": "riser-1"}])

    assert merit.riser_lookup("site-1") == {"SER": "riser-1"}
    assert merit._auth.logins == 2
    assert len(calls) == 2


def test_other_failures_are_not_repeated():
    """A 500 may have been a write that landed. Repeating it is the caller's
    decision, made with the upload record in hand — not this adapter's."""
    merit, calls = _live([MeritAPIError("boom", status_code=500)])

    with pytest.raises(MeritAPIError):
        merit.riser_lookup("site-1")
    assert len(calls) == 1


def test_refused_credentials_say_so():
    merit, calls = _live([], accept=False)

    with pytest.raises(MeritUnavailable):
        merit.riser_lookup("site-1")
    assert calls == []


def test_missing_credentials_are_reported_at_construction(monkeypatch):
    monkeypatch.delenv("MERIT_EMAIL", raising=False)
    monkeypatch.delenv("MERIT_PASSWORD", raising=False)

    with pytest.raises(MeritUnavailable):
        LiveMerit.from_env()


def test_saving_writes_nothing_to_the_servers_disk(tmp_path, monkeypatch):
    """The desktop client dropped a copy of every payload in the working
    directory. On a shared server that is inspection data left lying about;
    the hosted service keeps the payload in the database instead."""

    class _Response:
        status_code = 200

        def json(self):
            return {"success": True}

    class _Session:
        def request(self, method, url, **kwargs):
            return _Response()

    auth = _Auth()
    auth.is_authenticated = True
    auth.session = _Session()
    monkeypatch.chdir(tmp_path)

    MeritClient(auth).save_inspection(
        {"data": {"inspection": {"id": "insp-12345678"}}})

    assert os.listdir(tmp_path) == []
