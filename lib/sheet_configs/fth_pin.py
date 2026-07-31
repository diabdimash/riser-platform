



"""Cell coordinates for the FT-H Pin inspection sheet template.

Sub-field keys match HMF Notation Standard v0.8:
    wall, isf_pit, isf_scor - line components (3 zones, same as HMF Pin)
    wall, isf_pit, isf_scor, ltp_pit, ltp_scor - Main Tube (zone A only)

Differences from HMF Pin:
  * Line components have the same 3-zone structure as HMF Pin (A/B/C on
    Wall and Initial Surface Finish). No FT-H-specific zone expansion on
    the Pin side.
  * MT has only zone A on Wall, Initial Surface Finish, and Lifting Tool
    Profile sub-fields. Unlike FT-H Box, FT-H Pin MT does retain the LP
    section.
  * DPG (Dowel Pin Groove) is a Pin-side location qualifier analogous to
    SG on Box MT — details deferred until full DPG spec is available.
    Routing entries for DPG will be added to routing.py when ready;
    DPG-specific sub-fields (if any) will be added to MT below.

Coordinates verified against FT-H_Pin_Annual_Inspection_Sheet.xlsx
(Doc OPS-570-SF-1032 Rev 04).
"""

CONFIG = {
    "model":         "FTH",
    "side":          "Pin",
    "template_file": "FTH_PIN.xlsx",
    "sheet_name":    "PIN END",

    # FT-H Pin Annual inspection uses HMF-style 3-zone structure
    # (A/B/C) on line components — same as HMF Pin. Verified from
    # Merit's view_inspectionedit.js getStandardPostData branch for
    # FT-H risers, where pin chokeLine/killLine/etc. use:
    #   preRepair: {A, B, C}
    #   preRepairSurfaceFinish.scoring: {A, B, C}
    #   preRepairSurfaceFinish.pitting: {A, B, C}
    # No zone translation needed; the merit/payload builder falls back
    # to identity (A→A, B→B, C→C) when merit_zone_maps is absent.

    "meta": {
        "serial":  "B5",
        "rfid":    "L5",
    },

    "components": {
        "RH": {
            "name": "Riser Hardware",
            "overall": "D8",
            "notes":   "D9",
        },
        "C": {
            "name": "Choke Line (Pin)",
            "overall":  "D22",
            "notes":    "D23",
            "wall":     {"A": "E38",  "B": "H38",  "C": "K38"},
            "isf_pit":  {"A": "E43",  "B": "H43",  "C": "K43"},
            "isf_scor": {"A": "E46",  "B": "H46",  "C": "K46"},
        },
        "H1": {
            "name": "Hydraulic Line 1 (Pin)",
            "overall":  "D52",
            "notes":    "D53",
            "wall":     {"A": "E68",  "B": "H68",  "C": "K68"},
            "isf_pit":  {"A": "E72",  "B": "H72",  "C": "K72"},
            "isf_scor": {"A": "E75",  "B": "H75",  "C": "K75"},
        },
        "H2": {
            "name": "Hydraulic Line 2 (Pin)",
            "overall":  "D82",
            "notes":    "D83",
            "wall":     {"A": "E98",  "B": "H98",  "C": "K98"},
            "isf_pit":  {"A": "E102", "B": "H102", "C": "K102"},
            "isf_scor": {"A": "E105", "B": "H105", "C": "K105"},
        },
        "K": {
            "name": "Kill Line (Pin)",
            "overall":  "D112",
            "notes":    "D113",
            "wall":     {"A": "E128", "B": "H128", "C": "K128"},
            "isf_pit":  {"A": "E132", "B": "H132", "C": "K132"},
            "isf_scor": {"A": "E135", "B": "H135", "C": "K135"},
        },
        "MT": {
            "name": "MAINTUBE (PIN)",
            "overall":  "D142",
            "notes":    "D143",
            # MT has only zone A on FT-H Pin. Includes LP sub-fields
            # (unlike FT-H Box). Writing zones B/C/D to MT or LP on
            # FT-H emits a warning via the zone-unused check.
            "wall":     {"A": "E158"},
            "isf_pit":  {"A": "E163"},
            "isf_scor": {"A": "E166"},
            "ltp_pit":  {"A": "E171"},
            "ltp_scor": {"A": "E174"},
        },
        "B": {
            "name": "Mud Boost (Pin)",
            "overall":  "D182",
            "notes":    "D183",
            "wall":     {"A": "E198", "B": "H198", "C": "K198"},
            "isf_pit":  {"A": "E203", "B": "H203", "C": "K203"},
            "isf_scor": {"A": "E206", "B": "H206", "C": "K206"},
        },
    },
}