"""Excel xlsx → HTML grid widget.

Renders a generated ``.xlsx`` file as an HTML ``<table>`` mimicking
Excel's grid (column letters, row numbers, merged cells, column widths,
row heights, per-cell font/fill/border/alignment).

Carried over from the desktop application's Review tab, where operators
already know what a preview looks like. Pure function: takes the sheet's
bytes, as filed in Drive, and returns an HTML string.

Every value placed in the page is escaped. Cell text comes from findings,
which come from photographs and operators' typing; none of it may be
interpreted as markup.

Bounds detection: ``ws.print_area`` first, with a fallback that scans
for last-content row/col so unbounded templates don't render their
1000-row blank tail.

Theme color resolution: workbooks ship their own ``theme1.xml`` palette
that may override Office defaults — we extract it via ``_wb_theme_palette``
and pass it through to ``_resolve_theme_color_with_palette`` so accent
colors render correctly (the riser sheet templates use accent1=#4472C4
where Office's default would be #5B9BD5).
"""

import html
import io
import logging

logger = logging.getLogger(__name__)


def _parse_print_area(s: str):
    """Parse a print_area string like '$A$1:$M$45' to (r1, c1, r2, c2).

    Handles single ranges (multi-range print areas use the first range).
    Returns None if the string is missing or unparseable.
    """
    if not s:
        return None
    import re
    s = s.replace('$', '').upper().split(',')[0].strip()
    if '!' in s:
        s = s.split('!', 1)[1]
    m = re.match(r'^([A-Z]+)(\d+):([A-Z]+)(\d+)$', s)
    if not m:
        return None

    def col_to_num(letters: str) -> int:
        n = 0
        for c in letters:
            n = n * 26 + (ord(c) - ord('A') + 1)
        return n

    return (int(m.group(2)), col_to_num(m.group(1)),
            int(m.group(4)), col_to_num(m.group(3)))


def _effective_bounds(ws, max_row_scan: int = 300,
                      max_col_scan: int = 50) -> tuple[int, int]:
    """When print_area is empty, scan to find the last row/col that has a
    value or a real (solid) fill. Used so we don't render the full 1000-row
    blank tail of an unbounded template. Capped for performance."""
    last_row = 1
    last_col = 1
    rmax = min(ws.max_row or 1, max_row_scan)
    cmax = min(ws.max_column or 1, max_col_scan)

    for row in ws.iter_rows(min_row=1, max_row=rmax,
                            min_col=1, max_col=cmax):
        for cell in row:
            has_content = (
                cell.value is not None
                or (cell.fill and cell.fill.patternType == 'solid')
            )
            if has_content:
                if cell.row > last_row:
                    last_row = cell.row
                if cell.column > last_col:
                    last_col = cell.column

    # Merged ranges can extend the visible bounds even past the anchor cell
    for mr in ws.merged_cells.ranges:
        if mr.max_row <= rmax and mr.max_row > last_row:
            last_row = mr.max_row
        if mr.max_col <= cmax and mr.max_col > last_col:
            last_col = mr.max_col

    return last_row, last_col


# Office default theme palette — used when a workbook references theme
# colors without bundling its own theme. This covers >95% of user files.
# Indices follow OOXML's clrScheme order.
_THEME_COLORS = [
    'ffffff',  # 0: lt1 (background1)
    '000000',  # 1: dk1 (text1)
    'e7e6e6',  # 2: lt2 (background2)
    '44546a',  # 3: dk2 (text2)
    '5b9bd5',  # 4: accent1
    'ed7d31',  # 5: accent2
    'a5a5a5',  # 6: accent3
    'ffc000',  # 7: accent4
    '4472c4',  # 8: accent5
    '70ad47',  # 9: accent6
    '0563c1',  # 10: hlink
    '954f72',  # 11: folHlink
]


