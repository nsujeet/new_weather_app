/**
 * DataStory — what happened to the hourly data before the design conditions
 * were calculated: measured vs filled from another year vs interpolated,
 * per month, plus readings removed by limits and sensor checks.
 */
import { useState } from "react";
import type { DataStory as DataStoryT, DataStoryCell } from "../api";
import { useStore, useResultsStale } from "../store";
import { useRunProcess } from "../hooks/useRunProcess";
import MonthCheck from "./MonthCheck";

const MONTHS = ["J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"];
const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// One accent per kind of change; measured data stays neutral.
const C = {
  measured:     "var(--wa-data-measured)",
  donor:        "var(--wa-data-donor)",
  interpolated: "var(--wa-data-interp)",
  missing:      "var(--wa-data-missing)",
};

const pct = (n: number, d: number) => (d > 0 ? (100 * n) / d : 0);
const fmtPct = (v: number) => (v > 0 && v < 0.1 ? "<0.1" : v.toFixed(1));

function cellColor(c: DataStoryCell): string {
  if (c.missing / c.hours > 0.02) return C.missing;
  if (c.donor > 0) return C.donor;
  if (c.interpolated / c.hours > 0.02) return C.interpolated;
  return C.measured;
}

function cellTitle(c: DataStoryCell): string {
  const lines = [
    `${MONTH_NAMES[c.month - 1]} ${c.year}`,
    `Measured: ${fmtPct(pct(c.measured, c.hours))}%  (${c.measured.toLocaleString()} h)`,
  ];
  if (c.donor) lines.push(`Filled from ${c.donor_year}: ${c.donor.toLocaleString()} h`);
  if (c.interpolated) lines.push(`Interpolated: ${c.interpolated.toLocaleString()} h`);
  if (c.missing) lines.push(`Still missing: ${c.missing.toLocaleString()} h`);
  if (c.no_donor) lines.push("No suitable donor year was found for this month");
  return lines.join("\n");
}

function Legend({ color, label }: { color: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <span style={{ width: 10, height: 10, borderRadius: 3, background: color, display: "inline-block" }} />
      {label}
    </span>
  );
}

function FillRules({ strategy }: { strategy: "recent" | "similar" }) {
  return (
    <details className="wa-rules">
      <summary>How gaps are filled and how the donor year is chosen</summary>
      <ol>
        <li><strong>Short gaps</strong> in a month with <strong>10% or less</strong> missing are filled by drawing a straight line between the readings on either side (interpolation).</li>
        <li>A month with <strong>more than 10%</strong> missing gets its gaps filled from the <strong>same month in another year</strong> (the donor). Only the missing hours are filled, matched by day and hour; measured hours are never changed.</li>
        <li>A year qualifies as donor only if that month is <strong>under 5% missing</strong> and more complete than the month being filled. If no year qualifies, <strong>under 10%</strong> is accepted.</li>
        <li>The donor month must have the <strong>same number of days</strong>, so a February in a leap year can only take a leap-year February.</li>
        <li>Among the years that qualify, {strategy === "similar"
          ? <>the one whose <strong>measured hours match this month most closely</strong> (lowest Match value) is used.</>
          : <>the <strong>most recent</strong> one is used.</>} You can change this below, or pick a different year for any month.</li>
        <li>Any hours the donor is also missing are then interpolated.</li>
      </ol>
      <p className="wa-muted">Click a coloured month or a line below to see every candidate year, why it was or wasn't used, choose a different one, and compare the raw data with the filled data.</p>
    </details>
  );
}

