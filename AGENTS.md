# TUR fitgear: notes for working on this project

Internal order, size-sheet and payments app for one administrator. The plan is in `TUR_fitgear_Plan.md`.

## Stack
- Python 3.8+ (the host desktop runs 3.8.10 on an older Windows; keep `from __future__ import annotations` in every module and avoid 3.9+ syntax and stdlib APIs, such as `str.removeprefix`, `zoneinfo`, `match` or runtime `X | Y` types) · Flask 3 · Flask-SQLAlchemy · SQLite · Jinja templates · Bootstrap 5 + HTMX (stored locally in `app/static/vendor`, no CDN) · Waitress server · openpyxl.
- Amounts are stored as integer paise through the `Money` column type (`app/models.py`) and handled as `Decimal`.
- All balance and profit maths lives in `app/money.py`. Never store calculated balances.
- Size parsing, normalisation and warnings are in `app/sizes.py`.
- Old reports: `app/old_import.py` reads legacy .xlsx/.csv sheets locally (header detection + keyword column guessing, user confirms). Rows go into `OldImport`/`OldOrder`, which are report-only and never used in balances. No external AI services: the data is customer financials and must stay on the machine. Temporary uploads go in `<data dir>/imports` and are deleted after import or after 24 h.

## Paths
- Live database and secret key: `%LOCALAPPDATA%\TURfitgear\data` (override with `TUR_DATA_DIR`). Keep it out of OneDrive.
- Virtual environment: `%LOCALAPPDATA%\TURfitgear\venv` (created by `start.bat`).
- Backups: `./backups` (override with `TUR_BACKUP_DIR`), or the `backup_dir` setting chosen in Settings (e.g. a Google Drive for desktop folder), which takes precedence. Made on startup, daily and on stop; the last 30 are kept. When a custom folder is set, uploads are mirrored to `<backup folder>/uploads` (copy only, never deleted). `check_backup_dir` refuses relative paths and anything inside the live data folder.
- Google Drive link: `app/gdrive.py`, standard library only (urllib) plus optional `certifi` roots. Uses the OAuth installed-app flow with PKCE, the `drive.file` scope, and redirect_uri = the app's own root URL (`balances.home` forwards `?code&state` to `settings.gdrive_callback`). Client, token and state JSON files live in the data dir (never in the DB, so DB backups don't contain tokens). `make_backup(app, cloud=True)` uploads in a background thread (synchronously when `app.testing`). Tests replace `gdrive.http` with `FakeGoogle` (tests/test_gdrive.py), which also rejects unencoded URLs like http.client does.
- Backups are skipped when nothing changed: `make_backup` compares the SHA-256 of the new copy with the latest backup, keeps the latest instead, and records the outcome for `is_new_backup(app)`. `start_daily_timer` (not in tests) checks `backup_if_due` every 30 minutes.
- Restore: `app/restore.py` (`inspect_backup` checks the SQLite header, `integrity_check` and the required tables; `restore_database` makes a safety copy, disposes the engine, copies with the sqlite3 backup API, then runs `create_all`). Drive restore: `gdrive.list_drive_backups`, `download_backup` (file must be in the app's backup folder) and `restore_uploads`. `_folders` reuses an existing "TUR fitgear backups" folder (drive.file covers files created by the same OAuth client on any PC). `gdrive.has_data` keeps empty databases from being uploaded.
- Google Sheets import (Old reports): `app/gsheets.py`. OAuth scopes include `spreadsheets.readonly`; granted scopes are stored in gdrive_token.json (`has_sheets_access`). Reads via the Sheets API (values:batchGet, UNFORMATTED_VALUE) or the public `/export?format=xlsx` link, writes an .xlsx into `<data dir>/imports`, then reuses the normal old_map preview/confirm flow. FakeGoogle covers the sheets and docs endpoints.
- Size charts: `SizeChart`/`SizeChartRow` per vendor (kind top|bottom, measures JSON). `normalise_size` keeps kids sizes as `4-5 Yrs`; `get_scale` adds chart sizes (kids first). Jersey numbers up to 4 digits.
- Customer size sheet: `app/customer_sheet.py` (`build` from `SheetOptions`, `read` skips the grey example rows and returns players, team, answers, bottom item name). Routes in orders.py: download, upload -> preview (`group_players`) -> confirm (`apply_groups`, shared with the team-list paste).
- Drive size sheets: `app/drive_sheets.py` (main folder name in setting `drive_orders_folder`, app-created so drive.file can use it; per order folder <Team>_<Mon>_<Year>; xlsx uploaded as a Google Sheet; permission anyone/writer, PATCH to reader for view-only; export xlsx to read back into the normal preview). `OrderDriveSheet` stores folder/file/permission ids.
- Production sheet: `app/production_sheet.py`, per vendor, vendor's own size labels, no prices.
- Paste: `parse_player_list` handles the team sheet (P.NO, Name, Name on Jersey, Number on Jersey, T Shirt Size, Tshirt Sleeve, Track Size). "Number on Jersey" outranks "P.No"; top vs bottom sizes are told apart by TRACK_WORDS. Cells are split with `csv`, so quoted multi-line Excel cells stay in one row.
- Design / after-print uploads: `./uploads` (override with `TUR_UPLOAD_DIR`). It sits inside the OneDrive folder, so files are synced off the machine. Images and PDF only, 25 MB per request; stored as `<order>_<uuid>.<ext>`, served only to a logged-in user via `/files/<id>`.

## Commands
- Run (end user): double-click `start.bat`. It runs from a temp copy of itself, stops the running app (`fitgear_start.py --stop`: token-protected `/_control/stop`, which backs up first; fallback `taskkill` only for a Python process on the port), runs `git pull --ff-only origin main` if possible, installs requirements, and starts `pythonw fitgear_start.py`. Opens http://localhost:5000. `stop.bat` stops the app. Keep .bat files CRLF.
- Run (dev): `"%LOCALAPPDATA%\TURfitgear\venv\Scripts\python.exe" fitgear_start.py`. Env: `TUR_PORT`, `TUR_HOST=0.0.0.0` for phone access on Wi-Fi, `TUR_NO_BROWSER=1`.
- Install dev deps: `"%LOCALAPPDATA%\TURfitgear\venv\Scripts\python.exe" -m pip install -r requirements-dev.txt`
- Tests: `"%LOCALAPPDATA%\TURfitgear\venv\Scripts\python.exe" -m pytest -q -p no:cacheprovider -W error::sqlalchemy.exc.SAWarning` (no cache: OneDrive locks `.pytest_cache`)

- Test on Python 3.8 (uv is installed): `uv python install 3.8.10`, `uv venv --python 3.8.10 %TEMP%\tur_py38`, `uv pip install --python %TEMP%\tur_py38\Scripts\python.exe -r requirements-dev.txt`, then run pytest with that interpreter.

## Conventions
- Inline edits: inputs use `hx-post` + `hx-trigger="change"` + `hx-swap="none"`. Endpoints return `saved()` from `app/views/common.py`, which fires `moneyChanged`. Calculated partials (`_strip`, `_item_calc`, `_sizes_summary`, `_alloc_calc`) refresh on `moneyChanged from:body`.
- Structural changes (add/delete rows) are normal form posts that redirect back. `app.js` restores the scroll position.
- Compute `order_money(order)` before constructing a new `Transaction(order=...)`, because the constructor appends to `order.transactions`.
- Schema changes: new tables come from `db.create_all()`; new columns on existing tables must be added to `SCHEMA_UPGRADES` in `app/__init__.py` (ALTER TABLE ADD COLUMN on startup, with a NOT NULL default).
- Phase D/E: `app/business.py` (business details, `wa_link`, item templates; Jinja globals `business()`, `wa()`), `views/extras.py` (dashboard, receipts, repeat order), `views/insights.py` (monthly report, customer/vendor history, audit log). `ItemPriceLine` options replace the single rate; `OrderDefect` paid_by=us reduces actual profit; expenses have a `category`.
