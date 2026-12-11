"""
api/routes.py — all endpoints

Stages:
  POST /site/confirm        → elevation, pressure, Open-Meteo quick estimate
  GET  /stations            → ranked NOAA + ASHRAE stations for a lat/lon
  GET  /availability        → which years exist on NOAA for a station
  POST /fetch               → SSE stream: download NOAA years
  POST /process             → merge → filter → metadata → psychrometrics
  GET  /results/{token}     → return stored ProcessResult
  GET  /chart/psychrometric → render psychrometric PNG for a process result
"""

import asyncio
import json
import os
import time
import io
import base64
from collections import OrderedDict
from typing import AsyncGenerator

import numpy as np
import pandas as pd

# LRU cache for NOAA year data — stores compressed bytes, not raw DataFrames
# 20 slots × ~2MB compressed ≈ 40MB max (was ~200MB when storing raw DFs)
_years_cache: OrderedDict[str, bytes] = OrderedDict()
_MAX_YEARS_CACHE = 20


def _years_cache_put(key: str, gz: bytes) -> None:
    _years_cache[key] = gz
    _years_cache.move_to_end(key)
    while len(_years_cache) > _MAX_YEARS_CACHE:
        _years_cache.popitem(last=False)

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse, JSONResponse

from auth import get_current_user

from api.models import (
    SiteConfirmRequest,
    StationsRequest,
    AvailabilityRequest,
    FetchRequest,
    ProcessRequest,
    PsychroOptions,
    DesignConditionsRequest,
)

router = APIRouter()


def _resolve_email(request: Request | None) -> str:
    """
    Return the authenticated email for logging.
    Falls back to 'anonymous@<IP>' when the session is missing (e.g. after
    a server restart that wiped the in-memory session store).
    Never returns an empty string so Sheets rows are always identifiable.
    """
    if not request:
        return "unknown"
    email = get_current_user(request)
    if email:
        return email
    ip = (
        request.headers.get("x-forwarded-for", "")
        .split(",")[0].strip()
        or (request.client.host if request.client else "?")
    )
    return f"anonymous@{ip}"


# ── in-process result store — LRU capped to limit RAM ────────────
import gzip as _gzip
from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor as _ProcPool

_MAX_STORE = 25
_result_store: OrderedDict[str, dict] = OrderedDict()


def _gz(s: str) -> bytes:
    return _gzip.compress(s.encode("utf-8"), compresslevel=6)


def _ugz(v: "bytes | str") -> str:
    return _gzip.decompress(v).decode("utf-8") if isinstance(v, bytes) else v


def _store_put(key: str, value: dict) -> None:
    _result_store[key] = value
    _result_store.move_to_end(key)
    while len(_result_store) > _MAX_STORE:
        _result_store.popitem(last=False)

# ── Shared decompressed-DataFrame cache for chart endpoints ──────────
# Prevents N concurrent chart requests from each decompressing the same
# large hourly DataFrame independently (N × 100MB → 1 × 100MB peak).
import threading as _threading

_df_cache: dict[str, tuple["pd.DataFrame", float]] = {}
_df_cache_lock = _threading.Lock()
_DF_CACHE_TTL = 60  # seconds — freed after 60s of no requests for that token


def _get_cached_df(cache_key: str, gz: "bytes | str") -> "pd.DataFrame":
    """Return shared decompressed DataFrame; decompress once, reuse for TTL seconds."""
    now = time.time()
    with _df_cache_lock:
        entry = _df_cache.get(cache_key)
        if entry and now - entry[1] < _DF_CACHE_TTL:
            return entry[0]
        df = pd.read_json(io.StringIO(_ugz(gz)), orient="records")
        _df_cache[cache_key] = (df, now)
        # Purge expired entries while we hold the lock
        stale = [k for k, (_, ts) in _df_cache.items() if now - ts > _DF_CACHE_TTL]
        for k in stale:
            del _df_cache[k]
        return df


# ── subprocess worker for psychrometric chart (isolates matplotlib) ──
# max_tasks_per_child=1 forces the worker process to exit after each chart,
# freeing matplotlib's ~100MB resident memory back to the OS.

def _psychro_kwargs(opts: "dict | None", unit_system: str) -> dict:
    """Map the app's chart options onto create_simple_psychrometric_chart arguments."""
    if not opts:
        return {}
    kw: dict = {"show_dew_point": bool(opts.get("show_dew_point"))}
    for key, name, label in (("sea", "SEA", "SEGI"), ("customer", "Customer", "Customer")):
        pt = opts.get(key) or {}
        if pt.get("t1_tdb") is None or pt.get("t1_twb") is None:
            continue
        if pt["t1_twb"] > pt["t1_tdb"]:
            raise ValueError(f"{label} T1 wet bulb can't be higher than its dry bulb.")
        kw[f"T1_{name}_Tdb"] = float(pt["t1_tdb"])
        kw[f"T1_{name}_Twb"] = float(pt["t1_twb"])
        if pt.get("description"):
            kw[f"T1_{name}_description"] = str(pt["description"])[:60]
        if pt.get("t2_tdb") is not None:
            kw[f"T2_{name}_Tdb"] = float(pt["t2_tdb"])
        kw[f"show_{name}_Cooling_path"] = bool(pt.get("show_cooling_path", True))
        kw[f"show_T1_{name}_only"] = not kw[f"show_{name}_Cooling_path"]
        kw[f"show_{name}_axis_lines"] = bool(pt.get("show_axis_lines"))
    kw["show_enthalpy_line"] = bool(opts.get("show_enthalpy_line"))
    if opts.get("fit_all"):
        kw.update(tdb_min=None, tdb_max=None, w_max=None)

    # Chart range: explicit values win over "fit all" for that edge
    for k in ("tdb_min", "tdb_max", "w_min", "w_max"):
        if opts.get(k) is not None:
            kw[k] = float(opts[k])
    lo, hi = kw.get("tdb_min"), kw.get("tdb_max")
    if isinstance(lo, float) and isinstance(hi, float) and lo >= hi:
        raise ValueError("Dry bulb min must be lower than dry bulb max.")
    lo, hi = kw.get("w_min"), kw.get("w_max")
    if isinstance(lo, float) and isinstance(hi, float) and lo >= hi:
        raise ValueError("Humidity ratio min must be lower than max.")
    if kw.get("w_min") is not None and not 0 <= kw["w_min"] < 0.2:
        raise ValueError("Humidity ratio min must be between 0 and 0.2.")
    if isinstance(kw.get("w_max"), float) and not 0 < kw["w_max"] <= 0.2:
        raise ValueError("Humidity ratio max must be between 0 and 0.2.")

    # Bin sizes come in chart units; the chart function takes them in °F
    to_f = 9 / 5 if unit_system == "SI" else 1.0
    for k in ("bin_size_db", "bin_size_wb"):
        v = opts.get(k)
        if v is not None:
            if not 0.05 <= v <= 50:
                raise ValueError("Bin sizes must be between 0.05 and 50 degrees.")
            kw[k] = float(v) * to_f
    if opts.get("dot_size") is not None:
        if not 1 <= opts["dot_size"] <= 300:
            raise ValueError("Bubble size must be between 1 and 300.")
        kw["scatter_dot_size"] = float(opts["dot_size"])
    return kw


