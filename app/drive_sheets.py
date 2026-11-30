"""Order folders and customer size sheets in Google Drive (uses the connected Google login, drive.file).

Main folder (name set in Settings, default "TUR fitgear orders")
  └─ <Team>_<Mon>_<Year>            one folder per order, e.g. Kingslee_Nov_2026
       └─ <Order> - size sheet      Google Sheet, anyone with the link can edit
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import gdrive
from .gdrive import API_URL, UPLOAD_URL, DriveError, _auth, _create_folder, _find_folder, _folder_ok, _json, _read, _write

SHEET_MIME = "application/vnd.google-apps.spreadsheet"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DEFAULT_ROOT = "TUR fitgear orders"


def folder_link(folder_id: str) -> str:
    return f"https://drive.google.com/drive/folders/{folder_id}"


def order_folder_name(order) -> str:
    team = re.sub(r"[^\w\s-]", "", order.customer.name).strip().replace(" ", "_") or "Team"
    return f"{team}_{order.order_date:%b}_{order.order_date:%Y}"


def _state(data_dir: Path) -> tuple[Path, dict]:
    path = gdrive._files(data_dir)[2]
    return path, _read(path)


def root_folder(data_dir: Path, name: str) -> str:
    """The main orders folder: reused while it exists (even if moved elsewhere in Drive), created if missing."""
    token = gdrive.access_token(data_dir)
    path, state = _state(data_dir)
    folder_id = state.get("orders_root_id")
    if state.get("orders_root_name") != name or not _folder_ok(token, folder_id):
        folder_id = _find_folder(token, name) or _create_folder(token, name)
        state.update(orders_root_id=folder_id, orders_root_name=name)
        _write(path, state)
    return folder_id


def root_status(data_dir: Path) -> dict:
    _, state = _state(data_dir)
    folder_id = state.get("orders_root_id")
    return {"name": state.get("orders_root_name", ""), "link": folder_link(folder_id) if folder_id else ""}


def create_sheet(data_dir: Path, root_name: str, folder_name: str, sheet_name: str, content: bytes) -> dict:
    """Make the order folder (or reuse it), upload the Excel as a Google Sheet, and share it: anyone with link edits."""
    token = gdrive.access_token(data_dir)
    root = root_folder(data_dir, root_name)
    folder_id = _find_folder(token, folder_name, root) or _create_folder(token, folder_name, root)
    meta = {"name": sheet_name, "parents": [folder_id], "mimeType": SHEET_MIME}
    status, headers, body = gdrive.http(
        "POST", f"{UPLOAD_URL}?uploadType=resumable&fields=id,webViewLink", json.dumps(meta).encode("utf-8"),
        _auth(token, {"Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": XLSX_MIME,
                      "X-Upload-Content-Length": str(len(content))}))
    _json((status, headers, body), "Creating the Google Sheet")
    if not headers.get("location"):
        raise DriveError("Google did not accept the size sheet upload.")
    sheet = _json(gdrive.http("PUT", headers["location"], content, {"Content-Type": XLSX_MIME}, timeout=300),
                  "Uploading the size sheet")
    permission = _json(gdrive.http(
        "POST", f"{API_URL}/{sheet['id']}/permissions?fields=id",
        json.dumps({"role": "writer", "type": "anyone", "allowFileDiscovery": False}).encode("utf-8"),
        _auth(token, {"Content-Type": "application/json; charset=UTF-8"})), "Sharing the size sheet")
    return {"folder_id": folder_id, "file_id": sheet["id"], "permission_id": permission["id"],
            "link": sheet.get("webViewLink") or f"https://docs.google.com/spreadsheets/d/{sheet['id']}/edit"}


def set_editable(data_dir: Path, file_id: str, permission_id: str, editable: bool) -> None:
    token = gdrive.access_token(data_dir)
    _json(gdrive.http("PATCH", f"{API_URL}/{file_id}/permissions/{permission_id}",
                      json.dumps({"role": "writer" if editable else "reader"}).encode("utf-8"),
                      _auth(token, {"Content-Type": "application/json; charset=UTF-8"})), "Changing sharing")


def export_xlsx(data_dir: Path, file_id: str) -> bytes:
    """The Google Sheet as it is now (with the customer's entries), as .xlsx."""
    token = gdrive.access_token(data_dir)
    status, headers, body = gdrive.http("GET", f"{API_URL}/{file_id}/export?mimeType={XLSX_MIME.replace('+', '%2B')}",
                                        headers=_auth(token), timeout=300)
    if status == 404:
        raise DriveError("The size sheet is no longer in Google Drive (deleted?). Create it again.")
    if status >= 400:
        _json((status, headers, body), "Reading the size sheet")
    return body
