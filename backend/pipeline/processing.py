"""
pipeline/processing.py

Data processing pipeline — notebook Cell 23.
Four sequential steps, each producing a named DataFrame:

  df_original    — df6 set to hourly index, outliers clipped
  df_resample    — hourly mean resample, sensor-freeze values removed
  df_replacement — gap-fill from donor years (only if month >10% missing)
  df_interpolated — linear interpolation, sliced to 10-year window
  df_winterization — same interpolation, sliced to 15-year window

Your notebook variable names are preserved exactly throughout.

Returns a ProcessingResult dataclass with all DataFrames + QA stats.
"""

import calendar
import numpy as np
import pandas as pd
from dataclasses import dataclass, field


# ─────────────────────────────────────────────────────────────
#  Result dataclass
# ─────────────────────────────────────────────────────────────

@dataclass
class ProcessingResult:
    # DataFrames — notebook variable names
    df_original:      pd.DataFrame = field(default_factory=pd.DataFrame)
    df_resample:      pd.DataFrame = field(default_factory=pd.DataFrame)
    df_replacement:   pd.DataFrame = field(default_factory=pd.DataFrame)
    df_interpolated:  pd.DataFrame = field(default_factory=pd.DataFrame)
    df_winterization: pd.DataFrame = field(default_factory=pd.DataFrame)

    # arrays for psychrometrics (notebook names)
    hourly_temperature_2m: np.ndarray = field(default_factory=lambda: np.array([]))
    hourly_dew_point_2m:   np.ndarray = field(default_factory=lambda: np.array([]))
    date:                  np.ndarray = field(default_factory=lambda: np.array([]))

    # missing % tables at each step
    missing_original:     pd.DataFrame = field(default_factory=pd.DataFrame)
    missing_resample:     pd.DataFrame = field(default_factory=pd.DataFrame)
    missing_replacement:  pd.DataFrame = field(default_factory=pd.DataFrame)
    missing_interpolation:pd.DataFrame = field(default_factory=pd.DataFrame)

    # replacement log
    replacement_log: list = field(default_factory=list)
    # structured view of every data change, for the frontend
    data_story: dict = field(default_factory=dict)
    # raw / after-donor / final hourly TMP & DEW for the window, packed, so any
    # month's before/after chart can be built on request (month_series_from_blob)
    series_blob: bytes = b""
    total_filled:    dict = field(default_factory=dict)

    # window bounds
    start_10: pd.Timestamp = None
    start_15: pd.Timestamp = None
    end_date: pd.Timestamp = None

    # QA
    qa: dict = field(default_factory=dict)


# ─────────────────────────────────────────────────────────────
#  Main entry point
# ─────────────────────────────────────────────────────────────