def _psychro_worker(gz_bytes: "bytes | str", elevation_ft: float, station_name: str, unit_system: str,
                    opts: "dict | None" = None) -> "bytes | None":
    """Run in an isolated subprocess so matplotlib memory is freed on exit."""
    import gzip, io
    import pandas as _pd
    data = gzip.decompress(gz_bytes).decode("utf-8") if isinstance(gz_bytes, bytes) else gz_bytes
    df = _pd.read_json(io.StringIO(data), orient="records")
    df = df.rename(columns={"Tdb": "Tdb_F", "Twb": "Twb_F", "Tdp": "Tdp_F", "RH": "RH_percent"})
    # One chart for both unit systems (same as tiac-agent's tiac_tools/simple_psychrometric_chart.py,
    # extended to draw °C); the stored weather is in °F and is converted for SI.
    from simple_psychrometric_chart import create_simple_psychrometric_chart
    result = create_simple_psychrometric_chart(
        weather_data=df,
        elevation_ft=elevation_ft,
        location_name=station_name,
        unit_system=unit_system,
        **_psychro_kwargs(opts, unit_system),
    )
    try:
        import matplotlib.pyplot as _plt
        _plt.close("all")
    except Exception:
        pass
    return result.get("plot_bytes")


_psychro_executor = _ProcPool(max_workers=1, max_tasks_per_child=1)


# ── per-user chat token budget (resets on server restart) ────────
# Prevents a single user from running up large API bills.
# Monthly chat allowance per person (input + output tokens). A number in the
# token_limit column of the Weather Users tab overrides it for that person.
_CHAT_TOKEN_LIMIT = int(os.getenv("CHAT_TOKEN_LIMIT", "500000"))
_user_tokens: dict[str, int] = {}   # "email|YYYY-MM" → tokens used this month (this server run)


def _month_key(email: str) -> str:
    from datetime import datetime, timezone
    return f"{email}|{datetime.now(timezone.utc):%Y-%m}"


# ─────────────────────────────────────────────────────────────────
#  /site/confirm  — elevation + pressure + Open-Meteo
# ─────────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────────
#  /chat  — AI Q&A with weather analysis context
# ─────────────────────────────────────────────────────────────────

import logging as _logging
log = _logging.getLogger("weather_app")
_CHAT_MODEL = "claude-haiku-5-5"
_CHAT_FALLBACK_MODEL = "claude-haiku-4-5"
_chat_client_obj = None


def _chat_client():
    """One SDK client for the process, so connections to the API are reused (no new TLS handshake per message)."""
    global _chat_client_obj
    if _chat_client_obj is None:
        import anthropic
        _chat_client_obj = anthropic.Anthropic(max_retries=1, timeout=30.0)
    return _chat_client_obj


@router.post("/chat")
def chat_endpoint(request: dict, req: Request = None):
    import os

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return JSONResponse({"error": "ANTHROPIC_API_KEY not configured"}, status_code=503)

    message  = request.get("message", "")
    history  = request.get("history", [])   # [{role, content}]
    context  = request.get("context", {})
    stage    = context.get("stage", "unknown")

    try:
        from utils.logger import log_chat
        email = _resolve_email(req)
    except Exception:
        email = "unknown"

    # ── per-user token budget check ───────────────────────────────
    from utils.users_sheet import chat_usage, touch as _touch_user
    sheet_used, personal_limit = chat_usage(email)
    used  = max(_user_tokens.get(_month_key(email), 0), sheet_used)
    limit = personal_limit if personal_limit is not None else _CHAT_TOKEN_LIMIT
    if used >= limit:
        admin_email = os.getenv("ADMIN_EMAIL", "nsujeet@gmail.com")
        return JSONResponse(
            {"error": f"You've used your chat allowance for this month. Please email {admin_email} to request more access."},
            status_code=429,
        )

    system = (
        "You are a technical assistant embedded in a weather analysis tool. "
        "You ONLY answer questions directly related to: weather data, NOAA stations, ASHRAE design conditions, "
        "psychrometrics, ERA5/Open-Meteo data, site elevation/pressure, data quality, freezing analysis, "
        "or how to use this specific app. "
        "If the user asks about ANYTHING else (coding, general knowledge, current events, other tools, etc.), "
        "respond with exactly: 'I can only help with weather analysis questions for this app.' "
        "Be concise — 2-4 sentences unless a technical explanation requires more.\n\n"
        f"Current app state: stage={stage}\n{json.dumps(context, indent=2, default=str)}"
    )

    messages = [*history[-8:], {"role": "user", "content": message}]

    def generator():
        import anthropic
        reply_chunks: list[str] = []
        tokens_used = 0
        try:
            # Try the fast settings first. If the API rejects the request (400),
            # log its reason and fall back to plainer settings, then to the
            # model that worked before, so chat never breaks on a settings change.
            attempts = [
                (_CHAT_MODEL, {"thinking": {"type": "disabled"}, "output_config": {"effort": "low"}}),
                (_CHAT_MODEL, {}),
                (_CHAT_FALLBACK_MODEL, {}),
            ]
            final = None
            for i, (model, extra) in enumerate(attempts):
                try:
                    with _chat_client().messages.stream(
                        model=model, max_tokens=1024, system=system, messages=messages, **extra,
                    ) as stream:
                        for text in stream.text_stream:
                            reply_chunks.append(text)
                            yield f"data: {json.dumps({'text': text})}\n\n"
                        final = stream.get_final_message()
                    if i:
                        log.warning("chat: succeeded with fallback %d (model=%s, extra=%s)", i, model, list(extra))
                    break
                except (anthropic.BadRequestError, anthropic.NotFoundError) as e:
                    log.error("chat: API rejected attempt %d (model=%s, extra=%s): %s", i, model, list(extra), e)
                    if reply_chunks or i == len(attempts) - 1:
                        raise
            tokens_used = final.usage.input_tokens + final.usage.output_tokens
            if final.stop_reason == "refusal":
                note = "I can't help with that one. Try asking about the weather data or design conditions."
                reply_chunks.append(note)
                yield f"data: {json.dumps({'text': note})}\n\n"
        except anthropic.RateLimitError:
            yield f"data: {json.dumps({'text': 'The assistant is busy right now. Please try again in a moment.'})}\n\n"
        except anthropic.APIStatusError as e:
            yield f"data: {json.dumps({'text': f'Assistant error ({e.status_code}). Please try again.'})}\n\n"
        except anthropic.APIConnectionError:
            yield f"data: {json.dumps({'text': 'Could not reach the assistant. Please try again.'})}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'text': f'Error: {e}'})}\n\n"

        # Finish the reply first; budget and logging happen after, off the response path
        yield f"data: {json.dumps({'done': True})}\n\n"
        if tokens_used > 0:
            _user_tokens[_month_key(email)] = used + tokens_used
            _touch_user(email, tokens_used=used + tokens_used)
        full_reply = "".join(reply_chunks)

        def _log():
            try:
                log_chat(email, stage, tokens_used, message, full_reply, context)
            except Exception:
                pass
        import threading
        threading.Thread(target=_log, daemon=True).start()

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ─────────────────────────────────────────────────────────────────
#  /geocode  — text search → lat/lon via Nominatim
# ─────────────────────────────────────────────────────────────────

