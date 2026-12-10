/**
 * useRunProcess — runs /process with the current inputs from the store.
 * Shared by the Filter step and the Results screen (re-run after changing
 * donor choices), so both send exactly the same request.
 */
import { useState } from "react";
import { processData } from "../api";
import { useStore } from "../store";

export function useRunProcess() {
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  /** Returns null on success, otherwise the error message. */
  const run = async (): Promise<string | null> => {
    const s = useStore.getState();
    if (!s.fetchToken || !s.selectedFilter || s.lat == null || s.lon == null || !s.selectedStation) return "Missing site, station or filter";
    setRunning(true);
    setError(null);
    try {
      const result = await processData(s.fetchToken, {
        station_id: s.selectedStation,
        years: s.selectedYears,
        units: s.units,
        lat: s.lat,
        lon: s.lon,
        elevation_m: s.siteInfo?.elevation_m ?? 0,
        filter_type: s.selectedFilter,
        exclude_quality_codes: s.excludeQualityCodes,
        clip_lower_f: s.clipLower ?? undefined,
        clip_upper_f: s.clipUpper ?? undefined,
        clip_lower_dew_f: s.clipLowerDew ?? undefined,
        clip_upper_dew_f: s.clipUpperDew ?? undefined,
        donor_strategy: s.donorStrategy,
        donor_overrides: s.donorOverrides,
      });
      s.setProcessResult(result);
      return null;
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Processing failed";
      setError(msg);
      return msg;
    } finally {
      setRunning(false);
    }
  };

  return { run, running, error };
}