def _resolve_theme_color(theme_idx, tint: float):
    """Resolve an OOXML theme color (index + tint) to a 6-char rgb hex.

    The tint formula is from ECMA-376: in HSL space, tint > 0 lightens
    toward white (L = L*(1-tint) + tint), tint < 0 darkens toward black
    (L = L*(1+tint)). Returns None if the index is out of range.
    """
    if theme_idx is None:
        return None
    try:
        idx = int(theme_idx)
    except Exception:
        return None
    if not 0 <= idx < len(_THEME_COLORS):
        return None
    base = _THEME_COLORS[idx]
    r = int(base[0:2], 16)
    g = int(base[2:4], 16)
    b = int(base[4:6], 16)

    if not tint or abs(tint) < 0.001:
        return base

    import colorsys
    h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    if tint < 0:
        l = l * (1 + tint)
    else:
        l = l * (1 - tint) + tint
    l = max(0.0, min(1.0, l))
    nr, ng, nb = colorsys.hls_to_rgb(h, l, s)
    return f"{int(round(nr * 255)):02x}{int(round(ng * 255)):02x}{int(round(nb * 255)):02x}"


def _wb_theme_palette(wb) -> list:
    """Extract the workbook's theme palette (12 srgb hex strings) from its
    embedded theme1.xml. Falls back to Office defaults for any element it
    can't resolve, since some workbooks ship custom accent colors that
    don't match Office's standard palette.

    Order follows OOXML clrScheme: lt1, dk1, lt2, dk2, accent1..6, hlink,
    folHlink. Note: in the XML, dk1/lt1 appear in the *opposite* order
    from how they're indexed (Excel quirk) — we swap them back to match
    the index expected by cell.fill.fgColor.theme.
    """
    palette = list(_THEME_COLORS)  # start with defaults
    try:
        raw = getattr(wb, 'loaded_theme', None)
        if not raw:
            return palette
        xml = raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)
        import re
        m = re.search(r'<a:clrScheme[^>]*>(.*?)</a:clrScheme>', xml, re.S)
        if not m:
            return palette
        scheme = m.group(1)
        # OOXML order in clrScheme element: dk1, lt1, dk2, lt2, accent1..6,
        # hlink, folHlink. But the *theme index* used in cells maps:
        # 0=lt1, 1=dk1, 2=lt2, 3=dk2, 4..9=accent1..6, 10=hlink, 11=folHlink.
        # So we swap dk1<->lt1 and dk2<->lt2 from the XML order.
        order_xml = ['dk1', 'lt1', 'dk2', 'lt2',
                     'accent1', 'accent2', 'accent3', 'accent4',
                     'accent5', 'accent6', 'hlink', 'folHlink']
        # Map XML name -> position used by the theme index
        name_to_idx = {
            'lt1': 0, 'dk1': 1, 'lt2': 2, 'dk2': 3,
            'accent1': 4, 'accent2': 5, 'accent3': 6, 'accent4': 7,
            'accent5': 8, 'accent6': 9, 'hlink': 10, 'folHlink': 11,
        }
        for name in order_xml:
            block = re.search(
                rf'<a:{name}>(.*?)</a:{name}>', scheme, re.S)
            if not block:
                continue
            inner = block.group(1)
            srgb = re.search(r'<a:srgbClr\s+val="([0-9A-Fa-f]{6})"', inner)
            if srgb:
                palette[name_to_idx[name]] = srgb.group(1).lower()
                continue
            # sysClr (used for dk1/lt1) carries lastClr as the resolved value
            sys = re.search(r'<a:sysClr[^/]*lastClr="([0-9A-Fa-f]{6})"', inner)
            if sys:
                palette[name_to_idx[name]] = sys.group(1).lower()
    except Exception:
        pass
    return palette


def _resolve_theme_color_with_palette(theme_idx, tint: float, palette: list):
    """Same as _resolve_theme_color but uses a provided palette (e.g. one
    extracted from the workbook) instead of the Office defaults."""
    if theme_idx is None:
        return None
    try:
        idx = int(theme_idx)
    except Exception:
        return None
    if not 0 <= idx < len(palette):
        return None
    base = palette[idx]
    r = int(base[0:2], 16)
    g = int(base[2:4], 16)
    b = int(base[4:6], 16)

    if not tint or abs(tint) < 0.001:
        return base

    import colorsys
    h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    if tint < 0:
        l = l * (1 + tint)
    else:
        l = l * (1 - tint) + tint
    l = max(0.0, min(1.0, l))
    nr, ng, nb = colorsys.hls_to_rgb(h, l, s)
    return f"{int(round(nr * 255)):02x}{int(round(ng * 255)):02x}{int(round(nb * 255)):02x}"