@router.get("/geocode")
def geocode(q: str):
    import requests as _req
    try:
        r = _req.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": q, "format": "json", "limit": 5},
            headers={"User-Agent": "weather-app/1.0"},
            timeout=6,
        )
        r.raise_for_status()
        results = r.json()
        return {"results": [
            {"display_name": x["display_name"], "lat": float(x["lat"]), "lon": float(x["lon"])}
            for x in results
        ]}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=502)


@router.post("/site/confirm")
def site_confirm(req: SiteConfirmRequest, request: Request = None):
    from pipeline.geo_utils import get_site_info_om, calc_pressure_psi

    info         = get_site_info_om(req.lat, req.lon)
    ele_m        = info["elevation_m"]
    pressure_psi = calc_pressure_psi(ele_m)
    tz_name      = info["timezone"] or "Unknown"
    utc_offset   = info["utc_offset_h"]

    try:
        from utils.logger import log_event
        email = _resolve_email(request)
        log_event(email, "site_confirmed", f"{req.lat:.4f},{req.lon:.4f}")
    except Exception:
        pass

    return {
        "elevation_m": round(ele_m, 1),
        "elevation_ft": round(ele_m * 3.28084, 0),
        "pressure_psi": round(pressure_psi, 4),
        "pressure_kpa": round(pressure_psi * 6.8948, 4),
        "timezone": tz_name,
        "utc_offset_h": utc_offset,
    }


# ─────────────────────────────────────────────────────────────────
#  /stations — ranked NOAA + ASHRAE stations
# ─────────────────────────────────────────────────────────────────

@router.get("/stations")
def get_stations(lat: float, lon: float, elevation_m: float = 0.0):
    from pipeline.stations import load_station_list, find_nearest_stations, recommend_station
    from pipeline.ashrae import get_ashrae_wmo

    noaa_records: list = []
    rec_id: str | None  = None
    rec_msg: str | None = None
    noaa_error: str | None = None

    try:
        sdf    = load_station_list()
        ranked = find_nearest_stations(lat, lon, elevation_m, sdf, n=10)
        rec    = recommend_station(ranked)
        rec_id  = rec.get("station_id")
        rec_msg = rec.get("message")
        # to_json converts NaN→null then loads gives None — more reliable than
        # df.where() which can silently reintroduce NaN for numeric columns
        noaa_records = json.loads(ranked.to_json(orient="records"))
    except Exception as exc:
        noaa_error = str(exc)

    # Fetch ASHRAE independently — must succeed even if NOAA fails
    ashrae = get_ashrae_wmo(lat, lon, n_stations=5).get("stations", [])

    return {
        "noaa": noaa_records,
        "recommended_station_id": rec_id,
        "recommendation_message": rec_msg,
        "ashrae": ashrae,
        "noaa_error": noaa_error,
    }


# ─────────────────────────────────────────────────────────────────
#  /score-filters — merge + clean + score without full pipeline
#  Returns filter options with coverage % so user can pick
# ─────────────────────────────────────────────────────────────────

def _slim(df: pd.DataFrame) -> pd.DataFrame:
    from pipeline.download import slim
    return slim(df)


def _get_or_build_merged(stored: dict) -> pd.DataFrame:
    """Build merged DataFrame from compressed year JSONs. Always rebuilds — never cached in stored
    to avoid holding a 100MB raw DF per active fetch token across the full LRU lifespan."""
    from pipeline.download import build_merged
    years_data = {
        int(yr): _slim(pd.read_json(io.StringIO(_ugz(js))))
        for yr, js in stored["years_data"].items()
    }
    return build_merged(years_data)


def _apply_filter_direct(df3: pd.DataFrame, filter_key: str, min_year: int, max_year: int) -> pd.DataFrame:
    """
    Apply a named filter to df3 WITHOUT running score_filters (no pivot_tables).
    Recomputes best_value from df3 the same way score_filters does.
    """
    year_mask = (df3["DATE"].dt.year > min_year) & (df3["DATE"].dt.year <= max_year)

    def _idxmax(series):
        vc = series.value_counts()
        return vc.idxmax() if not vc.empty else None

    if filter_key == "report_type":
        best = _idxmax(df3["temperature_Report_Type"]) if "temperature_Report_Type" in df3.columns else None
        if best is None:
            return df3[year_mask].copy()
        return df3[(df3["temperature_Report_Type"] == best) & year_mask].copy()

    if filter_key == "minute_freq":
        best = _idxmax(df3["DATE"].dt.minute)
        if best is None:
            return df3[year_mask].copy()
        return df3[(df3["DATE"].dt.minute == best) & year_mask].copy()

    if filter_key == "minute_and_report":
        best_min = _idxmax(df3["DATE"].dt.minute)
        best_rep = _idxmax(df3["temperature_Report_Type"]) if "temperature_Report_Type" in df3.columns else None
        mask = pd.Series(True, index=df3.index)
        if best_min is not None:
            mask = mask & (df3["DATE"].dt.minute == best_min)
        if best_rep is not None:
            mask = mask & (df3["temperature_Report_Type"] == best_rep)
        return df3[mask & year_mask].copy()

    if filter_key.startswith("quality_temp"):
        best = _idxmax(df3["temperature_Quality_Code"]) if "temperature_Quality_Code" in df3.columns else None
        if best is None:
            return df3[year_mask].copy()
        return df3[(df3["temperature_Quality_Code"] == best) & year_mask].copy()

    return df3[year_mask].copy()


