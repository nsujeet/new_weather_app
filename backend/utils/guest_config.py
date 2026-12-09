"""
guest_config.py — reads email/password pairs from Google Sheet.
Sheet columns: A=email, B=password. Cached 5 min.
Env vars: GOOGLE_SERVICE_ACCOUNT_JSON, GUEST_CONFIG_SHEET_ID
"""
import json, os, time
from typing import Optional

_cache: dict = {"users": None, "ts": 0.0}
_TTL = 300

_SHEET_ID = os.getenv("USERS_SHEET_ID", "")
_RANGE    = "Guests!A:B"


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
        rows = (
            svc.spreadsheets().values()
            .get(spreadsheetId=_SHEET_ID, range=_RANGE)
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
# Tab "Settings", column A = setting name, column B = value, e.g.
#   google     | OFF
#   microsoft  | ON
#   password   | OFF
# Values: ON/OFF, TRUE/FALSE (checkboxes), YES/NO, 1/0. Read every 60 s.
_settings_cache: dict = {"values": None, "ts": 0.0}
_SETTINGS_TTL = 60
_SETTINGS_RANGE = "Settings!A:B"


def get_settings() -> dict[str, str]:
    """Return {name: value} from the Settings tab (lower-case), cached 60 s.
    Returns {} if the sheet or tab is unavailable."""
    now = time.time()
    if _settings_cache["values"] is not None and now - _settings_cache["ts"] < _SETTINGS_TTL:
        return _settings_cache["values"]

    creds_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if not creds_json or not _SHEET_ID:
        _settings_cache.update({"values": {}, "ts": now})
        return {}
    try:
        from google.oauth2.service_account import Credentials
        from googleapiclient.discovery import build

        creds = Credentials.from_service_account_info(
            json.loads(creds_json),
            scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
        )
        svc  = build("sheets", "v4", credentials=creds, cache_discovery=False)
        rows = (
            svc.spreadsheets().values()
            .get(spreadsheetId=_SHEET_ID, range=_SETTINGS_RANGE)
            .execute()
            .get("values", [])
        )
        values = {
            r[0].strip().lower(): r[1].strip().lower()
            for r in rows if len(r) >= 2 and r[0].strip()
        }
    except Exception:
        # Keep the last good values if the sheet is briefly unreachable.
        values = _settings_cache["values"] or {}
    _settings_cache.update({"values": values, "ts": now})
    return values


def setting_flag(name: str) -> Optional[bool]:
    """True/False if the Settings tab has an on/off value for `name`, else None."""
    v = get_settings().get(name.lower())
    if v in ("on", "true", "yes", "1", "enabled", "show"):
        return True
    if v in ("off", "false", "no", "0", "disabled", "hide"):
        return False
    return None
