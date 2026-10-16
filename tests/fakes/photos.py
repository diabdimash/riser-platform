"""A joint's photos in a fake Drive, and a vision model that reads them.

Each photo type is a blank image of its own width, and :class:`ByWidth`
reads a photo by its width, so a test knows which reading each photo gets
whatever order the queue hands them out in.
"""

from __future__ import annotations

import io
import json

from PIL import Image

from lib.riser_model import get_riser_model

SHORT = "J17"

# Width of the test image -> what the model reads off it.
WIDTH = {"BOX": 8, "PIN": 9, "RH BOX": 10, "RH PIN": 11}
UNREADABLE = 99


def png(width):
    buf = io.BytesIO()
    Image.new("RGB", (width, 8)).save(buf, format="PNG")
    return buf.getvalue()


def reading(photo_type, condition=3, warnings=(), spelled=None):
    """A clean reading: every component the model expects on this type.

    Anything less is not clean. The extraction layer warns about an expected
    component that is missing, and an Autonomous project rightly refuses to
    approve a joint with a warning on it.
    """
    expected = sorted(get_riser_model("HMF").spec.expected_components[photo_type])
    return json.dumps(
        {
            "joint_number": SHORT,
            "rfid_present": True,
            "photo_type": spelled or photo_type,
            "signature": "INSP-DA",
            "findings": [
                {
                    "component": c,
                    "raw_text": f"{c}-{condition}#",
                    "clauses": [{"damage": "Pit", "zones": ["A"], "condition": condition}],
                }
                for c in expected
            ],
            "warnings": list(warnings),
        }
    )


class ByWidth:
    """A vision model whose reading depends only on which photo it is shown."""

    model_id = "test-vision-model"

    def __init__(self, readings=None):
        by_type = {t: reading(t) for t in WIDTH}
        by_type.update(readings or {})
        self._by_width = {WIDTH[t]: r for t, r in by_type.items()}
        self.calls = 0

    def extract(self, img, prompt):
        self.calls += 1
        if img.width == UNREADABLE:
            raise RuntimeError("model could not read this photo")
        return self._by_width[img.width]


def photograph(drive, project, short=SHORT, types=tuple(WIDTH)):
    """Drop a joint's photos into its Drive folder. Returns {type: file id}."""
    folder = drive.create_folder(project.drive_folder_id, short)
    return {
        t: drive.add_file(f"{t.lower().replace(' ', '_')}.png", folder, content=png(WIDTH[t]))
        for t in types
    }
