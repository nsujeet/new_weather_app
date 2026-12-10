/**
 * PsychroControls — design points (T1 / T2) and extra lines for the
 * psychrometric chart. Values are in the units the app is showing.
 */
import { useState } from "react";
import type { PsychroOptions, PsychroPoint } from "../api";

type PointForm = { desc: string; t1: string; wb: string; t2: string; path: boolean; axis: boolean };

const num = (v: string) => (v.trim() === "" || isNaN(Number(v)) ? null : Number(v));
const fmt = (v: number | null | undefined) => (v == null ? "" : String(Math.round(v * 10) / 10));

function toPoint(f: PointForm): PsychroPoint | undefined {
  const t1 = num(f.t1), wb = num(f.wb);
  if (t1 == null || wb == null) return undefined;
  return { t1_tdb: t1, t1_twb: wb, t2_tdb: num(f.t2), description: f.desc.trim() || undefined,
           show_cooling_path: f.path, show_axis_lines: f.axis };
}

function PointFields({ title, color, f, set, isF, sfx }: {
  title: string; color: string; f: PointForm; set: (f: PointForm) => void; isF: boolean; sfx: string;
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
        {isF && <label><input type="checkbox" checked={f.axis} onChange={(e) => set({ ...f, axis: e.target.checked })} />
          Dry bulb / wet bulb lines through T1</label>}
      </div>
    </fieldset>
  );
}

export default function PsychroControls({ units, designDb, designMcwb, pctLabel, loading, onDraw }: {
  units: "F" | "C"; designDb: number | null; designMcwb: number | null; pctLabel: string;
  loading: boolean; onDraw: (opts: PsychroOptions | undefined) => void;
}) {
  const isF = units === "F";
  const sfx = isF ? "°F" : "°C";
  const empty: PointForm = { desc: "", t1: "", wb: "", t2: "", path: true, axis: false };
  const [sea, setSea] = useState<PointForm>({ ...empty, desc: `SEA design (${pctLabel})`, t1: fmt(designDb), wb: fmt(designMcwb) });
  const [cust, setCust] = useState<PointForm>({ ...empty, desc: "Customer" });
  const [dew, setDew] = useState(false);
  const [enthalpy, setEnthalpy] = useState(false);
  const [fit, setFit] = useState(false);

  const useDesign = () => setSea({ ...sea, desc: `SEA design (${pctLabel})`, t1: fmt(designDb), wb: fmt(designMcwb) });

  const draw = () => {
    const opts: PsychroOptions = {
      sea: toPoint(sea), customer: toPoint(cust),
      show_dew_point: dew, show_enthalpy_line: isF && enthalpy, fit_all: isF && fit,
    };
    const anything = opts.sea || opts.customer || dew || opts.show_enthalpy_line || opts.fit_all;
    onDraw(anything ? opts : undefined);
  };

  return (
    <details className="wa-pcontrols" open>
      <summary>Design points and chart options</summary>
      <div className="wa-pgrid">
        <PointFields title="SEA" color="#2563eb" f={sea} set={setSea} isF={isF} sfx={sfx} />
        <PointFields title="Customer" color="#f59e0b" f={cust} set={setCust} isF={isF} sfx={sfx} />
      </div>
      <div className="wa-pchecks wa-pglobal">
        <label><input type="checkbox" checked={dew} onChange={(e) => setDew(e.target.checked)} />Dew point lines</label>
        {isF && <label><input type="checkbox" checked={enthalpy} onChange={(e) => setEnthalpy(e.target.checked)} />
          Constant-enthalpy line through each T1</label>}
        {isF && <label><input type="checkbox" checked={fit} onChange={(e) => setFit(e.target.checked)} />
          Widen the chart to fit all hours and points</label>}
      </div>
      <p className="wa-pnote">
        T1 is the entering air (dry bulb + coincident wet bulb). T2 is the leaving dry bulb: if it is below
        T1's dew point the path follows the saturation curve, otherwise it is sensible cooling only.
        {designDb != null && <> <button type="button" className="wa-linkbtn" onClick={useDesign}>
          Fill SEA with the {pctLabel} design values ({fmt(designDb)} / {fmt(designMcwb)} {sfx})</button></>}
        {!isF && <> Enthalpy and axis lines are only on the °F chart.</>}
      </p>
      <button type="button" className="wa-btn-primary wa-pdraw" disabled={loading} onClick={draw}>
        {loading ? "Rendering…" : "Draw chart"}
      </button>
    </details>
  );
}
