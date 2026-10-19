"""What a report says: alerts, every joint at a glance, the day's figures.

Read from the inspection record as it stands, with the findings described by
the same renderer as the joint page and the sheets, so a report cannot say
something different about a finding than the sheet it came from.
"""

from __future__ import annotations

from ..access import checked_access
from ..inspection.findings import finding_rows
from ..inspection.joint import joint_status, natural_key
from ..repository import Repository

# Condition 4 is re-inspect, 5 replace: what a person must hear about.
ALERT_CONDITION = 4

PIN_SIDE = ("PIN", "RH PIN")
BOX_SIDE = ("BOX", "RH BOX")


def alerts(repo: Repository, project_id: str, operator_id: str) -> list:
    """Every finding at condition 4 or 5 in the current findings, worst first."""
    project, _ = checked_access(repo, project_id, operator_id, "viewer")
    return project_alerts(repo, project)


def project_alerts(repo: Repository, project) -> list:
    """:func:`alerts` for a caller that has already checked access."""
    joints = {j.id: j for j in repo.list_joints(project.id)}
    out = []
    for joint_id, latest in repo.project_latest_extractions(project.id).items():
        joint = joints.get(joint_id)
        if joint is None:
            continue
        for ptype, rec in latest.items():
            findings = rec.findings.get("findings") or []
            for row in finding_rows(findings, ptype, project.riser_model):
                if (row["condition"] or 0) >= ALERT_CONDITION:
                    out.append(
                        {
                            "joint": joint.short_number,
                            "photo_type": ptype,
                            "photo_id": rec.photo_id,
                            "component": row["component_name"],
                            "condition": row["condition"],
                            "note": row["notes"] or f"Condition {row['condition']}",
                            "raw_text": row["raw_text"],
                        }
                    )
    out.sort(key=lambda a: (-a["condition"], natural_key(a["joint"]), a["component"]))
    _add_filenames(repo, joints, out)
    return out


def _add_filenames(repo: Repository, joints: dict, alerts: list) -> None:
    """The photo each alert was read from, by name, for the report."""
    by_short = {j.short_number: j for j in joints.values()}
    names = {}
    for short in {a["joint"] for a in alerts}:
        for photo in repo.photos_for(by_short[short].id):
            names[photo.id] = photo.filename
    for a in alerts:
        a["photo"] = names.get(a["photo_id"], "")


def joint_rows(repo: Repository, project) -> list:
    """One row per joint, as the report's Joints sheet shows it."""
    latest = repo.project_latest_extractions(project.id)
    rows = []
    for o in repo.joint_overview(project.id):
        types = latest.get(o.joint_id, {})
        rows.append(
            {
                "joint": o.short_number,
                "serial": o.serial_number or "",
                "status": joint_status(o),
                "photos": o.photos,
                "pin": _side(types, PIN_SIDE),
                "box": _side(types, BOX_SIDE),
                "worst": o.max_condition,
                "sheets": len(o.sheet_types),
                "uploaded": o.merit_status == "saved",
            }
        )
    rows.sort(key=lambda r: natural_key(r["joint"]))
    return rows


def _side(types: dict, side: tuple) -> dict:
    """How many of a side's two photo types are read, and who signed them."""
    signed = []
    for t in side:
        signature = (types[t].findings.get("signature") or "") if t in types else ""
        if signature and signature not in signed:
            signed.append(signature)
    return {"read": sum(1 for t in side if t in types), "of": len(side), "by": signed}


def figures(rows: list, alerts: list, dictionary_size: int | None) -> list:
    """The day's figures, as label and number."""
    return [
        ("Joints in the dictionary", dictionary_size if dictionary_size is not None else "—"),
        ("Joints with sheets", sum(1 for r in rows if r["sheets"])),
        ("Joints uploaded to Merit", sum(1 for r in rows if r["uploaded"])),
        ("Sheets generated", sum(r["sheets"] for r in rows)),
        ("Findings at condition 4 or 5", len(alerts)),
        ("Condition 4 (re-inspect)", sum(1 for a in alerts if a["condition"] == 4)),
        ("Condition 5 (replace)", sum(1 for a in alerts if a["condition"] >= 5)),
    ]