def _score_filters_sync(token: str, exclude_quality_codes: list) -> dict:
    stored = _result_store.get(token)
    if not stored or stored.get("type") != "fetch":
        return {"_error": "Fetch token not found", "_status": 404}

    from pipeline.filtering import score_filters, clean_and_shift

    merged_df = _get_or_build_merged(stored)
    exclude = frozenset(exclude_quality_codes)

    df3, clean_qa = clean_and_shift(merged_df, delta_time=0, exclude_quality_codes=exclude)

    # score_filters treats min_year as an exclusive bound
    min_year = min(stored["years"]) - 1
    max_year = max(stored["years"])
    filter_results, best_key = score_filters(df3, min_year=min_year, max_year=max_year)

    stored["_filter_best"] = best_key
    stored["_scored_exclude"] = exclude

    filters_out = [
        {
            "name":         name,
            "label":        fr.label,
            "rows":         fr.rows,
            "coverage_pct": round(fr.coverage_pct, 1),
            "recommended":  fr.is_recommended,
        }
        for name, fr in filter_results.items()
    ]
    total_rows = len(merged_df)
    qa_dict = clean_qa if isinstance(clean_qa, dict) else {}

    import gc; del df3, filter_results, merged_df; gc.collect()

    return {
        "filters": sorted(filters_out, key=lambda x: -x["coverage_pct"]),
        "recommended": best_key,
        "total_rows": total_rows,
        "clean_qa": qa_dict,
    }


@router.post("/score-filters")
async def score_filters_endpoint(token: str = Query(...), exclude_quality_codes: list[str] = Query(default=["2", "3"])):
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, _score_filters_sync, token, exclude_quality_codes)
    if "_error" in result:
        return JSONResponse({"error": result["_error"]}, status_code=result["_status"])
    return result


# ─────────────────────────────────────────────────────────────────
#  /availability — which years exist on NOAA
# ─────────────────────────────────────────────────────────────────

_AVAIL_CACHE_DIR = os.path.join(os.path.dirname(__file__), "..", ".avail_cache")


@router.get("/availability")
def check_availability(station_id: str, year_start: int = 2000, year_end: int = 2025):
    from pipeline.download import probe_years
    have, unverified = probe_years(station_id, range(year_start, year_end + 1),
                                   cache_dir=_AVAIL_CACHE_DIR)
    # Years NOAA did not answer for are listed as available too (the download
    # reports them if they turn out to be missing) and flagged as unverified.
    return {"station_id": station_id,
            "available_years": sorted(set(have) | set(unverified)),
            "unverified_years": unverified}


@router.get("/bulk-availability")
def bulk_availability(station_ids: str, year_start: int = 2015, year_end: int = 2024):
    """
    Check NOAA data availability for multiple stations in one call.
    Results are disk-cached for 7 days so repeat queries are instant.
    station_ids: comma-separated list of GHCN IDs.
    """
    from pipeline.download import get_available_years
    from concurrent.futures import ThreadPoolExecutor

    ids = [s.strip() for s in station_ids.split(",") if s.strip()]
    if not ids:
        return {"availability": {}}

    def _check(sid: str):
        try:
            return sid, get_available_years(sid, range(year_start, year_end + 1),
                                            cache_dir=_AVAIL_CACHE_DIR)
        except Exception:
            return sid, []

    # At most 4 stations at once (each probes 6 years at a time) so NOAA
    # doesn't rate-limit us; a rate-limited year used to be cached as "no data".
    with ThreadPoolExecutor(max_workers=min(len(ids), 4)) as pool:
        results = dict(pool.map(_check, ids))

    return {"availability": results}


# ─────────────────────────────────────────────────────────────────
#  /fetch  — SSE stream: download NOAA years with progress
# ─────────────────────────────────────────────────────────────────

def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _fetch_stream(req: FetchRequest) -> AsyncGenerator[str, None]:
    from pipeline.download import fetch_years_incremental
    import gc

    # Pre-populate from cache: cache now stores compressed bytes, decompress only for
    # fetch_years_incremental which needs actual DataFrames to know what to skip.
    # These DFs are freed below as soon as the generator yields each cached year.
    years_compressed: dict[int, bytes] = {}
    years_data: dict[int, pd.DataFrame] = {}
    for yr in req.years:
        key = f"{req.station_id}_{yr}"
        if key in _years_cache:
            gz = _years_cache[key]                              # compressed bytes
            years_compressed[yr] = gz                          # already done
            years_data[yr] = _slim(pd.read_json(io.StringIO(_ugz(gz))))  # DF for the generator

    total = len(req.years)
    yield _sse("start", {"total": total, "years": req.years})

    for i, result in enumerate(
        fetch_years_incremental(req.station_id, req.years, years_data, cache_dir="")
    ):
        status = result.get("status", "")
        year  = result.get("year")
        rows  = result.get("rows", 0)

        if year and year in years_data:
            if year not in years_compressed:
                # Newly downloaded year: compress → cache bytes → free DF immediately
                df = years_data.pop(year)
                gz = _gz(df.to_json(date_format="iso"))
                del df; gc.collect()
                years_compressed[year] = gz
                _years_cache_put(f"{req.station_id}_{year}", gz)
            else:
                # Pre-cached year: DF was only needed for the generator, free it now
                years_data.pop(year, None)

        yield _sse("progress", {
            "i": i + 1, "total": total, "year": year,
            "status": status, "rows": rows,
            "pct": round((i + 1) / total * 100),
        })
        await asyncio.sleep(0)

    token = f"{req.station_id}_{int(time.time())}"
    _store_put(token, {
        "type": "fetch",
        "station_id": req.station_id,
        "years": sorted(years_compressed.keys()),
        "years_data": years_compressed,
    })
    yield _sse("done", {"token": token, "years_loaded": sorted(years_compressed.keys())})


