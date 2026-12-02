"""Discounts from vendors: reduce what we owe and add to profit."""
from app import db
from app.models import Order, Transaction, VendorAllocation
from app.money import alloc_due, order_money


def _order(client, items=1):
    client.post("/customers/new", data={"name": "Kingslee"})
    client.post("/vendors/new", data={"name": "Raghu"})
    client.post("/orders/new", data={"customer_id": "1", "title": "League"})
    for n in range(1, items + 1):
        client.post("/orders/1/items/new", data={"name": f"Item {n}", "price_type": "per_piece", "unit_price": "500",
                                                "manual_qty": "10"})
        client.post(f"/items/{n}/allocations/new", data={"vendor_id": "1", "agreed_cost": "3000"})


def test_discount_with_payment_on_order(client):
    _order(client)
    before = order_money(db.session.get(Order, 1)).actual_profit
    client.post("/orders/1/transactions/new", data={"kind": "vendor", "allocation_id": "1", "amount": "2500",
                                                    "discount": "500"})
    alloc = db.session.get(VendorAllocation, 1)
    assert alloc.discount == 500 and alloc.cost == 2500 and alloc_due(alloc) == 0
    assert db.session.query(Transaction).one().amount == 2500
    assert order_money(alloc.item.order).actual_profit == before + 500
    page = client.get("/orders/1?tab=vendors").get_data(as_text=True)
    assert 'name="discount"' in page and 'value="500"' in page


def test_discount_only_and_editing(client):
    _order(client)
    r = client.post("/orders/1/transactions/new", data={"kind": "vendor", "allocation_id": "1", "amount": "",
                                                        "discount": "300"}, follow_redirects=True)
    assert "discount of ₹300" in r.get_data(as_text=True)
    assert db.session.query(Transaction).count() == 0
    client.post("/allocations/1/update", data={"discount": "200"})       # corrected inline on the Vendors tab
    db.session.expire_all()
    assert db.session.get(VendorAllocation, 1).cost == 2800


def test_bulk_pay_with_discount(client):
    _order(client, items=2)                                              # owe 3000 + 3000
    r = client.post("/pay", data={"vendor_id": "1", "amount": "3000", "split_1": "3000", "split_2": "0",
                                  "discount": "400"}, follow_redirects=True)
    assert "and a discount of ₹400" in r.get_data(as_text=True)
    a1, a2 = db.session.get(VendorAllocation, 1), db.session.get(VendorAllocation, 2)
    assert (a1.discount, a2.discount) == (0, 400)                       # item 1 fully paid, so item 2 gets it
    assert alloc_due(a2) == 2600
    r = client.post("/pay", data={"vendor_id": "1", "amount": "100", "split_1": "0", "split_2": "100",
                                  "discount": "9999"}, follow_redirects=True)
    assert "more than what is still owed" in r.get_data(as_text=True)
    r = client.post("/pay", data={"vendor_id": "1", "amount": "100", "split_1": "0", "split_2": "100",
                                  "discount": "abc"}, follow_redirects=True)
    assert r.status_code == 200 and db.session.query(Transaction).count() == 1


def test_per_piece_discount(client):
    _order(client, items=2)                                              # 10 pcs each, owe 3000 + 3000
    client.post("/orders/1/transactions/new", data={"kind": "vendor", "allocation_id": "1", "amount": "1000",
                                                    "discount": "20", "discount_type": "per_piece"})
    assert db.session.get(VendorAllocation, 1).discount == 200          # 20 x 10 pcs
    r = client.post("/pay", data={"vendor_id": "1", "amount": "2000", "split_1": "1000", "split_2": "1000",
                                  "discount": "15", "discount_type": "per_piece"}, follow_redirects=True)
    assert "and a discount of ₹300" in r.get_data(as_text=True)         # 15 x 10 on each of the two items
    a1, a2 = db.session.get(VendorAllocation, 1), db.session.get(VendorAllocation, 2)
    assert (a1.discount, a2.discount) == (350, 150)
    r = client.post("/orders/1/transactions/new", data={"kind": "vendor", "allocation_id": "1", "amount": "",
                                                        "discount": "500", "discount_type": "per_piece"},
                    follow_redirects=True)
    assert "more than what is still owed" in r.get_data(as_text=True)    # 5000 > due
