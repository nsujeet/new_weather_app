/**
 * PsychroControls — design points (T1 / T2), extra lines and chart settings
 * (data source, units, elevation, range, bin sizes, bubble size) for the
 * psychrometric chart. Every value is in the chart's own units.
 */
import { useState } from "react";
import type { PsychroOptions, PsychroPoint } from "../api";

type Units = "F" | "C";
export type ChartSource = "noaa" | "era5";
type PointForm = { desc: string; t1: string; wb: string; t2: string; path: boolean; axis: boolean };
type Settings = {
  elev: string; tdbMin: string; tdbMax: string; wMin: string; wMax: string;
  binDb: string; binWb: string; dot: string;
};
const NO_SETTINGS: Settings = { elev: "", tdbMin: "", tdbMax: "", wMin: "", wMax: "", binDb: "", binWb: "", dot: "" };

const num = (v: string) => (v.trim() === "" || isNaN(Number(v)) ? null : Number(v));
const fmt = (v: number | null | undefined, dp = 1) =>
  v == null ? "" : String(Math.round(v * 10 ** dp) / 10 ** dp);

const FT_PER_M = 3.28084;
/** Convert a temperature (abs) or a temperature difference (diff) between °F and °C. */
const conv = (v: string, to: Units, kind: "abs" | "diff" = "abs") => {
  const n = num(v);
  if (n == null) return v;
  if (kind === "diff") return fmt(to === "C" ? n * 5 / 9 : n * 9 / 5, 2);
  return fmt(to === "C" ? (n - 32) * 5 / 9 : n * 9 / 5 + 32);
};

/** Chart defaults, shown as placeholders (same as simple_psychrometric_chart.py). */
const DEFAULTS = {
  F: { tdbMin: "10", tdbMax: "120", wMin: "0", wMax: "0.07", bin: "0.9" },
  C: { tdbMin: "-10", tdbMax: "50", wMin: "0", wMax: "0.03", bin: "0.5" },
};

function toPoint(f: PointForm): PsychroPoint | undefined {
  const t1 = num(f.t1), wb = num(f.wb);
  if (t1 == null || wb == null) return undefined;
  return { t1_tdb: t1, t1_twb: wb, t2_tdb: num(f.t2), description: f.desc.trim() || undefined,
           show_cooling_path: f.path, show_axis_lines: f.axis };
}

