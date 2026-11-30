"""Monthly profit, customer / vendor history and the audit log viewer."""
from __future__ import annotations

from datetime import date

from flask import Blueprint, render_template, request
from sqlalchemy import select

from .. import db
from ..models import ZERO, AuditLog, Customer, OldOrder, Order, Transaction, Vendor
from ..money import alloc_paid, order_money

bp = Blueprint("insights", __name__)
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@bp.get("/reports/monthly")
def monthly():
    orders = db.session.scalars(select(Order)).all()
    old = db.session.scalars(select(OldOrder)).all()
    years = sorted({o.order_date.year for o in orders} | {o.year for o in old} | {date.today().year}, reverse=True)
    year = request.args.get("year", type=int) or years[0]
    rows = {m: {"billed": ZERO, "spent": ZERO, "profit": ZERO, "orders": 0} for m in range(1, 13)}
    for o in orders:
        if o.order_date.year == year:
            m, r = order_money(o), rows[o.order_date.month]
            r["billed"] += m.billed
            r["spent"] += m.vendor_cost + m.expenses + m.defects
            r["profit"] += m.actual_profit
            r["orders"] += 1
    for o in old:
        if o.year == year and o.order_date:
            r = rows[o.order_date.month]
            r["billed"] += o.billed or ZERO
            r["spent"] += o.spent or ZERO
            r["profit"] += o.profit or ZERO
            r["orders"] += 1
    expenses = {}
    for t in db.session.scalars(select(Transaction).where(Transaction.type == "expense")):
        if t.date.year == year:
            expenses[t.category or "Other"] = expenses.get(t.category or "Other", ZERO) + t.amount
    top = max([r["billed"] for r in rows.values()] + [ZERO]) or 1
    return render_template("reports/monthly.html", rows=rows, months=MONTHS, year=year, years=years, top=top,
                           expenses=sorted(expenses.items(), key=lambda kv: -kv[1]),
                           totals={k: sum((r[k] for r in rows.values()), ZERO) for k in ("billed", "spent", "profit")})


@bp.get("/customers/<int:customer_id>/history")
def customer_history(customer_id: int):
    customer = db.get_or_404(Customer, customer_id)
    rows = [(o, order_money(o)) for o in sorted(customer.orders, key=lambda o: o.order_date, reverse=True)]
    paid_days = []
    for o, m in rows:
        last_in = max((t.date for t in o.transactions if t.direction == "in"), default=None)
        if m.billed and m.outstanding <= 0 and last_in and o.delivery_date:
            paid_days.append((last_in - o.delivery_date).days)
    billed = sum((m.billed for _, m in rows), ZERO)
    profit = sum((m.actual_profit for _, m in rows), ZERO)
    return render_template("directory/history.html", party=customer, kind="customer", rows=rows, billed=billed,
                           profit=profit, avg_pay=round(sum(paid_days) / len(paid_days)) if paid_days else None)


@bp.get("/vendors/<int:vendor_id>/history")
def vendor_history(vendor_id: int):
    vendor = db.get_or_404(Vendor, vendor_id)
    allocs = sorted(vendor.allocations, key=lambda a: a.item.order.order_date, reverse=True)
    rows = [(a, alloc_paid(a)) for a in allocs]
    received = [a for a in allocs if a.received_date and a.item.order.delivery_date]
    on_time = sum(1 for a in received if a.received_date <= a.item.order.delivery_date)
    return render_template("directory/history.html", party=vendor, kind="vendor", rows=rows,
                           billed=sum((a.cost for a in allocs), ZERO), profit=None,
                           on_time=f"{on_time} of {len(received)}" if received else None)


@bp.get("/settings/audit")
def audit_log():
    entity = request.args.get("entity", "")
    stmt = select(AuditLog).order_by(AuditLog.id.desc())
    if entity:
        stmt = stmt.where(AuditLog.entity == entity)
    page = db.paginate(stmt, per_page=100, error_out=False)
    entities = sorted(db.session.scalars(select(AuditLog.entity).distinct()))
    return render_template("settings/audit.html", page=page, entity=entity, entities=entities)
