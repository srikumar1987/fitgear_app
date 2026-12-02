"""Phase E part 2: monthly report, customer / vendor history, audit log viewer."""


def _data(client):
    client.post("/customers/new", data={"name": "Kingslee"})
    client.post("/vendors/new", data={"name": "Raghu"})
    client.post("/orders/new", data={"customer_id": "1", "title": "League", "order_date": "2026-03-05",
                                     "delivery_date": "2026-03-20"})
    client.post("/orders/1/items/new", data={"name": "Jersey", "price_type": "per_piece", "unit_price": "500",
                                            "manual_qty": "10"})
    client.post("/orders/1/quotations/new")
    client.post("/quotations/1/approve")
    client.post("/items/1/allocations/new", data={"vendor_id": "1", "agreed_cost": "3000"})
    client.post("/allocations/1/update", data={"received_date": "2026-03-18"})
    client.post("/orders/1/transactions/new", data={"kind": "expense", "amount": "200", "category": "Courier"})


def test_monthly(client):
    _data(client)
    page = client.get("/reports/monthly?year=2026").get_data(as_text=True)
    assert ">Jan<" not in page and "Audit log" in page             # months without orders are hidden
    assert "Mar" in page and "₹5,000" in page and "₹1,800" in page and "Courier" in page   # 5000-3000-200


def test_history(client):
    _data(client)
    page = client.get("/customers/1/history").get_data(as_text=True)
    assert "TUR-0001" in page and "₹1,800" in page
    page = client.get("/vendors/1/history").get_data(as_text=True)
    assert "1 of 1" in page and "₹3,000" in page
    assert "History" in client.get("/directory").get_data(as_text=True)


def test_audit_log(client):
    _data(client)
    page = client.get("/settings/audit").get_data(as_text=True)
    assert "quotation" in page and "approve" in page
    assert "approve" not in client.get("/settings/audit?entity=transaction").get_data(as_text=True)
