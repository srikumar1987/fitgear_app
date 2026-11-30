"""Phase D: business details, WhatsApp links, receipts, dashboard, repeat order, item templates."""
from urllib.parse import unquote

from app import db
from app.business import wa_link
from app.models import Order, OrderItem, Transaction


def _order(client):
    client.post("/customers/new", data={"name": "Kingslee", "phone": "98450 12345"})
    client.post("/vendors/new", data={"name": "Raghu - Jersey"})
    client.post("/orders/new", data={"customer_id": "1", "title": "League", "delivery_date": "2020-01-10"})
    client.post("/orders/1/items/new", data={"name": "Jersey, Half sleeve", "price_type": "per_piece",
                                            "unit_price": "450", "manual_qty": "10", "attributes": "Dry-fit 180 GSM"})
    client.post("/items/1/allocations/new", data={"vendor_id": "1", "line_label": ["Half"], "line_qty": ["10"],
                                                  "line_rate": ["250"]})
    client.post("/orders/1/quotations/new")
    client.post("/quotations/1/approve")


def test_wa_links():
    assert wa_link("98450 12345", "Hi").startswith("https://wa.me/919845012345?text=Hi")
    assert wa_link("+91 98450-12345", "a b").endswith("919845012345?text=a%20b")
    assert wa_link("", "Hi") == "https://wa.me/?text=Hi"


def test_business_details_appear_everywhere(client):
    _order(client)
    client.post("/settings/business", data={"name": "TUR fitgear", "phone": "+91 90000 11111", "upi": "tur@upi",
                                            "terms": "50% advance", "email": "", "address": "", "bank": "HDFC 123"})
    share = client.get("/orders/1/quote-card").get_data(as_text=True)
    assert "tur@upi" in share and "50% advance" in share and "wa.me/919845012345" in share
    client.post("/orders/1/transactions/new", data={"kind": "customer", "amount": "2000", "mode": "UPI"})
    statement = client.get("/statement/customer/1").get_data(as_text=True)
    assert "HDFC 123" in statement and "Send on WhatsApp" in statement
    balances = client.get("/balances").get_data(as_text=True)
    assert "Remind" in balances and "tur%40upi" in balances


def test_receipt(client):
    _order(client)
    client.post("/orders/1/transactions/new", data={"kind": "customer", "amount": "2000", "mode": "UPI"})
    txn = db.session.query(Transaction).one()
    page = client.get(f"/transactions/{txn.id}/receipt").get_data(as_text=True)
    assert "PAYMENT RECEIPT" in page and "₹2,000" in page and "₹2,500" in page        # 4500 billed - 2000
    assert "Receipt" in client.get("/orders/1?tab=payments").get_data(as_text=True)
    client.post("/orders/1/transactions/new", data={"kind": "expense", "amount": "100"})
    expense = db.session.query(Transaction).filter_by(type="expense").one()
    assert client.get(f"/transactions/{expense.id}/receipt").status_code == 404


def test_dashboard(client):
    _order(client)
    page = client.get("/dashboard").get_data(as_text=True)
    assert "Deliveries due in 7 days" in page and "TUR-0001" in page and "sizes not received yet" in page
    assert "Customer payments overdue" in page and "₹4,500" in page


def test_repeat_order_and_item_templates(client):
    _order(client)
    client.post("/orders/1/repeat")
    new = db.session.get(Order, 2)
    assert new.title == "League (repeat)" and new.customer.name == "Kingslee" and not new.transactions
    [item] = new.items
    assert item.name == "Jersey, Half sleeve" and item.unit_price == 450 and not item.sizes
    assert [l.label for l in item.allocations[0].lines] == ["Half"]

    client.post("/items/1/template")
    assert "Jersey, Half sleeve" in client.get("/settings").get_data(as_text=True)
    client.post("/orders/2/items/new", data={"name": "", "template": "Jersey, Half sleeve", "price_type": "per_piece"})
    added = db.session.query(OrderItem).filter_by(order_id=2).order_by(OrderItem.id).all()[-1]
    assert added.attributes == "Dry-fit 180 GSM" and added.unit_price == 450
    client.post("/settings/templates/delete", data={"name": "Jersey, Half sleeve"})
    assert "Save as template" in client.get("/orders/2?tab=items").get_data(as_text=True)
    assert unquote("x") == "x"
