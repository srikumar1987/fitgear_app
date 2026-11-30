"""Phase E part 1: customer price per option, defects & reprints, expense categories, schema upgrade."""
import sqlite3

from app import db
from app.models import OrderItem, Transaction
from app.money import order_money


def _order(client):
    client.post("/customers/new", data={"name": "Kingslee"})
    client.post("/orders/new", data={"customer_id": "1", "title": "League"})
    client.post("/orders/1/items/new", data={"name": "Jersey", "price_type": "per_piece", "unit_price": "450"})


def test_price_by_option(client):
    _order(client)
    client.post("/items/1/price-lines/new", data={"label": "Half sleeve", "qty": "20", "rate": "450"})
    client.post("/items/1/price-lines/new", data={"label": "Full sleeve", "qty": "30", "rate": "500"})
    item = db.session.get(OrderItem, 1)
    assert item.qty == 50 and item.line_total == 24000                 # 9000 + 15000
    client.post("/orders/1/quotations/new")
    assert "Full sleeve: 30 × ₹500 = ₹15,000" in client.get("/quotations/1").get_data(as_text=True)
    client.post(f"/price-lines/{item.price_lines[0].id}/delete")
    db.session.expire_all()
    assert db.session.get(OrderItem, 1).line_total == 15000


def test_defects_reduce_profit_only_when_we_pay(client):
    _order(client)
    client.post("/orders/1/defects/new", data={"description": "Misprint #7", "qty": "1", "cost": "300", "paid_by": "us"})
    client.post("/orders/1/defects/new", data={"description": "Wrong size", "qty": "1", "cost": "250", "paid_by": "vendor"})
    order = db.session.get(OrderItem, 1).order
    assert order_money(order).defects == 300
    page = client.get("/orders/1?tab=summary").get_data(as_text=True)
    assert "Misprint #7" in page and "Reprints we paid" in page


def test_expense_category(client):
    _order(client)
    client.post("/orders/1/transactions/new", data={"kind": "expense", "amount": "120", "category": "Courier"})
    assert db.session.query(Transaction).one().category == "Courier"
    assert "Courier" in client.get("/orders/1?tab=payments").get_data(as_text=True)


def test_schema_upgrade_adds_missing_column(tmp_path, monkeypatch):
    data = tmp_path / "old"
    data.mkdir()
    conn = sqlite3.connect(data / "tur_fitgear.db")
    conn.execute("CREATE TABLE ledger (id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL)")  # an older database
    conn.commit()
    conn.close()
    monkeypatch.setenv("TUR_DATA_DIR", str(data))
    from app import create_app

    app = create_app({"TESTING": True, "SECRET_KEY": "t"})
    with app.app_context():
        cols = [r[1] for r in db.session.execute(db.text("PRAGMA table_info(ledger)"))]
        db.engine.dispose()
    assert "category" in cols
