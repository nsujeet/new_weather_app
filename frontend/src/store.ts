/**
 * store.ts — global app state via Zustand
 */
import { create } from "zustand";
import type { SiteInfo, NoaaStation, AshraStation, ProcessResult, OmResult, FilterScore, AshraConditionResult, MonthlyPoint } from "./api";

export type Stage = "site" | "station" | "years" | "fetch" | "filter" | "results";

export interface AppState {
  // Step 0
  units: "F" | "C";
  setUnits: (u: "F" | "C") => void;

  // Stage 1 — site
  lat: number | null;
  lon: number | null;
  siteInfo: SiteInfo | null;
  setSite: (lat: number, lon: number, info: SiteInfo) => void;

  // Stage 1 — stations
  noaaStations: NoaaStation[];
  ashraStations: AshraStation[];
  selectedStation: string | null;
  recommendedStationId: string | null;
  ashraConditions: AshraConditionResult[];
  setStations: (noaa: NoaaStation[], ashra: AshraStation[], recommended: string | null) => void;
  selectStation: (id: string) => void;
  setAshraConditions: (c: AshraConditionResult[]) => void;

  // Availability cache from bulk check (station_id → available years)
  stationAvailMap: Record<string, number[]>;
  setStationAvailMap: (m: Record<string, number[]>) => void;

  // Stage 1 — years
  availableYears: number[];
  selectedYears: number[];
  setAvailableYears: (years: number[]) => void;
  toggleYear: (year: number) => void;
  setSelectedYears: (years: number[]) => void;

  // Stage 1 — fetch
  fetchToken: string | null;
  fetchProgress: { i: number; total: number; year: number; pct: number; status: string } | null;
  cachedYears: number[];
  setFetchToken: (token: string) => void;
  setFetchProgress: (p: AppState["fetchProgress"]) => void;
  setCachedYears: (years: number[]) => void;

  // Open-Meteo (auto-fetched after site confirm)
  omResult: OmResult | null;
  omLoading: boolean;
  omError: string | null;
  setOmResult: (r: OmResult | null) => void;
  setOmLoading: (v: boolean) => void;
  setOmError: (e: string | null) => void;

  // ERA5 chart cache — persists across navigation, cleared on new site
  omDensity: { cells: {x:number;y:number;v:number}[]; x_width:number; y_height:number; max_v:number; units:string } | null;
  omPsychroB64: string | null;
  omFreezeBars: {week:number;hours:number}[] | null;
  omHeatCells: {month:string;year:number;value:number}[] | null;
  omMonthlyData: { months: MonthlyPoint[]; units: string } | null;
  setOmDensity: (d: AppState["omDensity"]) => void;
  setOmPsychroB64: (b: string | null) => void;
  setOmFreezeBars: (b: AppState["omFreezeBars"]) => void;
  setOmHeatCells: (c: AppState["omHeatCells"]) => void;
  setOmMonthlyData: (m: AppState["omMonthlyData"]) => void;

  // ASHRAE edition + level (persisted so navigation doesn't reset them)
  ashraEdition: string;
  ashraLevel: "0.4" | "1" | "2";
  setAshraEdition: (e: string) => void;
  setAshraLevel: (l: "0.4" | "1" | "2") => void;

  // Filter stage
  filterScores: FilterScore[] | null;
  selectedFilter: string | null;
  excludeQualityCodes: string[];
  clipLower: number | null;
  clipUpper: number | null;
  clipLowerDew: number | null;
  clipUpperDew: number | null;

  // Donor-year gap filling: how the default donor is picked, and per-month
  // choices ("YYYY-MM" -> donor year; 0 = no donor, interpolate instead).
  donorStrategy: "recent" | "similar";
  donorOverrides: Record<string, number>;
  setDonorStrategy: (s: "recent" | "similar") => void;
  setDonorOverride: (month: string, year: number | null) => void;
  clearDonorOverrides: () => void;
  setFilterScores: (f: FilterScore[] | null) => void;
  setSelectedFilter: (f: string) => void;
  setExcludeQualityCodes: (codes: string[]) => void;
  setClipLower: (v: number | null) => void;
  setClipUpper: (v: number | null) => void;
  setClipLowerDew: (v: number | null) => void;
  setClipUpperDew: (v: number | null) => void;

  // Process result
  processResult: ProcessResult | null;
  /** Inputs used for processResult (see processInputsKey) — detects stale results. */
  processInputs: string | null;
  /** The result this one replaced, so changed values can be highlighted. */
  prevProcessResult: ProcessResult | null;
  setProcessResult: (r: ProcessResult) => void;
  clearPrevProcessResult: () => void;

  // Navigation
  stage: Stage;
  setStage: (s: Stage) => void;
  advanceTo: (s: Stage) => void;

  // Proactive chat injection — canvas chips write here, ChatPanel consumes it
  pendingChatMessage: string | null;
  setPendingChatMessage: (msg: string | null) => void;

  // Reset
  reset: () => void;
}

const initial = {
  units: "F" as const,
  lat: null,
  lon: null,
  siteInfo: null,
  omResult: null,
  omLoading: false,
  omError: null,
  omDensity: null,
  omPsychroB64: null,
  omFreezeBars: null,
  omMonthlyData: null,
  omHeatCells: null,
  noaaStations: [],
  ashraStations: [],
  selectedStation: null,
  recommendedStationId: null,
  ashraConditions: [],
  stationAvailMap: {} as Record<string, number[]>,
  availableYears: [],
  selectedYears: [],
  fetchToken: null,
  fetchProgress: null,
  cachedYears: [],
  ashraEdition: "2025",
  ashraLevel: "1" as "0.4" | "1" | "2",
  filterScores: null,
  selectedFilter: null,
  excludeQualityCodes: ["2", "3"],
  clipLower: null,           // no lower limit by default: cold readings are real
  clipUpper: null,
  clipLowerDew: null,
  clipUpperDew: null,
  donorStrategy: "recent" as const,
  donorOverrides: {} as Record<string, number>,
  processResult: null,
  processInputs: null,
  prevProcessResult: null,
  stage: "site" as Stage,
  pendingChatMessage: null,
};

