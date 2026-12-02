from __future__ import annotations

import json
import re
from datetime import date
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for
from sqlalchemy import func, or_, select

from .. import customer_sheet, db, drive_sheets, gdrive, production_sheet
from ..formatting import format_inr
from ..models import (
    ALLOCATION_STATUSES, FILE_KINDS, ORDER_STATUSES, PAYMENT_MODES, PRICE_TYPES, ZERO,
    DEFECT_PAYERS, EXPENSE_CATEGORIES, Adjustment, AllocationLine, Customer, ItemPriceLine, OrderDefect, OrderDriveSheet, SizeChart, Order, OrderItem, Quotation, SizeRow, Transaction, Vendor, VendorAllocation, audit,
    get_setting, to_decimal,
)
from ..money import alloc_due, alloc_paid, vendor_discount, customer_payment_type, order_money
from ..sizes import (
    get_scale, is_bottom_wear, normalise_size, parse_paste, parse_player_list, size_summary, sleeve_label,
    validate_order,
)
from ..business import templates
from .designs import remove_stored
from .common import (
    apply_form, choice, date_or_none, error, get_by_id, int_min0, money, money_or_none, saved, text,
)

bp = Blueprint("orders", __name__)

TABS = [
    ("items", "Items & Sizes"),
    ("quotation", "Quotation"),
    ("designs", "Designs"),
    ("vendors", "Vendors"),
    ("payments", "Payments"),
    ("summary", "Summary"),
]


def _vendor_id(value) -> int:
    vendor = get_by_id(Vendor, value)
    if vendor is None:
        raise ValueError("Choose a vendor")
    return vendor.id


ORDER_FIELDS = {
    "title": text,
    "status": choice(ORDER_STATUSES),
    "order_date": lambda v: date_or_none(v) or date.today(),
    "delivery_date": date_or_none,
    "payment_due_date": date_or_none,
    "notes": text,
}
ITEM_FIELDS = {
    "name": text,
    "attributes": text,
    "price_type": choice(list(PRICE_TYPES)),
    "unit_price": money,
    "lump_amount": money,
    "manual_qty": int_min0,
}
SIZE_FIELDS = {"player_name": text, "number": text, "size": normalise_size, "qty": int_min0}
ALLOCATION_FIELDS = {
    "vendor_id": _vendor_id,
    "agreed_cost": money,
    "actual_cost": money_or_none,
    "discount": money,
    "status": choice(ALLOCATION_STATUSES),
    "received_date": date_or_none,
    "due_date": date_or_none,
}
LINE_FIELDS = {"label": text, "qty": int_min0, "rate": money}
MONEY_FIELDS = {"unit_price", "lump_amount", "agreed_cost", "actual_cost", "discount", "rate"}
DEFAULT_OPTIONS = ["Half sleeve", "Full sleeve", "Sleeveless", "Track pant", "Shorts", "Collar", "Round neck"]


def _back(order: Order, tab: str, anchor: str | None = None):
    return redirect(url_for("orders.detail", order_id=order.id, tab=tab, _anchor=anchor))


def _audit_money(entity: str, obj, changed: dict) -> None:
    for field, (old, new) in changed.items():
        if field in MONEY_FIELDS:
            audit(entity, obj.id, "update", f"{field}: {old} -> {new}")


def quotation_lines(order: Order) -> list[dict]:
    return [
        {
            "name": item.name, "attributes": item.attributes or "", "price_type": item.price_type,
            "qty": item.qty, "unit_price": str(item.unit_price or ZERO),
            "lump_amount": str(item.lump_amount or ZERO), "total": str(item.line_total),
            "options": [{"label": l.label, "qty": l.qty, "rate": str(l.rate), "amount": str(l.amount)}
                        for l in item.price_lines],
        }
        for item in order.items
    ]


def quote_columns(lines: list[dict]) -> dict:
    """Which quotation columns have something to show (empty ones are hidden by default)."""
    def has_money(line, key):
        return to_decimal(line.get(key)) != ZERO

    return {
        "rate": any(l["price_type"] != "lump_sum" for l in lines),
        "lump": any(l["price_type"] != "per_piece" and has_money(l, "lump_amount") for l in lines),
        "details": any((l.get("attributes") or "").strip() for l in lines),
    }


def _quote_context(order: Order, lines: list[dict], total, notes: str, version=None, when=None) -> dict:
    return {"order": order, "lines": lines, "total": total, "notes": notes, "version": version,
            "when": when or date.today(), "cols": quote_columns(lines)}


def ledger_rows(order: Order) -> list[tuple[Transaction, object]]:
    balance, rows = ZERO, []
    for txn in order.transactions:
        balance += txn.amount if txn.direction == "in" else -txn.amount
        rows.append((txn, balance))
    return rows


# ---------------------------------------------------------------- orders

@bp.get("/orders")
def list_orders():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    stmt = select(Order).join(Order.customer).order_by(Order.id.desc())
    if status in ORDER_STATUSES:
        stmt = stmt.where(Order.status == status)
    if q:
        conditions = [Order.title.ilike(f"%{q}%"), Customer.name.ilike(f"%{q}%")]
        number = re.fullmatch(r"(?:TUR-?)?0*(\d+)", q, re.IGNORECASE)
        if number:
            conditions.append(Order.id == int(number.group(1)))
        stmt = stmt.where(or_(*conditions))
    page = db.paginate(stmt, per_page=50, error_out=False)
    counts = dict(db.session.execute(select(Order.status, func.count()).group_by(Order.status)).all())
    rows = [(o, order_money(o)) for o in page.items]
    return render_template(
        "orders/list.html", rows=rows, page=page, q=q, status=status, counts=counts, statuses=ORDER_STATUSES,
    )