@router.post("/fetch")
async def fetch_years(req: FetchRequest, request: Request = None):
    try:
        from utils.logger import log_event
        email = _resolve_email(request)
        log_event(email, "noaa_fetch", f"{req.station_id} years={req.years}")
    except Exception:
        pass
    return StreamingResponse(
        _fetch_stream(req),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ─────────────────────────────────────────────────────────────────
#  /process — merge → filter → metadata → psychrometrics
# ─────────────────────────────────────────────────────────────────

def _process_sync(req: "ProcessRequest", token: str, request: "Request | None"):
    import gc
    stored = _result_store.get(token)
    if not stored or stored.get("type") != "fetch":
        return JSONResponse({"error": "Token not found or expired"}, status_code=404)

    from pipeline.filtering import clean_and_shift, score_filters
    from pipeline.metadata import extract_metadata
    from pipeline.processing import process as run_process

    merged_df = _get_or_build_merged(stored)
    exclude = set(req.exclude_quality_codes)

    meta, meta_qa = extract_metadata(merged_df, req.lat, req.lon)
    df3, clean_qa = clean_and_shift(merged_df, delta_time=meta.delta_time, exclude_quality_codes=exclude)

    # Selected years are inclusive at both ends. The filters treat min_year as an
    # exclusive bound, and process() ends its window the year *before* end_year,
    # so shift both bounds out by one to keep the first and last selected year.
    first_year = min(req.years) if req.years else int(min(stored["years"]))
    last_year  = max(req.years) if req.years else int(max(stored["years"]))
    min_year = first_year - 1
    max_year = last_year

    filter_key = req.filter_type or stored.get("_filter_best")
    if not filter_key:
        filter_results, filter_key = score_filters(df3, min_year=min_year, max_year=max_year)
        from pipeline.filtering import apply_filter
        df6 = apply_filter(filter_results, filter_key)
        del filter_results
    else:
        df6 = _apply_filter_direct(df3, filter_key, min_year, max_year)

    del df3; gc.collect()

    if df6.empty:
        stored.pop("_merged_df", None)
        return JSONResponse({"error": f"Filter '{filter_key}' produced no rows"}, status_code=422)

    req = req.model_copy(update={"filter_type": filter_key})

    end_year = last_year + 1
    proc = run_process(
        df6, end_year=end_year,
        clip_lower_f=req.clip_lower_f, clip_upper_f=req.clip_upper_f,
        clip_lower_dew_f=req.clip_lower_dew_f, clip_upper_dew_f=req.clip_upper_dew_f,
        donor_strategy=req.donor_strategy, donor_overrides=req.donor_overrides,
    )
    del df6; gc.collect()

    from pipeline.psychrometrics import compute_psychrometrics
    psychro = compute_psychrometrics(
        hourly_temperature_2m=proc.hourly_temperature_2m,
        hourly_dew_point_2m=proc.hourly_dew_point_2m,
        date=proc.date,
        pressure_psi=meta.pressure_psi,
    )

    from pipeline.statistics import compute_design_conditions, compute_winterization
    dc = compute_design_conditions(
        hourly_dataframe        = psychro.hourly_dataframe,
        hourly_temperature_2m   = psychro.hourly_temperature_2m,
        hourly_wetbulb_point_2m = psychro.hourly_wetbulb_point_2m,
        thou_degG_hrs           = psychro.thou_degG_hrs,
    )
    wr = compute_winterization(
        df_winterization  = proc.df_winterization,
        freezing_threshold= 36.0,
        max_year_last_5   = dc.max_year_last_5,
    )

    # Serialize to compressed bytes before freeing DataFrames
    hourly_gz   = _gz(psychro.hourly_dataframe.reset_index().to_json(orient="records", date_format="iso"))
    winter_gz   = _gz(proc.df_winterization.reset_index().to_json(orient="records", date_format="iso"))
    n_rows      = len(psychro.hourly_dataframe)
    proc_qa     = proc.qa
    data_story  = proc.data_story
    series_blob = proc.series_blob
    psychro_qa  = psychro.qa
    meta_out = {
        "station_name":      meta.station_name,
        "station_id":        meta.station_id,
        "station_lat":       meta.station_lat,
        "station_lon":       meta.station_lon,
        "site_ele_m":        meta.site_ele,
        "site_ele_ft":       meta.site_ele * 3.28084,
        "pressure_psi":      meta.pressure_psi,
        "distance_miles":    meta.distance_miles,
        "delta_time":        meta.delta_time,
        "timezone":          meta.timezone_name,
        "elevation_delta_ft":meta.elevation_delta_ft,
    }
    dc_out = {
        "Stats":             dc.Stats.round(2).to_dict(orient="records"),
        "yearly_grouping":   dc.yearly_grouping.reset_index().round(2).to_dict(orient="records"),
        "T1_Tdb_acf":        dc.T1_Tdb_acf,
        "T1_MCWB_acf":       dc.T1_MCWB_acf,
        "T1_Twb_acf":        dc.T1_Twb_acf,
        "T1_MCDB_acf":       dc.T1_MCDB_acf,
        "max_year_last_5":   dc.max_year_last_5,
        "acf":               dc.acf,
        "qa":                dc.qa,
    }
    wr_out = {
        "no_freeze_start": str(wr.no_freeze_start_date) if wr.no_freeze_start_date else None,
        "no_freeze_end":   str(wr.no_freeze_end_date)   if wr.no_freeze_end_date   else None,
    }
    clean_qa_dict = clean_qa.__dict__ if hasattr(clean_qa, "__dict__") else clean_qa

    # Free all large objects now that we have serialized data
    del proc, psychro, dc, wr, merged_df
    gc.collect()

    result_token = f"result_{token}"
    _store_put(result_token, {
        "type":                   "process",
        "meta":                   meta_out,
        "meta_qa":                meta_qa,
        "clean_qa":               clean_qa_dict,
        "psychro_qa":             psychro_qa,
        "design_conditions":      dc_out,
        "filter_type":            req.filter_type,
        "winterization":          wr_out,
        "hourly_df_json":         hourly_gz,
        "df_winterization_json":  winter_gz,
        "n_rows":                 n_rows,
        "series_blob":            series_blob,
    })

    try:
        from utils.logger import log_event
        log_event(_resolve_email(request), "stage6_done",
                  f"{meta_out.get('station_name','')} n={n_rows}")
    except Exception:
        pass

    return {
        "result_token":     result_token,
        "filter_used":      req.filter_type,
        "n_rows":           n_rows,
        "meta":             meta_out,
        "design_conditions":dc_out,
        "psychro_qa":       psychro_qa,
        "processing_qa":    proc_qa,
        "data_story":       data_story,
        "winterization":    wr_out,
    }


@router.post("/process")
async def process(req: ProcessRequest, token: str = Query(...), request: Request = None):
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _process_sync, req, token, request)


