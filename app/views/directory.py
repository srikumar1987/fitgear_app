from __future__ import annotations

import json

from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy import select

from .. import db
from ..models import Customer, SizeChart, SizeChartRow, Vendor, audit
from ..sizes import _split_table
from ..money import customer_balances, vendor_balances
from .common import apply_form, error, int_min0, saved, text

bp = Blueprint("directory", __name__)

CUSTOMER_FIELDS = {"name": text, "phone": text, "email": text, "notes": text}
VENDOR_FIELDS = {"name": text, "phone": text, "credit_days": int_min0, "notes": text}


@bp.get("/directory")
def index():
    tab = "vendors" if request.args.get("tab") == "vendors" else "customers"
    q = request.args.get("q", "").strip()
    model = Vendor if tab == "vendors" else Customer
    stmt = select(model).order_by(model.name)
    if q:
        stmt = stmt.where(model.name.ilike(f"%{q}%"))
    parties = db.session.scalars(stmt).all()
    balances = (vendor_balances if tab == "vendors" else customer_balances)(parties)
    return render_template(
        "directory/index.html", tab=tab, q=q, parties=parties,
        balances={b.party.id: b for b in balances},
    )


def _create(model, fields, tab):
    name = text(request.form.get("name"))
    if not name:
        flash("Name is required", "danger")
        return redirect(url_for("directory.index", tab=tab))
    party = model(name=name)
    try:
        apply_form(party, fields)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("directory.index", tab=tab))
    db.session.add(party)
    db.session.commit()
    flash(f"Added {party.name}", "success")
    return redirect(url_for("directory.index", tab=tab))


def _update(model, party_id, fields):
    party = db.get_or_404(model, party_id)
    try:
        apply_form(party, fields)
    except ValueError as exc:
        return error(str(exc))
    if not party.name:
        return error("Name is required")
    db.session.commit()
    return saved()


@bp.post("/customers/new")
def customer_new():
    return _create(Customer, CUSTOMER_FIELDS, "customers")


@bp.post("/customers/<int:customer_id>/update")
def customer_update(customer_id: int):
    return _update(Customer, customer_id, CUSTOMER_FIELDS)


@bp.post("/customers/<int:customer_id>/delete")
def customer_delete(customer_id: int):
    customer = db.get_or_404(Customer, customer_id)
    if customer.orders or customer.transactions:
        flash(f"{customer.name} has orders or payments and cannot be deleted", "danger")
    else:
        audit("customer", customer.id, "delete", customer.name)
        db.session.delete(customer)
        db.session.commit()
        flash(f"Deleted {customer.name}", "success")
    return redirect(url_for("directory.index", tab="customers"))


@bp.post("/vendors/new")
def vendor_new():
    return _create(Vendor, VENDOR_FIELDS, "vendors")


@bp.post("/vendors/<int:vendor_id>/update")
def vendor_update(vendor_id: int):
    return _update(Vendor, vendor_id, VENDOR_FIELDS)


@bp.post("/vendors/<int:vendor_id>/delete")
def vendor_delete(vendor_id: int):
    vendor = db.get_or_404(Vendor, vendor_id)
    if vendor.allocations or vendor.transactions:
        flash(f"{vendor.name} has allocations or payments and cannot be deleted", "danger")
    else:
        audit("vendor", vendor.id, "delete", vendor.name)
        db.session.delete(vendor)
        db.session.commit()
        flash(f"Deleted {vendor.name}", "success")
    return redirect(url_for("directory.index", tab="vendors"))


# ---------------------------------------------------------------- vendor size charts