export default function DataStory({ story, token }: { story: DataStoryT; token: string }) {
  const units = useStore((s) => s.units) === "C" ? "C" : "F";
  const seriesByKey = new Map((story.series ?? []).map((x) => [`${x.year}-${x.month}`, x]));
  const eventByKey = new Map(story.events.map((e) => [`${e.year}-${e.month}`, e]));
  const firstKey = story.series?.[0] ? `${story.series[0].year}-${story.series[0].month}` : null;
  const [sel, setSel] = useState<string | null>(firstKey);
  const [open, setOpen] = useState(false);
  const pick = (k: string) => setSel((cur) => (cur === k ? null : k));
  const { donorStrategy, setDonorStrategy, donorOverrides, clearDonorOverrides } = useStore();
  const nOverrides = Object.keys(donorOverrides).length;
  const stale = useResultsStale();
  const { run, running, error } = useRunProcess();
  const t = story.totals;
  const years = [...new Set(story.cells.map((c) => c.year))].sort((a, b) => a - b);
  const byKey = new Map(story.cells.map((c) => [`${c.year}-${c.month}`, c]));
  const filledMonths = story.cells.filter((c) => c.donor > 0);
  const noDonor = story.cells.filter((c) => c.no_donor || c.user_skipped);
  const removed = story.removed;
  const removedTotal = removed.clipped_tmp + removed.clipped_dew + removed.sensor_freeze_hours;

  const parts = [
    { key: "measured",     label: "Measured",                 n: t.measured,     color: C.measured },
    { key: "donor",        label: "Filled from other years",  n: t.donor,        color: C.donor },
    { key: "interpolated", label: "Interpolated",             n: t.interpolated, color: C.interpolated },
    { key: "missing",      label: "Still missing",            n: t.missing,      color: C.missing },
  ].filter((p) => p.n > 0);

  return (
    <section className="wa-section">
      <button type="button" className="wa-collapse-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="wa-collapse-caret" aria-hidden>{open ? "▾" : "▸"}</span>
        <h2>How the data was prepared</h2>
        <span className="wa-muted">
          {fmtPct(pct(t.measured, t.hours))}% measured
          {t.donor > 0 && <> · {filledMonths.length} month{filledMonths.length !== 1 ? "s" : ""} filled from other years</>}
          {t.interpolated > 0 && <> · {fmtPct(pct(t.interpolated, t.hours))}% interpolated</>}
          {nOverrides > 0 && <> · {nOverrides} choice{nOverrides !== 1 ? "s" : ""} by you</>}
        </span>
        <span className="wa-muted wa-collapse-hint">{open ? "Hide" : "Show details"}</span>
      </button>
      {open && <>
      <p className="text-xs wa-muted mb-3">{story.window[0]} → {story.window[1]} · {t.hours.toLocaleString()} hours</p>

      {/* Plain-English summary */}
      <p className="wa-lede">
        <strong>{fmtPct(pct(t.measured, t.hours))}%</strong> of hours are measured readings.
        {t.donor > 0 && <> {filledMonths.length} month{filledMonths.length !== 1 ? "s" : ""} with large gaps
          {" "}were filled from the same month in another year (<strong>{fmtPct(pct(t.donor, t.hours))}%</strong>).</>}
        {t.interpolated > 0 && <> Short gaps were interpolated (<strong>{fmtPct(pct(t.interpolated, t.hours))}%</strong>).</>}
        {t.missing > 0 && <> <strong>{fmtPct(pct(t.missing, t.hours))}%</strong> could not be filled.</>}
      </p>

      {/* Share bar */}
      <div className="wa-sharebar" role="img" aria-label="Share of measured, filled and interpolated hours">
        {parts.map((p) => (
          <span key={p.key} style={{ width: `${Math.max(pct(p.n, t.hours), 0.6)}%`, background: p.color }}
                title={`${p.label}: ${p.n.toLocaleString()} h (${fmtPct(pct(p.n, t.hours))}%)`} />
        ))}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs wa-muted mt-2 mb-5">
        {parts.map((p) => (
          <Legend key={p.key} color={p.color} label={`${p.label} ${fmtPct(pct(p.n, t.hours))}%`} />
        ))}
      </div>

      <FillRules strategy={donorStrategy} />

      {/* Donor settings */}
      <div className="wa-donorbar">
        <span className="wa-muted text-xs">Default donor year</span>
        <div className="wa-seg" role="radiogroup" aria-label="Default donor year">
          <button type="button" aria-pressed={donorStrategy === "recent"} onClick={() => setDonorStrategy("recent")}>Most recent</button>
          <button type="button" aria-pressed={donorStrategy === "similar"} onClick={() => setDonorStrategy("similar")}>Closest match</button>
        </div>
        {nOverrides > 0 && (
          <span className="text-xs">
            {nOverrides} month{nOverrides !== 1 ? "s" : ""} set by you ·{" "}
            <button type="button" className="wa-linkbtn wa-linkbtn-muted" onClick={clearDonorOverrides}>reset to automatic</button>
          </span>
        )}
        {stale && (
          <button type="button" className="wa-btn-primary" disabled={running} onClick={run}>
            {running ? "Re-running…" : "↻ Re-run with these choices"}
          </button>
        )}
        {error && <span className="text-xs" style={{ color: "#f87171" }}>{error}</span>}
      </div>

      {/* Month × year grid */}
      <div className="wa-mgrid" style={{ gridTemplateColumns: `44px repeat(12, minmax(0, 1fr))` }}>
        <span />
        {MONTHS.map((m, i) => <span key={i} className="wa-mgrid-head">{m}</span>)}
        {years.map((y) => (
          <div key={y} style={{ display: "contents" }}>
            <span className="wa-mgrid-year">{y}</span>
            {MONTHS.map((_, i) => {
              const c = byKey.get(`${y}-${i + 1}`);
              if (!c) return <span key={i} />;
              const k = `${y}-${i + 1}`;
              const clickable = seriesByKey.has(k) || eventByKey.has(k) || c.interpolated > 0 || c.missing > 0;
              const label = c.donor > 0 && c.donor_year ? `'${String(c.donor_year).slice(-2)}` : "";
              return clickable ? (
                <button key={i} type="button" className={`wa-mgrid-cell wa-mgrid-btn${sel === k ? " is-sel" : ""}`}
                        style={{ background: cellColor(c) }} title={cellTitle(c)} onClick={() => pick(k)}
                        aria-pressed={sel === k}>
                  {label}
                </button>
              ) : (
                <span key={i} className="wa-mgrid-cell" style={{ background: cellColor(c) }} title={cellTitle(c)}>
                  {label}
                </span>
              );
            })}
          </div>
        ))}
      </div>
      <p className="text-xs wa-muted mt-2">
        Hover a month for details; click any coloured month to see its raw and filled data. A year label (e.g. ’21) means gaps were filled from that year.
      </p>

      {/* What was filled, in words */}
      {(filledMonths.length > 0 || noDonor.length > 0) && (
        <ul className="wa-changelist">
          {filledMonths.map((c) => (
            <li key={`${c.year}-${c.month}`} className={`wa-clickrow${sel === `${c.year}-${c.month}` ? " is-sel" : ""}`}
                onClick={() => pick(`${c.year}-${c.month}`)}>
              <span className="wa-dot" style={{ background: C.donor }} />
              <strong>{MONTH_NAMES[c.month - 1]} {c.year}</strong>
              <span className="wa-muted">
                {" "}· {fmtPct(pct(c.hours - c.measured, c.hours))}% missing → {c.donor.toLocaleString()} h filled from {c.donor_year}
              </span>
              {c.user_choice && <span className="wa-chip">your choice</span>}
            </li>
          ))}
          {noDonor.map((c) => (
            <li key={`nd-${c.year}-${c.month}`} className={`wa-clickrow${sel === `${c.year}-${c.month}` ? " is-sel" : ""}`}
                onClick={() => pick(`${c.year}-${c.month}`)}>
              <span className="wa-dot" style={{ background: C.missing }} />
              <strong>{MONTH_NAMES[c.month - 1]} {c.year}</strong>
              <span className="wa-muted"> · large gap, {c.user_skipped ? "donor turned off by you" : "no suitable donor year"}; interpolated instead</span>
            </li>
          ))}
        </ul>
      )}

      {sel && (() => {
        const [y, m] = sel.split("-").map(Number);
        return <MonthCheck key={sel} year={y} month={m} event={eventByKey.get(sel)}
                           series={seriesByKey.get(sel)} units={units} token={token} />;
      })()}

      {/* Removed before processing */}
      {removedTotal > 0 && (
        <p className="text-xs wa-muted mt-4">
          Removed before filling:{" "}
          {[
            removed.clipped_tmp && `${removed.clipped_tmp.toLocaleString()} dry-bulb readings outside your limits`,
            removed.clipped_dew && `${removed.clipped_dew.toLocaleString()} dew-point readings outside your limits`,
            removed.sensor_freeze_hours && `${removed.sensor_freeze_hours.toLocaleString()} h of stuck-sensor values (32°F/23°F)`,
          ].filter(Boolean).join(" · ")}.
        </p>
      )}
      </>}
    </section>
  );
}