@bp.route("/orders/new", methods=["GET", "POST"])
def new_order():
    customers = db.session.scalars(select(Customer).order_by(Customer.name)).all()
    if request.method == "POST":
        new_name = text(request.form.get("new_customer"))
        customer = Customer(name=new_name) if new_name else get_by_id(Customer, request.form.get("customer_id"))
        title = text(request.form.get("title"))
        try:
            order_date = date_or_none(request.form.get("order_date")) or date.today()
            delivery_date = date_or_none(request.form.get("delivery_date"))
        except ValueError as exc:
            flash(str(exc), "danger")
        else:
            if customer is None:
                flash("Choose a customer or type a new customer name", "danger")
            elif not title:
                flash("Give the order a title, for example 'Vintage Warriors jerseys'", "danger")
            else:
                order = Order(customer=customer, title=title, order_date=order_date, delivery_date=delivery_date)
                db.session.add(order)
                db.session.commit()
                return _back(order, "items")
    return render_template(
        "orders/new.html", customers=customers, form=request.form,
        selected=request.values.get("customer_id", type=int), today=date.today(),
    )


@bp.get("/orders/<int:order_id>")
def detail(order_id: int):
    order = db.get_or_404(Order, order_id)
    tab = request.args.get("tab", "items")
    if tab not in dict(TABS):
        tab = "items"
    ctx = {
        "order": order, "m": order_money(order), "tab": tab, "tabs": TABS,
        "statuses": ORDER_STATUSES, "price_types": PRICE_TYPES,
    }
    if tab == "items":
        scale = get_scale()
        ctx.update(scale=scale, summary=size_summary(order, scale), warnings=validate_order(order, scale),
                   sheet=customer_sheet_defaults(order), top_charts=_charts("top"), bottom_charts=_charts("bottom"),
                   drive_connected=gdrive.is_connected(_drive_dir()),
                   drive_folder=drive_sheets.order_folder_name(order), item_templates=templates())
    elif tab == "quotation":
        lines = quotation_lines(order)
        notes = order.quotations[-1].notes if order.quotations else ""
        ctx.update(draft_lines=lines, quote=_quote_context(order, lines, ctx["m"].items_total, notes))
    elif tab == "summary":
        ctx.update(payers=DEFECT_PAYERS)
    elif tab == "designs":
        ctx.update(file_kinds=FILE_KINDS)
    elif tab == "vendors":
        used = db.session.scalars(select(AllocationLine.label).distinct()).all()
        ctx.update(
            option_names=DEFAULT_OPTIONS + sorted(set(used) - set(DEFAULT_OPTIONS)),
            vendors=db.session.scalars(select(Vendor).order_by(Vendor.name)).all(),
            alloc_statuses=ALLOCATION_STATUSES, alloc_paid=alloc_paid, alloc_due=alloc_due,
        )
    elif tab == "payments":
        ctx.update(
            modes=PAYMENT_MODES, ledger=ledger_rows(order), alloc_due=alloc_due, categories=EXPENSE_CATEGORIES,
            allocations=[a for item in order.items for a in item.allocations],
        )
    return render_template("orders/detail.html", **ctx)


@bp.post("/orders/<int:order_id>/update")
def order_update(order_id: int):
    order = db.get_or_404(Order, order_id)
    try:
        changed = apply_form(order, ORDER_FIELDS)
    except ValueError as exc:
        return error(str(exc))
    if not order.title:
        return error("Order title is required")
    if "status" in changed:
        audit("order", order.id, "status", f"{changed['status'][0]} -> {changed['status'][1]}")
    db.session.commit()
    return saved()


@bp.post("/orders/<int:order_id>/delete")
def order_delete(order_id: int):
    order = db.get_or_404(Order, order_id)
    if order.transactions:
        flash("This order has payments recorded. Delete those first, or set the status to Closed.", "danger")
        return _back(order, "summary")
    audit("order", order.id, "delete", f"{order.number} {order.title}")
    stored_files = [f.stored_name for f in order.files]
    db.session.delete(order)
    db.session.commit()
    for stored in stored_files:
        remove_stored(stored)
    flash(f"Deleted {order.number}", "success")
    return redirect(url_for("orders.list_orders"))


@bp.get("/orders/<int:order_id>/strip")
def strip(order_id: int):
    order = db.get_or_404(Order, order_id)
    return render_template("orders/_strip.html", order=order, m=order_money(order))


# ---------------------------------------------------------------- items & sizes

