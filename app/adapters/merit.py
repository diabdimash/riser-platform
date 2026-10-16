"""The production Merit: the system's own account, through ``lib.merit``."""

from __future__ import annotations

import os

from lib.merit.auth import DEFAULT_BASE_URL, MeritAuth
from lib.merit.client import MeritAPIError, MeritClient

from ..merit import MeritUnavailable


class LiveMerit:
    """The real Merit, through the existing client, signed in as the system.

    Signs in lazily and once more if Merit says the session has lapsed — the
    web service is long-lived and Merit's session cookies are not. A rejected
    call never reached Merit, so repeating it once after signing in again
    cannot duplicate anything.
    """

    def __init__(self, email: str, password: str, base_url: str = DEFAULT_BASE_URL):
        self._email = email
        self._password = password
        self._auth = MeritAuth(base_url=base_url)
        self._client = MeritClient(self._auth)

    @classmethod
    def from_env(cls) -> LiveMerit:
        email = os.environ.get("MERIT_EMAIL")
        password = os.environ.get("MERIT_PASSWORD")
        if not email or not password:
            raise MeritUnavailable("MERIT_EMAIL / MERIT_PASSWORD are not set.")
        return cls(email, password, os.environ.get("MERIT_BASE_URL") or DEFAULT_BASE_URL)

    def _sign_in(self) -> None:
        self._auth.logout()
        if not self._auth.login(self._email, self._password):
            raise MeritUnavailable("Could not sign in to Merit.")

    def _call(self, fn, *args):
        if not self._auth.is_authenticated:
            self._sign_in()
        try:
            return fn(*args)
        except MeritAPIError as e:
            if e.status_code not in (401, 403):
                raise
        self._sign_in()
        return fn(*args)

    def riser_lookup(self, site_id: str) -> dict:
        return self._call(self._client.build_riser_lookup, site_id)

    def create_inspection(self, riser_id: str, kind: str = "standard") -> dict:
        return self._call(self._client.create_inspection, riser_id, kind)

    def save_inspection(self, payload: dict) -> None:
        self._call(self._client.save_inspection, payload)
