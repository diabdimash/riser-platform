"""The seam to Merit.

Three operations are all the upload needs: find the joint's riser record,
have Merit create a blank inspection for it, and send the filled inspection
back. Everything else about Merit — the payload's shape, its enums, its zone
names — stays in ``lib.merit`` (ADR-0002), and this module only decides how
that client is reached.

Credentials are one Merit account held by the server. Autonomous projects
upload with nobody signed in, so the system needs an account of its own
whatever else is decided (ADR-0006, ADR-0012). Merit therefore records that
account as the uploader; which operator approved the upload is recorded here,
in the audit trail, where it is not at the mercy of another system's model.
"""

from __future__ import annotations

import os
from typing import Protocol

from lib.merit.auth import DEFAULT_BASE_URL, MeritAuth
from lib.merit.client import MeritAPIError, MeritClient


class MeritUnavailable(Exception):
    """Merit could not be reached or would not let us in."""


class Merit(Protocol):
    def riser_lookup(self, site_id: str) -> dict:
        """``{serial_number: riser_id}`` for every riser at the site."""
        ...

    def create_inspection(self, riser_id: str, kind: str = "standard") -> dict:
        """Have Merit create a blank inspection; returns its template.

        Not idempotent and cannot be undone from here: every call leaves an
        inspection in Merit. Callers record the attempt before calling.
        """
        ...

    def save_inspection(self, payload: dict) -> None:
        """Send the filled inspection. Raises if Merit does not accept it."""
        ...


# ---------------------------------------------------------------------------

class LiveMerit:
    """The real Merit, through the existing client, signed in as the system.

    Signs in lazily and once more if Merit says the session has lapsed — the
    web service is long-lived and Merit's session cookies are not. A rejected
    call never reached Merit, so repeating it once after signing in again
    cannot duplicate anything.
    """

    def __init__(self, email: str, password: str,
                 base_url: str = DEFAULT_BASE_URL):
        self._email = email
        self._password = password
        self._auth = MeritAuth(base_url=base_url)
        self._client = MeritClient(self._auth)

    @classmethod
    def from_env(cls) -> "LiveMerit":
        email = os.environ.get("MERIT_EMAIL")
        password = os.environ.get("MERIT_PASSWORD")
        if not email or not password:
            raise MeritUnavailable("MERIT_EMAIL / MERIT_PASSWORD are not set.")
        return cls(email, password,
                   os.environ.get("MERIT_BASE_URL") or DEFAULT_BASE_URL)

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


# ---------------------------------------------------------------------------

def _blank_sub():
    return {"condition": None, "notes": None,
            "preRepair": {"A": None, "B": None, "C": None, "D": None},
            "preRepairSurfaceFinish": {"pitting": {}, "scoring": {}},
            "liftingToolProfile": {"pitting": {}, "scoring": {}}}


class FakeMerit:
    """A Merit that lives in lists.

    The template it hands out has the envelope the payload builder checks —
    riser type, inspection type, the three components — so a test exercises
    the real ``build_merit_payload`` rather than a stand-in for it.
    ``created`` and ``saved`` are what a test asserts against: an inspection
    in ``created`` but not ``saved`` is exactly the orphan the upload record
    exists to keep track of.
    """

    SIDE = ("chokeLine", "killLine", "hydraulicLine1", "hydraulicLine2",
            "mudBoost", "mainTube", "ariserHardware")
    MAIN_TUBE = ("ariserHardware", "buoyancy", "wall")

    def __init__(self, risers=None, riser_type: int = 0):
        self.risers = dict(risers or {})        # serial -> riser id
        self.riser_type = riser_type             # 0 = HMF, 2 = FT-H
        self.created: list = []                  # inspection ids
        self.saved: list = []                    # payloads, as sent
        self.lookups = 0
        self.fail_create = None                  # exception to raise
        self.fail_save = None
        self._n = 0

    def riser_lookup(self, site_id: str) -> dict:
        self.lookups += 1
        return dict(self.risers)

    def create_inspection(self, riser_id: str, kind: str = "standard") -> dict:
        if self.fail_create is not None:
            raise self.fail_create
        self._n += 1
        inspection_id = f"insp-{self._n}"
        self.created.append(inspection_id)
        return {
            "success": True,
            "data": {"inspection": {
                "id": inspection_id,
                "isNew": True,
                "riser": {"id": riser_id, "riserType": self.riser_type},
                "type": {"id": 2, "name": "Annual"},
                "components": {
                    "box": {"subComponents": {k: _blank_sub() for k in self.SIDE}},
                    "pin": {"subComponents": {k: _blank_sub() for k in self.SIDE}},
                    "mainTube": {"subComponents":
                                 {k: _blank_sub() for k in self.MAIN_TUBE}},
                },
            }},
        }

    def save_inspection(self, payload: dict) -> None:
        if self.fail_save is not None:
            raise self.fail_save
        import copy
        self.saved.append(copy.deepcopy(payload))