# ─────────────────────────────────────────────────────────────────
#  /results/{token}  — fetch stored result
# ─────────────────────────────────────────────────────────────────

@router.get("/process/month-series")
def month_series(token: str, year: int, month: int):
    """Raw vs filled hourly data for one month of a process result (any month in the window)."""
    from pipeline.processing import month_series_from_blob
    stored = _result_store.get(token)
    if not stored or not stored.get("series_blob"):
        return JSONResponse({"error": "Results have expired. Re-run the analysis."}, status_code=404)
    out = month_series_from_blob(stored["series_blob"], year, month)
    if out is None:
        return JSONResponse({"error": "That month is outside the design window."}, status_code=404)
    return out


@router.get("/results/{token}")
def get_result(token: str):
    stored = _result_store.get(token)
    if not stored:
        return JSONResponse({"error": "Token not found"}, status_code=404)
    # Return everything except the large hourly DataFrame
    return {k: v for k, v in stored.items() if k != "hourly_df_json"}


# ─────────────────────────────────────────────────────────────────
#  /chart/psychrometric  — render psychrometric chart as PNG
# ─────────────────────────────────────────────────────────────────

@router.get("/chart/psychrometric")
async def psychrometric_chart(token: str, units: str = "F"):
    return await _render_psychro(token, units, None)


@router.post("/chart/psychrometric")
async def psychrometric_chart_custom(opts: PsychroOptions, token: str, units: str = "F"):
    """Same chart, with SEGI / Customer design points, cooling paths and extra lines."""
    return await _render_psychro(token, units, opts.model_dump())


async def _render_psychro(token: str, units: str, opts: "dict | None"):
    stored = _result_store.get(token)
    if not stored or "hourly_df_json" not in stored:
        return JSONResponse({"error": "Results have expired. Re-run the analysis, then draw the chart again."}, status_code=404)

    meta = stored.get("meta", {})
    elevation_ft = float(meta.get("site_ele_ft", 0))
    if opts and opts.get("elevation_ft") is not None:
        elevation_ft = float(opts["elevation_ft"])
        if not -1500 <= elevation_ft <= 30000:
            return JSONResponse({"error": "Elevation must be between -1,500 and 30,000 ft."}, status_code=422)
    loop = asyncio.get_event_loop()
    try:
        plot_bytes = await loop.run_in_executor(
            _psychro_executor,
            _psychro_worker,
            stored["hourly_df_json"],           # pass compressed bytes directly
            elevation_ft,
            str(meta.get("station_name", "")),
            "SI" if units.upper() == "C" else "IP",
            opts,
        )
    except ValueError as e:                     # bad input, e.g. a point off the chart
        return JSONResponse({"error": str(e)}, status_code=422)
    except Exception as e:
        return JSONResponse({"error": f"chart failed: {e}"}, status_code=500)

    if plot_bytes:
        return {"image_b64": base64.b64encode(plot_bytes).decode(), "format": "png"}
    return JSONResponse({"error": "chart failed"}, status_code=500)


# ─────────────────────────────────────────────────────────────────
#  /ashrae/conditions — parallel fetch for a list of WMO stations
# ─────────────────────────────────────────────────────────────────

@router.post("/ashrae/conditions")
async def ashrae_conditions(request: dict):
    """
    Fetch ASHRAE design conditions for multiple WMO stations in parallel.
    Body: { wmos: [...], edition: "2025", si_ip: "IP" }
    Returns conditions at 0.4%, 1%, 2% exceedance for each station.
    """
    import asyncio
    from pipeline.ashrae import fetch_ashrae_conditions, conditions_for_level

    wmos    = request.get("wmos", [])
    edition = request.get("edition", "2025")
    si_ip   = request.get("si_ip", "IP")

    async def _one(wmo: str) -> dict:
        try:
            d = await asyncio.to_thread(
                fetch_ashrae_conditions, wmo, level="1", si_ip=si_ip, ashrae_version=edition
            )
            if not d:
                return {"wmo": wmo, "error": "no data"}
            return {
                "wmo":          wmo,
                "station":      d.get("station", wmo),
                "ashrae_version": d.get("ashrae_version", edition),
                "pressure_psia": d.get("pressure_psia"),
                "levels": {
                    "0.4": {k: conditions_for_level(d, "0.4").get(k) for k in ("tdb","mcwb","twb","mcdb")},
                    "1":   {k: d.get(k) for k in ("tdb","mcwb","twb","mcdb")},
                    "2":   {k: conditions_for_level(d, "2").get(k) for k in ("tdb","mcwb","twb","mcdb")},
                },
            }
        except Exception as e:
            return {"wmo": wmo, "error": str(e)}

    results = await asyncio.gather(*[_one(w) for w in wmos])
    return {"results": list(results)}


# ─────────────────────────────────────────────────────────────────
#  Chart data endpoints — return aggregated JSON for frontend rendering
# ─────────────────────────────────────────────────────────────────

@router.get("/chart/scatter-data")
def scatter_data(token: str, units: str = "F"):
    """Return all hourly Tdb/Twb points for scatter chart."""
    stored = _result_store.get(token)
    if not stored or "hourly_df_json" not in stored:
        return JSONResponse({"error": "Token not found"}, status_code=404)

    df = _get_cached_df(f"hourly_{token}", stored["hourly_df_json"])
    tdb_col = "Tdb"
    twb_col = "Twb"
    if tdb_col not in df.columns:
        return JSONResponse({"error": "No Tdb column"}, status_code=500)

    # Work on Series copies — never mutate the shared cached DataFrame
    tdb = df[tdb_col].copy()
    twb = df[twb_col].copy()
    if units.upper() == "C":
        tdb = (tdb - 32) * 5 / 9
        twb = (twb - 32) * 5 / 9

    points = pd.DataFrame({"x": tdb, "y": twb}).dropna()

    return {
        "points": points.to_dict(orient="records"),
        "units": units.upper(),
    }


