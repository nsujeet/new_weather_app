"""
Psychrometric chart (ASHRAE style) with hourly weather data and the TIAC design points.
Draws IP (°F, lb/lb, BTU/lb) or SI (°C, kg/kg, kJ/kg) with the same layout, lines and legend.
"""

from io import BytesIO, StringIO

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import psychrolib as psy
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.patches import FancyArrowPatch

psy.SetUnitSystem(psy.IP)


def normalize_weather_columns(df):
    """Normalize column names to standard format"""
    column_map = {
        'Tdb': 'Tdb_F',
        'Tdp': 'Tdp_F',
        'Twb': 'Twb_F',
        'RH': 'RH_percent',
    }
    return df.rename(columns=column_map)


def load_weather_file(file_path: str) -> pd.DataFrame:
    """Load weather data from CSV file"""
    return normalize_weather_columns(pd.read_csv(file_path))


def calculate_point_data(tdb, twb, pressure_psia):
    """(tdb, twb, humidity ratio, dew point) for a design point."""
    w = psy.GetHumRatioFromTWetBulb(tdb, twb, pressure_psia)
    tdp = psy.GetTDewPointFromHumRatio(tdb, w, pressure_psia)
    return (tdb, twb, w, tdp)


def _safe(func, *args):
    """psychrolib raises on impossible inputs (bad weather rows); return NaN instead."""
    try:
        return func(*args)
    except Exception:
        return np.nan


def _read_weather(weather_data):
    """Weather as a DataFrame, from a file path, a Streamlit upload or a DataFrame."""
    if isinstance(weather_data, str):
        return load_weather_file(weather_data)
    if hasattr(weather_data, 'read'):  # Streamlit upload: rewind so a re-run can read it again
        weather_data.seek(0)
        return normalize_weather_columns(pd.read_csv(StringIO(weather_data.read().decode('utf-8'))))
    return normalize_weather_columns(weather_data)