function PointFields({ title, color, f, set, sfx }: {
  title: string; color: string; f: PointForm; set: (f: PointForm) => void; sfx: string;
}) {
  const field = (k: "t1" | "wb" | "t2", label: string, hint: string) => (
    <label className="wa-pfield">
      <span>{label} <em>{sfx}</em></span>
      <input inputMode="decimal" value={f[k]} placeholder={hint}
             onChange={(e) => set({ ...f, [k]: e.target.value })} />
    </label>
  );
  const bad = num(f.t1) != null && num(f.wb) != null && (num(f.wb) as number) > (num(f.t1) as number);
  return (
    <fieldset className="wa-pgroup" style={{ borderTopColor: color }}>
      <legend><i className="wa-pdot" style={{ background: color }} />{title}</legend>
      <label className="wa-pfield wa-pfield-wide">
        <span>Label on chart</span>
        <input value={f.desc} maxLength={60} onChange={(e) => set({ ...f, desc: e.target.value })} />
      </label>
      <div className="wa-prow">
        {field("t1", "T1 dry bulb", "e.g. 95")}
        {field("wb", "T1 wet bulb", "e.g. 74")}
        {field("t2", "T2 leaving", "optional")}
      </div>
      {bad && <p className="wa-perr">Wet bulb can't be higher than dry bulb.</p>}
      <div className="wa-pchecks">
        <label><input type="checkbox" checked={f.path} onChange={(e) => set({ ...f, path: e.target.checked })} />
          Cooling path T1 → T2</label>
        <label><input type="checkbox" checked={f.axis} onChange={(e) => set({ ...f, axis: e.target.checked })} />
          Dry bulb / wet bulb lines through T1</label>
      </div>
    </fieldset>
  );
}

export default function PsychroControls({
  appUnits, designDb, designMcwb, pctLabel, loading, onDraw, siteElevFt, era5ElevFt, era5Available,
}: {
  appUnits: Units; designDb: number | null; designMcwb: number | null; pctLabel: string;
  loading: boolean; siteElevFt: number | null; era5ElevFt: number | null; era5Available: boolean;
  onDraw: (opts: PsychroOptions | undefined, units: Units, source: ChartSource) => void;
}) {
  const [units, setUnits] = useState<Units>(appUnits);
  const [source, setSource] = useState<ChartSource>("noaa");
  const sfx = units === "F" ? "°F" : "°C";
  /** Design values arrive in the app's units; show them in the chart's. */
  const inUnits = (v: number | null) => (v == null ? "" : units === appUnits ? fmt(v) : conv(String(v), units));

  const empty: PointForm = { desc: "", t1: "", wb: "", t2: "", path: true, axis: false };
  const [sea, setSea] = useState<PointForm>({ ...empty, desc: `SEGI design (${pctLabel})`,
                                              t1: inUnits(designDb), wb: inUnits(designMcwb) });
  const [cust, setCust] = useState<PointForm>({ ...empty, desc: "Customer" });
  const [dew, setDew] = useState(false);
  const [enthalpy, setEnthalpy] = useState(false);
  const [fit, setFit] = useState(false);
  const [st, setSt] = useState<Settings>(NO_SETTINGS);

  const useDesign = () => setSea({ ...sea, desc: `SEGI design (${pctLabel})`, t1: inUnits(designDb), wb: inUnits(designMcwb) });

  /** Switch chart units and convert everything already typed in. */
  const switchUnits = (to: Units) => {
    if (to === units) return;
    const pt = (f: PointForm) => ({ ...f, t1: conv(f.t1, to), wb: conv(f.wb, to), t2: conv(f.t2, to) });
    setSea(pt(sea)); setCust(pt(cust));
    const e = num(st.elev);
    setSt({ ...st,
      elev: e == null ? st.elev : fmt(to === "C" ? e / FT_PER_M : e * FT_PER_M, 0),
      tdbMin: conv(st.tdbMin, to), tdbMax: conv(st.tdbMax, to),
      binDb: conv(st.binDb, to, "diff"), binWb: conv(st.binWb, to, "diff") });
    setUnits(to);
  };

  const elevUnit = units === "F" ? "ft" : "m";
  const defElevFt = source === "era5" ? era5ElevFt : siteElevFt;
  const defElev = defElevFt == null ? "" : fmt(units === "F" ? defElevFt : defElevFt / FT_PER_M, 0);
  const d = DEFAULTS[units];

  const e = num(st.elev);
  const settings = {
    elevation_ft: e == null ? null : units === "F" ? e : e * FT_PER_M,
    tdb_min: num(st.tdbMin), tdb_max: num(st.tdbMax),
    w_min: num(st.wMin), w_max: num(st.wMax),
    bin_size_db: num(st.binDb), bin_size_wb: num(st.binWb),
    dot_size: num(st.dot),
  };
  const custom = Object.values(settings).some((v) => v != null);

  const draw = () => {
    const opts: PsychroOptions = {
      sea: toPoint(sea), customer: toPoint(cust),
      show_dew_point: dew, show_enthalpy_line: enthalpy, fit_all: fit, ...settings,
    };
    const anything = opts.sea || opts.customer || dew || enthalpy || fit || custom;
    onDraw(anything ? opts : undefined, units, source);
  };

  const sField = (k: keyof Settings, label: string, unit: string, hint: string) => (
    <label className="wa-pfield">
      <span>{label} {unit && <em>{unit}</em>}</span>
      <input inputMode="decimal" value={st[k]} placeholder={hint}
             onChange={(ev) => setSt({ ...st, [k]: ev.target.value })} />
    </label>
  );

  return (
    <details className="wa-pcontrols" open>
      <summary>Design points and chart options</summary>

      <div className="wa-pbar">
        {era5Available && (
          <div className="wa-seg" role="group" aria-label="Weather data">
            <span className="wa-pbar-lbl">Weather data</span>
            <button type="button" aria-pressed={source === "noaa"} onClick={() => setSource("noaa")}>NOAA station</button>
            <button type="button" aria-pressed={source === "era5"} onClick={() => setSource("era5")}>ERA5</button>
          </div>
        )}
        <div className="wa-seg" role="group" aria-label="Chart units">
          <span className="wa-pbar-lbl">Units</span>
          <button type="button" aria-pressed={units === "F"} onClick={() => switchUnits("F")}>I-P (°F)</button>
          <button type="button" aria-pressed={units === "C"} onClick={() => switchUnits("C")}>SI (°C)</button>
        </div>
      </div>

      <div className="wa-pgrid">
        <PointFields title="SEGI" color="#2563eb" f={sea} set={setSea} sfx={sfx} />
        <PointFields title="Customer" color="#f59e0b" f={cust} set={setCust} sfx={sfx} />
      </div>
      <div className="wa-pchecks wa-pglobal">
        <label><input type="checkbox" checked={dew} onChange={(ev) => setDew(ev.target.checked)} />Dew point lines</label>
        <label><input type="checkbox" checked={enthalpy} onChange={(ev) => setEnthalpy(ev.target.checked)} />
          Constant-enthalpy line through each T1</label>
        <label><input type="checkbox" checked={fit} onChange={(ev) => setFit(ev.target.checked)} />
          Widen the chart to fit all hours and points</label>
      </div>

      <details className="wa-psettings">
        <summary>Chart settings{custom ? " · changed" : ""}</summary>
        <div className="wa-prow wa-prow-4">
          {sField("elev", "Elevation", elevUnit, defElev ? `${defElev} (site)` : "site")}
          {sField("dot", "Bubble size", "", "20")}
          {sField("binDb", "Bin size dry bulb", sfx, d.bin)}
          {sField("binWb", "Bin size wet bulb", sfx, d.bin)}
        </div>
        <div className="wa-prow wa-prow-4">
          {sField("tdbMin", "Dry bulb min", sfx, d.tdbMin)}
          {sField("tdbMax", "Dry bulb max", sfx, d.tdbMax)}
          {sField("wMin", "Humidity ratio min", units === "F" ? "lb/lb" : "kg/kg", d.wMin)}
          {sField("wMax", "Humidity ratio max", units === "F" ? "lb/lb" : "kg/kg", d.wMax)}
        </div>
        <p className="wa-pnote">
          Leave a box empty to use the default shown. Elevation sets the air pressure, which moves every
          humidity line. Bin sizes set how hours are grouped for the colour scale; bubble size is the dot
          size for each hour. A range you type here overrides "widen to fit" for that edge.
          {custom && <> <button type="button" className="wa-linkbtn" onClick={() => setSt(NO_SETTINGS)}>
            Reset to defaults</button></>}
        </p>
      </details>

      <p className="wa-pnote">
        T1 is the entering air (dry bulb + coincident wet bulb). T2 is the leaving dry bulb: if it is below
        T1's dew point the path follows the saturation curve, otherwise it is sensible cooling only.
        {designDb != null && <> <button type="button" className="wa-linkbtn" onClick={useDesign}>
          Fill SEGI with the {pctLabel} design values ({inUnits(designDb)} / {inUnits(designMcwb)} {sfx})</button></>}
      </p>
      <button type="button" className="wa-btn-primary wa-pdraw" disabled={loading} onClick={draw}>
        {loading ? "Rendering…" : `Draw ${source === "era5" ? "ERA5" : "NOAA"} chart`}
      </button>
    </details>
  );
}