/** Everything that changes what /process computes. Display-only settings
 *  (units, ACF level) are deliberately left out. */
export function processInputsKey(s: Pick<AppState,
  "fetchToken" | "selectedStation" | "selectedYears" | "selectedFilter" | "excludeQualityCodes" |
  "clipLower" | "clipUpper" | "clipLowerDew" | "clipUpperDew" | "donorStrategy" | "donorOverrides">): string {
  return JSON.stringify([
    s.fetchToken, s.selectedStation, [...s.selectedYears].sort(), s.selectedFilter,
    [...s.excludeQualityCodes].sort(), s.clipLower, s.clipUpper, s.clipLowerDew, s.clipUpperDew,
    s.donorStrategy, Object.entries(s.donorOverrides).sort(),
  ]);
}

/** True when results exist but were computed from different inputs. */
export function useResultsStale(): boolean {
  return useStore((s) => s.processResult != null && s.processInputs !== processInputsKey(s));
}

export const useStore = create<AppState>((set, get) => ({
  ...initial,

  setUnits: (u) => set({ units: u }),

  setSite: (lat, lon, info) => set({
    lat, lon, siteInfo: info,
    // Clear downstream so StationStage refetches for the new location
    noaaStations: [], ashraStations: [], selectedStation: null,
    recommendedStationId: null, ashraConditions: [],
    stationAvailMap: {}, availableYears: [],
    omResult: null,  // ERA5 re-fetched in SiteStage.handleConfirm after this
    omDensity: null, omPsychroB64: null, omFreezeBars: null, omHeatCells: null, omMonthlyData: null,
  }),

  setStations: (noaa, ashra, recommended) =>
    set({
      noaaStations: noaa,
      ashraStations: ashra,
      selectedStation: recommended ?? (noaa[0]?.GHCN_ID ?? null),
      recommendedStationId: recommended,
    }),

  setStationAvailMap: (m) => set({ stationAvailMap: m }),
  selectStation: (id) => set({ selectedStation: id }),
  setAshraConditions: (c) => set({ ashraConditions: c }),

  setAvailableYears: (years) => {
    const lastFullYear = new Date().getFullYear() - 1;
    const sorted = [...years].filter((y) => y <= lastFullYear).sort((a, b) => a - b);
    const last10 = sorted.slice(-10);
    set({ availableYears: years, selectedYears: last10 });
  },

  toggleYear: (year) => {
    const sel = get().selectedYears;
    set({
      selectedYears: sel.includes(year) ? sel.filter((y) => y !== year) : [...sel, year].sort(),
    });
  },

  setSelectedYears: (years) => set({ selectedYears: years }),

  setFetchToken: (token) => set((s) => (s.fetchToken === token ? {} : { fetchToken: token, donorOverrides: {} })),
  setFetchProgress: (p) => set({ fetchProgress: p }),
  setCachedYears: (years) => set({ cachedYears: years }),

  setOmResult: (r) => set({ omResult: r }),
  setOmLoading: (v) => set({ omLoading: v }),
  setOmError: (e) => set({ omError: e }),
  setOmDensity: (d) => set({ omDensity: d }),
  setOmPsychroB64: (b) => set({ omPsychroB64: b }),
  setOmFreezeBars: (b) => set({ omFreezeBars: b }),
  setOmHeatCells: (c) => set({ omHeatCells: c }),
  setOmMonthlyData: (m) => set({ omMonthlyData: m }),

  setAshraEdition: (e) => set({ ashraEdition: e }),
  setAshraLevel: (l) => set({ ashraLevel: l }),

  setFilterScores: (f) => set({ filterScores: f }),
  setSelectedFilter: (f) => set({ selectedFilter: f }),
  setExcludeQualityCodes: (codes) => set({ excludeQualityCodes: codes }),
  setClipLower: (v) => set({ clipLower: v }),
  setClipUpper: (v) => set({ clipUpper: v }),
  setClipLowerDew: (v) => set({ clipLowerDew: v }),
  setClipUpperDew: (v) => set({ clipUpperDew: v }),
  setDonorStrategy: (v) => set({ donorStrategy: v }),
  setDonorOverride: (month, year) => set((s) => {
    const next = { ...s.donorOverrides };
    if (year == null) delete next[month]; else next[month] = year;
    return { donorOverrides: next };
  }),
  clearDonorOverrides: () => set({ donorOverrides: {} }),

  setProcessResult: (r) => set((s) => ({
    processResult: r,
    processInputs: processInputsKey(s),
    // Only compare against a previous run of the same station.
    prevProcessResult:
      s.processResult && s.processResult.meta?.station_id === r.meta?.station_id
        ? s.processResult
        : null,
  })),
  clearPrevProcessResult: () => set({ prevProcessResult: null }),

  setStage: (s) => set({ stage: s }),
  advanceTo: (s) => set({ stage: s }),

  setPendingChatMessage: (msg) => set({ pendingChatMessage: msg }),

  reset: () => set(initial),
}));