def create_simple_psychrometric_chart(
    weather_data: str,
    elevation_ft: float = 0,
    location_name: str = "Location",
    output_file: str = None,  # ignored, kept so older calls still work
    unit_system: str = "IP",  # "IP" (°F) or "SI" (°C); temperatures below are in these units
    tdb_min: float = "standard",  # standard = 10 °F / -10 °C; None = automatic (lower if the data needs it)
    tdb_max: float = "standard",  # standard = 120 °F / 50 °C; None = automatic (higher if needed)
    w_min: float = 0.0,
    w_max: float = "standard",  # standard = 0.07 lb/lb / 0.03 kg/kg; None = automatic
    show_dew_point: bool = False,
    T1_SEA_Tdb: float = None,
    T1_SEA_Twb: float = None,
    T1_SEA_description: str = None,
    T1_Customer_Tdb: float = None,
    T1_Customer_Twb: float = None,
    T1_Customer_description: str = None,
    T2_SEA_Tdb: float = None,
    T2_Customer_Tdb: float = None,
    show_SEA_Cooling_path: bool = True,
    show_T1_SEA_only: bool = False,
    show_Customer_Cooling_path: bool = True,
    show_T1_Customer_only: bool = False,
    bin_size_db: float = 0.9,  # °F, bin size for the hours-per-bin colour
    bin_size_wb: float = 0.9,
    show_enthalpy_line: bool = False,  # constant-enthalpy line from each T1 to the saturation curve
    show_SEA_axis_lines: bool = False,  # vertical (const Tdb) + wet-bulb diagonal from SEA T1
    show_Customer_axis_lines: bool = False,  # same for Customer T1
    scatter_dot_size: float = 20.0,
) -> dict:
    """
    Psychrometric chart with hourly weather data and the TIAC design points, in IP or SI units.

    Chart range: defaults are 10-120 °F and 0-0.07 lb/lb (IP) or -10-50 °C and 0-0.03 kg/kg (SI);
    change them to zoom in or out. elevation_ft is always in feet.
    Weather hours left outside the chart are counted in a note under it. Pass None for an
    edge to widen it automatically so every weather hour and design point fits.

    weather_data: file path, Streamlit upload or DataFrame with Tdb plus Twb (or RH) columns,
    in °F (Tdb/Tdb_F) or, for SI, °C (Tdb_C/Twb_C); °F data is converted for an SI chart.
    Returns {"plot_bytes": PNG bytes}.
    """
    units = str(unit_system).upper()
    if units not in ("IP", "SI"):
        raise ValueError("unit_system must be 'IP' (°F) or 'SI' (°C).")
    si = units == "SI"
    psy.SetUnitSystem(psy.SI if si else psy.IP)  # psychrolib's unit setting is global; set it every call
    temp_unit = '°C' if si else '°F'
    ts = 2 if si else 5                    # spacing of dry bulb, wet bulb and dew point lines
    w_tick = 0.005 if si else 0.01         # humidity ratio grid spacing
    h_scale = 1000.0 if si else 1.0        # psychrolib enthalpy units per displayed unit (J -> kJ)
    h_step = 10 if si else 5               # enthalpy line spacing, displayed units
    std = dict(tdb_min=-10.0, tdb_max=50.0, w_max=0.03) if si else dict(tdb_min=10.0, tdb_max=120.0, w_max=0.07)
    if tdb_min == "standard":
        tdb_min = std["tdb_min"]
    if tdb_max == "standard":
        tdb_max = std["tdb_max"]
    if w_max == "standard":
        w_max = std["w_max"]

    pressure_inHg = 29.92 * (1 - 0.0000068753 * elevation_ft) ** 5.2559
    p = pressure_inHg * 3386.389 if si else pressure_inHg * 0.491154  # Pa (SI) or psia (IP)

    # ---- Weather: dry bulb, wet bulb (from RH if there is no wet bulb) and humidity ratio ----
    df = _read_weather(weather_data)
    if si:  # SI chart: use °C columns if given, otherwise convert the °F ones
        for c in ('Tdb', 'Twb'):
            if f'{c}_C' in df.columns:
                df[f'{c}_F'] = pd.to_numeric(df[f'{c}_C'], errors='coerce')
            elif f'{c}_F' in df.columns:
                df[f'{c}_F'] = (pd.to_numeric(df[f'{c}_F'], errors='coerce') - 32) * 5 / 9
    if 'Tdb_F' not in df.columns:
        raise ValueError("Weather data needs a dry bulb column (Tdb or Tdb_F).")
    tdb = pd.to_numeric(df['Tdb_F'], errors='coerce').to_numpy(float)
    if 'Twb_F' in df.columns:
        twb = np.minimum(pd.to_numeric(df['Twb_F'], errors='coerce').to_numpy(float), tdb)
        w = np.array([_safe(psy.GetHumRatioFromTWetBulb, a, b, p) for a, b in zip(tdb, twb)])
    elif 'RH_percent' in df.columns:
        rh = np.clip(pd.to_numeric(df['RH_percent'], errors='coerce').to_numpy(float) / 100, 0, 1)
        w = np.array([_safe(psy.GetHumRatioFromRelHum, a, b, p) for a, b in zip(tdb, rh)])
        twb = np.array([_safe(psy.GetTWetBulbFromHumRatio, a, b, p) for a, b in zip(tdb, w)])
    else:
        raise ValueError("Weather data needs a wet bulb (Twb) or relative humidity (RH) column.")
    ok = np.isfinite(tdb) & np.isfinite(twb) & np.isfinite(w)
    tdb, twb, w = tdb[ok], twb[ok], w[ok]

    # Design points: (T1 dry bulb, T1 wet bulb, T2) for SEGI (the T1_SEA_* arguments) and Customer
    designs = [(T1_SEA_Tdb, T1_SEA_Twb, T2_SEA_Tdb), (T1_Customer_Tdb, T1_Customer_Twb, T2_Customer_Tdb)]
    design_t = [v for d in designs for v in d if v is not None]
    design_w = [psy.GetHumRatioFromTWetBulb(a, b, p) for a, b, _ in designs if a is not None and b is not None]

    # ---- Chart range: standard range, widened to fit the data and design points ----
    all_t = np.concatenate([tdb, design_t])
    all_w = np.concatenate([w, design_w])
    pad = 1.0 if si else 2.0
    if tdb_min is None:
        tdb_min = min(std["tdb_min"], ts * np.floor((all_t.min() - pad) / ts)) if all_t.size else std["tdb_min"]
    if tdb_max is None:
        tdb_max = max(std["tdb_max"], ts * np.ceil((all_t.max() + pad) / ts)) if all_t.size else std["tdb_max"]
    if w_min is None:
        w_min = 0.0
    if w_max is None:
        w_max = (max(std["w_max"], w_tick / 2 * np.ceil((all_w.max() + w_tick / 5) / (w_tick / 2)))
                 if all_w.size else std["w_max"])
    if not (tdb_max > tdb_min and w_max > w_min):
        raise ValueError(f"Chart range is empty: tdb {tdb_min}-{tdb_max}, w {w_min}-{w_max}.")
    span = tdb_max - tdb_min
    hours_outside = int(np.sum((tdb < tdb_min) | (tdb > tdb_max) | (w < w_min) | (w > w_max)))

    fig, ax = plt.subplots(figsize=(21, 14))
    fig.patch.set_facecolor('white')
    ax.set_facecolor('white')

    # ---- Saturation curve (100% RH) ----
    tdb_sat = np.linspace(tdb_min, tdb_max, 400)
    w_sat = np.array([psy.GetHumRatioFromTWetBulb(t, t, p) for t in tdb_sat])
    ax.plot(tdb_sat, w_sat, 'k-', linewidth=3, label='Saturation Line (100% RH)')
    on_chart = w_sat <= w_max

    def t_on_curve(w_):
        """Dry bulb where the saturation curve has humidity ratio w_ (w rises with t)."""
        return float(np.interp(w_, w_sat, tdb_sat))

    t_sat_top = t_on_curve(w_max) if not on_chart.all() else tdb_max  # curve meets the top edge

    # Temperatures where a callout sits just outside the curve (T2s and dew points)
    busy = []
    for t1, wb1, t2 in designs:
        if t1 is not None and wb1 is not None:
            busy.append(calculate_point_data(t1, wb1, p)[3])
            if t2 is not None:
                busy.append(t2)

    # ---- Relative humidity lines, every 10 % ----
    t_grid = np.linspace(tdb_min, tdb_max, 300)
    for rh in range(10, 100, 10):
        w_grid = np.array([psy.GetHumRatioFromRelHum(t, rh / 100, p) for t in t_grid])
        inside = w_grid <= w_max
        tt, ww = list(t_grid[inside]), list(w_grid[inside])
        if inside.any() and not inside.all():  # end exactly on the top edge
            tt.append(float(np.interp(w_max, w_grid, t_grid)))
            ww.append(w_max)
        if len(tt) > 1:
            ax.plot(tt, ww, 'b-', alpha=0.7, linewidth=1.0,
                    label='Relative Humidity Lines (%)' if rh == 10 else None)
    t_rh_label = tdb_min + 0.86 * span  # RH numbers in a column near the right side
    for rh in (10, 20, 30, 40, 50, 60, 70):
        w_ = psy.GetHumRatioFromRelHum(t_rh_label, rh / 100, p)
        if w_min <= w_ <= w_max:
            ax.text(t_rh_label, w_, f'{rh}%', fontsize=12, fontweight='bold', rotation=45,
                    ha='center', va='center', color='blue')

    # ---- Wet bulb lines, numbered on the saturation curve (Tdb = Twb there) ----
    twb_top = t_on_curve(0.95 * w_max) if w_sat[-1] > 0.95 * w_max else tdb_max
    twb_range = list(range(int(ts * np.ceil(tdb_min / ts)), int(twb_top) + 1, ts))
    for i, twb_line in enumerate(twb_range):
        tt = np.linspace(twb_line, tdb_max, 100)
        ww = np.array([psy.GetHumRatioFromTWetBulb(t, twb_line, p) for t in tt])
        keep = (ww >= w_min) & (ww <= w_max)
        if keep.sum() < 2:
            continue
        ax.plot(tt[keep], ww[keep], 'g-', alpha=0.7, linewidth=1.0,
                label=f'Wet Bulb Temperature Lines ({temp_unit})' if i == 0 else None)
        if keep[0] and all(abs(twb_line - b) > 0.5 * ts for b in busy):  # skip where a callout sits
            ax.annotate(f'{twb_line}', xy=(tt[0], ww[0]), xytext=(-3, 3), textcoords='offset points',
                        fontsize=12, fontweight='bold', color='green', rotation=-45, ha='right', va='bottom')

    # ---- Enthalpy lines: each starts a fixed distance outside the saturation curve, so the
    # numbered ends form an enthalpy scale off the curve. Range follows the visible curve. ----
    h_unit = 'kJ/kg' if si else 'BTU/lb'
    h_title = f'ENTHALPY - {h_unit}'
    sat_t = tdb_sat[on_chart]
    sat_h = np.array([psy.GetSatAirEnthalpy(t, p) for t in sat_t]) / h_scale  # rises with t
    scale_gap = 0.10 * span  # room between curve and scale for the wet bulb title
    termination_points = []
    first = True
    if len(sat_h) > 1:
        for h in range(h_step * int(sat_h[0] // h_step + 1), int(sat_h[-1]) + 1, h_step):
            t_start = max(tdb_min, float(np.interp(h, sat_h, sat_t)) - scale_gap)
            tt = np.linspace(t_start, tdb_max, 100)
            ww = np.array([psy.GetHumRatioFromEnthalpyAndTDryBulb(h * h_scale, t) for t in tt])
            keep = (ww >= w_min) & (ww <= w_max)
            if keep.sum() < 2:
                continue
            ax.plot(tt[keep], ww[keep], 'r-', alpha=0.6, linewidth=0.8,
                    label=f'Enthalpy Lines ({h_unit})' if first else None)
            first = False
            # Numbered only if the line reaches the scale (not cut by the top or left edge)
            if keep[0] and t_start > tdb_min:
                termination_points.append((tt[0], ww[0]))
                ax.annotate(f'{h}', xy=(tt[0], ww[0]), xytext=(-4, 4), textcoords='offset points',
                            ha='right', va='bottom', fontsize=12, fontweight='bold', color='red')
    if len(termination_points) > 1:
        ax.plot(*zip(*termination_points), 'r-', linewidth=1.2, alpha=0.8)  # the scale line

    # ---- Dew point lines (horizontal, from the curve where Tdb = Tdp) + magenta axis ----
    if show_dew_point:
        ax2 = ax.twinx()
        ax2.set_ylim(w_min, w_max)
        for side in ('top', 'bottom', 'left'):
            ax2.spines[side].set_visible(False)
        ax2.spines['right'].set_color('magenta')
        ax2.spines['right'].set_linewidth(2)
        ax2.spines['right'].set_position(('outward', 100))  # outside the humidity ratio axis
        ax2.tick_params(axis='y', pad=10, colors='magenta', direction='out', length=4)
        tdp_top = t_on_curve(w_max) if w_sat[-1] > w_max else tdb_max
        tick_w, tick_lab = [], []
        dps = 4 if si else 5  # dew point line spacing (about the same in both units)
        for tdp in range(int(dps * np.ceil(tdb_min / dps)), int(tdp_top) + 1, dps):
            w_dp = psy.GetHumRatioFromTWetBulb(tdp, tdp, p)
            if not (w_min <= w_dp <= w_max):
                continue
            ax.plot([tdp, tdb_max], [w_dp, w_dp], 'm-', alpha=0.5, linewidth=0.8,
                    label=f'Dew Point Lines ({temp_unit})' if not tick_w else None)
            if not tick_w or w_dp - tick_w[-1] > 0.012 * (w_max - w_min):  # skip crowded ticks
                tick_w.append(w_dp)
                tick_lab.append(f'{tdp}')
        if tick_w:
            ax2.set_ylabel(f'DEW POINT TEMPERATURE - {temp_unit}', fontsize=12, fontweight='bold', color='magenta')
            ax2.set_yticks(tick_w)
            ax2.set_yticklabels(tick_lab, fontsize=9)

    # ---- Weather hours, coloured by hours in the same dry bulb x wet bulb bin ----
    if tdb.size:
        k = 5 / 9 if si else 1.0  # bin sizes are given in °F; same physical size in °C
        bins = pd.DataFrame({'db': np.floor(tdb / ((bin_size_db or 3.6) * k)),
                             'wb': np.floor(twb / ((bin_size_wb or 3.6) * k)), 'n': 1})
        hours = bins.groupby(['db', 'wb'])['n'].transform('size').to_numpy()
        cmap = LinearSegmentedColormap.from_list('traffic_light', ['green', 'yellow', 'red'], N=256)
        scatter = ax.scatter(tdb, w, c=hours, cmap=cmap, vmin=0, vmax=hours.max(),
                             s=scatter_dot_size, alpha=0.7, edgecolors='none', zorder=1)
        cax = ax.inset_axes([0.02, 0.955, 0.28, 0.018])  # colour bar in the empty top-left corner
        cbar = fig.colorbar(scatter, cax=cax, orientation='horizontal')
        cbar.set_label('Hours per bin', fontsize=12, fontweight='bold', labelpad=2)
        cbar.ax.xaxis.set_label_position('top')
        cbar.ax.tick_params(labelsize=10)

    # ---- Design points, cooling paths and callouts ----
    offset_x, offset_y = 0.05 * span, 0.05 * (w_max - w_min)

    def callout(text, xy, color, dx, dy, ha='left'):
        """Boxed label at (dx, dy) data units from the point, with an arrow to it."""
        ax.annotate(text, xy=xy, xytext=(xy[0] + dx, xy[1] + dy), ha=ha, fontsize=11,
                    fontweight='bold', color=color, zorder=20,
                    bbox=dict(boxstyle='round,pad=0.5', facecolor='white', edgecolor=color, linewidth=2),
                    arrowprops=dict(arrowstyle='->', color=color, lw=3))

    def t1_callout(t1, wb1, w1, desc, color):
        label = f'Tdb={t1:.1f}{temp_unit}\nTwb={wb1:.1f}{temp_unit}'
        label = f'{desc}\n{label}' if desc else label
        callout(label, (t1, w1), color, offset_x, offset_y)  # up-right at 45°

    def check_on_chart(t1, w1, name):
        if not (tdb_min <= t1 <= tdb_max and w_min <= w1 <= w_max):
            raise ValueError(f"{name} T1 ({t1:.1f}{temp_unit}, w={w1:.4f}) is outside the chart range "
                             f"(tdb {tdb_min}-{tdb_max}, w {w_min:.4f}-{w_max:.4f}); widen the range.")

    def arrow(x1, y1, x2, y2, color):
        """Dashed line with an arrowhead at the end."""
        ax.plot([x1, x2], [y1, y2], color=color, linewidth=4, linestyle='--', zorder=14)
        ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle='->', color=color, linewidth=0, zorder=15))

    def plot_cooling_path(t1, wb1, t2, color, name, desc):
        """T1 -> dew point -> T2 along the saturation curve (or T1 -> T2 if T2 stays above the dew point)."""
        _, _, w1, dp = calculate_point_data(t1, wb1, p)
        check_on_chart(t1, w1, name)
        w_dp = psy.GetHumRatioFromTWetBulb(dp, dp, p)
        below_dp = t2 < dp
        w2 = psy.GetHumRatioFromTWetBulb(t2, t2, p) if below_dp else w1

        ax.scatter(t1, w1, s=150, color=color, edgecolors='black', linewidth=2.5, zorder=10)
        if dp >= tdb_min:
            ax.scatter(dp, w_dp, s=150, color=color, edgecolors='black', linewidth=2.5, zorder=10, marker='s')
        ax.scatter(t2, w2, s=150, color=color, edgecolors='black', linewidth=2.5, zorder=10, marker='^')

        if below_dp:
            arrow(t1, w1, dp, w_dp, color)  # constant humidity ratio down to the dew point
            seg = (tdb_sat > t2) & (tdb_sat < dp)
            st, sw = np.r_[t2, tdb_sat[seg], dp], np.r_[w2, w_sat[seg], w_dp]
            # White underlay hides the black curve here so the path still reads as dashed
            ax.plot(st, sw, color='white', linewidth=6, solid_capstyle='butt', zorder=13)
            ax.plot(st, sw, color=color, linewidth=4, linestyle='--', zorder=14)
            ax.add_patch(FancyArrowPatch((st[1], sw[1]), (st[0], sw[0]), arrowstyle='->',
                                         color=color, linewidth=0, zorder=15))
        else:
            arrow(t1, w1, t2, w2, color)

        t1_callout(t1, wb1, w1, desc, color)
        if dp >= tdb_min:
            callout(f'{dp:.1f}{temp_unit}', (dp, w_dp), color, -offset_x, offset_y)
        if abs(t2 - dp) < 0.1 * span:  # close to the dew point callout: put T2's below-right
            callout(f'{t2:.1f}{temp_unit}', (t2, w2), color, offset_x, -offset_y)
        else:
            callout(f'{t2:.1f}{temp_unit}', (t2, w2), color, -offset_x, offset_y)

    def plot_t1_only(t1, wb1, desc, color, name):
        w1 = psy.GetHumRatioFromTWetBulb(t1, wb1, p)
        check_on_chart(t1, w1, name)
        ax.scatter(t1, w1, s=200, color=color, edgecolors='black', linewidth=2.5, zorder=10)
        t1_callout(t1, wb1, w1, desc, color)

    def plot_axis_lines(t1, wb1, color):
        """Vertical drop to the x axis (const Tdb) + wet-bulb diagonal up to the curve."""
        w1 = psy.GetHumRatioFromTWetBulb(t1, wb1, p)
        ax.plot([t1, t1], [w_min, w1], color=color, linewidth=2.5, linestyle='-.', alpha=0.65, zorder=3)
        ax.plot([wb1, t1], [psy.GetHumRatioFromRelHum(wb1, 1.0, p), w1], color=color,
                linewidth=2.5, linestyle='-.', alpha=0.65, zorder=3)

    def plot_enthalpy_line(t1, wb1, color):
        """Constant-enthalpy line from T1 to the saturation curve (reached at T = T1 wet bulb)."""
        h1 = psy.GetMoistAirEnthalpy(t1, psy.GetHumRatioFromTWetBulb(t1, wb1, p))
        tt = np.linspace(t1, wb1, 30)
        ww = [max(psy.GetHumRatioFromEnthalpyAndTDryBulb(h1, t), 0) for t in tt]
        ax.plot(tt, ww, color=color, linewidth=3, alpha=0.9, zorder=4,
                label=f'Constant enthalpy through T1 ({h1 / h_scale:.1f} {h_unit})')
        ax.scatter([wb1], [psy.GetHumRatioFromRelHum(wb1, 1.0, p)], color=color, s=40, zorder=5, marker='D')

    def has_t2(t2, t1):
        """T2 is drawn when set, on the chart, and at least 0.5° cooler than T1."""
        return t2 is not None and t2 >= tdb_min and (t1 - t2) > 0.5

    paths = [
        ('SEGI', T1_SEA_Tdb, T1_SEA_Twb, T2_SEA_Tdb, T1_SEA_description, 'blue',
         show_T1_SEA_only, show_SEA_Cooling_path, show_SEA_axis_lines),
        ('Customer', T1_Customer_Tdb, T1_Customer_Twb, T2_Customer_Tdb, T1_Customer_description, 'orange',
         show_T1_Customer_only, show_Customer_Cooling_path, show_Customer_axis_lines),
    ]
    for name, t1, wb1, t2, desc, color, t1_only, show_path, axis_lines in paths:
        if t1 is None or wb1 is None:
            continue
        if t1_only or not show_path or not has_t2(t2, t1):
            plot_t1_only(t1, wb1, desc, color, name)
        else:
            plot_cooling_path(t1, wb1, t2, color, name, desc)
        if show_enthalpy_line:
            plot_enthalpy_line(t1, wb1, color)
        if axis_lines:
            plot_axis_lines(t1, wb1, color)

    ax.set_xlim(tdb_min, tdb_max)
    ax.set_ylim(w_min, w_max)

    # ---- Scale titles (angles need the final axis limits) ----
    if len(termination_points) > 2:
        i = len(termination_points) // 2
        (x0, y0), (x1, y1) = ax.transData.transform([termination_points[i - 1], termination_points[i]])
        ax.annotate(h_title, xy=termination_points[i], xytext=(-30, 30), textcoords='offset points',
                    rotation=np.degrees(np.arctan2(y1 - y0, x1 - x0)), rotation_mode='anchor',
                    ha='center', va='center', fontsize=12, fontweight='bold', color='red')

    # Wet bulb title along the saturation curve, centred in the band between the curve and the
    # enthalpy scale, at the widest spot that is clear of callouts.
    def band_ends(t):
        """Curve point at t and the scale point on the same enthalpy line, in pixels."""
        w_c = psy.GetHumRatioFromTWetBulb(t, t, p)
        w_s = psy.GetHumRatioFromEnthalpyAndTDryBulb(psy.GetSatAirEnthalpy(t, p), t - scale_gap)
        return ax.transData.transform([(t, w_c), (t - scale_gap, w_s)])

    def curve_dir(t):
        """Direction of the saturation curve at t, in pixels."""
        (x0, y0), (x1, y1) = ax.transData.transform(
            [(u, psy.GetHumRatioFromTWetBulb(u, u, p)) for u in (t - 0.5, t + 0.5)])
        return x1 - x0, y1 - y0

    def band_width(t):
        """Band width in pixels, measured at right angles to the curve."""
        (cx, cy), (sx, sy) = band_ends(t)
        tx, ty = curve_dir(t)
        return abs(tx * (sy - cy) - ty * (sx - cx)) / np.hypot(tx, ty)

    spots = [ts * k + ts / 2 for k in range(int((tdb_min + scale_gap) // ts), int(twb_top // ts))
             if tdb_min + scale_gap < ts * k + ts / 2 < twb_top - ts
             and all(abs(ts * k + ts / 2 - b) > 0.11 * span for b in busy)]
    if spots:
        t_lab = max(spots, key=band_width)
        tx, ty = curve_dir(t_lab)
        ax.annotate(f'WET BULB TEMPERATURE - {temp_unit}',
                    xy=tuple(ax.transData.inverted().transform(band_ends(t_lab).mean(axis=0))),
                    rotation=np.degrees(np.arctan2(ty, tx)), rotation_mode='anchor',
                    ha='center', va='center', fontsize=12, fontweight='bold', color='green')

    # ---- Axes, title, legend ----
    ax.set_xlabel(f'DRY BULB TEMPERATURE - {temp_unit}', fontsize=14, fontweight='bold')
    ax.set_ylabel('HUMIDITY RATIO - ' + ('kg water/kg dry air' if si else 'lb water/lb dry air'),
                  fontsize=14, fontweight='bold')
    ax.yaxis.tick_right()
    ax.yaxis.set_label_position('right')
    if si:
        site = f'Elevation: {elevation_ft * 0.3048:.0f} m  Barometric Pressure: {p / 1000:.1f} kPa'
    else:
        site = f'Elevation: {elevation_ft:.0f} ft  Barometric Pressure: {pressure_inHg:.3f} inHg'
    ax.set_title(f'PSYCHROMETRIC CHART - NORMAL TEMPERATURE {"SI" if si else "I-P"} UNITS\n'
                 f'{site}\n{location_name}', fontsize=16, fontweight='bold', pad=20)
    if hours_outside:
        ax.annotate(f'{hours_outside:,} of {tdb.size:,} weather hours fall outside the chart range and are not shown.',
                    xy=(0, 0), xycoords='axes fraction', xytext=(0, -45), textcoords='offset points',
                    fontsize=11, color='dimgray')

    # ---- Grid, cut at the saturation curve ----
    x_ticks = np.arange(ts * np.ceil(tdb_min / ts), tdb_max + 1e-9, ts)
    w_ticks = np.arange(w_min, w_max + 1e-9, w_tick)
    ax.set_xticks(x_ticks)
    ax.set_yticks(w_ticks)
    ax.grid(False)
    first = True
    for t_g in x_ticks:  # dry bulb lines: bottom edge up to the curve (or the top edge)
        w_top = psy.GetHumRatioFromTWetBulb(t_g, t_g, p)
        if w_top >= w_min:
            ax.plot([t_g, t_g], [w_min, min(w_top, w_max)], 'gray', alpha=0.6, linewidth=0.8,
                    label=f'Dry Bulb Temperature Lines ({temp_unit})' if first else None)
            first = False
    for w_g in w_ticks:  # humidity ratio lines: from the curve to the right edge
        if w_g >= w_sat[-1]:
            continue  # line would be entirely left of the curve
        t_start = tdb_min if w_g <= w_sat[0] else t_on_curve(w_g)
        ax.plot([t_start, tdb_max], [w_g, w_g], 'gray', alpha=0.6, linewidth=0.8)

    # Border: the saturation curve is the left boundary; top edge only right of the curve
    ax.spines['left'].set_visible(False)
    ax.spines['top'].set_visible(False)
    ax.plot([t_sat_top, tdb_max], [w_max, w_max], 'k-', linewidth=2, clip_on=False)
    for side in ('right', 'bottom'):
        ax.spines[side].set_linewidth(2)
        ax.spines[side].set_color('black')

    # Legend last, so it includes the grid lines; top-left corner under the colour bar
    ax.legend(loc='upper left', bbox_to_anchor=(0.005, 0.90), frameon=True, fancybox=True,
              framealpha=0.95, fontsize=12)

    plt.tight_layout()
    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=200, bbox_inches="tight")
    plt.close(fig)
    return {"plot_bytes": buf.getvalue()}