@router.get("/chart/density-data")
def density_data(token: str, units: str = "F", bins: int = 60):
    """Return 2D histogram grid of Tdb vs Twb for density heatmap."""
    stored = _result_store.get(token)
    if not stored or "hourly_df_json" not in stored:
        return JSONResponse({"error": "Token not found"}, status_code=404)

    df = _get_cached_df(f"hourly_{token}", stored["hourly_df_json"])
    tdb = pd.to_numeric(df.get("Tdb", pd.Series(dtype=float)), errors="coerce").dropna().values
    twb = pd.to_numeric(df.get("Twb", pd.Series(dtype=float)), errors="coerce").dropna().values
    n = min(len(tdb), len(twb))
    tdb, twb = tdb[:n], twb[:n]
    mask = ~(np.isnan(tdb) | np.isnan(twb))
    tdb, twb = tdb[mask], twb[mask]

    if units.upper() == "C":
        tdb = (tdb - 32) * 5 / 9
        twb = (twb - 32) * 5 / 9

    counts, xedges, yedges = np.histogram2d(tdb, twb, bins=bins)
    x_width  = float(xedges[1] - xedges[0])
    y_height = float(yedges[1] - yedges[0])

    cells = [
        {"x": round(float(xedges[i] + x_width / 2), 2),
         "y": round(float(yedges[j] + y_height / 2), 2),
         "v": int(counts[i, j])}
        for i in range(len(xedges) - 1)
        for j in range(len(yedges) - 1)
        if counts[i, j] > 0
    ]

    return {
        "cells":    cells,
        "x_width":  round(x_width, 3),
        "y_height": round(y_height, 3),
        "max_v":    int(counts.max()),
        "units":    units.upper(),
    }


@router.get("/chart/monthly-data")
def monthly_data(token: str, units: str = "F"):
    """Return monthly mean + p10/p90 for Tdb and Twb across all years."""
    stored = _result_store.get(token)
    if not stored or "hourly_df_json" not in stored:
        return JSONResponse({"error": "Token not found"}, status_code=404)

    df = _get_cached_df(f"hourly_{token}", stored["hourly_df_json"])

    # Build a minimal local frame — never mutate the shared cached DataFrame
    dt_col = next((c for c in df.columns if c.lower() in ("index", "time", "datetime", "date", "timestamp")), df.columns[0])
    _dt   = pd.to_datetime(df[dt_col], errors="coerce", utc=True).dt.tz_convert(None)
    month = _dt.dt.month
    tdb   = pd.to_numeric(df.get("Tdb", pd.Series(dtype=float)), errors="coerce")
    twb   = pd.to_numeric(df.get("Twb", pd.Series(dtype=float)), errors="coerce")

    if units.upper() == "C":
        tdb = (tdb - 32) * 5 / 9
        twb = (twb - 32) * 5 / 9

    local = pd.DataFrame({"month": month, "Tdb": tdb, "Twb": twb})

    month_names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    records = []
    for m in range(1, 13):
        sub = local[local["month"] == m].dropna(subset=["Tdb", "Twb"])
        if sub.empty:
            continue
        records.append({
            "month":    month_names[m - 1],
            "tdb_mean": round(float(sub["Tdb"].mean()), 1),
            "twb_mean": round(float(sub["Twb"].mean()), 1),
            "tdb_p10":  round(float(sub["Tdb"].quantile(0.10)), 1),
            "tdb_p90":  round(float(sub["Tdb"].quantile(0.90)), 1),
            "twb_p10":  round(float(sub["Twb"].quantile(0.10)), 1),
            "twb_p90":  round(float(sub["Twb"].quantile(0.90)), 1),
        })

    return {"months": records, "units": units.upper()}


@router.get("/chart/heatmap-data")
def heatmap_data(token: str, units: str = "F"):
    """Return min-temp-per-month pivot for heatmap (180 cells max)."""
    stored = _result_store.get(token)
    if not stored or "df_winterization_json" not in stored:
        return JSONResponse({"error": "Token not found"}, status_code=404)

    # Work on a local copy — never mutate the shared cached DataFrame
    dfw = _get_cached_df(f"winter_{token}", stored["df_winterization_json"]).copy()
    date_col = next((c for c in ("DATE", "date") if c in dfw.columns), None)
    if date_col:
        dfw[date_col] = pd.to_datetime(dfw[date_col], utc=True).dt.tz_localize(None)
        dfw = dfw.set_index(date_col)

    dfw["TMP_F"] = pd.to_numeric(dfw["TMP_F"] if "TMP_F" in dfw.columns else pd.Series(dtype=float), errors="coerce")
    dfw["year"]  = dfw.index.year
    dfw["month"] = dfw.index.month

    pivot = dfw.pivot_table(index="month", columns="year", values="TMP_F", aggfunc="min")
    if units.upper() == "C":
        pivot = (pivot - 32) * 5 / 9

    month_names = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]
    cells = []
    for month_idx, mname in enumerate(month_names, start=1):
        if month_idx in pivot.index:
            row = pivot.loc[month_idx]
            for yr in row.index:
                v = row[yr]
                if not np.isnan(v):
                    cells.append({"month": mname, "year": int(yr), "value": round(float(v), 1)})

    return {"cells": cells, "units": units.upper()}


@router.get("/chart/freezing-data")
def freezing_data(token: str, threshold_f: float = 36.0):
    """Return freezing hours per ISO week."""
    stored = _result_store.get(token)
    if not stored or "df_winterization_json" not in stored:
        return JSONResponse({"error": "Token not found"}, status_code=404)

    # Work on a local copy — never mutate the shared cached DataFrame
    dfw = _get_cached_df(f"winter_{token}", stored["df_winterization_json"]).copy()
    date_col = next((c for c in ("DATE", "date") if c in dfw.columns), None)
    if date_col:
        dfw[date_col] = pd.to_datetime(dfw[date_col], utc=True).dt.tz_localize(None)
        dfw = dfw.set_index(date_col)

    dfw["TMP_F"] = pd.to_numeric(dfw["TMP_F"] if "TMP_F" in dfw.columns else pd.Series(dtype=float), errors="coerce")
    dfw["below"] = dfw["TMP_F"] < threshold_f
    dfw["week"]  = dfw.index.isocalendar().week.astype(int)

    by_week = dfw.groupby("week")["below"].sum().reset_index()
    by_week.columns = ["week", "hours"]

    # Fill all 52 weeks so chart always shows a full-year view (0-hour weeks = no freezing)
    all_weeks = pd.DataFrame({"week": range(1, 53)})
    by_week = all_weeks.merge(by_week, on="week", how="left").fillna(0)
    by_week["hours"] = by_week["hours"].astype(int)

    return {
        "bars": by_week.to_dict(orient="records"),
        "threshold_f": threshold_f,
    }


