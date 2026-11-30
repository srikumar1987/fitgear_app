"""Vendor production sheet: what one vendor must make for an order (sizes, counts, player list). No prices."""
from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L

from .business import contact_line
from .formatting import format_date
from .sizes import BLANK, normalise_size, validate_order

GOLD, INK, LIGHT, GREY = "FDB913", "1F2328", "F6F7F9", "6B7280"


def _style(cell, bold=False, fill=None, color=INK, center=False, wrap=False, border=True, size=None):
    thin = Side(style="thin", color="D0D4DA")
    cell.font = Font(bold=bold, color=color, size=size)
    if fill:
        cell.fill = PatternFill("solid", fgColor=fill)
    if border:
        cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
    cell.alignment = Alignment(horizontal="center" if center else "left", vertical="top", wrap_text=wrap)
    return cell


def _number_key(number: str):
    return (0, int(number)) if number.isdigit() else (1, number)


def vendor_items(order, vendor) -> list:
    return [i for i in order.items if any(a.vendor_id == vendor.id for a in i.allocations)]


def build(order, vendor, scale: list[str]) -> bytes:
    items = vendor_items(order, vendor)
    labels = {normalise_size(r.size): r.size for c in vendor.size_charts for r in c.rows}  # vendor's own size names
    show = lambda size: labels.get(size, size) if size else BLANK  # noqa: E731
    used = {s.size or BLANK for i in items for s in i.sizes}
    sizes = [s for s in scale if s in used] + sorted(used - set(scale))
    order_of = {s: n for n, s in enumerate(sizes)}

    wb = Workbook()
    ws = wb.active
    ws.title = "Production sheet"
    ws.sheet_view.showGridLines = False
    ncol = 3 + len(sizes)
    for c, w in enumerate([24, 46] + [8] * len(sizes) + [11], 1):
        ws.column_dimensions[L(c)].width = w

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncol)
    _style(ws.cell(1, 1, "TUR FITGEAR  ·  PRODUCTION SHEET"), bold=True, fill=INK, color=GOLD, size=16, border=False)
    ws.row_dimensions[1].height = 32
    info = [("Vendor", vendor.name), ("Order", f"{order.number} · {order.title}"), ("Team", order.customer.name),
            ("Order date", format_date(order.order_date)), ("Required by", format_date(order.delivery_date)),
            ("Contact", contact_line())]
    r = 3
    for label, value in info:
        _style(ws.cell(r, 1, label), bold=True, color=GREY, border=False)
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=ncol)
        _style(ws.cell(r, 2, value), bold=label in ("Vendor", "Required by"),
               color="DC2626" if label == "Required by" else INK, border=False)
        r += 1

    r += 1
    for c, h in enumerate(["Item", "Details"] + [show(s) for s in sizes] + ["Total pcs"], 1):
        _style(ws.cell(r, c, h), bold=True, fill=GOLD, center=c > 2)
    r += 1
    totals = [0] * len(sizes)
    grand = 0
    for item in items:
        counts = [sum(s.qty or 0 for s in item.sizes if (s.size or BLANK) == size) for size in sizes]
        totals = [a + b for a, b in zip(totals, counts)]
        details = [item.attributes] if item.attributes else []
        options = [f"{line.label} × {line.qty}" for a in item.allocations if a.vendor_id == vendor.id for line in a.lines]
        if options:
            details.append("Options: " + ", ".join(options))
        if not item.sizes:
            details.append("Sizes not entered yet")
        qty = item.qty
        grand += qty
        row = [item.name, " · ".join(details)] + [n or "–" for n in counts] + [qty]
        for c, v in enumerate(row, 1):
            _style(ws.cell(r, c, v), bold=c in (1, ncol), center=c > 2, wrap=c == 2)
        ws.row_dimensions[r].height = 32
        r += 1
    for c, v in enumerate(["TOTAL", ""] + totals + [grand], 1):
        _style(ws.cell(r, c, v), bold=True, fill=INK, color="FFFFFF", center=c > 2)
    r += 2

    notes = []
    approved = [f.original_name for f in order.files if f.kind == "design" and f.approved]
    notes.append(f"Design: approved design {', '.join(approved)}." if approved else "Design: will be shared separately.")
    if any(i.sizes for i in items):
        notes.append("Print names and numbers exactly as in the 'Player list' sheet.")
    if order.notes:
        notes.append(order.notes)

    class _Order:  # only this vendor's items, for the size checks
        pass

    view = _Order()
    view.items = items
    notes += validate_order(view, scale)
    notes.append("Pack each size separately and label the packet: item + size + count.")
    _style(ws.cell(r, 1, "Notes"), bold=True, border=False)
    r += 1
    for note in notes:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ncol)
        _style(ws.cell(r, 1, "•  " + note), wrap=True, border=False)
        r += 1
    r += 1
    _style(ws.cell(r, 1, "Received by (vendor):"), bold=True, border=False)
    _style(ws.cell(r, max(3, ncol - 2), "Date:"), bold=True, border=False)
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    players = wb.create_sheet("Player list")
    players.sheet_view.showGridLines = False
    for col, w in zip("ABCDE", (7, 26, 12, 12, 7)):
        players.column_dimensions[col].width = w
    players.merge_cells("A1:E1")
    _style(players["A1"], bold=True, fill=INK, color=GOLD, size=13, border=False)
    players["A1"] = f"PLAYER LIST  ·  {order.customer.name}  ·  {order.number}"
    r = 3
    for item in [i for i in items if i.sizes]:
        players.merge_cells(start_row=r, start_column=1, end_row=r, end_column=5)
        _style(players.cell(r, 1, f"{item.name}  ({item.qty} pcs)"), bold=True, size=12, border=False)
        r += 1
        for c, h in enumerate(["S.No", "Name on jersey", "Number", "Size", "Qty"], 1):
            _style(players.cell(r, c, h), bold=True, fill=GOLD, center=c != 2)
        r += 1
        rows = sorted(item.sizes, key=lambda s: (order_of.get(s.size or BLANK, 999), _number_key(s.number or "")))
        for n, s in enumerate(rows, 1):
            for c, v in enumerate([n, s.player_name, s.number, show(s.size), s.qty], 1):
                _style(players.cell(r, c, v), fill=LIGHT if n % 2 == 0 else None, center=c != 2)
            r += 1
        r += 1

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
