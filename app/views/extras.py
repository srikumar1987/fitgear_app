"""Dashboard, payment receipts, repeat orders, item templates and business details."""
from __future__ import annotations

from datetime import date, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select

from .. import db
from ..business import get_business, save_business, save_templates, templates
from ..models import (
    ZERO, AllocationLine, Customer, Order, OrderItem, Transaction, Vendor, VendorAllocation, audit,
)
from ..money import alloc_due, customer_balances, order_money, vendor_balances
from .common import text

bp = Blueprint("extras", __name__)
OPEN = ("Delivered", "Closed")


@bp.get("/dashboard")
def dashboard():
    today = date.today()
    week = today + timedelta(days=7)
    orders = db.session.scalars(select(Order)).all()
    rows = [(o, order_money(o)) for o in orders]
    deliveries = sorted([(o, m) for o, m in rows if o.status not in OPEN and o.delivery_date and o.delivery_date <= week],
                        key=lambda r: r[0].delivery_date)
    overdue = sorted([(o, m) for o, m in rows if m.outstanding > 0 and o.due_date and o.due_date < today],
                     key=lambda r: r[0].due_date)
    vendor_due = sorted([(a, alloc_due(a)) for v in db.session.scalars(select(Vendor)) for a in v.allocations
                         if alloc_due(a) > 0 and a.effective_due_date and a.effective_due_date <= week],
                        key=lambda r: r[0].effective_due_date)
    awaiting = [o for o in orders if o.status not in OPEN and any(f.kind == "design" for f in o.files)
                and not any(f.kind == "design" and f.approved for f in o.files)]
    no_sizes = [o for o in orders if o.status in ("Quoted", "Advance received", "In design")
                and o.items and not any(i.sizes for i in o.items)]
    month = [m for o, m in rows if o.order_date.year == today.year and o.order_date.month == today.month]
    counts = {}
    for o in orders:
        counts[o.status] = counts.get(o.status, 0) + 1
    collect = sum((b.balance for b in customer_balances(db.session.scalars(select(Customer)).all()) if b.balance > 0), ZERO)
    pay = sum((b.balance for b in vendor_balances(db.session.scalars(select(Vendor)).all()) if b.balance > 0), ZERO)
    return render_template(
        "dashboard.html", today=today, deliveries=deliveries, overdue=overdue, vendor_due=vendor_due, awaiting=awaiting,
        no_sizes=no_sizes, counts=counts, to_collect=collect, to_pay=pay,
        month_billed=sum((m.billed for m in month), ZERO), month_profit=sum((m.actual_profit for m in month), ZERO),
    )


@bp.get("/transactions/<int:transaction_id>/receipt")
def receipt(transaction_id: int):
    txn = db.get_or_404(Transaction, transaction_id)
    if txn.party_type != "customer" or txn.direction != "in":
        abort(404)
    return render_template("receipt.html", t=txn, order=txn.order, m=order_money(txn.order), business=get_business())


@bp.post("/orders/<int:order_id>/repeat")
def repeat_order(order_id: int):
    """Same customer, items, prices and vendors; new dates; no sizes, payments, quotations or designs."""
    old = db.get_or_404(Order, order_id)
    new = Order(customer=old.customer, title=f"{old.title} (repeat)", order_date=date.today(), notes=old.notes)
    db.session.add(new)
    for item in old.items:
        copy = OrderItem(order=new, name=item.name, attributes=item.attributes, price_type=item.price_type,
                         unit_price=item.unit_price, lump_amount=item.lump_amount, manual_qty=item.manual_qty,
                         position=item.position)
        db.session.add(copy)
        for a in item.allocations:
            alloc = VendorAllocation(item=copy, vendor_id=a.vendor_id, agreed_cost=a.agreed_cost)
            alloc.lines = [AllocationLine(label=l.label, qty=l.qty, rate=l.rate) for l in a.lines]
            db.session.add(alloc)
    db.session.flush()
    audit("order", new.id, "repeat", f"from {old.number}")
    db.session.commit()
    flash(f"{new.number} created as a repeat of {old.number}: same items, prices and vendors. Add the new sizes.", "success")
    return redirect(url_for("orders.detail", order_id=new.id, tab="items"))


@bp.post("/items/<int:item_id>/template")
def save_item_template(item_id: int):
    item = db.get_or_404(OrderItem, item_id)
    entry = {"name": item.name, "attributes": item.attributes, "price_type": item.price_type,
             "unit_price": str(item.unit_price or ZERO), "lump_amount": str(item.lump_amount or ZERO)}
    items = [t for t in templates() if t["name"].lower() != item.name.lower()] + [entry]
    save_templates(sorted(items, key=lambda t: t["name"].lower()))
    db.session.commit()
    flash(f"Saved '{item.name}' as an item template. Pick it when adding items to any order.", "success")
    return redirect(url_for("orders.detail", order_id=item.order_id, tab="items", _anchor=f"item-{item.id}"))


@bp.post("/settings/templates/delete")
def delete_item_template():
    name = request.form.get("name", "")
    save_templates([t for t in templates() if t["name"] != name])
    db.session.commit()
    flash(f"Template '{name}' removed", "success")
    return redirect(url_for("settings.index"))


@bp.post("/settings/business")
def save_business_details():
    save_business({k: text(v) if k != "terms" and k != "address" and k != "bank" else (v or "")
                   for k, v in request.form.items()})
    audit("setting", None, "business", "updated")
    db.session.commit()
    flash("Business details saved. They now appear on quotations, receipts, statements and sheets.", "success")
    return redirect(url_for("settings.index", _anchor="business"))
