"""A project config file, as the desktop app wrote them (``_config.xlsx``)."""

import io

import openpyxl


def config_file(serials, model="FTH", site="site-from-file"):
    """A config file laid out as the desktop app wrote them."""
    wb = openpyxl.Workbook()
    ws = wb.active
    rows = [
        ["PROJECT CONFIGURATION"],
        [],
        ["Project Code", "033-26-COR"],
        ["Riser Model", model],
        ["Client", "Transocean", "Client company name."],
        ["Rig", "Corcovado"],
        ["Inspectors", "D. Abdimash, J. Smith"],
        ["Merit Site ID", site, "UUID from Merit for this vessel."],
        [],
        ["JOINT DICTIONARY"],
        ["Map the short number written on each joint to its full serial number."],
        ["Short#", "Serial Number", "Joint Number"],
        *[[short, serial, short] for short, serial in serials.items()],
    ]
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