def process(
    df6:              pd.DataFrame,
    end_year:         int | str,
    clip_lower_f:     float | None = None,
    clip_upper_f:     float | None = None,
    clip_lower_dew_f: float | None = None,
    clip_upper_dew_f: float | None = None,
    donor_strategy:   str = "recent",
    donor_overrides:  dict | None = None,
) -> ProcessingResult:
    """
    Run the full processing pipeline on df6.

    Args:
        df6:              filtered DataFrame from filtering.apply_filter()
        end_year:         MaxYear / EndYear from config
        clip_lower_f:     clip TMP_F (dry bulb) below this → NaN (None = no lower limit)
        clip_upper_f:     clip TMP_F above this → NaN (None = no upper clip)
        clip_lower_dew_f: clip DEW_F below this → NaN (None = no lower limit)
        clip_upper_dew_f: clip DEW_F above this → NaN (None = use clip_upper_f)

    Returns:
        ProcessingResult with all DataFrames and QA stats
    """
    import gc as _gc

    result = ProcessingResult()
    messages = []

    # No fallback to the dry-bulb limit: dew points are often far below the dry bulb,
    # so a dry-bulb floor would discard genuine dry-air readings.
    dew_lower = clip_lower_dew_f
    dew_upper = clip_upper_dew_f if clip_upper_dew_f is not None else clip_upper_f

    # ── Step 1: Outlier clip + set index ──────────────────────
    raw_tmp = int(pd.to_numeric(df6["TMP_F"], errors="coerce").notna().sum())
    raw_dew = int(pd.to_numeric(df6["DEW_F"], errors="coerce").notna().sum())
    df_original, count_orig, max_orig = _clip_and_index(
        df6, clip_lower_f, clip_upper_f, dew_lower, dew_upper
    )
    result.missing_original = _missing_pct(count_orig, max_orig)
    rows_original = len(df_original)
    clipped_tmp = raw_tmp - int(df_original["TMP_F"].notna().sum())
    clipped_dew = raw_dew - int(df_original["DEW_F"].notna().sum())

    # ── Step 2: Resample to hourly ────────────────────────────
    df_resample, count_res, max_res = _resample(df_original)
    result.missing_resample = _missing_pct(count_res, max_res)
    rows_resample = len(df_resample)
    freeze_hrs    = int(df_resample.attrs.get("freeze_hrs", 0))
    del df_original; _gc.collect()          # no longer needed after resample

    # ── Step 3: Donor replacement ─────────────────────────────
    missing_pct_resample = _missing_pct(count_res, max_res)
    df_replacement, log, filled, events = _donor_replacement(
        df_resample, missing_pct_resample,
        strategy=donor_strategy, overrides=donor_overrides or {},
    )
    result.replacement_log = log
    result.total_filled    = filled
    rows_replacement = len(df_replacement)
    raw_hourly = df_resample[["TMP_F", "DEW_F"]].astype(np.float32)   # for before/after charts
    del df_resample; _gc.collect()          # no longer needed after replacement

    count_repl = _count_hrs(df_replacement)
    max_repl   = _max_hrs(df_replacement)
    result.missing_replacement = _missing_pct(count_repl, max_repl)

    # ── Step 4: Define windows + interpolate ──────────────────
    anchor   = _make_anchor(end_year)
    end_date = anchor - pd.Timedelta(hours=1)
    start_10 = anchor - pd.DateOffset(years=10)
    start_15 = anchor - pd.DateOffset(years=15)

    result.start_10 = start_10
    result.start_15 = start_15
    result.end_date = end_date

    df_interp_full = df_replacement.interpolate(method="linear")
    repl_hourly = df_replacement[["TMP_F", "DEW_F"]].astype(np.float32)
    del df_replacement; _gc.collect()       # no longer needed after interpolation

    result.df_interpolated  = df_interp_full.loc[start_10:end_date].copy()
    result.df_winterization = df_interp_full.loc[start_15:end_date].copy()
    del df_interp_full; _gc.collect()       # both slices captured; free the full DF

    count_interp = _count_hrs(result.df_interpolated)
    max_interp   = _max_hrs(result.df_interpolated)
    result.missing_interpolation = _missing_pct(count_interp, max_interp)

    result.data_story = _build_data_story(
        count_res, count_repl, count_interp, max_interp, events,
        start_10, end_date,
        clipped_tmp=clipped_tmp, clipped_dew=clipped_dew, freeze_hrs=freeze_hrs,
    )
    try:
        result.data_story["series"] = _month_series(
            raw_hourly, repl_hourly, result.df_interpolated[["TMP_F", "DEW_F"]],
            events, start_10, end_date)
    except Exception as e:                   # the charts are a nice-to-have
        result.data_story["series"] = []
        messages.append(f"Before/after charts unavailable: {e}")
    try:
        result.series_blob = _pack_series(
            raw_hourly, repl_hourly, result.df_interpolated[["TMP_F", "DEW_F"]], start_10, end_date)
    except Exception:
        result.series_blob = b""
    del raw_hourly, repl_hourly; _gc.collect()

    # ── Arrays for psychrometrics (notebook names) ─────────────
    result.hourly_temperature_2m = (
        result.df_interpolated["TMP_F"].to_numpy(dtype=np.float32)
    )
    result.hourly_dew_point_2m = (
        result.df_interpolated["DEW_F"].to_numpy(dtype=np.float32)
    )
    result.date = result.df_interpolated.index.to_numpy()

    # ── QA ────────────────────────────────────────────────────
    final_missing = float(result.missing_interpolation.to_numpy().mean())
    remaining_nan = int(result.df_interpolated["TMP_F"].isna().sum())

    if final_missing > 15:
        messages.append(
            f"Average missing after interpolation: {final_missing:.1f}% — "
            "consider reviewing year selection or filter choice."
        )
    if remaining_nan > 0:
        messages.append(
            f"{remaining_nan} NaN values remain after interpolation — "
            "likely at the edges of the date range."
        )

    result.qa = {
        "status":   "pass" if not messages else "warn",
        "metrics": {
            "rows_original":     rows_original,
            "rows_resample":     rows_resample,
            "rows_replacement":  rows_replacement,
            "rows_interpolated": len(result.df_interpolated),
            "rows_winterization":len(result.df_winterization),
            "filled_TMP_F":     filled.get("TMP_F", 0),
            "filled_DEW_F":     filled.get("DEW_F", 0),
            "remaining_nan":    remaining_nan,
            "avg_missing_pct":  round(final_missing, 1),
            "window_10y":       f"{start_10.date()} → {end_date.date()}",
            "window_15y":       f"{start_15.date()} → {end_date.date()}",
        },
        "messages": messages,
    }

    return result


