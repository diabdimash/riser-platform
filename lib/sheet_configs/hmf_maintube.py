"""Cell coordinates for the HMF MAIN TUBE inspection sheet.

This is the third inspection sheet per joint, filled from the RH photos
(RH BOX and RH PIN). It covers:
    RH  - Riser Hardware (Riser Clamps and Clamp Hardware)
    BM  - Buoyancy Module
    EC  - External Coating (Entire Joint Condition)

The RH row on this sheet receives the worst condition across both sides.
BM and EC are whole-joint items.

Coordinates verified against Annual_Main_Tube_Flanged_Riser_Inspection_Sheet_-_Rev_06.xlsx.
"""

CONFIG = {
    "model":         "HMF",
    "side":          "MainTube",   # not Pin or Box; this is the third sheet
    "template_file": "HMF_MAIN.xlsx",
    "sheet_name":    "MAIN TUBE",

    "meta": {
        "serial":  "B5",
        "rfid":    "L5",
    },

    "components": {
        "RH": {
            "name": "Riser Hardware (Riser Clamps and Clamp Hardware)",
            "condition": "D8",
            "notes":     "D9",
        },
        "BM": {
            "name": "Buoyancy Module",
            "condition": "D22",
            "notes":     "D23",
        },
        "EC": {
            "name": "External Coating (Entire Joint Condition)",
            "condition": "D36",
            "notes":     "D37",
        },
    },
}
