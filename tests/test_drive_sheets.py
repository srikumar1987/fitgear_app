"""Customer size sheet in Google Drive: order folder, shared Google Sheet, read back with preview."""
from io import BytesIO

from openpyxl import load_workbook

from app import db
from app.models import OrderItem
from tests.test_gdrive import _connect, google  # noqa: F401  (fixture)

SHEET_ARGS = {"jersey": "1", "sleeve": "1", "bottom": "Shorts", "subtitle": "Jerseys"}


def _order(client):
    client.post("/orders/new", data={"customer_id": "1", "title": "League", "order_date": "2026-11-20"})


def test_create_share_lock_and_read_back(file_app, file_client, google):
    _connect(file_client)                                    # creates customer "Vintage Warriors"
    file_client.post("/settings/drive-orders-folder", data={"name": "Teams 2026"})
    _order(file_client)
    assert "Create in Google Drive and share" in file_client.get("/orders/1?tab=items").get_data(as_text=True)

    file_client.post("/orders/1/drive-sheet", data=SHEET_ARGS)
    folders = {v["name"]: k for k, v in google.files.items() if v.get("mimeType") == "application/vnd.google-apps.folder"}
    assert "Teams 2026" in folders and "Vintage_Warriors_Nov_2026" in folders
    [sheet_id] = [k for k, v in google.files.items() if v.get("mimeType") == "application/vnd.google-apps.spreadsheet"]
    sheet = google.files[sheet_id]
    assert sheet["parents"] == [folders["Vintage_Warriors_Nov_2026"]]
    assert sheet["permissions"]["p1"] == {"role": "writer", "type": "anyone", "allowFileDiscovery": False}
    page = file_client.get("/orders/1?tab=items").get_data(as_text=True)
    assert "Anyone with the link can edit" in page and "please fill your team" in page

    file_client.post("/orders/1/drive-sheet/editable", data={"editable": "0"})
    assert sheet["permissions"]["p1"]["role"] == "reader"
    assert "View only" in file_client.get("/orders/1?tab=items").get_data(as_text=True)

    wb = load_workbook(BytesIO(sheet["content"]))             # the team fills it in Google Sheets
    ws = wb["Team list"]
    head = next(r for r in range(1, 20) if ws.cell(r, 1).value == "S.No")
    for c, v in enumerate(("Dhanasekar R", "DHANA", "07", "L", "Half", "M"), 2):
        ws.cell(head + 4, c, v)
    buf = BytesIO()
    wb.save(buf)
    sheet["export"] = buf.getvalue()

    r = file_client.post("/orders/1/drive-sheet/read")
    preview = file_client.get(r.headers["Location"]).get_data(as_text=True)
    assert "1 players read" in preview and "Shorts" in preview
    file_client.post(r.headers["Location"])
    items = {i.name: i for i in db.session.query(OrderItem)}
    assert [s.number for s in items["Jersey, Half sleeve"].sizes] == ["07"] and "Shorts" in items


def test_second_order_reuses_main_folder(file_app, file_client, google):
    _connect(file_client)
    _order(file_client)
    _order(file_client)
    file_client.post("/orders/1/drive-sheet", data=SHEET_ARGS)
    file_client.post("/orders/2/drive-sheet", data=SHEET_ARGS)
    roots = [v for v in google.files.values() if v["name"] == "TUR fitgear orders"]
    team = [v for v in google.files.values() if v["name"] == "Vintage_Warriors_Nov_2026"]
    assert len(roots) == 1 and len(team) == 1                 # same team + month: same folder


def test_no_drive_button_when_not_connected(client):
    client.post("/customers/new", data={"name": "A"})
    _order(client)
    assert "Create in Google Drive" not in client.get("/orders/1?tab=items").get_data(as_text=True)