@bp.post("/orders/<int:order_id>/items/new")
def item_new(order_id: int):
    order = db.get_or_404(Order, order_id)
    template = next((t for t in templates() if t["name"] == request.form.get("template")), None)
    item = OrderItem(order=order, name=text(request.form.get("name")) or (template or {}).get("name", ""),
                     position=len(order.items))
    try:
        if template:
            item.attributes, item.price_type = template["attributes"], template["price_type"]
            item.unit_price, item.lump_amount = money(template["unit_price"]), money(template["lump_amount"])
        apply_form(item, {k: v for k, v in ITEM_FIELDS.items() if not template or (request.form.get(k) and k != "price_type")})
    except ValueError as exc:
        flash(str(exc), "danger")
        return _back(order, "items")
    if not item.name:
        flash("Item name is required, for example 'Jersey, half sleeve'", "danger")
        return _back(order, "items")
    db.session.add(item)
    db.session.commit()
    return _back(order, "items", f"item-{item.id}")


@bp.post("/items/<int:item_id>/update")
def item_update(item_id: int):
    item = db.get_or_404(OrderItem, item_id)
    try:
        changed = apply_form(item, ITEM_FIELDS)
    except ValueError as exc:
        return error(str(exc))
    if not item.name:
        return error("Item name is required")
    _audit_money("item", item, changed)
    db.session.commit()
    return saved()


@bp.post("/items/<int:item_id>/delete")
def item_delete(item_id: int):
    item = db.get_or_404(OrderItem, item_id)
    order = item.order
    if any(a.transactions for a in item.allocations):
        flash("Vendor payments are recorded against this item. Delete those payments first.", "danger")
        return _back(order, "items", f"item-{item.id}")
    audit("item", item.id, "delete", item.name)
    for record in order.files:
        if record.item_id == item.id:
            record.item = None
    db.session.delete(item)
    db.session.commit()
    return _back(order, "items")


@bp.get("/items/<int:item_id>/calc")
def item_calc(item_id: int):
    return render_template("orders/_item_calc.html", item=db.get_or_404(OrderItem, item_id))


@bp.post("/items/<int:item_id>/sizes/add")
def size_add(item_id: int):
    item = db.get_or_404(OrderItem, item_id)
    db.session.add(SizeRow(item=item, qty=1, position=len(item.sizes)))
    db.session.commit()
    return _back(item.order, "items", f"item-{item.id}")


@bp.post("/items/<int:item_id>/sizes/paste")
def size_paste(item_id: int):
    item = db.get_or_404(OrderItem, item_id)
    rows = parse_paste(request.form.get("rows", ""), bottom_wear=is_bottom_wear(item.name))
    if not rows:
        flash("Nothing to add. Copy the rows from Excel and paste them into the box.", "danger")
        return _back(item.order, "items", f"item-{item.id}")
    if request.form.get("mode") == "replace":
        item.sizes.clear()
        db.session.flush()
    start = len(item.sizes)
    for offset, row in enumerate(rows):
        db.session.add(SizeRow(item=item, position=start + offset, **row))
    db.session.commit()
    flash(f"Added {len(rows)} size rows to {item.name}", "success")
    return _back(item.order, "items", f"item-{item.id}")


@bp.post("/orders/<int:order_id>/players/paste")
def players_paste(order_id: int):
    """Whole team list in one paste: jerseys split into items by sleeve, plus a track pants item."""
    order = db.get_or_404(Order, order_id)
    players = parse_player_list(request.form.get("rows", ""))
    if players is None:
        flash("Could not find the header row. Copy the header (P.NO, Name, Name on Jersey, Number on Jersey, "
              "T Shirt Size, Tshirt Sleeve, Track Size) together with the players.", "danger")
        return _back(order, "items")
    if not players:
        flash("Found the header but no players under it.", "danger")
        return _back(order, "items")

    groups = group_players(players, text(request.form.get("jersey_item")) or "Jersey",
                           text(request.form.get("track_item")) or "Track pants")
    flash(apply_groups(order, groups, request.form.get("mode") == "replace", len(players)), "success")
    return _back(order, "items")


def group_players(players: list[dict], jersey_base: str, bottom_name: str) -> dict[str, list[dict]]:
    """Jersey rows split into items by sleeve ("Jersey, Half sleeve"), and a bottoms item from the bottoms size."""
    groups: dict[str, list[dict]] = {}
    for p in players:
        row = {"player_name": p["player_name"], "number": p["number"], "qty": p["qty"]}
        if p["size"] or not p["track_size"]:
            label = sleeve_label(p["sleeve"])
            groups.setdefault(f"{jersey_base}, {label}" if label else jersey_base, []).append({**row, "size": p["size"]})
        if p["track_size"]:
            groups.setdefault(bottom_name, []).append({**row, "size": p["track_size"]})
    return groups


def apply_groups(order: Order, groups: dict[str, list[dict]], replace: bool, player_count: int) -> str:
    """Add the size rows to existing items (matched by name) or new items; commit; return a summary message."""
    existing = {i.name.strip().lower(): i for i in order.items}
    created, summary = [], []
    for name, rows in groups.items():
        item = existing.get(name.lower())
        if item is None:
            item = OrderItem(order=order, name=name, price_type="per_piece", position=len(order.items))
            db.session.add(item)
            existing[name.lower()] = item
            created.append(name)
        elif replace:
            item.sizes.clear()
            db.session.flush()
        start = len(item.sizes)
        for offset, row in enumerate(rows):
            db.session.add(SizeRow(item=item, position=start + offset, **row))
        summary.append(f"{name} ({sum(r['qty'] for r in rows)})")
    db.session.commit()
    message = f"Added {player_count} players: " + ", ".join(summary) + "."
    if created:
        message += f" New items: {', '.join(created)}. Set their rates below."
    return message