def _cell_inline_style(cell, palette=None) -> str:
    """Build an inline CSS string from openpyxl cell formatting.

    Covers bold/italic/size, font color, fill color, alignment, wrap_text,
    and per-side borders. Theme/indexed colors aren't supported (we silently
    drop them). Cells without an actual fill (patternType=None) are skipped
    even if their fgColor.rgb is set, since openpyxl returns '00000000'
    as a sentinel for "no color" — interpreting that as black caused the
    whole sheet to render nearly all-black.
    """
    styles = []

    def _solid_rgb(color_obj):
        """Return rgb hex (lowercase, 6-char) for a real opaque color.
        Handles type='rgb' (raw ARGB) and type='theme' (theme idx + tint).
        Returns None for indexed colors and for the '00xxxxxx' transparent
        sentinel that Excel uses to mean 'no color set'."""
        if not color_obj:
            return None
        ctype = getattr(color_obj, 'type', None)
        if ctype == 'rgb':
            rgb_raw = getattr(color_obj, 'rgb', None)
            if not rgb_raw:
                return None
            try:
                rgb = str(rgb_raw)
            except Exception:
                return None
            if len(rgb) == 8:
                # ARGB — alpha 00 means transparent / no color set
                if rgb[:2] == '00':
                    return None
                rgb = rgb[2:]
            if len(rgb) != 6:
                return None
            return rgb.lower()
        if ctype == 'theme':
            theme_idx = getattr(color_obj, 'theme', None)
            tint = getattr(color_obj, 'tint', 0.0) or 0.0
            try:
                tint_f = float(tint)
            except Exception:
                tint_f = 0.0
            if palette is not None:
                return _resolve_theme_color_with_palette(
                    theme_idx, tint_f, palette)
            return _resolve_theme_color(theme_idx, tint_f)
        return None

    f = cell.font
    if f:
        if f.bold:
            styles.append('font-weight:600')
        if f.italic:
            styles.append('font-style:italic')
        if f.size and abs(f.size - 11) > 0.5:
            sz = max(9, min(int(f.size), 22))
            styles.append(f'font-size:{sz}px')
        rgb = _solid_rgb(f.color)
        if rgb and rgb != '000000':
            styles.append(f'color:#{rgb}')

    fill = cell.fill
    if fill and fill.patternType == 'solid':
        rgb = _solid_rgb(fill.fgColor)
        if rgb and rgb != 'ffffff':
            styles.append(f'background:#{rgb}')

    al = cell.alignment
    if al:
        if al.horizontal in ('left', 'center', 'right', 'justify'):
            styles.append(f'text-align:{al.horizontal}')
        if al.vertical:
            v_map = {'top': 'top', 'center': 'middle', 'bottom': 'bottom'}
            styles.append(
                f'vertical-align:{v_map.get(al.vertical, "middle")}')
        if al.wrap_text:
            styles.append('white-space:normal')

    b = cell.border
    if b:
        for side in ('left', 'right', 'top', 'bottom'):
            bs = getattr(b, side, None)
            if not bs or not bs.style:
                continue
            color = '94a3b8'
            rgb = _solid_rgb(bs.color)
            if rgb:
                color = rgb
            w = '2px' if bs.style in ('thick', 'double', 'medium') else '1px'
            styles.append(f'border-{side}:{w} solid #{color}')

    return ';'.join(styles)


