"""
utils/users_sheet.py

The "Weather Users" tab: one row per person who signs in or uses the chat.

    email | name | tokens_used | token_limit | last_seen

The app fills in email, name, tokens_used and last_seen itself.
tokens_used counts chat tokens for the current month and starts again at 0
in a new month. token_limit is optional: type a number to give one person a
bigger (or smaller) monthly chat allowance than the default.

Columns are found by their header names in row 1, so their order does not
matter and extra columns are left alone. Access control is NOT read from here
(that stays with ALLOWED_USERS), so a row can never lock anyone out.
"""

import os
import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Optional

_log = logging.getLogger("weather_app")

_TAB      = "Weather Users"
_HEADERS  = ["email", "name", "tokens_used", "token_limit", "last_seen"]
_TTL      = 60.0          # seconds between re-reads of the tab
_lock     = threading.Lock()
_cache: dict = {"ts": 0.0, "rows": {}, "cols": {}, "refreshing": False}


def _sheet_id() -> str:
    return os.getenv("USERS_SHEET_ID", "1Vhrsi3ygKEMjanrD6p48MvIoTJNH8dfXXycoAEN1who")


def _service():
    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        return None
    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build
    creds = Credentials.from_service_account_info(
        json.loads(raw), scopes=["https://www.googleapis.com/auth/spreadsheets"])
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def _col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _month(ts: str) -> str:
    return (ts or "")[:7]          # "2026-12-11 14:31 UTC" -> "2026-12"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _to_int(v) -> Optional[int]:
    try:
        return int(float(str(v).replace(",", "").strip()))
    except (TypeError, ValueError):
        return None


def _read(svc) -> None:
    """Read the tab into the cache; create it (or its header row) if missing."""
    sid = _sheet_id()
    meta = svc.spreadsheets().get(spreadsheetId=sid).execute()
    titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
    if _TAB not in titles:
        svc.spreadsheets().batchUpdate(
            spreadsheetId=sid,
            body={"requests": [{"addSheet": {"properties": {"title": _TAB}}}]},
        ).execute()
    values = svc.spreadsheets().values().get(
        spreadsheetId=sid, range=f"'{_TAB}'!A:Z").execute().get("values", [])
    header = [h.strip().lower() for h in values[0]] if values else []
    missing = [h for h in _HEADERS if h not in header]
    if missing:                               # add any missing header to the right
        header = header + missing
        svc.spreadsheets().values().update(
            spreadsheetId=sid, range=f"'{_TAB}'!A1", valueInputOption="RAW",
            body={"values": [header]}).execute()
    cols = {h: i for i, h in enumerate(header)}
    rows = {}
    for n, r in enumerate(values[1:], start=2):
        email = (r[cols["email"]] if len(r) > cols["email"] else "").strip().lower()
        if "@" not in email:
            continue
        get = lambda k: r[cols[k]] if len(r) > cols[k] else ""
        rows[email] = {
            "row": n,
            "tokens_used": _to_int(get("tokens_used")) or 0,
            "token_limit": _to_int(get("token_limit")),
            "last_seen": get("last_seen"),
        }
    _cache.update({"ts": time.time(), "rows": rows, "cols": cols})


def _refresh_bg() -> None:
    try:
        svc = _service()
        if svc:
            with _lock:
                _read(svc)
    except Exception as exc:
        _log.warning("users sheet read failed: %s", exc)
    finally:
        _cache["refreshing"] = False


def _rows() -> dict:
    """Cached rows. Re-read in the background once the cache is a minute old."""
    if time.time() - _cache["ts"] > _TTL and not _cache["refreshing"]:
        _cache["refreshing"] = True
        if _cache["ts"] == 0.0:
            _refresh_bg()                     # first use: read now
        else:
            threading.Thread(target=_refresh_bg, daemon=True).start()
    return _cache["rows"]


def chat_usage(email: str) -> tuple[int, Optional[int]]:
    """(tokens used this month, personal monthly limit or None) from the tab."""
    r = _rows().get((email or "").lower())
    if not r:
        return 0, None
    used = r["tokens_used"] if _month(r["last_seen"]) == _month(_now()) else 0
    return used, r["token_limit"]


def touch(email: str, name: str = "", tokens_used: Optional[int] = None) -> None:
    """Add or update this person's row in the background (never blocks a request).
    tokens_used, if given, is their new total for this month."""
    email = (email or "").strip().lower()
    if "@" not in email or email.startswith("anonymous@"):
        return
    threading.Thread(target=_touch, args=(email, name, tokens_used), daemon=True).start()


def _touch(email: str, name: str, tokens_used: Optional[int]) -> None:
    try:
        svc = _service()
        if not svc:
            return
        sid = _sheet_id()
        with _lock:
            _read(svc)                        # fresh row numbers before writing
            cols, row = _cache["cols"], _cache["rows"].get(email)
            now = _now()
            if row is None:
                line = [""] * (max(cols.values()) + 1)
                line[cols["email"]] = email
                line[cols["name"]] = name
                line[cols["tokens_used"]] = tokens_used or 0
                line[cols["last_seen"]] = now
                svc.spreadsheets().values().append(
                    spreadsheetId=sid, range=f"'{_TAB}'!A:A", valueInputOption="RAW",
                    insertDataOption="INSERT_ROWS", body={"values": [line]}).execute()
            else:
                n = row["row"]
                month_used = row["tokens_used"] if _month(row["last_seen"]) == _month(now) else 0
                updates = [("last_seen", now),
                           ("tokens_used", tokens_used if tokens_used is not None else month_used)]
                if name:
                    updates.append(("name", name))
                svc.spreadsheets().values().batchUpdate(spreadsheetId=sid, body={
                    "valueInputOption": "RAW",
                    "data": [{"range": f"'{_TAB}'!{_col_letter(cols[k])}{n}", "values": [[v]]}
                             for k, v in updates],
                }).execute()
            _read(svc)
    except Exception as exc:
        _log.warning("users sheet write failed: %s", exc)