# ─────────────────────────────────────────────────────────────────
#  /openmeteo  — quick estimate for a lat/lon + year range
# ─────────────────────────────────────────────────────────────────

def _openmeteo_sync(lat: float, lon: float, year_start: int, year_end: int, units: str) -> dict:
    import gc, traceback as _tb
    try:
        from pipeline.openmeteo import fetch_openmeteo
        from pipeline.om_pipeline import run_om_pipeline
        from pipeline.geo_utils import get_elevation_m, calc_pressure_psi
    except ImportError as e:
        return {"_error": f"Missing package: {e}", "_status": 500}

    try:
        result = fetch_openmeteo(lat, lon, year_start, year_end)
    except Exception as e:
        return {"_error": f"Open-Meteo API error: {e}", "_status": 502}

    if result is None:
        return {"_error": "Open-Meteo returned no data", "_status": 502}

    raw, om_ele_m = result

    try:
        ele_m = om_ele_m or get_elevation_m(lat, lon) or 0.0
        pressure_psi = calc_pressure_psi(ele_m)
        proc, psychro, dc, wr = run_om_pipeline(
            om_df=raw, end_year=year_end + 1, pressure_psi=pressure_psi,  # window ends Dec 31 of year_end
        )
    except Exception as e:
        return {"_error": f"Pipeline error: {e}\n{_tb.format_exc()}", "_status": 500}

    # Extract all needed values to plain dicts/scalars before freeing DataFrames
    stats_rows = dc.Stats.round(2).to_dict(orient="records") if dc is not None else []
    if units.upper() == "C" and stats_rows:
        for row in stats_rows:
            for fk, ck in [("DB_F","DB_C"),("WB_F","WB_C"),("MCWB_F","MCWB_C"),("MCDB_F","MCDB_C")]:
                if fk in row and row[fk] is not None:
                    row[ck] = round((row[fk] - 32) * 5 / 9, 2)
    yearly_rows = (
        dc.yearly_grouping.reset_index().round(2).to_dict(orient="records")
        if dc is not None and not dc.yearly_grouping.empty else []
    )
    wint_start = str(wr.no_freeze_start_date) if wr and wr.no_freeze_start_date else None
    wint_end   = str(wr.no_freeze_end_date)   if wr and wr.no_freeze_end_date   else None
    hourly_gz  = _gz(psychro.hourly_dataframe.reset_index().to_json(orient="records", date_format="iso"))
    winter_gz  = _gz(proc.df_winterization.reset_index().to_json(orient="records", date_format="iso"))

    # Free all large objects before storing
    del raw, proc, psychro, dc, wr
    gc.collect()

    om_token = f"om_{lat}_{lon}_{year_start}_{year_end}"
    _store_put(om_token, {
        "type": "om",
        "hourly_df_json":         hourly_gz,
        "df_winterization_json":  winter_gz,
        "meta": {
            "station_name": f"ERA5 ({lat:.4f}, {lon:.4f})",
            "site_ele_ft":  ele_m * 3.28084,
        },
    })

    return {
        "stats":         stats_rows,
        "yearly":        yearly_rows,
        "winterization": {"no_freeze_start": wint_start, "no_freeze_end": wint_end},
        "om_token":      om_token,
        "elevation_ft":  round(ele_m * 3.28084, 1),
    }


@router.get("/openmeteo")
async def openmeteo_estimate(lat: float, lon: float, year_start: int = 2015, year_end: int = 2024, units: str = "F"):
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, _openmeteo_sync, lat, lon, year_start, year_end, units)
    if "_error" in result:
        return JSONResponse({"error": result["_error"]}, status_code=result["_status"])
    return result


# ─────────────────────────────────────────────────────────────────
#  /download-csv  — merged raw NOAA data as CSV
# ─────────────────────────────────────────────────────────────────

@router.get("/download-csv")
def download_csv(token: str):
    stored = _result_store.get(token)
    if not stored or stored.get("type") != "fetch":
        return JSONResponse({"error": "Fetch token not found"}, status_code=404)

    from pipeline.download import build_merged
    years_data = {
        int(yr): _slim(pd.read_json(io.StringIO(_ugz(js))))
        for yr, js in stored["years_data"].items()
    }
    merged = build_merged(years_data)
    station_id = stored.get("station_id", "station")

    buf = io.StringIO()
    merged.to_csv(buf, index=True)
    buf.seek(0)

    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{station_id}_merged.csv"'},
    )


# ─────────────────────────────────────────────────────────────────
#  /download-om-csv  — raw ERA5 hourly data as CSV
# ─────────────────────────────────────────────────────────────────

@router.get("/download-om-csv")
def download_om_csv(token: str):
    stored = _result_store.get(token)
    if not stored or "hourly_df_json" not in stored:
        return JSONResponse({"error": "Token not found"}, status_code=404)

    df = pd.read_json(io.StringIO(_ugz(stored["hourly_df_json"])), orient="records")
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    buf.seek(0)

    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{token}_hourly.csv"'},
    )


# ─────────────────────────────────────────────────────────────────
#  /download-results  — Stats + yearly summary as CSV
# ─────────────────────────────────────────────────────────────────

@router.get("/download-results")
def download_results(token: str):
    stored = _result_store.get(token)
    if not stored or stored.get("type") != "process":
        return JSONResponse({"error": "Result token not found"}, status_code=404)

    dc   = stored.get("design_conditions", {})
    meta = stored.get("meta", {})
    station_id = meta.get("station_id", "station")

    stats_df   = pd.DataFrame(dc.get("Stats", []))
    yearly_df  = pd.DataFrame(dc.get("yearly_grouping", []))

    buf = io.StringIO()
    buf.write(f"# Station: {meta.get('station_name', '')} ({station_id})\n")
    buf.write(f"# Filter: {stored.get('filter_type', '')}\n")
    buf.write(f"# Pressure (psia): {meta.get('pressure_psi', '')}\n\n")
    buf.write("## Design Conditions (Stats)\n")
    stats_df.to_csv(buf, index=False)
    buf.write("\n## Yearly Summary\n")
    yearly_df.to_csv(buf, index=False)
    buf.seek(0)

    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{station_id}_results.csv"'},
    )
