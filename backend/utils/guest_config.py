"""
guest_config.py — reads email/password pairs from Google Sheet.
Tab "Weather Guests" (temporary password access; old name "Guests" still
works), columns A=email,
B=password. Cached 5 min.
Env vars: GOOGLE_SERVICE_ACCOUNT_JSON, USERS_SHEET_ID
"""
import json, os, threading, time
from typing import Optional

from utils.sheet_tabs import SETTINGS_TAB, GUESTS_TAB, a1, resolve_tab

_cache: dict = {"users": None, "ts": 0.0}
_TTL = 300

_SHEET_ID = os.getenv("USERS_SHEET_ID", "")
_COLS     = "A:B"   # tab: sheet_tabs.GUESTS_TAB


def get_password_users() -> dict[str, str]:
    """Return {email: password} from sheet, cached 5 min."""
    now = time.time()
    if _cache["users"] is not None and now - _cache["ts"] < _TTL:
        return _cache["users"]

    creds_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if not creds_json or not _SHEET_ID:
        _cache.update({"users": {}, "ts": now})
        return {}

    try:
        from google.oauth2.service_account import Credentials
        from googleapiclient.discovery import build

        creds = Credentials.from_service_account_info(
            json.loads(creds_json),
            scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
        )
        svc  = build("sheets", "v4", credentials=creds, cache_discovery=False)
        tab  = resolve_tab(svc, _SHEET_ID, GUESTS_TAB)
        rows = [] if tab is None else (
            svc.spreadsheets().values()
            .get(spreadsheetId=_SHEET_ID, range=a1(tab, _COLS))
            .execute()
            .get("values", [])
        )
        users = {
            r[0].strip().lower(): r[1].strip()
            for r in rows if len(r) >= 2 and r[0].strip()
        }
        _cache.update({"users": users, "ts": now})
        return users
    except Exception:
        _cache.update({"users": {}, "ts": now})
        return {}


# ── Settings tab: on/off switches editable in the sheet, no redeploy ──
# Tab "Weather Settings" (old name "Settings" still works), column A = setting name, column B = value, e.g.
#   google     | OFF
#   microsoft  | ON
#   password   | OFF
# Values: ON/OFF, TRUE/FALSE (checkboxes), YES/NO, 1/0. Read every 60 s.
_settings_cache: dict = {"values": None, "ts": 0.0, "svc": None}
_settings_lock = threading.Lock()
_SETTINGS_TTL = 60
_SETTINGS_COLS = "A:B"   # tab: sheet_tabs.SETTINGS_TAB


def _read_settings_sheet() -> Optional[dict[str, str]]:
    """Read the Weather Settings tab. None if it can't be read right now."""
    creds_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if not creds_json or not _SHEET_ID:
        return {}
    try:
        if _settings_cache.get("svc") is None:
            from google.oauth2.service_account import Credentials
            from googleapiclient.discovery import build
            creds = Credentials.from_service_account_info(
                json.loads(creds_json),
                scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
            )
            _settings_cache["svc"] = build("sheets", "v4", credentials=creds, cache_discovery=False)
        svc = _settings_cache["svc"]
        tab = resolve_tab(svc, _SHEET_ID, SETTINGS_TAB)
        if tab is None:
            return {}
        rows = (
            svc.spreadsheets().values()
            .get(spreadsheetId=_SHEET_ID, range=a1(tab, _SETTINGS_COLS))
            .execute()
            .get("values", [])
        )
        return {
            r[0].strip().lower(): r[1].strip().lower()
            for r in rows if len(r) >= 2 and r[0].strip()
        }
    except Exception:
        return None


def _refresh_settings() -> None:
    try:
        values = _read_settings_sheet()
        if values is not None:                  # keep last good values on failure
            _settings_cache["values"] = values
        elif _settings_cache["values"] is None:
            _settings_cache["values"] = {}
        _settings_cache["ts"] = time.time()
    finally:
        _settings_lock.release()


def refresh_settings_async() -> None:
    """Start a background refresh unless one is already running."""
    if _settings_lock.acquire(blocking=False):
        threading.Thread(target=_refresh_settings, daemon=True).start()


def get_settings() -> dict[str, str]:
    """Return {name: value} from the Weather Settings tab (lower-case).

    Never waits on Google once a value is known: an expired cache is returned
    as is and refreshed in the background, so the login page answers at once
    and picks up a sheet change within about a minute. Only the very first
    call after start-up (before the warm-up finishes) reads the sheet inline.
    Returns {} if the sheet or tab is unavailable."""
    if _settings_cache["values"] is None:
        _settings_lock.acquire()
        if _settings_cache["values"] is None:
            _refresh_settings()                 # releases the lock
        else:
            _settings_lock.release()
        return _settings_cache["values"] or {}
    if time.time() - _settings_cache["ts"] >= _SETTINGS_TTL:
        refresh_settings_async()
    return _settings_cache["values"]


def setting_flag(name: str) -> Optional[bool]:
    """True/False if the Weather Settings tab has an on/off value for `name`, else None."""
    v = get_settings().get(name.lower())
    if v in ("on", "true", "yes", "1", "enabled", "show"):
        return True
    if v in ("off", "false", "no", "0", "disabled", "hide"):
        return False
    return None