# ---------------------------------------------------------------- customer size sheet

def _charts(kind: str) -> list[SizeChart]:
    return [c for c in db.session.scalars(select(SizeChart).order_by(SizeChart.vendor_id, SizeChart.id)) if c.kind == kind]


FABRIC_WORDS = [  # (words in the item, words in the chart name): cotton and sublimation have different charts
    (("cotton",), ("cotton",)),
    (("sublimation", "dry-fit", "dry fit", "dryfit", "jersey", "polyester"), ("sublimation", "jersey", "dry")),
]


def _vendor_chart(items, kind: str, words: tuple = ()) -> SizeChart | None:
    for item in items:
        for alloc in item.allocations:
            charts = [c for c in alloc.vendor.size_charts if c.kind == kind]
            preferred = [c for c in charts if any(w in c.name.lower() for w in words)]
            if preferred or charts:
                return (preferred or charts)[0]
    return None


def customer_sheet_defaults(order: Order) -> dict:
    tops = [i for i in order.items if not is_bottom_wear(i.name)]
    bottoms = [i for i in order.items if is_bottom_wear(i.name)]
    jersey = any("jersey" in i.name.lower() for i in tops) or not tops
    bottom = "Shorts" if any("short" in i.name.lower() for i in bottoms) else ("Track pants" if bottoms else "")
    top_text = " ".join(f"{i.name} {i.attributes}" for i in tops).lower()
    fabric = next((words for key, words in FABRIC_WORDS if any(k in top_text for k in key)), ())
    top_chart = (_vendor_chart(tops, "top", fabric)
                 or next((c for c in _charts("top") if fabric and any(w in c.name.lower() for w in fabric)), None)
                 or next(iter(_charts("top")), None))
    words = ("short",) if bottom == "Shorts" else ("track", "pant")
    bottom_chart = _vendor_chart(bottoms, "bottom", words) or next(
        (c for c in _charts("bottom") if any(w in c.name.lower() for w in words)), None)
    first = tops[0] if tops else None
    subtitle = " · ".join(x for x in [first.name if first else order.title, first.attributes if first else ""] if x)
    questions = "\n".join(f"{q} | {', '.join(o)}" for q, o in customer_sheet.DEFAULT_QUESTIONS) if jersey else ""
    return {
        "jersey": jersey,
        "sleeve": jersey or any("sleeve" in f"{i.name} {i.attributes}".lower() for i in tops),
        "bottom": bottom, "top_chart": top_chart.id if top_chart else None,
        "bottom_chart": bottom_chart.id if bottom_chart else None,
        "subtitle": subtitle, "questions": questions,
    }


def _parse_questions(raw: str) -> list[tuple[str, list[str]]]:
    questions = []
    for line in (raw or "").splitlines():
        question, _, options = line.partition("|")
        if question.strip():
            questions.append((question.strip(), [o.strip() for o in options.split(",") if o.strip()]))
    return questions


def _sheet_bytes(order: Order, args) -> bytes:
    bottom = args.get("bottom", "")
    bottom = bottom if bottom in ("Track pants", "Shorts") else ""
    scale = get_scale()
    top_chart = get_by_id(SizeChart, args.get("top_chart"))
    bottom_chart = get_by_id(SizeChart, args.get("bottom_chart")) if bottom else None
    return customer_sheet.build(customer_sheet.SheetOptions(
        team=order.customer.name,
        title=f"TEAM LIST: {order.title.upper()}"[:60],
        subtitle=text(args.get("subtitle")),
        jersey=args.get("jersey") == "1", sleeve=args.get("sleeve") == "1", bottom=bottom,
        top_chart=customer_sheet.chart_from(top_chart, scale, "T-Shirt: size chart"),
        bottom_chart=customer_sheet.chart_from(bottom_chart, scale, f"{bottom}: size chart") if bottom else None,
        questions=_parse_questions(args.get("questions", "")),
    ))


def _sheet_name(order: Order) -> str:
    return re.sub(r"[^A-Za-z0-9 _-]", "", f"{order.number} {order.customer.name} - size sheet").strip()


