"""Phase A + B: vendor size charts, customer size sheet (download, fill, upload, preview, confirm), production sheet."""
from io import BytesIO
from types import SimpleNamespace as N

from openpyxl import load_workbook

from app import db
from app.models import OrderItem, SizeChart, SizeRow
from app.sizes import get_scale, normalise_size, validate_order


def _setup(client, items=("Jersey, Half sleeve",)):
    client.post("/customers/new", data={"name": "Vintage Warriors"})
    client.post("/vendors/new", data={"name": "Raghu - Jersey"})
    client.post("/orders/new", data={"customer_id": "1", "title": "League jerseys"})
    for name in items:
        client.post("/orders/1/items/new", data={"name": name, "price_type": "per_piece", "unit_price": "450"})


def test_kids_sizes_and_number_rules():
    assert normalise_size("4-5 Yrs") == "4-5 Yrs" and normalise_size("10 - 12 yrs") == "10-12 Yrs"
    assert normalise_size("2XL") == normalise_size("XXL") == "XXL"
    order = N(items=[N(name="Jersey", sizes=[N(player_name="A", number="0007", size="M", qty=1),
                                               N(player_name="B", number="12345", size="M", qty=1)])])
    text = " | ".join(validate_order(order, ["M"]))
    assert "B (12345)" in text and "0007" not in text           # up to 4 digits is fine


def test_vendor_size_charts(client):
    _setup(client)
    assert client.get("/vendors/1/charts").status_code == 200
    client.post("/vendors/1/charts/new", data={"preset": "cotton_tee"})
    client.post("/vendors/1/charts/new", data={"name": "Shorts", "kind": "bottom",
                                                 "rows": "Size\tWaist\tLength\nM\t30\t18\nL\t32\t19"})
    charts = db.session.query(SizeChart).order_by(SizeChart.id).all()
    assert [c.name for c in charts] == ["Cotton tee", "Shorts"] and charts[1].kind == "bottom"
    assert charts[1].measures == ["Waist", "Length"] and [r.size for r in charts[1].rows] == ["M", "L"]
    assert get_scale()[:3] == ["0-1 Yrs", "2-3 Yrs", "4-5 Yrs"]             # kids sizes from charts come first
    r = client.post("/vendors/1/charts/new", data={"name": "Bad", "kind": "top", "rows": "M\t40"},
                    follow_redirects=True)
    assert "first line must be the header" in r.get_data(as_text=True)
    client.post(f"/charts/{charts[1].id}/update", data={"name": "Shorts", "kind": "bottom", "rows": "Size\tHip\nS\t32"})
    db.session.expire_all()
    assert [r.size for r in db.session.get(SizeChart, charts[1].id).rows] == ["S"]
    client.post(f"/charts/{charts[1].id}/delete")
    assert db.session.query(SizeChart).count() == 1
    assert "Size charts (1)" in client.get("/directory?tab=vendors").get_data(as_text=True)


def _download(client, **args):
    r = client.get("/orders/1/customer-sheet", query_string=args)
    assert r.status_code == 200
    return load_workbook(BytesIO(r.data))


def _header(wb):
    for row in wb["Team list"].iter_rows(values_only=True):
        if row and row[0] == "S.No":
            return [c for c in row if c]


def test_customer_sheet_layouts(client):
    _setup(client, items=("Jersey, Half sleeve", "Track pants"))
    client.post("/vendors/1/charts/new", data={"preset": "jersey"})
    client.post("/vendors/1/charts/new", data={"preset": "shorts"})
    page = client.get("/orders/1?tab=items").get_data(as_text=True)
    assert "Customer size sheet" in page and "Raghu - Jersey · Sublimation jersey" in page

    tees = _download(client, jersey="0", sleeve="0", bottom="", top_chart="1")
    assert _header(tees)[:3] == ["S.No", "Name", "T Shirt Size"] and "Track Size" not in _header(tees)
    shorts = _download(client, jersey="1", sleeve="1", bottom="Shorts", top_chart="1", bottom_chart="2",
                       questions="Round Neck or Collar? | Round Neck, Collar")
    assert _header(shorts)[:7] == ["S.No", "Name", "Name on Jersey", "Number on Jersey", "T Shirt Size",
                                   "Tshirt Sleeve", "Shorts Size"]
    values = [c for row in shorts["Team list"].iter_rows(values_only=True) for c in row if c]
    assert "Round Neck or Collar?" in values and "Shorts: size chart" in values and "4-5 Yrs" in values


