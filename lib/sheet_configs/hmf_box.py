"""Cell coordinates for the HMF Box inspection sheet template.

Sub-field keys match HMF Notation Standard v0.5 sections 8.5-8.6:
    wall, sg_pit, sg_scor  - line components (zone C does not exist on SG)
    wall, isf_pit, isf_scor, ltp_pit, ltp_scor  - Main Tube

These coordinates were verified by writing test markers into the actual
template and confirming they appeared in the right visual positions.
If the template layout ever changes, these need to be re-verified.
"""

CONFIG = {
    "model":         "HMF",
    "side":          "Box",
    "template_file": "HMF_BOX.xlsx",
    "sheet_name":    "BOX END",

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
            "wall":    {"A": "E43",  "B": "H43",  "C": "K43"},
            "sg_pit":  {"A": "E55",  "B": "H55"},
            "sg_scor": {"A": "E58",  "B": "H58"},
        },
        "H1": {
            "name": "Hydraulic Line 1 (Box)",
            "overall": "D71",
            "notes":   "D72",
            "wall":    {"A": "E89",  "B": "H89",  "C": "K89"},
            "sg_pit":  {"A": "E101", "B": "H101"},
            "sg_scor": {"A": "E104", "B": "H104"},
        },
        "H2": {
            "name": "Hydraulic Line 2 (Box)",
            "overall": "D119",
            "notes":   "D120",
            "wall":    {"A": "E137", "B": "H137", "C": "K137"},
            "sg_pit":  {"A": "E149", "B": "H149"},
            "sg_scor": {"A": "E152", "B": "H152"},
        },
        "K": {
            "name": "Kill Line (Box)",
            "overall": "D167",
            "notes":   "D168",
            "wall":    {"A": "E185", "B": "H185", "C": "K185"},
            "sg_pit":  {"A": "E197", "B": "H197"},
            "sg_scor": {"A": "E200", "B": "H200"},
        },
        "MT": {
            "name": "MAINTUBE (Box)",
            "overall":  "D215",
            "notes":    "D216",
            "wall":     {"A": "E231", "B": "H231", "C": "K231"},
            "isf_pit":  {"A": "E236", "B": "H236", "C": "K236"},
            "isf_scor": {"A": "E239", "B": "H239", "C": "K239"},
            "ltp_pit":  {"A": "E244", "B": "H244", "C": "K244"},
            "ltp_scor": {"A": "E247", "B": "H247", "C": "K247"},
        },
        "B": {
            "name": "Mud Boost (Box)",
            "overall": "D254",
            "notes":   "D255",
            "wall":    {"A": "E272", "B": "H272", "C": "K272"},
            "sg_pit":  {"A": "E284", "B": "H284"},
            "sg_scor": {"A": "E287", "B": "H287"},
        },
    },
}
