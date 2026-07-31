



"""Cell coordinates for the FT-H Box inspection sheet template.

Sub-field keys match HMF Notation Standard v0.8 (zones A-D where applicable):
    wall, sg_pit, sg_scor  - line components (4 zones on FT-H Box)
    wall, isf_pit, isf_scor - Main Tube (zone A only on FT-H, no LP section)

Differences from HMF Box:
  * Line components (C, K, H1, H2, B) have 4 zones on Wall and Seal Groove
    instead of 3 (Wall) / 2 (SG). Inspectors write A, B, C, D in order;
    the parser maps to the sheet columns:
        - Wall sheet columns: A, B1, B2, C → internal A, B, C, D
        - SG sheet columns:   A, B, C1, C2 → internal A, B, C, D
  * MT has only zone A on Wall and Initial Seal Area Finish.
  * MT has no Lifting Tool Profile section on FT-H Box (LP findings on
    a Box photo are dropped with a warning by the routing pipeline).
  * Section labels differ from HMF ("ID Wall Conditions", "Seal Groove
    Surface Finish", "Through Bore Conditions", "Initial Seal Area Finish",
    "Mud Boost") but the routing logic treats them as identical to the HMF
    equivalents.

Coordinates verified against FT-H_Box_Annual_Inspection_Sheet.xlsx
(Doc OPS-570-SF-1032 Rev 06).
"""

CONFIG = {
    "model":         "FTH",
    "side":          "Box",
    "template_file": "FTH_BOX.xlsx",
    "sheet_name":    "BOX END",

    # Inspector and software use A/B/C/D uniformly. Merit's FT-H JSON
    # template uses A/B1/B2/C on wall fields and A/B/C1/C2 on surface
    # finish fields. Translation is applied only inside the Merit
    # payload builder, never in the sheets or the UI.
    "merit_zone_maps": {
        "wall":     {"A": "A", "B": "B1", "C": "B2", "D": "C"},
        "sg_pit":   {"A": "A", "B": "B",  "C": "C1", "D": "C2"},
        "sg_scor":  {"A": "A", "B": "B",  "C": "C1", "D": "C2"},
        "isf_pit":  {"A": "A", "B": "B",  "C": "C1", "D": "C2"},
        "isf_scor": {"A": "A", "B": "B",  "C": "C1", "D": "C2"},
    },

    "meta": {
        "serial":  "B5",   # Serial / Joint No. value cell (merged B5:K6)
        "rfid":    "L5",   # RFID Tag No. value cell (merged L5:P6)
    },

    "components": {
        "RH": {
            "name": "Riser Hardware",
            "overall": "D8",
            "notes":   "D9",
        },
        "C": {
            "name": "Choke Line (Box)",
            "overall": "D22",
            "notes":   "D23",
            # Wall sheet labels A/B1/B2/C → internal A/B/C/D
            "wall":    {"A": "E43",  "B": "H43",  "C": "K43", "D": "N43"},
            # SG sheet labels A/B/C1/C2 → internal A/B/C/D
            "sg_pit":  {"A": "E55",  "B": "H55",  "C": "K55", "D": "N55"},
            "sg_scor": {"A": "E58",  "B": "H58",  "C": "K58", "D": "N58"},
        },
        "H1": {
            "name": "Hydraulic Line 1 (Box)",
            "overall": "D71",
            "notes":   "D72",
            "wall":    {"A": "E89",  "B": "H89",  "C": "K89",  "D": "N89"},
            "sg_pit":  {"A": "E101", "B": "H101", "C": "K101", "D": "N101"},
            "sg_scor": {"A": "E104", "B": "H104", "C": "K104", "D": "N104"},
        },
        "H2": {
            "name": "Hydraulic Line 2 (Box)",
            "overall": "D119",
            "notes":   "D120",
            "wall":    {"A": "E137", "B": "H137", "C": "K137", "D": "N137"},
            "sg_pit":  {"A": "E149", "B": "H149", "C": "K149", "D": "N149"},
            "sg_scor": {"A": "E152", "B": "H152", "C": "K152", "D": "N152"},
        },
        "K": {
            "name": "Kill Line (Box)",
            "overall": "D167",
            "notes":   "D168",
            "wall":    {"A": "E185", "B": "H185", "C": "K185", "D": "N185"},
            "sg_pit":  {"A": "E197", "B": "H197", "C": "K197", "D": "N197"},
            "sg_scor": {"A": "E200", "B": "H200", "C": "K200", "D": "N200"},
        },
        "MT": {
            "name": "MAINTUBE (Box)",
            "overall":  "D215",
            "notes":    "D216",
            # MT has only zone A on FT-H Box. The sheet template includes
            # cells at E/H/K columns visually similar to HMF, but per the
            # spec these are not used — only the first column (E) carries
            # data. Writing zones B/C/D to MT on FT-H emits a warning via
            # the zone-unused check in fill._apply_clause.
            "wall":     {"A": "E231"},
            "isf_pit":  {"A": "E236"},
            "isf_scor": {"A": "E239"},
            # No Lifting Tool Profile sub-fields: FT-H Box MT has no LP
            # section. LP findings on a Box photo are dropped with a
            # warning at the normalization layer (see fill.py).
        },
        "B": {
            "name": "Mud Boost (Box)",
            "overall": "D254",
            "notes":   "D255",
            "wall":    {"A": "E272", "B": "H272", "C": "K272", "D": "N272"},
            "sg_pit":  {"A": "E284", "B": "H284", "C": "K284", "D": "N284"},
            "sg_scor": {"A": "E287", "B": "H287", "C": "K287", "D": "N287"},
        },
    },
}