"""Customer size sheet: an Excel the team fills in (layout depends on the order), and reading it back."""
from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L
from openpyxl.worksheet.datavalidation import DataValidation

from .old_import import read_sheet, to_text
from .sizes import _find_header, bottom_item_name, parse_player_rows

GOLD, INK, GREY = "FDB913", "1F2328", "6B7280"
SHEET = "Team list"
ROWS = 50
EXAMPLES = [("Virat Kohli", "Virat Kohli", "18", "M", "Full", "M"), ("MS Dhoni", "MS", "07", "L", "Half", "L"),
            ("Rohit Sharma", "Rohit", "45", "M", "Full", "M")]
EXAMPLE_NAMES = {e[0].lower() for e in EXAMPLES}
DEFAULT_QUESTIONS = [("Do you prefer Top Quality Material?", ["Yes", "No"]),
                     ("Round Neck or Collar?", ["Round Neck", "Collar"])]


@dataclass
class Chart:
    label: str
    headers: list[str]            # ["Size", "Chest (in)", ...]
    rows: list[list]              # [["M", 40, 27], ...]


@dataclass
class SheetOptions:
    team: str = ""
    title: str = "TEAM LIST"
    subtitle: str = ""
    jersey: bool = True           # Name on Jersey + Number on Jersey columns
    sleeve: bool = True           # Tshirt Sleeve column
    bottom: str = ""              # "", "Track pants" or "Shorts"
    top_chart: Chart | None = None
    bottom_chart: Chart | None = None
    questions: list[tuple[str, list[str]]] = field(default_factory=list)


def chart_from(size_chart, fallback_sizes: list[str], label: str) -> Chart:
    """A Chart from a SizeChart (vendor), or just a list of sizes when there is none."""
    if size_chart is None:
        return Chart(label, ["Size"], [[s] for s in fallback_sizes])

    def num(v):
        try:
            return float(v) if "." in str(v) else int(v)
        except (TypeError, ValueError):
            return v

    headers = ["Size"] + [f"{m} (in)" if "(" not in m else m for m in size_chart.measures]
    return Chart(label, headers, [[r.size] + [num(v) for v in r.values] for r in size_chart.rows])


def _put(ws, r, c, v=None, bold=False, fill=None, color=INK, center=False, border=True, italic=False, size=None):
    thin = Side(style="thin", color="D0D4DA")
    x = ws.cell(r, c, v)
    x.font = Font(bold=bold, color=color, italic=italic, size=size)
    if fill:
        x.fill = PatternFill("solid", fgColor=fill)
    if border:
        x.border = Border(left=thin, right=thin, top=thin, bottom=thin)
    x.alignment = Alignment(horizontal="center" if center else "left", vertical="center", wrap_text=True)
    return x


def columns_for(opts: SheetOptions) -> list[tuple[str, int]]:
    cols = [("S.No", 6), ("Name", 24)]
    if opts.jersey:
        cols += [("Name on Jersey", 18), ("Number on Jersey", 10)]
    cols.append(("T Shirt Size", 11))
    if opts.sleeve:
        cols.append(("Tshirt Sleeve", 11))
    if opts.bottom:
        cols.append(("Shorts Size" if opts.bottom == "Shorts" else "Track Size", 11))
    return cols


def _box(ws, r, c1, c2, fill=None):
    """Border (and fill) every cell of a merged range, so the whole box is drawn, not just its first cell."""
    thin = Side(style="thin", color="C7CBD1")
    for c in range(c1, c2 + 1):
        cell = ws.cell(r, c)
        cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
        if fill:
            cell.fill = PatternFill("solid", fgColor=fill)


