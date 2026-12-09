/**
 * DataStory — what happened to the hourly data before the design conditions
 * were calculated: measured vs filled from another year vs interpolated,
 * per month, plus readings removed by limits and sensor checks.
 */
import type { DataStory as DataStoryT, DataStoryCell } from "../api";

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

export default function DataStory({ story }: { story: DataStoryT }) {
  const t = story.totals;
  const years = [...new Set(story.cells.map((c) => c.year))].sort((a, b) => a - b);
  const byKey = new Map(story.cells.map((c) => [`${c.year}-${c.month}`, c]));
  const filledMonths = story.cells.filter((c) => c.donor > 0);
  const noDonor = story.cells.filter((c) => c.no_donor);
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
      <header className="wa-section-head">
        <h2>How the data was prepared</h2>
        <span className="wa-muted">{story.window[0]} → {story.window[1]} · {t.hours.toLocaleString()} hours</span>
      </header>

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
              return (
                <span key={i} className="wa-mgrid-cell" style={{ background: cellColor(c) }} title={cellTitle(c)}>
                  {c.donor > 0 && c.donor_year ? `'${String(c.donor_year).slice(-2)}` : ""}
                </span>
              );
            })}
          </div>
        ))}
      </div>
      <p className="text-xs wa-muted mt-2">
        Hover a month for details. A year label (e.g. ’21) means gaps were filled from that year.
      </p>

      {/* What was filled, in words */}
      {(filledMonths.length > 0 || noDonor.length > 0) && (
        <ul className="wa-changelist">
          {filledMonths.map((c) => (
            <li key={`${c.year}-${c.month}`}>
              <span className="wa-dot" style={{ background: C.donor }} />
              <strong>{MONTH_NAMES[c.month - 1]} {c.year}</strong>
              <span className="wa-muted">
                {" "}· {fmtPct(pct(c.hours - c.measured, c.hours))}% missing → {c.donor.toLocaleString()} h filled from {c.donor_year}
              </span>
            </li>
          ))}
          {noDonor.map((c) => (
            <li key={`nd-${c.year}-${c.month}`}>
              <span className="wa-dot" style={{ background: C.missing }} />
              <strong>{MONTH_NAMES[c.month - 1]} {c.year}</strong>
              <span className="wa-muted"> · large gap, no suitable donor year; interpolated instead</span>
            </li>
          ))}
        </ul>
      )}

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
    </section>
  );
}
