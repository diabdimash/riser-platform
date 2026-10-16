"""A Merit that lives in lists."""

from __future__ import annotations


def _blank_sub():
    return {
        "condition": None,
        "notes": None,
        "preRepair": {"A": None, "B": None, "C": None, "D": None},
        "preRepairSurfaceFinish": {"pitting": {}, "scoring": {}},
        "liftingToolProfile": {"pitting": {}, "scoring": {}},
    }


class FakeMerit:
    """A Merit that lives in lists.

    The template it hands out has the envelope the payload builder checks —
    riser type, inspection type, the three components — so a test exercises
    the real ``build_merit_payload`` rather than a stand-in for it.
    ``created`` and ``saved`` are what a test asserts against: an inspection
    in ``created`` but not ``saved`` is exactly the orphan the upload record
    exists to keep track of.
    """

    SIDE = (
        "chokeLine",
        "killLine",
        "hydraulicLine1",
        "hydraulicLine2",
        "mudBoost",
        "mainTube",
        "ariserHardware",
    )
    MAIN_TUBE = ("ariserHardware", "buoyancy", "wall")

    def __init__(self, risers=None, riser_type: int = 0):
        self.risers = dict(risers or {})  # serial -> riser id
        self.riser_type = riser_type  # 0 = HMF, 2 = FT-H
        self.created: list = []  # inspection ids
        self.saved: list = []  # payloads, as sent
        self.lookups = 0
        self.fail_create = None  # exception to raise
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
            "data": {
                "inspection": {
                    "id": inspection_id,
                    "isNew": True,
                    "riser": {"id": riser_id, "riserType": self.riser_type},
                    "type": {"id": 2, "name": "Annual"},
                    "components": {
                        "box": {"subComponents": {k: _blank_sub() for k in self.SIDE}},
                        "pin": {"subComponents": {k: _blank_sub() for k in self.SIDE}},
                        "mainTube": {"subComponents": {k: _blank_sub() for k in self.MAIN_TUBE}},
                    },
                }
            },
        }

    def save_inspection(self, payload: dict) -> None:
        if self.fail_save is not None:
            raise self.fail_save
        import copy

        self.saved.append(copy.deepcopy(payload))