def build(opts: SheetOptions) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    ws.sheet_view.showGridLines = False
    columns = columns_for(opts)
    col = {h: c for c, (h, _) in enumerate(columns, 1)}
    ncol = len(columns)
    cx = ncol + 2                                   # size charts start after a narrow spacer column
    charts = [opts.top_chart] + ([opts.bottom_chart] if opts.bottom else [])
    chart_width = max([len(c.headers) + 1 for c in charts if c] + [2])
    right = cx + chart_width - 1

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=right)
    _put(ws, 1, 1, f"TUR FITGEAR  ·  {opts.title}", bold=True, fill=INK, color=GOLD, size=14, border=False)
    _box(ws, 1, 2, right, INK)
    ws.row_dimensions[1].height = 32
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=right)
    _put(ws, 2, 1, opts.subtitle, color=GREY, italic=True, border=False)
    ws.row_dimensions[2].height = 20

    label_end = 2 if ncol <= 4 else 3               # labels use the first 2-3 columns, the box the rest
    r = 3
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=label_end)
    _put(ws, r, 1, "TEAM NAME", bold=True, fill=GOLD)
    _box(ws, r, 1, label_end, GOLD)
    ws.merge_cells(start_row=r, start_column=label_end + 1, end_row=r, end_column=ncol)
    team_cell = _put(ws, r, label_end + 1, opts.team, bold=True)
    _box(ws, r, label_end + 1, ncol)
    ws.row_dimensions[r].height = 22
    r += 1
    for question, options in opts.questions:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=label_end)
        _put(ws, r, 1, question, bold=True, fill="FFF3CD")
        _box(ws, r, 1, label_end, "FFF3CD")
        ws.merge_cells(start_row=r, start_column=label_end + 1, end_row=r, end_column=ncol)
        _put(ws, r, label_end + 1, None)
        _box(ws, r, label_end + 1, ncol)
        if options:
            dv = DataValidation(type="list", formula1='"' + ",".join(options) + '"', allow_blank=True,
                                showInputMessage=True, promptTitle="Choose", prompt=" / ".join(options))
            ws.add_data_validation(dv)
            dv.add(ws.cell(r, label_end + 1))
        ws.row_dimensions[r].height = 22
        r += 1

    ws.row_dimensions[r].height = 8                 # small gap before the table
    r += 1
    head = r
    for c, (h, w) in enumerate(columns, 1):
        _put(ws, r, c, h, bold=True, fill=GOLD, center=True)
        ws.column_dimensions[L(c)].width = w
    ws.column_dimensions[L(ncol + 1)].width = 3
    ws.row_dimensions[r].height = 32
    first, last = r + 1, r + ROWS
    for i in range(ROWS):
        rr = first + i
        _put(ws, rr, 1, i + 1, center=True, color=GREY)
        for c in range(2, ncol + 1):
            _put(ws, rr, c, None, center=c > 2 and columns[c - 1][0] not in ("Name", "Name on Jersey"))
        if "Number on Jersey" in col:
            ws.cell(rr, col["Number on Jersey"]).number_format = "@"
        ws.row_dimensions[rr].height = 18
    for i, (name, jname, number, size, sleeve, bottom) in enumerate(EXAMPLES):
        values = {"Name": name, "Name on Jersey": jname, "Number on Jersey": number, "T Shirt Size": size,
                  "Tshirt Sleeve": sleeve, "Track Size": bottom, "Shorts Size": bottom}
        for h, c in col.items():
            if h in values:
                ws.cell(first + i, c, values[h]).font = Font(italic=True, color=GREY)
    ws.freeze_panes = ws.cell(first, 1)
    ws.sheet_view.selection[0].activeCell = team_cell.coordinate
    ws.sheet_view.selection[0].sqref = team_cell.coordinate
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    def chart(top: int, ch: Chart, size_col: int) -> int:
        width = len(ch.headers) + 1
        ws.merge_cells(start_row=top, start_column=cx, end_row=top, end_column=cx + width - 1)
        _put(ws, top, cx, ch.label, bold=True, fill=INK, color=GOLD, center=True)
        _box(ws, top, cx, cx + width - 1, INK)
        for j, h in enumerate(ch.headers + ["Count"]):
            _put(ws, top + 1, cx + j, h, bold=True, fill=GOLD, center=True)
            ws.column_dimensions[L(cx + j)].width = 12 if j == 0 else 11
        rng = f"${L(size_col)}${first}:${L(size_col)}${last}"
        for k, row in enumerate(ch.rows):
            rr = top + 2 + k
            for j, v in enumerate(row):
                _put(ws, rr, cx + j, v, center=True)
            _put(ws, rr, cx + len(ch.headers), f"=COUNTIF({rng},{L(cx)}{rr})", center=True, bold=True)
        end = top + 1 + len(ch.rows)
        tr = end + 1
        _put(ws, tr, cx, "TOTAL", bold=True, fill=INK, color="FFFFFF", center=True)
        for j in range(1, len(ch.headers)):
            _put(ws, tr, cx + j, "", fill=INK)
        cc = L(cx + len(ch.headers))
        _put(ws, tr, cx + len(ch.headers), f"=SUM({cc}{top + 2}:{cc}{end})", bold=True, fill=INK, color="FFFFFF",
             center=True)
        if ch.rows:
            dv = DataValidation(type="list", formula1=f"=${L(cx)}${top + 2}:${L(cx)}${end}", allow_blank=True,
                                showErrorMessage=True, errorTitle="Size",
                                error="Please pick a size from the list (see the size chart).")
            ws.add_data_validation(dv)
            dv.add(f"{L(size_col)}{first}:{L(size_col)}{last}")
        return tr + 2

    nxt = chart(head, opts.top_chart or Chart("T-Shirt: size chart", ["Size"], []), col["T Shirt Size"])
    if opts.bottom:
        bcol = col["Shorts Size" if opts.bottom == "Shorts" else "Track Size"]
        nxt = chart(nxt, opts.bottom_chart or Chart(f"{opts.bottom}: size chart", ["Size"], []), bcol)
    if opts.sleeve:
        sc = col["Tshirt Sleeve"]
        dv = DataValidation(type="list", formula1='"Half,Full"', allow_blank=True)
        ws.add_data_validation(dv)
        dv.add(f"{L(sc)}{first}:{L(sc)}{last}")
        ws.merge_cells(start_row=nxt, start_column=cx, end_row=nxt, end_column=cx + 1)
        _put(ws, nxt, cx, "T-Shirt sleeve count", bold=True, fill=INK, color=GOLD, center=True)
        _box(ws, nxt, cx, cx + 1, INK)
        for k, s in enumerate(["Half", "Full"]):
            _put(ws, nxt + 1 + k, cx, s, center=True)
            _put(ws, nxt + 1 + k, cx + 1, f'=COUNTIF(${L(sc)}${first}:${L(sc)}${last},"{s}")', bold=True, center=True)
        _put(ws, nxt + 3, cx, "TOTAL", bold=True, fill=INK, color="FFFFFF", center=True)
        _put(ws, nxt + 3, cx + 1, f"=SUM({L(cx + 1)}{nxt + 1}:{L(cx + 1)}{nxt + 2})", bold=True, fill=INK,
             color="FFFFFF", center=True)

    guide = wb.create_sheet("How to fill")
    guide.sheet_view.showGridLines = False
    guide.column_dimensions["A"].width = 110
    _put(guide, 1, 1, "How to fill this sheet", bold=True, fill=INK, color=GOLD, size=13, border=False)
    tips = ["Fill one row per player on the 'Team list' sheet. The grey rows are examples: replace them with your team.",
            "Name: please give the full name, to avoid confusion when two players have similar names."]
    if opts.jersey:
        tips += ["Name on Jersey: any name you like, exactly as it should be printed.",
                 "Number on Jersey: up to 4 digits. If you want 07 instead of 7, type 07 (it stays 07)."]
    tips.append("T Shirt Size: pick from the list, and check the size chart on the right (measurements in inches).")
    if opts.sleeve:
        tips.append("Tshirt Sleeve: pick Half or Full.")
    if opts.bottom:
        tips.append(f"{'Shorts' if opts.bottom == 'Shorts' else 'Track'} Size: pick from the list, and check its size chart.")
    tips.append("The counts next to the size charts update by themselves as you fill the list. Send the sheet back when done.")
    for i, tip in enumerate(tips, 3):
        _put(guide, i, 1, "•  " + tip, border=False)

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