@bp.get("/orders/<int:order_id>/customer-sheet")
def customer_sheet_download(order_id: int):
    order = db.get_or_404(Order, order_id)
    return send_file(BytesIO(_sheet_bytes(order, request.args)), as_attachment=True,
                     download_name=f"{_sheet_name(order)}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _drive_dir() -> Path:
    return Path(current_app.config["DATA_DIR"])


@bp.post("/orders/<int:order_id>/drive-sheet")
def drive_sheet_create(order_id: int):
    """Create <Team>_<Mon>_<Year> in the main Drive folder, put the size sheet in it, share it (anyone can edit)."""
    order = db.get_or_404(Order, order_id)
    try:
        info = drive_sheets.create_sheet(_drive_dir(), get_setting("drive_orders_folder") or drive_sheets.DEFAULT_ROOT,
                                         drive_sheets.order_folder_name(order), _sheet_name(order),
                                         _sheet_bytes(order, request.form))
    except gdrive.DriveError as exc:
        flash(f"Could not create the sheet in Google Drive: {exc}", "danger")
        return _back(order, "items", "customer-sheet")
    if order.drive_sheet:
        db.session.delete(order.drive_sheet)
        db.session.flush()
    db.session.add(OrderDriveSheet(order=order, **info))
    audit("order", order.id, "drive_sheet", info["link"])
    db.session.commit()
    flash("Size sheet created in Google Drive and shared: anyone with the link can edit. Copy the link below and "
          "send it to the team.", "success")
    return _back(order, "items", "customer-sheet")


@bp.post("/orders/<int:order_id>/drive-sheet/read")
def drive_sheet_read(order_id: int):
    order = db.get_or_404(Order, order_id)
    if not order.drive_sheet:
        abort(404)
    try:
        content = drive_sheets.export_xlsx(_drive_dir(), order.drive_sheet.file_id)
    except gdrive.DriveError as exc:
        flash(str(exc), "danger")
        return _back(order, "items", "customer-sheet")
    token = uuid4().hex
    (_sheet_dir() / f"sizes_{token}.xlsx").write_bytes(content)
    return redirect(url_for("orders.customer_sheet_preview", order_id=order.id, token=token))


@bp.post("/orders/<int:order_id>/drive-sheet/editable")
def drive_sheet_editable(order_id: int):
    order = db.get_or_404(Order, order_id)
    sheet = order.drive_sheet
    if not sheet:
        abort(404)
    editable = request.form.get("editable") == "1"
    try:
        drive_sheets.set_editable(_drive_dir(), sheet.file_id, sheet.permission_id, editable)
    except gdrive.DriveError as exc:
        flash(str(exc), "danger")
        return _back(order, "items", "customer-sheet")
    sheet.editable = editable
    db.session.commit()
    flash("The team can edit the size sheet again." if editable else
          "The size sheet is now view-only for anyone with the link.", "success")
    return _back(order, "items", "customer-sheet")


def _sheet_dir() -> Path:
    folder = Path(current_app.config["DATA_DIR"]) / "imports"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _sheet_path(token: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", token or ""):
        abort(404)
    for ext in (".xlsx", ".xlsm", ".csv"):
        path = _sheet_dir() / f"sizes_{token}{ext}"
        if path.exists():
            return path
    abort(404)


@bp.post("/orders/<int:order_id>/customer-sheet/upload")
def customer_sheet_upload(order_id: int):
    order = db.get_or_404(Order, order_id)
    upload = request.files.get("file")
    ext = Path(upload.filename).suffix.lower() if upload and upload.filename else ""
    if ext not in (".xlsx", ".xlsm", ".csv"):
        flash("Choose the filled size sheet (.xlsx). Old .xls files: open in Excel and Save As .xlsx.", "danger")
        return _back(order, "items")
    token = uuid4().hex
    upload.save(_sheet_dir() / f"sizes_{token}{ext}")
    return redirect(url_for("orders.customer_sheet_preview", order_id=order.id, token=token))


def _read_filled(token: str):
    try:
        return customer_sheet.read(_sheet_path(token))
    except ValueError as exc:
        raise ValueError(str(exc)) from None
    except Exception as exc:  # unreadable file: show a message instead of a server error
        raise ValueError(f"Could not read that file ({exc.__class__.__name__}). Save it again as .xlsx.") from None


def _default_names(order: Order, filled) -> tuple[str, str]:
    tops = [i for i in order.items if not is_bottom_wear(i.name)]
    bottoms = [i for i in order.items if is_bottom_wear(i.name)]
    base = tops[0].name.split(",")[0].strip() if tops else "Jersey"
    bottom = bottoms[0].name if bottoms else (filled.bottom_name or "Track pants")
    return base, bottom


@bp.get("/orders/<int:order_id>/customer-sheet/<token>")
def customer_sheet_preview(order_id: int, token: str):
    order = db.get_or_404(Order, order_id)
    try:
        filled = _read_filled(token)
    except ValueError as exc:
        flash(str(exc), "danger")
        return _back(order, "items")
    base_default, bottom_default = _default_names(order, filled)
    base = text(request.args.get("jersey_item")) or base_default
    bottom = text(request.args.get("bottom_item")) or bottom_default
    groups = group_players(filled.players, base, bottom)
    preview_items = [SimpleNamespace(id=n, name=name, sizes=[SimpleNamespace(**r) for r in rows])
                     for n, (name, rows) in enumerate(groups.items())]
    scale = get_scale()
    preview_order = SimpleNamespace(items=preview_items)
    return render_template(
        "orders/customer_sheet_preview.html", order=order, token=token, filled=filled, groups=groups,
        summary=size_summary(preview_order, scale), warnings=validate_order(preview_order, scale),
        base=base, bottom=bottom, existing={i.name.strip().lower() for i in order.items},
    )


@bp.post("/orders/<int:order_id>/customer-sheet/<token>")
def customer_sheet_confirm(order_id: int, token: str):
    order = db.get_or_404(Order, order_id)
    try:
        filled = _read_filled(token)
    except ValueError as exc:
        flash(str(exc), "danger")
        return _back(order, "items")
    base_default, bottom_default = _default_names(order, filled)
    groups = group_players(filled.players, text(request.form.get("jersey_item")) or base_default,
                           text(request.form.get("bottom_item")) or bottom_default)
    if not groups:
        flash("No players found in the sheet.", "danger")
        return _back(order, "items")
    if filled.answers:
        answers = "; ".join(f"{q} {a}" for q, a in filled.answers)
        order.notes = (order.notes + "\n" if order.notes else "") + f"Customer sheet: {answers}"
    message = apply_groups(order, groups, request.form.get("mode") == "replace", len(filled.players))
    audit("order", order.id, "size_sheet", message[:500])
    db.session.commit()
    _sheet_path(token).unlink(missing_ok=True)
    flash(message, "success")
    return _back(order, "items")


# ---------------------------------------------------------------- customer price per option, defects

@bp.post("/items/<int:item_id>/price-lines/new")
def price_line_new(item_id: int):
    item = db.get_or_404(OrderItem, item_id)
    try:
        line = ItemPriceLine(label=text(request.form.get("label")) or "Option", qty=int_min0(request.form.get("qty")),
                             rate=money(request.form.get("rate")))
    except ValueError as exc:
        flash(str(exc), "danger")
        return _back(item.order, "items", f"item-{item.id}")
    item.price_lines.append(line)
    audit("item", item.id, "price_option", f"{line.label} {line.qty} x {line.rate}")
    db.session.commit()
    return _back(item.order, "items", f"item-{item.id}")


@bp.post("/price-lines/<int:line_id>/delete")
def price_line_delete(line_id: int):
    line = db.get_or_404(ItemPriceLine, line_id)
    item = line.item
    db.session.delete(line)
    db.session.commit()
    return _back(item.order, "items", f"item-{item.id}")


@bp.post("/orders/<int:order_id>/defects/new")
def defect_new(order_id: int):
    order = db.get_or_404(Order, order_id)
    paid_by = request.form.get("paid_by") if request.form.get("paid_by") in DEFECT_PAYERS else "us"
    try:
        defect = OrderDefect(order=order, description=text(request.form.get("description"))[:300] or "Defect",
                             qty=int_min0(request.form.get("qty")) or 1, cost=money(request.form.get("cost")),
                             paid_by=paid_by)
    except ValueError as exc:
        flash(str(exc), "danger")
        return _back(order, "summary")
    db.session.add(defect)
    audit("order", order.id, "defect", f"{defect.description} {defect.cost} {paid_by}")
    db.session.commit()
    return _back(order, "summary")


@bp.post("/defects/<int:defect_id>/delete")
def defect_delete(defect_id: int):
    defect = db.get_or_404(OrderDefect, defect_id)
    order = defect.order
    db.session.delete(defect)
    db.session.commit()
    return _back(order, "summary")


# ---------------------------------------------------------------- vendor production sheet

@bp.get("/orders/<int:order_id>/production-sheet/<int:vendor_id>")
def production_sheet_download(order_id: int, vendor_id: int):
    order = db.get_or_404(Order, order_id)
    vendor = db.get_or_404(Vendor, vendor_id)
    if not production_sheet.vendor_items(order, vendor):
        abort(404)
    name = re.sub(r"[^A-Za-z0-9 _-]", "", f"{order.number} {vendor.name} - production sheet").strip()
    return send_file(BytesIO(production_sheet.build(order, vendor, get_scale())), as_attachment=True,
                     download_name=f"{name}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.post("/items/<int:item_id>/sizes/clear")
def size_clear(item_id: int):
    item = db.get_or_404(OrderItem, item_id)
    item.sizes.clear()
    db.session.commit()
    return _back(item.order, "items", f"item-{item.id}")


@bp.post("/sizes/<int:size_id>/update")
def size_update(size_id: int):
    row = db.get_or_404(SizeRow, size_id)
    try:
        apply_form(row, SIZE_FIELDS)
    except ValueError as exc:
        return error(str(exc))
    db.session.commit()
    return saved((f"size-{row.id}", row.size)) if "size" in request.form else saved()


@bp.post("/sizes/<int:size_id>/delete")
def size_delete(size_id: int):
    row = db.get_or_404(SizeRow, size_id)
    item = row.item
    db.session.delete(row)
    db.session.commit()
    return _back(item.order, "items", f"item-{item.id}")


@bp.get("/orders/<int:order_id>/sizes-summary")
def sizes_summary(order_id: int):
    order = db.get_or_404(Order, order_id)
    scale = get_scale()
    return render_template(
        "orders/_sizes_summary.html", order=order,
        summary=size_summary(order, scale), warnings=validate_order(order, scale),
    )


# ---------------------------------------------------------------- adjustments

@bp.post("/orders/<int:order_id>/adjustments/new")
def adjustment_new(order_id: int):
    order = db.get_or_404(Order, order_id)
    kind = request.form.get("kind")
    try:
        amount = money(request.form.get("amount"))
    except ValueError as exc:
        flash(str(exc), "danger")
        return _back(order, "quotation", "adjustments")
    if kind not in ("charge", "discount") or amount <= 0:
        flash("Choose charge or discount and enter an amount", "danger")
        return _back(order, "quotation", "adjustments")
    adj = Adjustment(order=order, kind=kind, label=text(request.form.get("label")), amount=amount)
    db.session.add(adj)
    db.session.flush()
    audit("adjustment", adj.id, "create", f"{kind} {amount} {adj.label}")
    db.session.commit()
    return _back(order, "quotation", "adjustments")


@bp.post("/adjustments/<int:adjustment_id>/delete")
def adjustment_delete(adjustment_id: int):
    adj = db.get_or_404(Adjustment, adjustment_id)
    order = adj.order
    audit("adjustment", adj.id, "delete", f"{adj.kind} {adj.amount} {adj.label}")
    db.session.delete(adj)
    db.session.commit()
    return _back(order, "quotation", "adjustments")


# ---------------------------------------------------------------- vendor allocations

def _posted_lines() -> list[AllocationLine]:
    """Option rows from the allocate form; blank rows are ignored."""
    form = request.form
    lines = []
    for label, qty, rate in zip(form.getlist("line_label"), form.getlist("line_qty"), form.getlist("line_rate")):
        if not (label.strip() or qty.strip() or rate.strip()):
            continue
        lines.append(AllocationLine(label=text(label) or "Option", qty=int_min0(qty), rate=money(rate)))
    return lines


@bp.post("/items/<int:item_id>/allocations/new")
def allocation_new(item_id: int):
    item = db.get_or_404(OrderItem, item_id)
    try:
        vendor_id = _vendor_id(request.form.get("vendor_id"))
        lines = _posted_lines()
        agreed_cost = ZERO if lines else money(request.form.get("agreed_cost"))
    except ValueError as exc:
        flash(str(exc), "danger")
        return _back(item.order, "vendors", f"item-{item.id}")
    alloc = VendorAllocation(item=item, vendor_id=vendor_id, agreed_cost=agreed_cost, lines=lines)
    db.session.add(alloc)
    db.session.flush()
    audit("allocation", alloc.id, "create", f"agreed_total {alloc.agreed_total} ({len(lines)} options)")
    db.session.commit()
    return _back(item.order, "vendors", f"item-{item.id}")


@bp.post("/allocations/<int:allocation_id>/lines/new")
def allocation_line_new(allocation_id: int):
    alloc = db.get_or_404(VendorAllocation, allocation_id)
    order = alloc.item.order
    try:
        line = AllocationLine(
            label=text(request.form.get("label")) or "Option",
            qty=int_min0(request.form.get("qty")), rate=money(request.form.get("rate")),
        )
    except ValueError as exc:
        flash(str(exc), "danger")
        return _back(order, "vendors", f"item-{alloc.item_id}")
    if not alloc.lines and alloc.agreed_cost:
        audit("allocation", alloc.id, "update", f"agreed_cost {alloc.agreed_cost} -> priced by option")
        alloc.agreed_cost = ZERO
    alloc.lines.append(line)
    db.session.flush()
    audit("allocation_line", line.id, "create", f"{line.label} {line.qty} x {line.rate}")
    db.session.commit()
    return _back(order, "vendors", f"item-{alloc.item_id}")


@bp.post("/alloc-lines/<int:line_id>/update")
def allocation_line_update(line_id: int):
    line = db.get_or_404(AllocationLine, line_id)
    try:
        changed = apply_form(line, LINE_FIELDS)
    except ValueError as exc:
        return error(str(exc))
    if not line.label:
        return error("Option name is required")
    _audit_money("allocation_line", line, changed)
    db.session.commit()
    alloc = line.allocation
    return saved(
        (f"line-amt-{line.id}", format_inr(line.amount)),
        (f"agreed-{alloc.id}", format_inr(alloc.agreed_total)),
        (f"lines-qty-{alloc.id}", str(alloc.lines_qty)),
    )


@bp.post("/alloc-lines/<int:line_id>/delete")
def allocation_line_delete(line_id: int):
    line = db.get_or_404(AllocationLine, line_id)
    alloc = line.allocation
    audit("allocation_line", line.id, "delete", f"{line.label} {line.qty} x {line.rate}")
    db.session.delete(line)
    db.session.commit()
    return _back(alloc.item.order, "vendors", f"item-{alloc.item_id}")


@bp.post("/allocations/<int:allocation_id>/update")
def allocation_update(allocation_id: int):
    alloc = db.get_or_404(VendorAllocation, allocation_id)
    try:
        changed = apply_form(alloc, ALLOCATION_FIELDS)
    except ValueError as exc:
        return error(str(exc))
    set_values = []
    if changed.get("status", (None, None))[1] == "Received" and not alloc.received_date:
        alloc.received_date = date.today()
        set_values.append((f"recv-{alloc.id}", alloc.received_date.isoformat()))
    _audit_money("allocation", alloc, changed)
    db.session.commit()
    return saved(*set_values)


@bp.post("/allocations/<int:allocation_id>/delete")
def allocation_delete(allocation_id: int):
    alloc = db.get_or_404(VendorAllocation, allocation_id)
    order = alloc.item.order
    if alloc.transactions:
        flash("Payments are recorded against this allocation. Delete those payments first.", "danger")
    else:
        audit("allocation", alloc.id, "delete", f"{alloc.vendor.name} {alloc.agreed_total}")
        db.session.delete(alloc)
        db.session.commit()
    return _back(order, "vendors")


@bp.get("/allocations/<int:allocation_id>/calc")
def allocation_calc(allocation_id: int):
    alloc = db.get_or_404(VendorAllocation, allocation_id)
    return render_template("orders/_alloc_calc.html", a=alloc, paid=alloc_paid(alloc), due=alloc_due(alloc))


# ---------------------------------------------------------------- quotations

@bp.post("/orders/<int:order_id>/quotations/new")
def quotation_new(order_id: int):
    order = db.get_or_404(Order, order_id)
    lines = quotation_lines(order)
    if not lines:
        flash("Add items before creating a quotation", "danger")
        return _back(order, "quotation")
    version = max((q.version for q in order.quotations), default=0) + 1
    quote = Quotation(
        order=order, version=version, lines_json=json.dumps(lines),
        total=sum((i.line_total for i in order.items), ZERO), notes=text(request.form.get("notes")),
    )
    if order.status == "Enquiry":
        order.status = "Quoted"
    db.session.add(quote)
    db.session.flush()
    audit("quotation", quote.id, "create", f"v{version} total {quote.total}")
    db.session.commit()
    flash(f"Saved quotation v{version}", "success")
    return _back(order, "quotation")


@bp.post("/quotations/<int:quotation_id>/approve")
def quotation_approve(quotation_id: int):
    quote = db.get_or_404(Quotation, quotation_id)
    for other in quote.order.quotations:
        other.approved = other.id == quote.id
    audit("quotation", quote.id, "approve", f"v{quote.version} total {quote.total}")
    db.session.commit()
    flash(f"Quotation v{quote.version} approved. Billed amount now uses it.", "success")
    return _back(quote.order, "quotation")


@bp.get("/quotations/<int:quotation_id>")
def quotation_print(quotation_id: int):
    quote = db.get_or_404(Quotation, quotation_id)
    return render_template("orders/quote_share.html", **_quote_context(
        quote.order, quote.lines, quote.total, quote.notes, quote.version, quote.created_at.date()))


@bp.get("/orders/<int:order_id>/quote-card")
def quote_draft_share(order_id: int):
    """The current items as a customer-ready card, for a screenshot or PDF."""
    order = db.get_or_404(Order, order_id)
    notes = order.quotations[-1].notes if order.quotations else ""
    return render_template("orders/quote_share.html", **_quote_context(
        order, quotation_lines(order), order_money(order).items_total, notes))


# ---------------------------------------------------------------- order payments

@bp.post("/orders/<int:order_id>/transactions/new")
def transaction_new(order_id: int):
    order = db.get_or_404(Order, order_id)
    kind = request.form.get("kind")
    try:
        amount = money(request.form.get("amount"))
        when = date_or_none(request.form.get("date")) or date.today()
    except ValueError as exc:
        flash(str(exc), "danger")
        return _back(order, "payments")
    try:
        discount = money(request.form.get("discount")) if kind == "vendor" else ZERO
        per_piece = request.form.get("discount_type") == "per_piece"
    except ValueError as exc:
        flash(str(exc), "danger")
        return _back(order, "payments")
    if amount <= 0 and discount <= 0:
        flash("Enter an amount", "danger")
        return _back(order, "payments")
    fields = {"amount": amount, "date": when, "mode": text(request.form.get("mode")), "note": text(request.form.get("note"))}
    if kind == "customer":
        fields.update(direction="in", party_type="customer", customer=order.customer,
                      type=customer_payment_type(order_money(order), amount))
    elif kind == "refund":
        fields.update(direction="out", party_type="customer", customer=order.customer, type="refund")
    elif kind == "vendor":
        alloc = get_by_id(VendorAllocation, request.form.get("allocation_id"))
        if alloc is None or alloc.item.order_id != order.id:
            flash("Choose which vendor and item this payment is for", "danger")
            return _back(order, "payments")
        fields.update(direction="out", party_type="vendor", vendor=alloc.vendor, allocation=alloc, type="vendor_payment")
        if discount > 0:
            rate, discount = discount, vendor_discount(alloc, discount, per_piece)
            if discount > alloc_due(alloc) - max(amount, ZERO):
                flash(f"The discount ({format_inr(discount)}) is more than what is still owed to "
                      f"{alloc.vendor.name} for {alloc.item.name}", "danger")
                return _back(order, "payments")
            alloc.discount = (alloc.discount or ZERO) + discount
            how = f" ({format_inr(rate)} x {alloc.pieces} pcs)" if per_piece else ""
            audit("allocation", alloc.id, "discount", f"{discount}{how} from {alloc.vendor.name} on {order.number}")
            if amount <= 0:
                db.session.commit()
                flash(f"Recorded a discount of {format_inr(discount)}{how} from {alloc.vendor.name}", "success")
                return _back(order, "payments")
    elif kind == "expense":
        category = request.form.get("category", "")
        fields.update(direction="out", party_type="other", type="expense",
                      category=category if category in EXPENSE_CATEGORIES else "Other")
    else:
        abort(400)
    txn = Transaction(order=order, **fields)
    db.session.add(txn)
    db.session.flush()
    audit("transaction", txn.id, "create", f"{txn.type} {amount} on {order.number}")
    db.session.commit()
    flash(f"Recorded {txn.type_label.lower()} of {format_inr(amount)}", "success")
    return _back(order, "payments")


@bp.post("/transactions/<int:transaction_id>/delete")
def transaction_delete(transaction_id: int):
    txn = db.get_or_404(Transaction, transaction_id)
    order = txn.order
    audit("transaction", txn.id, "delete", f"{txn.type} {txn.amount} {txn.date} on {order.number}")
    db.session.delete(txn)
    db.session.commit()
    flash("Payment deleted", "success")
    return _back(order, "payments")