# ─────────────────────────────────────────────────────────────
#  Step 1 — clip outliers + set datetime index
# ─────────────────────────────────────────────────────────────

def _clip_and_index(
    df6:              pd.DataFrame,
    clip_lower_tmp:   float,
    clip_upper_tmp:   float | None,
    clip_lower_dew:   float | None,
    clip_upper_dew:   float | None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Mirrors notebook Cell 23 — clip TMP_F/DEW_F separately, set DATE as index.
    Returns (df_original, count_hrs, max_hrs)
    """
    df = df6[["DATE", "TMP_F", "DEW_F"]].copy()
    df["DATE"] = pd.to_datetime(df["DATE"], errors="coerce")
    df = df.dropna(subset=["DATE"]).set_index("DATE")

    # ensure numeric — df6 may have string columns from merged_df
    df["TMP_F"] = pd.to_numeric(df["TMP_F"], errors="coerce")
    df["DEW_F"] = pd.to_numeric(df["DEW_F"], errors="coerce")

    # dry bulb clips
    if clip_lower_tmp is not None:
        df["TMP_F"] = df["TMP_F"].where(df["TMP_F"] >= clip_lower_tmp, np.nan)
    if clip_upper_tmp is not None:
        df["TMP_F"] = df["TMP_F"].where(df["TMP_F"] <= clip_upper_tmp, np.nan)
    # dew point clips
    if clip_lower_dew is not None:
        df["DEW_F"] = df["DEW_F"].where(df["DEW_F"] >= clip_lower_dew, np.nan)
    if clip_upper_dew is not None:
        df["DEW_F"] = df["DEW_F"].where(df["DEW_F"] <= clip_upper_dew, np.nan)

    count = _count_hrs(df)
    maxh  = _max_hrs(df)
    return df, count, maxh


# ─────────────────────────────────────────────────────────────
#  Step 2 — resample to hourly
# ─────────────────────────────────────────────────────────────

def _resample(
    df_original: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Resample to hourly mean. Remove sensor-freeze artefacts (32°F / 23°F).
    Returns (df_resample, count_hrs, max_hrs)
    """
    df_resample = df_original[["TMP_F", "DEW_F"]].resample("h").mean()

    # remove sensor-freeze values — same as notebook
    mask_freeze = (
        (
            np.isclose(df_resample["TMP_F"], 32.0, atol=1e-9) &
            np.isclose(df_resample["DEW_F"], 32.0, atol=1e-9)
        ) | (
            np.isclose(df_resample["TMP_F"], 23.0, atol=1e-9) &
            np.isclose(df_resample["DEW_F"], 23.0, atol=1e-9)
        )
    )
    df_resample.loc[mask_freeze, ["TMP_F", "DEW_F"]] = np.nan
    df_resample.attrs["freeze_hrs"] = int(mask_freeze.sum())

    count = _count_hrs(df_resample)
    maxh  = _max_hrs(df_resample)
    return df_resample, count, maxh


# ─────────────────────────────────────────────────────────────
#  Step 3 — donor replacement
# ─────────────────────────────────────────────────────────────

def _donor_replacement(
    df_resample:      pd.DataFrame,
    missing_pct_in:   pd.DataFrame,
    columns:          list = None,
    thresholds:       list = None,
    strategy:         str = "recent",
    overrides:        dict | None = None,
) -> tuple[pd.DataFrame, list, dict]:
    """
    Fill gaps from donor years. Only fills months with >10% missing.
    Donor must have <5% or <10% missing AND be better than target.

    Mirrors the replacement logic in notebook Cell 23 exactly.

    Returns (df_replacement, replacement_log, total_filled, events)
    events: one dict per month that needed filling (filled or no donor found).
    """
    if columns is None:
        columns = ["TMP_F", "DEW_F"]
    if thresholds is None:
        thresholds = [5, 10]

    df_replacement  = df_resample.copy()
    replacement_log = []
    events          = []
    total_filled    = {col: 0 for col in columns}
    missing_pct     = missing_pct_in.copy()

    for month in range(1, 13):
        years_here = sorted(int(y) for y in
            df_replacement.index[df_replacement.index.month == month].year.unique()
        )

        if month not in missing_pct.index:
            continue
        month_row = missing_pct.loc[month].dropna()

        for year in years_here:
            target_mask = (
                (df_replacement.index.year  == year) &
                (df_replacement.index.month == month)
            )
            if not target_mask.any():
                continue

            target_block = df_replacement.loc[target_mask, columns]

            if not target_block.isna().any().any():
                replacement_log.append(
                    f"[{year}-{month:02d}] Skipped (no NaNs).")
                continue

            # target missing %
            try:
                target_miss = float(month_row.get(year, np.nan))
            except Exception:
                total_h = 24 * calendar.monthrange(year, month)[1]
                have_h  = int(target_block["TMP_F"].count())
                target_miss = 100 * (1 - have_h / max(1, total_h))

            # only replace if >10% missing
            if target_miss <= 10:
                replacement_log.append(
                    f"[{year}-{month:02d}] Skipped "
                    f"(missing {target_miss:.1f}% ≤ 10%).")
                continue

            # score every other year's copy of this month, then pick a donor
            candidates = _donor_candidates(
                df_resample, month_row, year, month, target_miss, thresholds)
            auto = _auto_donor(candidates, thresholds, strategy)
            for c in candidates:
                c["auto"] = bool(auto and c["year"] == auto["year"])

            key = f"{year}-{month:02d}"
            source, donor_year, donor_tier = "auto", None, None
            if auto:
                donor_year, donor_tier = auto["year"], auto["tier"]
            if overrides and key in overrides:
                want = int(overrides[key] or 0)
                if want == 0:
                    source, donor_year, donor_tier = "user", None, None
                elif any(c["year"] == want and c["selectable"] for c in candidates):
                    source, donor_year, donor_tier = "user", want, None
                else:
                    replacement_log.append(
                        f"[{key}] Requested donor {want} is not usable; kept automatic choice.")
            for c in candidates:
                if c["year"] == donor_year:
                    c["verdict"] = "chosen"
                    if source == "user":
                        c["why"] = "Chosen by you"

            if donor_year is None and source == "user":
                replacement_log.append(f"[{key}] Donor turned off by user; gaps interpolated.")
                events.append({"year": year, "month": month, "status": "user_skipped",
                               "missing_pct": round(target_miss, 1), "source": "user",
                               "auto_donor": auto["year"] if auto else None,
                               "strategy": strategy, "candidates": candidates})
                continue

            if donor_year is None:
                replacement_log.append(
                    f"[{year}-{month:02d}] No suitable donor found.")
                events.append({"year": year, "month": month, "status": "no_donor",
                               "missing_pct": round(target_miss, 1), "source": "auto",
                               "auto_donor": None, "strategy": strategy,
                               "candidates": candidates})
                continue

            # pull donor block
            donor_mask = (
                (df_resample.index.year  == donor_year) &
                (df_resample.index.month == month)
            )
            donor_block = df_resample.loc[donor_mask, columns]

            # align by day + hour position
            tgt = df_replacement.loc[target_mask, columns].copy()
            tgt_key = pd.MultiIndex.from_arrays(
                [tgt.index.day, tgt.index.hour])
            donor_key = pd.MultiIndex.from_arrays(
                [donor_block.index.day, donor_block.index.hour])
            tgt.index         = tgt_key
            donor_block_copy  = donor_block.copy()
            donor_block_copy.index = donor_key
            donor_aligned     = donor_block_copy.reindex(tgt.index)

            before_na = tgt.isna().sum()
            tgt       = tgt.where(~tgt.isna(), donor_aligned)
            after_na  = tgt.isna().sum()

            # write back
            orig_idx = df_replacement.loc[target_mask].index
            tgt      = tgt.set_index(orig_idx)
            df_replacement.loc[target_mask, columns] = tgt.values

            filled_counts = (before_na - after_na).astype(int)
            for col in columns:
                total_filled[col] += int(filled_counts[col])

            events.append({
                "year": year, "month": month,
                "status": "filled" if filled_counts.sum() > 0 else "no_match",
                "donor_year": int(donor_year),
                "filled": {col: int(filled_counts[col]) for col in columns},
                "missing_pct": round(target_miss, 1),
                "donor_missing_pct": round(float(month_row[donor_year]), 1),
                "donor_tier": donor_tier,
                "source": source,
                "auto_donor": auto["year"] if auto else None,
                "strategy": strategy,
                "candidates": candidates,
            })
            if filled_counts.sum() > 0:
                cs = ", ".join(
                    f"{col}:{filled_counts[col]}" for col in columns)
                replacement_log.append(
                    f"[{year}-{month:02d}] Filled {cs} from {donor_year} "
                    f"(target={target_miss:.1f}%, "
                    f"donor={month_row[donor_year]:.1f}%).")
            else:
                replacement_log.append(
                    f"[{year}-{month:02d}] Donor {donor_year}: "
                    f"no matching hours to fill.")

    return df_replacement, replacement_log, total_filled, events


def _match_rmse(df, year, cand_year, month, col="TMP_F"):
    """How closely another year's month tracks this one: RMSE (°F) over the hours
    both measured, matched by day and hour. None if they share under a day of hours."""
    def block(y):
        b = df.loc[(df.index.year == y) & (df.index.month == month), col]
        b.index = pd.MultiIndex.from_arrays([b.index.day, b.index.hour])
        return b[~b.index.duplicated()]
    both = pd.concat([block(year), block(cand_year)], axis=1, keys=["t", "c"]).dropna()
    if len(both) < 24:
        return None
    return round(float(np.sqrt(((both["t"] - both["c"]) ** 2).mean())), 2)


def _donor_candidates(df, month_row, year, month, target_miss, thresholds) -> list:
    """Every other year's copy of this month: missing %, how well it matches the
    measured hours of this month, whether it may be used, and why (not)."""
    days = calendar.monthrange(year, month)[1]
    out = []
    for y, mp in sorted(month_row.items(), key=lambda kv: -int(kv[0])):
        y = int(y)
        if y == year:
            continue
        mp = float(mp)
        same_days = calendar.monthrange(y, month)[1] == days
        better = mp < target_miss
        tier = next((th for th in thresholds if mp < th), None)
        if not better:
            why = "Not more complete than the month being filled"
        elif tier is None:
            why = f"Too many gaps (≥{max(thresholds)}% missing)"
        elif not same_days:
            why = "Different number of days (leap year)"
        else:
            why = "Usable"
        out.append({
            "year": y, "missing_pct": round(mp, 1),
            "rmse": _match_rmse(df, year, y, month) if same_days and mp < 100 else None,
            "tier": tier if (better and same_days) else None,
            "selectable": bool(better and same_days and tier is not None),
            "verdict": "eligible" if why == "Usable" else "rejected",
            "why": why,
        })
    return out


def _auto_donor(candidates, thresholds, strategy):
    """Pick within the strictest tier that has any usable year: the most recent
    year ("recent") or the one that best matches the measured hours ("similar")."""
    for th in thresholds:
        pool = [c for c in candidates if c["verdict"] == "eligible" and c["tier"] is not None and c["tier"] <= th]
        if not pool:
            continue
        if strategy == "similar" and any(c["rmse"] is not None for c in pool):
            best = min(pool, key=lambda c: (c["rmse"] if c["rmse"] is not None else 1e9, -c["year"]))
            why = f"Closest match to the measured hours (<{th}% missing)"
        else:
            best = max(pool, key=lambda c: c["year"])
            why = f"Most recent year with <{th}% missing"
        for c in pool:
            if c is not best:
                c["why"] = ("Usable, but a closer match was preferred" if strategy == "similar"
                            else "Usable, but a more recent year was preferred")
        best["why"] = why
        # years in a looser tier than the chosen one
        for c in candidates:
            if c["verdict"] == "eligible" and c not in pool:
                c["why"] = f"Usable, but a year with <{th}% missing exists"
        return {"year": best["year"], "tier": th}
    return None


def _month_series(raw, repl, final, events, start, end, max_extra=3) -> list:
    """Hourly before/after values for months that were changed, for a visual check.
    Includes every donor-filled or no-donor month in the window, plus the months
    with the most interpolated hours."""
    picks = [(e["year"], e["month"]) for e in events
             if start.year <= e["year"] <= end.year and e["status"] in ("filled", "no_donor", "no_match", "user_skipped")]
    # months with the most interpolation
    interp = (final["TMP_F"].notna() & repl["TMP_F"].reindex(final.index).isna())
    by_month = interp.groupby([final.index.year, final.index.month]).sum()
    by_month = by_month[by_month >= 12].sort_values(ascending=False)
    extra = [(int(y), int(m)) for (y, m) in by_month.index if (int(y), int(m)) not in picks]
    picks += extra[:max_extra]

    return [_one_month(raw, repl, final, y, m, start, end) for y, m in sorted(set(picks))]


def _src_codes(r, d, f) -> str:
    """Per hour: m = measured, d = from donor year, i = interpolated, x = still missing."""
    return "".join(
        "m" if not np.isnan(a) else "d" if not np.isnan(b) else "i" if not np.isnan(c) else "x"
        for a, b, c in zip(r, d, f))


def _one_month(raw, repl, final, y, m, start, end) -> dict:
    lo = max(pd.Timestamp(y, m, 1), start)
    hi = min(pd.Timestamp(y, m, 1) + pd.offsets.MonthEnd(0) + pd.Timedelta(hours=23), end)
    idx = pd.date_range(lo, hi, freq="h")
    r = raw.reindex(idx); d = repl.reindex(idx); f = final.reindex(idx)
    rnd = lambda s_: [None if np.isnan(v) else round(float(v), 1) for v in s_.to_numpy()]
    return {
        "year": y, "month": m, "start": str(idx[0]),
        "src": _src_codes(r["TMP_F"].to_numpy(), d["TMP_F"].to_numpy(), f["TMP_F"].to_numpy()),
        "tmp_raw": rnd(r["TMP_F"]), "tmp_final": rnd(f["TMP_F"]),
        "dew_raw": rnd(r["DEW_F"]), "dew_final": rnd(f["DEW_F"]),
    }


_NA16 = np.int16(-32768)


def _pack_series(raw, repl, final, start, end) -> bytes:
    """Window's raw / after-donor / final TMP & DEW as int16 tenths of °F, compressed (~0.5 MB)."""
    import io
    idx = pd.date_range(start, end, freq="h")
    arrs = {}
    for name, df in (("raw", raw), ("repl", repl), ("final", final)):
        df = df.reindex(idx)
        for col in ("TMP_F", "DEW_F"):
            v = np.round(df[col].to_numpy(np.float64) * 10)
            arrs[f"{name}_{col}"] = np.where(np.isnan(v), _NA16, np.clip(v, -32767, 32767)).astype(np.int16)
    buf = io.BytesIO()
    np.savez_compressed(buf, start=np.array([str(idx[0])]), end=np.array([str(idx[-1])]), **arrs)
    return buf.getvalue()


def month_series_from_blob(blob: bytes, year: int, month: int) -> "dict | None":
    """Before/after chart data for one month, from _pack_series output."""
    import io
    z = np.load(io.BytesIO(blob))
    start, end = pd.Timestamp(str(z["start"][0])), pd.Timestamp(str(z["end"][0]))
    idx = pd.date_range(start, end, freq="h")
    lo = pd.Timestamp(year, month, 1)
    if lo + pd.offsets.MonthEnd(0) + pd.Timedelta(hours=23) < start or lo > end:
        return None
    def frame(name):
        cols = {}
        for col in ("TMP_F", "DEW_F"):
            a = z[f"{name}_{col}"].astype(np.float64)
            a[a == _NA16] = np.nan
            cols[col] = a / 10
        return pd.DataFrame(cols, index=idx)
    return _one_month(frame("raw"), frame("repl"), frame("final"), year, month, start, end)


def _build_data_story(count_res, count_repl, count_interp, max_interp, events,
                      start, end, *, clipped_tmp, clipped_dew, freeze_hrs) -> dict:
    """Per month (inside the design window): how many dry-bulb hours were measured,
    filled from a donor year, interpolated, or are still missing."""
    donor_by_cell = {(e["year"], e["month"]): e for e in events}

    def cnt(tbl, m, y):
        try:
            return int(tbl.at[m, y])
        except (KeyError, ValueError):
            return 0

    cells = []
    totals = {"hours": 0, "measured": 0, "donor": 0, "interpolated": 0, "missing": 0}
    for y in sorted(int(c) for c in max_interp.columns):
        for m in range(1, 13):
            total = cnt(max_interp, m, y)
            if total == 0:
                continue
            measured = min(cnt(count_res, m, y), total)
            after_donor = min(cnt(count_repl, m, y), total)
            final = min(cnt(count_interp, m, y), total)
            donor = max(after_donor - measured, 0)
            interp = max(final - after_donor, 0)
            missing = max(total - final, 0)
            ev = donor_by_cell.get((y, m))
            cells.append({
                "year": y, "month": m, "hours": total,
                "measured": measured, "donor": donor, "interpolated": interp, "missing": missing,
                "donor_year": ev.get("donor_year") if ev and donor else None,
                "no_donor": bool(ev and ev["status"] == "no_donor"),
                "user_skipped": bool(ev and ev["status"] == "user_skipped"),
                "user_choice": bool(ev and ev.get("source") == "user"),
            })
            for k, v in (("hours", total), ("measured", measured), ("donor", donor),
                         ("interpolated", interp), ("missing", missing)):
                totals[k] += v

    return {
        "window": [str(start.date()), str(end.date())],
        "totals": totals,
        "cells": cells,
        "removed": {"clipped_tmp": int(clipped_tmp), "clipped_dew": int(clipped_dew),
                    "sensor_freeze_hours": int(freeze_hrs)},
        "events": [e for e in events if start.year <= e["year"] <= end.year],
    }


# ─────────────────────────────────────────────────────────────
#  Shared helpers
# ─────────────────────────────────────────────────────────────

def _count_hrs(df: pd.DataFrame) -> pd.DataFrame:
    return df.pivot_table(
        values="TMP_F",
        index=df.index.month,
        columns=df.index.year,
        aggfunc="count",
        fill_value=0,
    )


def _max_hrs(df: pd.DataFrame) -> pd.DataFrame:
    years = df.index.year.unique()
    return pd.DataFrame(
        {y: [calendar.monthrange(y, m)[1] * 24 for m in range(1, 13)]
         for y in years},
        index=range(1, 13),
    )


def _missing_pct(
    count: pd.DataFrame,
    maxh:  pd.DataFrame,
) -> pd.DataFrame:
    """100 × (1 - count/max) — same formula as notebook Cell 30."""
    aligned_max = maxh.reindex(
        index=count.index, columns=count.columns, fill_value=0
    )
    pct = 100 * (1 - count / aligned_max.replace(0, np.nan))
    return pct.clip(0, 100).round(1)


def _make_anchor(end_year) -> pd.Timestamp:
    """Convert EndYear in any format to a Timestamp."""
    if isinstance(end_year, (int, np.integer)):
        return pd.Timestamp(int(end_year), 1, 1)
    s = str(end_year).strip()
    if len(s) == 4 and s.isdigit():
        return pd.Timestamp(int(s), 1, 1)
    return pd.Timestamp(pd.to_datetime(s).year, 1, 1)


# ─────────────────────────────────────────────────────────────
#  Self-test
# ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import pandas as pd
    import numpy as np

    print("=== processing.py self-test ===")

    # build synthetic df6
    np.random.seed(42)
    dates = pd.date_range("2014-01-01", "2024-12-31 23:00", freq="h")
    n = len(dates)

    df6 = pd.DataFrame({
        "DATE":  dates,
        "TMP_F": np.random.normal(75, 20, n).astype(str),
        "DEW_F": np.random.normal(45, 15, n).astype(str),
    })
    # inject some bad values
    df6.loc[100:105, "TMP_F"] = "2"    # below clip threshold
    df6.loc[200:210, "TMP_F"] = np.nan

    result = process(df6, end_year=2025)

    m = result.qa["metrics"]
    print(f"\nRows at each step:")
    print(f"  df_original:      {m['rows_original']:,}")
    print(f"  df_resample:      {m['rows_resample']:,}")
    print(f"  df_replacement:   {m['rows_replacement']:,}")
    print(f"  df_interpolated:  {m['rows_interpolated']:,}")
    print(f"  df_winterization: {m['rows_winterization']:,}")
    print(f"\nGap filling:")
    print(f"  TMP_F filled: {m['filled_TMP_F']}")
    print(f"  DEW_F filled: {m['filled_DEW_F']}")
    print(f"  Remaining NaN: {m['remaining_nan']}")
    print(f"\nWindows:")
    print(f"  10-year: {m['window_10y']}")
    print(f"  15-year: {m['window_15y']}")
    print(f"\nQA: {result.qa['status'].upper()}")
    for msg in result.qa["messages"]:
        print(f"  ⚠ {msg}")

    print(f"\nhourly_temperature_2m: {result.hourly_temperature_2m[:5]}")
    print(f"hourly_dew_point_2m:   {result.hourly_dew_point_2m[:5]}")
