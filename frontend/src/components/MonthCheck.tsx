/**
 * MonthCheck — for one month: why a donor year was (or wasn't) picked, and a
 * chart of the raw readings against the final filled series.
 */
import { useEffect, useMemo, useState } from "react";
import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from "recharts";
import type { DataStoryEvent, DataStorySeries } from "../api";
import { getMonthSeries } from "../api";
import { useStore, useResultsStale } from "../store";
import { useRunProcess } from "../hooks/useRunProcess";

const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const toUnit = (v: number | null, c: boolean) =>
  v == null ? null : c ? Math.round(((v - 32) * 5) / 9 * 10) / 10 : v;

export default function MonthCheck({
  year, month, event, series: given, units, token,
}: {
  year: number; month: number;
  event?: DataStoryEvent; series?: DataStorySeries; units: "F" | "C"; token: string;
}) {
  // Months not sent with the result (e.g. a few interpolated hours) are loaded on click
  const [loaded, setLoaded] = useState<DataStorySeries | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  useEffect(() => {
    if (given) return;
    let live = true;
    getMonthSeries(token, year, month)
      .then((s) => { if (live) setLoaded(s); })
      .catch((e: Error) => { if (live) setLoadErr(e.message); });
    return () => { live = false; };
  }, [given, token, year, month]);
  const series = given ?? loaded ?? undefined;
  const stale = useResultsStale();
  const { run, running, error: runError } = useRunProcess();
  const [field, setField] = useState<"tmp" | "dew">("tmp");
  const isC = units === "C";
  const name = `${MONTH_NAMES[month - 1]} ${year}`;
  const key = `${year}-${String(month).padStart(2, "0")}`;
  const overrides = useStore((s) => s.donorOverrides);
  const setDonorOverride = useStore((s) => s.setDonorOverride);
  const applied = event?.donor_year ?? 0;              // what the current result used
  const auto = event?.auto_donor ?? 0;
  // What the radios show: your pending choice, else automatic if you just
  // cleared a choice the result still has, else what the result used.
  const picked = key in overrides ? overrides[key] : event?.source === "user" ? auto : applied;
  const choose = (y: number) => setDonorOverride(key, y === auto ? null : y);
  const cands = event?.candidates ?? [];
  const best = Math.min(...cands.filter((c) => c.selectable && c.rmse != null).map((c) => c.rmse as number));
  const fmtRmse = (r: number | null) => r == null ? "—" : `±${(isC ? (r * 5) / 9 : r).toFixed(1)}°`;

  const rows = useMemo(() => {
    if (!series) return [];
    const raw = field === "tmp" ? series.tmp_raw : series.dew_raw;
    const fin = field === "tmp" ? series.tmp_final : series.dew_final;
    const t0 = new Date(series.start.replace(" ", "T")).getTime();
    return fin.map((f, i) => {
      const s = series.src[i];
      // Each filled run also gets its neighbouring measured hour, so the
      // coloured segment joins the grey line instead of floating.
      const near = (k: string) => s === k || series.src[i - 1] === k || series.src[i + 1] === k;
      const v = toUnit(f, isC);
      return {
        t: t0 + i * 3600_000,
        raw: toUnit(raw[i], isC),
        donor: near("d") && s !== "i" ? v : null,
        interp: near("i") && s !== "d" ? v : null,
        src: s,
      };
    });
  }, [series, field, isC]);

  // One tick every few days, at midnight
  const ticks = useMemo(() => {
    const out: number[] = [];
    for (const r of rows) {
      const d = new Date(r.t);
      if (d.getHours() === 0 && (d.getDate() - 1) % 3 === 0) out.push(r.t);
    }
    return out;
  }, [rows]);

  const counts = useMemo(() => {
    const c = { m: 0, d: 0, i: 0, x: 0 } as Record<string, number>;
    for (const ch of series?.src ?? "") c[ch] = (c[ch] ?? 0) + 1;
    return c;
  }, [series]);

  return (
    <div className="wa-monthcheck">
      <header className="flex items-baseline justify-between gap-3 flex-wrap">
        <h3>{name}</h3>
        {event?.status === "filled" && (
          <span className="wa-muted text-xs">
            {event.missing_pct}% missing → gaps filled from <strong>{event.donor_year}</strong>
            {" "}({event.donor_missing_pct}% missing in that year)
          </span>
        )}
        {event?.status === "user_skipped" && (
          <span className="wa-muted text-xs">{event.missing_pct}% missing · you turned the donor off, so gaps were interpolated</span>
        )}
        {event?.status === "no_donor" && (
          <span className="wa-muted text-xs">{event.missing_pct}% missing · no usable donor year, so gaps were interpolated</span>
        )}
        {!event && <span className="wa-muted text-xs">Under 10% missing · gaps interpolated only</span>}
      </header>

      {/* Which year fills the gaps — pick one */}
      {cands.length > 0 && (
        <fieldset className="wa-cands-wrap">
          <legend className="sr-only">Donor year for {name}</legend>
          <table className="wa-table wa-table-sm wa-cands">
            <thead>
              <tr>
                <th>Use</th><th>Year</th><th>Missing</th>
                <th title="Root-mean-square difference from this month over the hours both years measured. Lower = closer match.">Match</th>
                <th>Why</th>
              </tr>
            </thead>
            <tbody>
              {cands.map((c) => (
                <tr key={c.year} className={`wa-cand-${c.verdict}${picked === c.year ? " is-picked" : ""}`}
                    onClick={() => c.selectable && choose(c.year)}>
                  <td>
                    <input type="radio" name={`donor-${key}`} checked={picked === c.year}
                           disabled={!c.selectable} onChange={() => choose(c.year)}
                           aria-label={`Use ${c.year}`} />
                  </td>
                  <td>
                    {c.year}
                    {c.auto && <span className="wa-chip">auto</span>}
                  </td>
                  <td>{c.missing_pct}%</td>
                  <td>
                    {fmtRmse(c.rmse)}
                    {c.selectable && c.rmse != null && c.rmse === best && <span className="wa-chip wa-chip-good">closest</span>}
                  </td>
                  <td className="wa-why">{c.why}</td>
                </tr>
              ))}
              <tr className={picked === 0 ? "is-picked" : ""} onClick={() => choose(0)}>
                <td><input type="radio" name={`donor-${key}`} checked={picked === 0} onChange={() => choose(0)}
                           aria-label="No donor year" /></td>
                <td colSpan={4} className="wa-why">No donor year: interpolate the gaps instead</td>
              </tr>
            </tbody>
          </table>
          {picked !== applied && (
            <p className="wa-pending">
              Changed to {picked === 0 ? "no donor" : picked}. Press <strong>Re-run</strong> below to apply.
            </p>
          )}
        </fieldset>
      )}

      {/* Re-run right above the chart, so the effect of a new choice is visible here */}
      {stale && (
        <div className="wa-rerun-inline">
          <button type="button" className="wa-btn-primary" disabled={running} onClick={run}>
            {running ? "Re-running…" : "↻ Re-run with these choices"}
          </button>
          <span className="text-xs wa-muted">The chart below updates after the re-run.</span>
          {runError && <span className="text-xs" style={{ color: "#f87171" }}>{runError}</span>}
        </div>
      )}

      {/* Raw vs filled */}
      {series ? (
        <>
          <div className="flex items-center justify-between mt-4 mb-1 flex-wrap gap-2">
            <div className="wa-seg" role="tablist" aria-label="Variable">
              <button type="button" aria-pressed={field === "tmp"} onClick={() => setField("tmp")}>Dry bulb</button>
              <button type="button" aria-pressed={field === "dew"} onClick={() => setField("dew")}>Dew point</button>
            </div>
            <div className="flex gap-4 text-xs wa-muted">
              <span><i className="wa-key" style={{ background: "var(--wa-data-raw)" }} />Measured {counts.m} h</span>
              {counts.d > 0 && <span><i className="wa-key" style={{ background: "var(--wa-data-donor)" }} />From donor year {counts.d} h</span>}
              {counts.i > 0 && <span><i className="wa-key" style={{ background: "var(--wa-data-interp)" }} />Interpolated {counts.i} h</span>}
              {counts.x > 0 && <span>Still missing {counts.x} h</span>}
            </div>
          </div>
          <div style={{ width: "100%", height: 240 }}>
            <ResponsiveContainer>
              <LineChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
                <CartesianGrid stroke="var(--wa-border)" vertical={false} />
                <XAxis dataKey="t" type="number" scale="time" domain={["dataMin", "dataMax"]} ticks={ticks}
                       tickFormatter={(t) => String(new Date(t).getDate())}
                       tick={{ fontSize: 10, fill: "var(--wa-text-muted)" }} stroke="var(--wa-border)" />
                <YAxis tick={{ fontSize: 10, fill: "var(--wa-text-muted)" }} stroke="var(--wa-border)"
                       unit={`°${units}`} domain={["auto", "auto"]} />
                <Tooltip
                  contentStyle={{ background: "var(--wa-bg)", border: "1px solid var(--wa-border)", fontSize: 12 }}
                  labelFormatter={(t) => new Date(Number(t)).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit" })}
                  formatter={(v, key) => [`${v}°${units}`,
                    key === "raw" ? "Measured" : key === "donor" ? "From donor year" : "Interpolated"]}
                />
                <Line dataKey="raw" stroke="var(--wa-data-raw)" dot={false} strokeWidth={1.2}
                      connectNulls={false} isAnimationActive={false} />
                <Line dataKey="donor" stroke="var(--wa-data-donor)" dot={false} strokeWidth={1.6}
                      connectNulls={false} isAnimationActive={false} />
                <Line dataKey="interp" stroke="var(--wa-data-interp)" dot={false} strokeWidth={1.6}
                      connectNulls={false} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <p className="text-xs wa-muted mt-1">
            Grey is what the station recorded; breaks are gaps. Coloured segments are the values put in their place.
            Check that they follow the daily rise and fall of the measured days around them.
          </p>
        </>
      ) : (
        <p className="text-xs wa-muted mt-3">{loadErr ?? "Loading the hourly data…"}</p>
      )}
    </div>
  );
}