@dataclass
class FilledSheet:
    players: list[dict]
    team: str
    answers: list[tuple[str, str]]
    bottom_name: str | None
    skipped_examples: int


def read(path: Path) -> FilledSheet:
    """Read a filled customer sheet (or any team list in Excel/CSV). Raises ValueError with a clear message."""
    names, _, _ = read_sheet(path)
    _, _, rows = read_sheet(path, SHEET if SHEET in names else None)
    table = [[to_text(v) for v in row] for row in rows]
    cols, start = _find_header(table)
    if cols is None:
        raise ValueError("Could not find the header row (Name, T Shirt Size, …) in that file.")
    team, answers = "", []
    for row in table[:start - 1]:
        first = (row[0] if row else "").strip()
        if first.upper() == "TEAM NAME":
            team = next((v for v in row[1:] if v), "")
        elif first.endswith("?"):
            answer = next((v for v in row[1:] if v), "")
            if answer:
                answers.append((first, answer))
    name_col = cols.get("name")
    kept, skipped = table[:start], 0
    for row in table[start:]:
        if name_col is not None and name_col < len(row) and row[name_col].strip().lower() in EXAMPLE_NAMES:
            skipped += 1
            continue
        kept.append(row)
    players = parse_player_rows(kept) or []
    return FilledSheet(players, team, answers, bottom_item_name(kept), skipped)