CHART_PRESETS = {
    "cotton_tee": ("Cotton tee", "top", "Size\tChest\tLength\n0-1 Yrs\t20\t13\n2-3 Yrs\t22\t15\n4-5 Yrs\t24\t17\n"
                   "6-7 Yrs\t26\t18.5\n8-9 Yrs\t28\t20\n10-11 Yrs\t30\t20.5\n12-13 Yrs\t32\t22.34\n14-15 Yrs\t34\t23.5\n"
                   "16-17 Yrs\t36\t24.5\nS\t38\t26\nM\t40\t27\nL\t42\t28\nXL\t44\t29\n2XL\t46\t30\n3XL\t48\t31\n"
                   "4XL\t50\t32\n5XL\t52\t33\n6XL\t54\t34"),
    "jersey": ("Sublimation jersey", "top", "Size\tChest\n4-5 Yrs\t24\n5-6 Yrs\t26\n6-8 Yrs\t28\n8-10 Yrs\t30\n10-12 Yrs\t32\n"
               "12-14 Yrs\t34\nXS\t36\nS\t38\nM\t40\nL\t42\nXL\t44\nXXL\t46\nXXXL\t48\n4XL\t50"),
    "track": ("Track pants", "bottom", "Size\tHip\n4-5 Yrs\t18\n5-6 Yrs\t20\n6-8 Yrs\t22\n8-10 Yrs\t24\n10-12 Yrs\t26\n"
              "12-14 Yrs\t28\nXS\t30\nS\t32\nM\t34\nL\t36\nXL\t38\nXXL\t40\nXXXL\t42\n4XL\t44"),
    "shorts": ("Shorts", "bottom", "Size\tHip\n4-5 Yrs\t18\n5-6 Yrs\t20\n6-8 Yrs\t22\n8-10 Yrs\t24\n10-12 Yrs\t26\n"
               "12-14 Yrs\t28\nXS\t30\nS\t32\nM\t34\nL\t36\nXL\t38\nXXL\t40\nXXXL\t42\n4XL\t44"),
}


def parse_chart(raw: str) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """'Size<TAB>Chest<TAB>Length' header then one row per size (pasted from Excel)."""
    table = _split_table(raw)
    if not table or "size" not in (table[0][0] or "").lower():
        raise ValueError("The first line must be the header, starting with 'Size' (e.g. Size, Chest, Length).")
    measures = [h for h in table[0][1:] if h]
    rows = [(r[0], [(r[i] if i < len(r) else "") for i in range(1, len(measures) + 1)]) for r in table[1:] if r and r[0]]
    if not rows:
        raise ValueError("Add at least one size under the header.")
    return measures, rows


def _save_chart(chart: SizeChart, name: str, kind: str, raw: str) -> None:
    measures, rows = parse_chart(raw)
    chart.name, chart.kind = name or "Size chart", "bottom" if kind == "bottom" else "top"
    chart.measures_json = json.dumps(measures)
    chart.rows.clear()
    db.session.flush()
    for n, (size, values) in enumerate(rows):
        chart.rows.append(SizeChartRow(size=size, values_json=json.dumps(values), position=n))


def chart_text(chart: SizeChart) -> str:
    return "\n".join(["\t".join(["Size"] + chart.measures)] + ["\t".join([r.size] + r.values) for r in chart.rows])


@bp.get("/vendors/<int:vendor_id>/charts")
def vendor_charts(vendor_id: int):
    vendor = db.get_or_404(Vendor, vendor_id)
    return render_template("directory/charts.html", vendor=vendor, presets=CHART_PRESETS, chart_text=chart_text)


@bp.post("/vendors/<int:vendor_id>/charts/new")
def chart_new(vendor_id: int):
    vendor = db.get_or_404(Vendor, vendor_id)
    preset = CHART_PRESETS.get(request.form.get("preset", ""))
    name, kind, raw = preset if preset else (text(request.form.get("name")), request.form.get("kind"),
                                             request.form.get("rows", ""))
    chart = SizeChart(vendor=vendor)
    db.session.add(chart)
    try:
        _save_chart(chart, name, kind, raw)
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
        return redirect(url_for("directory.vendor_charts", vendor_id=vendor.id))
    audit("size_chart", None, "create", f"{vendor.name}: {chart.name}")
    db.session.commit()
    flash(f"Size chart '{chart.name}' added for {vendor.name}", "success")
    return redirect(url_for("directory.vendor_charts", vendor_id=vendor.id))


@bp.post("/charts/<int:chart_id>/update")
def chart_update(chart_id: int):
    chart = db.get_or_404(SizeChart, chart_id)
    try:
        _save_chart(chart, text(request.form.get("name")), request.form.get("kind"), request.form.get("rows", ""))
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    else:
        audit("size_chart", chart.id, "update", chart.name)
        db.session.commit()
        flash(f"Size chart '{chart.name}' saved", "success")
    return redirect(url_for("directory.vendor_charts", vendor_id=chart.vendor_id))


@bp.post("/charts/<int:chart_id>/delete")
def chart_delete(chart_id: int):
    chart = db.get_or_404(SizeChart, chart_id)
    vendor_id = chart.vendor_id
    audit("size_chart", chart.id, "delete", chart.name)
    db.session.delete(chart)
    db.session.commit()
    flash("Size chart removed", "success")
    return redirect(url_for("directory.vendor_charts", vendor_id=vendor_id))
