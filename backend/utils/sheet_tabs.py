"""
sheet_tabs.py — find this app's tabs in the shared Google spreadsheet.

The spreadsheet (USERS_SHEET_ID) is shared with TIAC Performance, so every
tab this app uses has a "Weather …" name. Older spreadsheets still have the
original names; those keep working until the tabs are renamed in Sheets:

    Weather Settings     <- Settings
    Weather Guests       <- Guests   (temporary password access)
    Weather Log          <- new_weather_app
    Weather Chatbot Log  <- new_weather_app_chatbot

The new name wins if both exist. The spreadsheet's tab list is cached for
about 5 minutes, so renaming a tab takes effect within that time.
"""
import threading
import time
from typing import Optional

SETTINGS_TAB = ("Weather Settings", "Settings")
GUESTS_TAB   = ("Weather Guests", "Guests")
# Not read: "Weather Users" is a different tab and must never be taken as
# the password list.
LOG_TAB      = ("Weather Log", "new_weather_app")
CHAT_LOG_TAB = ("Weather Chatbot Log", "new_weather_app_chatbot")

_TTL = 300
_cache: dict = {}            # sheet_id -> (set of tab titles, time read)
_lock = threading.Lock()


def tab_titles(service, sheet_id: str, refresh: bool = False) -> set[str]:
    """Titles of every tab in the spreadsheet, cached ~5 min. Raises on API errors."""
    with _lock:
        hit = _cache.get(sheet_id)
        if hit and not refresh and time.time() - hit[1] < _TTL:
            return hit[0]
    meta = service.spreadsheets().get(
        spreadsheetId=sheet_id, fields="sheets.properties.title"
    ).execute()
    titles = {s["properties"]["title"] for s in meta.get("sheets", [])}
    with _lock:
        _cache[sheet_id] = (titles, time.time())
    return titles


def forget(sheet_id: str) -> None:
    """Drop the cached tab list (e.g. after a write to a tab failed)."""
    with _lock:
        _cache.pop(sheet_id, None)


def remember_tab(sheet_id: str, title: str) -> None:
    """Add a tab this process just created to the cached list."""
    with _lock:
        hit = _cache.get(sheet_id)
        if hit:
            _cache[sheet_id] = (hit[0] | {title}, hit[1])


def resolve_tab(service, sheet_id: str, names: tuple[str, str],
                refresh: bool = False) -> Optional[str]:
    """The new name if the spreadsheet has it, else the old name, else None."""
    titles = tab_titles(service, sheet_id, refresh=refresh)
    for name in names:
        if name in titles:
            return name
    return None


def a1(tab: str, cells: str) -> str:
    """A1 range with the tab name quoted, e.g. 'Weather Log'!A:D."""
    return "'" + tab.replace("'", "''") + "'!" + cells