def test_upload_filled_sheet_preview_and_confirm(client):
    _setup(client, items=("Jersey, Half sleeve",))
    client.post("/vendors/1/charts/new", data={"preset": "jersey"})
    wb = _download(client, jersey="1", sleeve="1", bottom="Track pants", top_chart="1",
                   questions="Round Neck or Collar? | Round Neck, Collar")
    ws = wb["Team list"]
    head = next(r for r in range(1, 20) if ws.cell(r, 1).value == "S.No")
    q_row = next(r for r in range(1, 20) if ws.cell(r, 1).value == "Round Neck or Collar?")
    ws.cell(q_row, 4, "Collar")
    players = [("Dhanasekar R", "DHANA", "07", "L", "Half", "L"), ("Mustaq Ahmed", "MUSTAQ", "10", "3XL", "Full", ""),
               ("Loki", "LOKI", "26", "8-10 Yrs", "Full", "8-10 Yrs")]
    for i, p in enumerate(players):                       # rows 4-6; the grey examples in rows 1-3 stay
        for c, v in enumerate(p, 2):
            ws.cell(head + 4 + i, c, v)
    buf = BytesIO()
    wb.save(buf)

    r = client.post("/orders/1/customer-sheet/upload", content_type="multipart/form-data",
                    data={"file": (BytesIO(buf.getvalue()), "filled.xlsx")})
    preview_url = r.headers["Location"]
    page = client.get(preview_url).get_data(as_text=True)
    assert "3 players read" in page and "3 example rows" in page and "Vintage Warriors" in page
    assert "Jersey, Half sleeve" in page and "Jersey, Full sleeve" in page and "Track pants" in page
    assert "adds to the existing item" in page and "Collar" in page
    assert db.session.query(SizeRow).count() == 0                       # nothing saved yet

    client.post(preview_url)
    items = {i.name: i for i in db.session.query(OrderItem)}
    assert [s.number for s in items["Jersey, Half sleeve"].sizes] == ["07"]      # 07 kept
    assert [s.size for s in items["Jersey, Full sleeve"].sizes] == ["XXXL", "8-10 Yrs"]
    assert [s.player_name for s in items["Track pants"].sizes] == ["DHANA", "LOKI"]
    assert "Round Neck or Collar? Collar" in items["Track pants"].order.notes
    assert client.get(preview_url).status_code == 302                   # temp file removed


def test_production_sheet(client):
    _setup(client, items=("Jersey, Half sleeve", "Track pants"))
    client.post("/vendors/new", data={"name": "Pants Co"})
    client.post("/vendors/1/charts/new", data={"preset": "cotton_tee"})
    client.post("/orders/1/players/paste", data={
        "rows": "Name on Jersey\tNumber on Jersey\tT Shirt Size\tTshirt Sleeve\tTrack Size\n"
                "DHANA\t07\tXXL\tHalf\tL\nVARUN\t9\tM\tHalf\tM"})
    client.post("/items/1/allocations/new", data={"vendor_id": "1", "agreed_cost": "3000"})
    client.post("/items/2/allocations/new", data={"vendor_id": "2", "agreed_cost": "1500"})
    assert "Export for Raghu - Jersey" in client.get("/orders/1?tab=vendors").get_data(as_text=True)

    wb = load_workbook(BytesIO(client.get("/orders/1/production-sheet/1").data))
    flat = [c for row in wb["Production sheet"].iter_rows(values_only=True) for c in row if c is not None]
    assert "Raghu - Jersey" in flat and "Jersey, Half sleeve" in flat and "Track pants" not in flat
    assert "2XL" in flat and "XXL" not in flat                                  # vendor's own size name
    assert not any(isinstance(c, str) and "₹" in c for c in flat)                 # no prices
    players = [c for row in wb["Player list"].iter_rows(values_only=True) for c in row if c is not None]
    assert "DHANA" in players and "07" in players
    assert client.get("/orders/1/production-sheet/2").status_code == 200        # Pants Co gets the pants
    client.post("/vendors/new", data={"name": "Unused"})
    assert client.get("/orders/1/production-sheet/3").status_code == 404


def test_chart_picked_by_fabric(client):
    _setup(client, items=("Cotton tees",))
    client.post("/vendors/1/charts/new", data={"preset": "jersey"})
    client.post("/vendors/1/charts/new", data={"preset": "cotton_tee"})
    client.post("/items/1/allocations/new", data={"vendor_id": "1", "agreed_cost": "100"})
    page = client.get("/orders/1?tab=items").get_data(as_text=True)
    assert 'value="2" selected' in page                       # Cotton tee, not the first (sublimation) chart
    client.post("/orders/1/items/new", data={"name": "Jersey", "attributes": "Sublimation", "price_type": "per_piece"})
    client.post("/items/1/delete")
    page = client.get("/orders/1?tab=items").get_data(as_text=True)
    assert 'value="1" selected' in page