def xlsx_grid_html(content: bytes) -> str:
    """Render an xlsx (as bytes) as an HTML grid mimicking Excel.

    Bounds are determined by ws.print_area if defined, otherwise by the
    sheet's used range (max_row / max_column). Preserves merged cells,
    column widths, row heights, and per-cell formatting (bold, fills,
    borders, alignment, text colors)."""
    try:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
        ws = wb.active
    except Exception as e:
        return ('<div class="sheet-error">Could not read the spreadsheet: '
                f'{html.escape(str(e))}</div>')

    # Resolve the workbook's actual theme palette (templates often ship
    # custom accent colors, e.g. accent1=#4472C4 instead of the Office
    # default #5B9BD5)
    palette = _wb_theme_palette(wb)

    # Bounds: print area first, scan for last-content as fallback (templates
    # without print_area set max_row=1000 and that produces a 1000-row blank
    # tail that's both slow and visually broken).
    pa = _parse_print_area(getattr(ws, 'print_area', None))
    if pa:
        r1, c1, r2, c2 = pa
    else:
        r1, c1 = 1, 1
        r2, c2 = _effective_bounds(ws)
    r2 = min(r2, r1 + 800)
    c2 = min(c2, c1 + 60)

    # Collect cell values + per-cell inline styles
    cell_values: dict = {}
    cell_styles: dict = {}
    for row in ws.iter_rows(min_row=r1, max_row=r2, min_col=c1, max_col=c2):
        for cell in row:
            if cell.value is not None:
                cell_values[(cell.row, cell.column)] = cell.value
            try:
                style = _cell_inline_style(cell, palette=palette)
            except Exception:
                style = ''
            if style:
                cell_styles[(cell.row, cell.column)] = style

    # Merged ranges (clipped to bounds)
    skip: set = set()
    span: dict = {}
    for mr in ws.merged_cells.ranges:
        m_r1, m_c1 = mr.min_row, mr.min_col
        m_r2, m_c2 = mr.max_row, mr.max_col
        if m_r1 > r2 or m_r2 < r1 or m_c1 > c2 or m_c2 < c1:
            continue
        m_r1 = max(m_r1, r1); m_c1 = max(m_c1, c1)
        m_r2 = min(m_r2, r2); m_c2 = min(m_c2, c2)
        span[(m_r1, m_c1)] = (m_r2 - m_r1 + 1, m_c2 - m_c1 + 1)
        for r in range(m_r1, m_r2 + 1):
            for c in range(m_c1, m_c2 + 1):
                if (r, c) != (m_r1, m_c1):
                    skip.add((r, c))

    def col_letter(n: int) -> str:
        s = ""
        while n > 0:
            s = chr(((n - 1) % 26) + 65) + s
            n = (n - 1) // 26
        return s

    # Column widths from the workbook (Excel units → px ≈ × 7.5)
    # 16px floor lets narrow spacer columns (e.g. width=2.66) render
    # close to their actual size instead of being padded out to 48px.
    col_widths_px: dict = {}
    for c in range(c1, c2 + 1):
        cl = col_letter(c)
        cd = ws.column_dimensions.get(cl)
        if cd and cd.width:
            col_widths_px[c] = max(16, int(cd.width * 7.5))

    # Row heights (points → px ≈ × 1.33)
    row_heights_px: dict = {}
    for r in range(r1, r2 + 1):
        rd = ws.row_dimensions.get(r)
        if rd and rd.height:
            row_heights_px[r] = max(20, int(rd.height * 1.33))

    wb.close()

    parts = ['<div class="excel-grid-wrap"><table class="excel-grid">']

    # colgroup so column widths render consistently with merges/borders
    parts.append('<colgroup><col style="width:42px;">')
    for c in range(c1, c2 + 1):
        w = col_widths_px.get(c, 64)
        parts.append(f'<col style="width:{w}px;">')
    parts.append('</colgroup>')

    # Header row (column letters)
    parts.append('<thead><tr><th class="excel-corner"></th>')
    for c in range(c1, c2 + 1):
        parts.append(f'<th class="excel-col">{col_letter(c)}</th>')
    parts.append('</tr></thead><tbody>')

    # Data rows
    for r in range(r1, r2 + 1):
        row_attr = ''
        if r in row_heights_px:
            row_attr = f' style="height:{row_heights_px[r]}px;"'
        parts.append(f'<tr{row_attr}><th class="excel-row">{r}</th>')
        for c in range(c1, c2 + 1):
            if (r, c) in skip:
                continue
            attrs = ''
            if (r, c) in span:
                rspan, cspan = span[(r, c)]
                if rspan > 1:
                    attrs += f' rowspan="{rspan}"'
                if cspan > 1:
                    attrs += f' colspan="{cspan}"'
            style = cell_styles.get((r, c), '')
            style_attr = f' style="{style}"' if style else ''
            v = cell_values.get((r, c), '')
            v_esc = html.escape(str(v)).replace('\n', '<br>')
            parts.append(f'<td{attrs}{style_attr}>{v_esc}</td>')
        parts.append('</tr>')
    parts.append('</tbody></table></div>')
    return ''.join(parts)

