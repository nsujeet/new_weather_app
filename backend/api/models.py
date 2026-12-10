"""
api/models.py — Pydantic request/response models
"""
from pydantic import BaseModel
from typing import Literal, Optional


class SiteConfirmRequest(BaseModel):
    lat: float
    lon: float
    units: str = "F"           # "F" or "C"
    acf: float = 1.0           # annual correction factor (1% default = ACF 99)


class StationsRequest(BaseModel):
    lat: float
    lon: float
    elevation_m: float = 0.0


class AvailabilityRequest(BaseModel):
    station_id: str
    year_start: int = 2000
    year_end: int = 2025


class FetchRequest(BaseModel):
    station_id: str
    years: list[int]
    units: str = "F"


class ProcessRequest(BaseModel):
    station_id: str
    years: list[int]
    units: str = "F"
    lat: float
    lon: float
    elevation_m: float = 0.0
    filter_type: Optional[str] = None      # e.g. "TYPE_3H", "FM-15"
    exclude_quality_codes: list[str] = ["2", "3"]
    clip_lower_f: Optional[float] = None      # None = no lower limit (real readings can be very cold)
    clip_upper_f: Optional[float] = None
    clip_lower_dew_f: Optional[float] = None   # None = no lower limit
    clip_upper_dew_f: Optional[float] = None   # None = fall back to clip_upper_f
    # Donor-year gap filling: how the default donor is picked, and per-month
    # choices made by the user ("YYYY-MM" -> donor year; 0 = no donor, interpolate).
    donor_strategy: Literal["recent", "similar"] = "recent"
    donor_overrides: dict[str, int] = {}


class DesignConditionsRequest(BaseModel):
    lat: float
    lon: float
    units: str = "F"
    acf: float = 1.0
    year_start: int = 2000
    year_end: int = 2024


class PsychroPoint(BaseModel):
    """One design point: T1 (dry bulb + wet bulb) and an optional T2 (leaving dry bulb).
    Temperatures are in the units of the request (°F or °C)."""
    t1_tdb: Optional[float] = None
    t1_twb: Optional[float] = None
    t2_tdb: Optional[float] = None
    description: Optional[str] = None
    show_cooling_path: bool = True     # T1 -> (dew point ->) T2; off = T1 point only
    show_axis_lines: bool = False      # constant dry bulb + wet bulb lines through T1


class PsychroOptions(BaseModel):
    sea: PsychroPoint = PsychroPoint()
    customer: PsychroPoint = PsychroPoint()
    show_dew_point: bool = False
    show_enthalpy_line: bool = False   # constant enthalpy through each T1
    fit_all: bool = False              # widen the range so every hour and point fits
    # Chart settings; None = the chart's default. Temperatures and bin sizes are in the
    # chart's units (°F or °C, from the request's `units`); humidity ratio is lb/lb = kg/kg.
    elevation_ft: Optional[float] = None   # always feet; None = site elevation
    tdb_min: Optional[float] = None
    tdb_max: Optional[float] = None
    w_min: Optional[float] = None
    w_max: Optional[float] = None
    bin_size_db: Optional[float] = None
    bin_size_wb: Optional[float] = None
    dot_size: Optional[float] = None
