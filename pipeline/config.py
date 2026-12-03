"""Load and validate config/definitions.yaml and config/clusters.yaml."""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Annotated, Any, Literal, Optional

import yaml
from pydantic import Field, field_validator, model_validator

from .schemas.common import Slug, StateCode, StrictModel
from .color import delta_e, oklab
from .schemas.geo import Geometry

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- definitions
class SnowDefs(StrictModel):
    powder_day_in: float = Field(gt=0)
    banner_day_in: float = Field(gt=0)
    window_hours: int = Field(gt=0)

    @model_validator(mode="after")
    def _order(self) -> "SnowDefs":
        if self.banner_day_in <= self.powder_day_in:
            raise ValueError("banner_day_in must exceed powder_day_in")
        return self


class DensityDefs(StrictModel):
    dry_max_pct: float = Field(gt=0, lt=100)
    moist_min_pct: float = Field(gt=0, lt=100)

    @model_validator(mode="after")
    def _order(self) -> "DensityDefs":
        if self.moist_min_pct <= self.dry_max_pct:
            raise ValueError("moist_min_pct must exceed dry_max_pct")
        return self

    def classify(self, pct: float) -> Literal["dry", "average", "moist"]:
        if pct < self.dry_max_pct:
            return "dry"
        if pct > self.moist_min_pct:
            return "moist"
        return "average"


class SeasonDefs(StrictModel):
    length_rule: Literal["median_open_to_close"]
    lookback_seasons: int = Field(gt=0)


class DisplayDefs(StrictModel):
    priority: list[Literal["published", "reported", "estimated"]]
    size_rank_acres_breaks: list[float] = Field(min_length=4, max_length=4)

    @model_validator(mode="after")
    def _check(self) -> "DisplayDefs":
        if sorted(set(self.priority)) != sorted(["published", "reported", "estimated"]):
            raise ValueError("priority must list published, reported and estimated once each")
        if self.size_rank_acres_breaks != sorted(self.size_rank_acres_breaks):
            raise ValueError("size_rank_acres_breaks must be ascending")
        return self

    def size_rank(self, acres: Optional[float]) -> int:
        if acres is None:
            return 1
        return 1 + sum(1 for b in self.size_rank_acres_breaks if acres >= b)


class ReportDefs(StrictModel):
    aggregation_min: int = Field(ge=1)


class SubmissionsDefs(StrictModel):
    endpoint: Optional[str] = Field(default=None, pattern=r"^https://")


class OperatorScaleDefs(StrictModel):
    values: dict[int, str]

    @model_validator(mode="after")
    def _check(self) -> "OperatorScaleDefs":
        if sorted(self.values) != [1, 2, 3]:
            raise ValueError("operator_scale.values needs exactly 1, 2 and 3")
        return self


class AccessDefs(StrictModel):
    ratings: list[Literal["convenient", "transit_friendly", "mixed", "car_centric"]]


class StalenessDefs(StrictModel):
    max_age_months: int = Field(gt=0)


class MatchingDefs(StrictModel):
    radius_km: float = Field(gt=0)
    name_similarity_min: float = Field(ge=0, le=1)
    strong_name_similarity_min: float = Field(ge=0, le=1)
    strong_name_radius_km: float = Field(gt=0)


class OpenSkiMapDefs(StrictModel):
    require_mapped_lifts_or_runs: bool
    dedupe_radius_km: Optional[float] = Field(default=None, gt=0)
    dedupe_name_similarity_min: float = Field(ge=0, le=1)

    def filter_kwargs(self) -> dict:
        return {
            "require_infrastructure": self.require_mapped_lifts_or_runs,
            "dedupe_radius_km": self.dedupe_radius_km,
            "dedupe_similarity_min": self.dedupe_name_similarity_min,
        }


class OwnershipDefs(StrictModel):
    missing_tier_a_record: Literal["warn", "fail"] = "warn"
    # One build cycle in days: a Vail Resorts or Alterra ownership source accessed longer ago fails the build.
    max_source_age_days: int = Field(default=400, ge=1)


class ProfessionalismWeights(StrictModel):
    cert_pay_differential: Optional[float] = None
    paid_training_hours: Optional[float] = None
    examiner_trainer_presence: Optional[float] = None
    private_lesson_share: Optional[float] = None
    year_round_staff: Optional[float] = None
    clinic_access: Optional[float] = None


class ProfessionalismDefs(StrictModel):
    scale_min: float
    scale_max: float
    weights: ProfessionalismWeights
    min_components: Optional[int] = Field(default=None, ge=1, le=6)

    @model_validator(mode="after")
    def _weights(self) -> "ProfessionalismDefs":
        vals = [v for v in self.weights.model_dump().values() if v is not None]
        if any(v < 0 for v in vals):
            raise ValueError("professionalism weights must not be negative")
        if self.weights_set and sum(vals) <= 0:
            raise ValueError("professionalism weights must not all be zero")
        return self

    @property
    def weights_set(self) -> bool:
        return all(v is not None for v in self.weights.model_dump().values())


class LucrativenessAssumptions(StrictModel):
    """Owner decision 4. Null hours or season months means assumptions_unset."""

    hours_per_week: Optional[float] = Field(default=None, gt=0)
    default_season_months: Optional[float] = Field(default=None, gt=0)
    days_per_month: float = Field(default=30.4, gt=0)
    weeks_per_month: float = Field(default=4.33, gt=0)


class LucrativenessDefs(StrictModel):
    assumptions: LucrativenessAssumptions


BaselineKey = Literal["fmr_studio", "fmr_one_br", "fmr_two_br", "acs_median"]


class MedianRentDefs(StrictModel):
    """Median rent across sources (pipeline/rent_median.py)."""

    # Unit sizes in order of preference: the first with any current figure is used (all, then one bedroom).
    units: list[Literal["all", "studio", "1br", "2br", "3br"]] = Field(default_factory=lambda: ["all", "1br"], min_length=1)
    # Only the best geography level with a usable figure is used; levels are never mixed.
    geography_order: list[Literal["zip", "city", "county", "metro"]] = Field(
        default_factory=lambda: ["zip", "city", "county", "metro"], min_length=1)
    # Figures whose period ended longer ago than this are ignored.
    max_age_months: int = Field(default=18, ge=1)
    # The publisher is the registered domain of the source URL; this maps it to the name shown.
    publishers: dict[str, str] = Field(default_factory=dict)
    # Domains used only when no other publisher has a figure (any unit) for the same town at the same level.
    last_resort_publishers: list[str] = Field(default_factory=list)


class ZoriDefs(StrictModel):
    """Zillow Observed Rent Index (pipeline/rent_zillow.py)."""

    match_levels: list[Literal["zip", "county", "metro"]] = Field(
        default_factory=lambda: ["zip", "county", "metro"], min_length=1)
    zip_radius_km: float = Field(default=10, gt=0, le=50)
    # latest: the latest month with a value; trailing_mean: the mean of the trailing_months months to then.
    value: Literal["latest", "trailing_mean"] = "latest"
    trailing_months: int = Field(default=12, ge=1, le=36)


RentStep = Literal["median_rent", "zillow_zori", "employee_housing", "reported_area", "baseline", "fmr_studio",
                   "fmr_one_br", "fmr_two_br", "acs_median"]


class RentDefs(StrictModel):
    baseline_preference: list[BaselineKey] = Field(min_length=1)
    lucrativeness_rent: list[RentStep] = Field(min_length=1)
    median: MedianRentDefs = Field(default_factory=MedianRentDefs)
    zori: ZoriDefs = Field(default_factory=ZoriDefs)
    hud_fmr_year: Optional[int] = None
    acs_year: int
    acs_dataset: str = "acs/acs5"


class DateWindow(StrictModel):
    start: dt.date
    end: dt.date

    @model_validator(mode="after")
    def _order(self) -> "DateWindow":
        if self.end < self.start:
            raise ValueError("end is before start")
        return self


class MonthDayWindow(StrictModel):
    """A yearly window of "MM-DD" days; an end before the start runs into the next year (Dec 1 to Mar 31)."""
    start: str = Field(pattern=r"^\d{2}-\d{2}$")
    end: str = Field(pattern=r"^\d{2}-\d{2}$")

    @model_validator(mode="after")
    def _real_days(self) -> "MonthDayWindow":
        for v in (self.start, self.end):
            dt.date(2024, int(v[:2]), int(v[3:]))   # a leap year, so 02-29 is allowed
        return self


class TransitDefs(StrictModel):
    search_radius_km: float = Field(gt=0)
    simplify_tolerance_m: Optional[float] = Field(default=None, gt=0, le=50)
    target_season: Optional[DateWindow] = None   # a feed overlapping this window is current
    max_validity_years: float = Field(default=3, gt=0)
    winter_window: MonthDayWindow = Field(default_factory=lambda: MonthDayWindow(start="12-01", end="03-31"))
    winter_min_overlap_days: int = Field(default=30, ge=1)
    walk_speed_kmh: Optional[float] = Field(default=None, gt=0)
    max_walk_km: Optional[float] = Field(default=None, gt=0)


class TrailmapDefs(StrictModel):
    simplify_tolerance_m: float = Field(gt=0, le=50)
    # Operator image CDNs an official trail map file (image_url) may load from, besides the resort's own site.
    official_image_domains: list[str] = Field(default_factory=list)


class RoutingDefs(StrictModel):
    provider: Literal["valhalla", "osrm", "ors"]
    base_url: str = Field(pattern=r"^https?://")
    api_key_env: Optional[str] = None
    isochrone_minutes: list[int] = Field(default_factory=list)
    timeout_s: float = Field(default=30, gt=0)
    min_interval_s: float = Field(default=1.0, ge=0)                 # seconds between requests to the server
    isochrone_simplify_m: Optional[float] = Field(default=None, ge=0)  # Douglas Peucker tolerance of cached polygons
    refresh_after_days: Optional[int] = Field(default=None, gt=0)    # `run` fetches an older cached answer again


class CareerVocab(StrictModel):
    client_profiles: list[str]
    enthusiast_types: list[str] = Field(default_factory=list)
    professional_types: list[str] = Field(default_factory=list)


class CareerDefs(StrictModel):
    vocab: CareerVocab



# ------------------------------------------------------------------- heat maps
HEX_COLOR = r"^#[0-9a-fA-F]{6}$"
HexColor = Annotated[str, Field(pattern=HEX_COLOR)]
# Neighbouring classes of a classed palette must differ by at least this much (OKLab x 100, normal vision).
CLASS_MIN_DELTA_E = 6.0


def oklab_lightness(hex_color: str) -> float:
    """OKLab L (0 to 1) of an sRGB hex color (Bjorn Ottosson's OKLab)."""
    return oklab(hex_color)[0]


class HeatRamp(StrictModel):
    name: str = Field(min_length=1)
    colors: list[HexColor] = Field(min_length=3)

    @model_validator(mode="after")
    def _ordered(self) -> "HeatRamp":
        ls = [oklab_lightness(c) for c in self.colors]
        if any(b <= a for a, b in zip(ls, ls[1:])):
            raise ValueError("heat.ramp.colors must rise in OKLab lightness at every stop (perceptual order)")
        return self


class HeatBox(StrictModel):
    west: float = Field(ge=-180, le=180)
    south: float = Field(ge=-85, le=85)
    east: float = Field(ge=-180, le=180)
    north: float = Field(ge=-85, le=85)

    @model_validator(mode="after")
    def _order(self) -> "HeatBox":
        if self.east <= self.west or self.north <= self.south:
            raise ValueError("a heat region needs west < east and south < north")
        return self


class HeatRegions(StrictModel):
    lower48: HeatBox
    alaska: HeatBox


class HeatField(StrictModel):
    neighbors: int = Field(ge=1, le=64)
    min_distance_km: float = Field(gt=0)
    decluster_km: float = Field(ge=0)
    full_opacity_km: float = Field(gt=0)
    fade_end_km: float = Field(gt=0)
    max_alpha: float = Field(gt=0, le=1)
    floor_alpha: float = Field(gt=0, le=1)
    fade_to: Literal["neutral", "alpha"] = "neutral"
    px_per_degree: float = Field(gt=0, le=60)
    grid_step_px: int = Field(ge=1, le=16)
    max_pixels: int = Field(ge=10000)

    @model_validator(mode="after")
    def _check(self) -> "HeatField":
        if self.fade_end_km <= self.full_opacity_km:
            raise ValueError("heat.field.fade_end_km must exceed full_opacity_km")
        if self.floor_alpha > self.max_alpha:
            raise ValueError("heat.field.floor_alpha must not exceed max_alpha")
        return self


class HeatMode(StrictModel):
    scale: Literal["linear", "sqrt", "classed"] = "linear"
    domain: Optional[list[float]] = Field(default=None, min_length=2, max_length=2)
    domain_min: Optional[float] = None
    ticks: Optional[list[float]] = None
    breaks: Optional[list[float]] = None
    colors: Optional[list[HexColor]] = None
    legend_compress_below: Optional[float] = None
    legend_ticks: Optional[list[float]] = None

    @model_validator(mode="after")
    def _check(self) -> "HeatMode":
        if self.domain and self.domain[1] <= self.domain[0]:
            raise ValueError("heat mode domain must be [min, max] with min < max")
        if self.ticks and self.ticks != sorted(self.ticks):
            raise ValueError("heat mode ticks must be ascending")
        if self.domain and self.ticks and not all(self.domain[0] <= t <= self.domain[1] for t in self.ticks):
            raise ValueError("heat mode ticks must sit inside the domain")
        if self.scale == "classed":
            # The lightness rule of `ramp` does not apply: a classed palette may change lightness in both
            # directions (snowfall alternates it on purpose) as long as neighbours stay distinct.
            if not self.breaks or not self.colors:
                raise ValueError("a classed heat mode needs breaks and colors")
            if self.breaks != sorted(set(self.breaks)):
                raise ValueError("heat mode breaks must be strictly ascending")
            if len(self.colors) != len(self.breaks) + 1:
                raise ValueError("a classed heat mode needs one more color than breaks")
            weak = [(a, b) for a, b in zip(self.colors, self.colors[1:]) if delta_e(a, b) < CLASS_MIN_DELTA_E]
            if weak:
                raise ValueError(f"neighbouring heat classes too alike (OKLab below {CLASS_MIN_DELTA_E}): {weak}")
            if self.legend_ticks and self.legend_ticks != sorted(self.legend_ticks):
                raise ValueError("heat mode legend_ticks must be ascending")
        elif self.breaks or self.colors:
            raise ValueError("breaks and colors belong to scale: classed")
        return self


class HeatModes(StrictModel):
    lucrativeness: HeatMode
    season: HeatMode
    snowfall: HeatMode


class HeatIsolines(StrictModel):
    start: float = Field(gt=0)
    end: float = Field(gt=0)
    step: float = Field(gt=0)
    major_step: float = Field(gt=0)
    simplify_px: float = Field(ge=0, le=5)
    supersample: int = Field(default=1, ge=1, le=8)
    min_length_px: float = Field(default=0, ge=0)
    label_min_px: float = Field(ge=0)

    @model_validator(mode="after")
    def _check(self) -> "HeatIsolines":
        if self.end < self.start:
            raise ValueError("heat.snowfall.isolines end must not be below start")
        if abs(self.major_step / self.step - round(self.major_step / self.step)) > 1e-9:
            raise ValueError("heat.snowfall.isolines major_step must be a multiple of step")
        return self

    def levels(self) -> list[float]:
        n = int(round((self.end - self.start) / self.step))
        return [self.start + i * self.step for i in range(n + 1)]


class HeatSnowfallSnotel(StrictModel):
    """NRCS SNOTEL station snowfall (pipeline/climate/snotel_stations.py): the water years and the completeness
    rule of the committed extract."""
    first_water_year: int = Field(ge=1980, le=2100)
    last_water_year: int = Field(ge=1980, le=2100)
    min_complete_years: int = Field(ge=1, le=60)

    @model_validator(mode="after")
    def _check(self) -> "HeatSnowfallSnotel":
        if self.last_water_year < self.first_water_year:
            raise ValueError("heat.snowfall.snotel.last_water_year must not be before first_water_year")
        if self.min_complete_years > self.last_water_year - self.first_water_year + 1:
            raise ValueError("heat.snowfall.snotel.min_complete_years exceeds the water years in the window")
        return self


class HeatSnowfallElevation(StrictModel):
    """Elevation aware snowfall field (pipeline/heat.py ``gids_node``): a local snowfall gradient with
    elevation from each node's neighbours, applied at every pixel's terrain height (pipeline/terrain.py)."""
    log_offset_in: float = Field(gt=0, le=100)
    max_gradient_per_km: float = Field(ge=0, le=5)
    spread_prior_m: float = Field(gt=0, le=2000)
    max_extrapolation_m: float = Field(ge=0, le=1000)
    terrain_smooth_cells: int = Field(default=0, ge=0, le=8)
    resort_points: bool = False
    pocket_terrain: bool = True


class HeatSnowfall(StrictModel):
    accept_completeness: list[Literal["S", "R", "P", "E"]] = Field(min_length=1)
    accept_measurement_flags: list[Literal["", "M", "V", "W", "X", "Y", "Z"]] = Field(min_length=1)
    snotel: Optional[HeatSnowfallSnotel] = None
    elevation: Optional[HeatSnowfallElevation] = None
    neighbors: int = Field(ge=1, le=64)
    min_distance_km: float = Field(gt=0)
    pocket_radius_km: float = Field(ge=5, le=50)
    px_per_degree: float = Field(gt=0, le=60)
    grid_step_px: int = Field(ge=1, le=16)
    full_opacity_km: float = Field(gt=0)
    fade_end_km: float = Field(gt=0)
    floor_alpha: float = Field(gt=0, le=1)
    fade_to: Literal["neutral", "alpha"] = "alpha"
    isolines: HeatIsolines


class HeatSeason(StrictModel):
    """Season length rasters: resolution and fade (the interpolation itself is heat.field)."""
    px_per_degree: float = Field(gt=0, le=60)
    grid_step_px: int = Field(ge=1, le=16)
    full_opacity_km: float = Field(gt=0)
    fade_end_km: float = Field(gt=0)
    floor_alpha: float = Field(ge=0, le=1)
    fade_to: Literal["neutral", "alpha"] = "neutral"
    # In states with no resort data the colors end this far from the nearest resort with data.
    no_data_reach_km: float = Field(ge=0)

    @model_validator(mode="after")
    def _check(self) -> "HeatSeason":
        if self.fade_end_km <= self.full_opacity_km:
            raise ValueError("heat.season.fade_end_km must exceed full_opacity_km")
        return self


class HeatDefs(StrictModel):
    ramp: HeatRamp
    neutral: HexColor
    regions: HeatRegions
    field: HeatField
    modes: HeatModes
    snowfall: HeatSnowfall
    season: HeatSeason


# ---------------------------------------------------------------- webcams and jobs (links, live postings)
class WebcamDefs(StrictModel):
    max_named_cams: int = Field(default=4, ge=0, le=12)


DOMAIN_RE = r"^[a-z0-9-]+(\.[a-z0-9-]+)+$"


class JobsFeedDefs(StrictModel):
    keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    require_keywords: dict[Slug, list[str]] = Field(default_factory=dict)
    role_keywords: dict[Literal["management", "coaching", "ski_school"], list[str]] = Field(default_factory=dict)
    location_aliases: dict[Slug, list[str]] = Field(default_factory=dict)
    max_postings_per_board: int = Field(default=150, ge=1, le=1000)
    max_age_days: int = Field(default=14, ge=1)
    refresh_days: int = Field(default=7, ge=1)
    timeout_s: float = Field(default=20, gt=0)

    @model_validator(mode="after")
    def _words(self) -> "JobsFeedDefs":
        words = self.keywords + self.exclude_keywords + [w for ws in self.role_keywords.values() for w in ws]
        words += [w for ws in self.location_aliases.values() for w in ws]
        words += [w for ws in self.require_keywords.values() for w in ws]
        bad = [w for w in words if not w.strip()]
        if bad:
            raise ValueError("jobs.feed keywords and aliases must not be empty")
        return self


class HiringWindowDefs(StrictModel):
    """How pipeline/hiring.py reads a hiring window's text into months (the "Hiring now" filter)."""

    max_months: int = Field(default=9, ge=1, le=12)


class JobsDefs(StrictModel):
    ats_domains: dict[str, list[Annotated[str, Field(pattern=DOMAIN_RE)]]] = Field(default_factory=dict)
    blocked_domains: list[Annotated[str, Field(pattern=DOMAIN_RE)]] = Field(default_factory=list)
    feed: JobsFeedDefs = Field(default_factory=JobsFeedDefs)
    hiring_windows: HiringWindowDefs = Field(default_factory=HiringWindowDefs)

    @model_validator(mode="after")
    def _vendors(self) -> "JobsDefs":
        from .schemas.jobs import ATS_VENDORS
        unknown = sorted(set(self.ats_domains) - set(ATS_VENDORS))
        if unknown:
            raise ValueError(f"jobs.ats_domains has unknown vendors: {unknown}")
        return self

    def domains(self, vendor: str) -> set[str]:
        return set(self.ats_domains.get(vendor) or [])


class PassesDefs(StrictModel):
    """Multi resort pass membership (data/raw/passes, ROADMAP item 12)."""

    # Only memberships of this season reach data/build, plus (when fallback_previous_season) the previous season's
    # record for a resort and pass that has none for this season, marked season_fallback.
    season: str = "2026/27"
    fallback_previous_season: bool = True
    # A membership must cite a page on its pass company's own site: registered domains per pass id.
    domains: dict[Literal["epic", "ikon", "mountain_collective", "indy"], list[Annotated[str, Field(pattern=DOMAIN_RE)]]] = \
        Field(default_factory=dict)
    # Reference sites a membership may cite in addition (for example a Wikipedia list), marked estimated.
    supplemental_domains: list[Annotated[str, Field(pattern=DOMAIN_RE)]] = Field(default_factory=list)

    @field_validator("season")
    @classmethod
    def _season(cls, v: str) -> str:
        from .schemas.passes import check_season
        return check_season(v)

    def domain_sets(self) -> dict[str, set[str]]:
        return {k: set(v) for k, v in self.domains.items()}


class HousingSearchDefs(StrictModel):
    """Housing search links (data/raw/housing_search, ROADMAP item 8c)."""

    # A resort shows at most this many housing search tools (resort scoped first, then its cluster's).
    max_tools: int = Field(default=8, ge=1, le=20)
    # A Furnished Finder link must sit on one of these registered domains.
    furnished_finder_domains: list[Annotated[str, Field(pattern=DOMAIN_RE)]] = Field(
        default_factory=lambda: ["furnishedfinder.com"])


class EventsSeason(StrictModel):
    label: str
    start: dt.date
    end: dt.date

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        from .schemas.passes import check_season
        return check_season(v)

    @model_validator(mode="after")
    def _window(self) -> "EventsSeason":
        first = int(self.label[:4])
        if self.start != dt.date(first, 7, 1) or self.end != dt.date(first + 1, 6, 30):
            raise ValueError(f"season {self.label} runs from {first}-07-01 to {first + 1}-06-30")
        return self


class EventsLabel(StrictModel):
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    label: str = Field(min_length=1)


class EventsGroup(EventsLabel):
    color: str = Field(pattern=HEX_COLOR)
    disciplines: list[EventsLabel] = Field(min_length=1)


# Group colors carry badge text on the panel surfaces (map.css: #0a0a0a to #1e1e1e), so they need AA contrast on the
# lightest one, and stay apart from each other (OKLab distance x 100, pipeline/color.py).
EVENTS_SURFACE = "#1e1e1e"
EVENTS_MIN_CONTRAST = 4.5
EVENTS_MIN_DELTA_E = 8.0
# A word of a timing text: letters and digits, with an apostrophe inside ("Year's", "Year’s").
TIMING_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z0-9]+)*")


def timing_words(text: str) -> list[str]:
    """The words of a timing text in lower case, apostrophes dropped: "New Year's Eve" -> ["new", "years", "eve"],
    "end-of-season" -> ["end", "of", "season"]."""
    return [re.sub(r"['’]", "", w).lower() for w in TIMING_WORD_RE.findall(text or "")]


class EventsDefs(StrictModel):
    """Events and competitions (data/raw/events, ROADMAP item 22; docs/map/EVENTS.md)."""

    season: EventsSeason
    groups: list[EventsGroup] = Field(min_length=1)
    levels: list[EventsLabel] = Field(min_length=1)
    signup_methods: list[EventsLabel] = Field(min_length=1)
    venue_kinds: list[EventsLabel] = Field(min_length=1)
    abroad_groups: list[str] = Field(default_factory=list)
    format_max_chars: int = Field(default=160, ge=40, le=400)
    resort_match_km: float = Field(default=1.5, ge=0)
    month_chips: list[int] = Field(min_length=1)
    resort_panel_max: int = Field(default=3, ge=1, le=10)
    # Season words of a usual_timing text and the months they cover ("spring": [3, 4, 5]), for an event whose timing
    # names no month (pipeline/events.py timing_months). Keys are stored as their words in lower case.
    season_words: dict[str, list[int]] = Field(default_factory=dict)

    @field_validator("season_words")
    @classmethod
    def _season_words(cls, v: dict[str, list[int]]) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {}
        for phrase, months in v.items():
            key = " ".join(timing_words(phrase))
            if not key:
                raise ValueError(f"events.season_words: '{phrase}' has no words")
            if key in out:
                raise ValueError(f"events.season_words: '{phrase}' is listed twice")
            if not months or len(set(months)) != len(months) or any(not 1 <= m <= 12 for m in months):
                raise ValueError(f"events.season_words '{phrase}': give distinct month numbers 1 to 12")
            out[key] = list(months)
        return out

    @model_validator(mode="after")
    def _check(self) -> "EventsDefs":
        from .color import contrast
        for name, items in (("groups", self.groups), ("levels", self.levels), ("signup_methods", self.signup_methods),
                            ("venue_kinds", self.venue_kinds)):
            ids = [x.id for x in items]
            dup = sorted({i for i in ids if ids.count(i) > 1})
            if dup:
                raise ValueError(f"events.{name}: ids listed twice: {dup}")
        disc = [d.id for g in self.groups for d in g.disciplines]
        dup = sorted({i for i in disc if disc.count(i) > 1})
        if dup:
            raise ValueError(f"events.groups: discipline ids in two groups: {dup}")
        unknown = sorted(set(self.abroad_groups) - {g.id for g in self.groups})
        if unknown:
            raise ValueError(f"events.abroad_groups: unknown groups {unknown}")
        if len(set(self.month_chips)) != len(self.month_chips) or any(not 1 <= m <= 12 for m in self.month_chips):
            raise ValueError("events.month_chips: distinct month numbers 1 to 12")
        for g in self.groups:
            c = contrast(g.color, EVENTS_SURFACE)
            if c < EVENTS_MIN_CONTRAST:
                raise ValueError(f"events group {g.id}: color {g.color} has {c:.2f}:1 contrast on {EVENTS_SURFACE}; "
                                 f"needs {EVENTS_MIN_CONTRAST}:1")
        for i, a in enumerate(self.groups):
            for b in self.groups[i + 1:]:
                d = delta_e(a.color, b.color)
                if d < EVENTS_MIN_DELTA_E:
                    raise ValueError(f"events groups {a.id} and {b.id}: colors {a.color} and {b.color} are {d:.1f} apart "
                                     f"(OKLab x 100); keep them {EVENTS_MIN_DELTA_E} or more apart")
        return self

    def discipline_group(self) -> dict[str, str]:
        """Discipline id -> group id."""
        return {d.id: g.id for g in self.groups for d in g.disciplines}

    def ids(self, name: str) -> list[str]:
        return [x.id for x in getattr(self, name)]



class JetstreamEnso(StrictModel):
    index: Literal["RONI"] = "RONI"
    threshold: float = Field(gt=0)
    episode_min_seasons: int = Field(ge=1)
    season_value: Literal["DJF", "JFM", "FMA", "MAM", "NDJ", "OND"] = "DJF"
    strength: "JetstreamStrength"
    strength_min_seasons: int = Field(default=1, ge=1)


class JetstreamStrength(StrictModel):
    weak: float = Field(gt=0)
    moderate: float = Field(gt=0)
    strong: float = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> "JetstreamStrength":
        if not self.weak < self.moderate < self.strong:
            raise ValueError("jetstream.enso.strength: weak < moderate < strong")
        return self


class JetstreamAxis(StrictModel):
    lat_min: float
    lat_max: float
    min_speed_ms: float = Field(ge=0)
    min_prominence_ms: float = Field(ge=0)
    max_step_deg: float = Field(gt=0)
    min_length_deg: float = Field(ge=0)
    smooth_deg: float = Field(ge=0)


class JetstreamBand(StrictModel):
    fraction: float = Field(gt=0, lt=1)
    max_half_width_deg: float = Field(gt=0)
    taper_deg: float = Field(default=0, ge=0)
    taper_min_fraction: float = Field(default=0.3, ge=0, le=1)


class JetstreamOverflies(StrictModel):
    sample_deg: float = Field(gt=0, le=2)


class JetstreamSplit(StrictModel):
    min_seasons: int = Field(ge=1)
    min_mean_shift_deg: float = Field(gt=0)
    lon_west: float
    lon_east: float


class JetstreamDefs(StrictModel):
    """Jet stream layer (docs/map/JETSTREAM.md, pipeline/jetstream.py)."""

    season_label: str
    baseline_seasons: int = Field(ge=1)
    first_season: str = Field(pattern=r"^\d{4}/\d{2}$")
    enso: JetstreamEnso
    axis: JetstreamAxis
    band: JetstreamBand
    overflies: JetstreamOverflies
    split: JetstreamSplit
    colors: dict[str, str]
    method: str
    # Drop a branch whose band crosses no US state (the main branch always stays): a branch over the open Pacific or
    # Canada adds lines but no answer to "which states and mountains".
    drop_branches_without_states: bool = True

    @field_validator("colors")
    @classmethod
    def _colors(cls, v: dict[str, str]) -> dict[str, str]:
        for k, c in v.items():
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", c):
                raise ValueError(f"jetstream.colors.{k}: give a #rrggbb color")
        return v


class EnsoSnowGroup(StrictModel):
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    label: str = Field(min_length=1)
    phase: Literal["el_nino", "la_nina", "neutral"]
    strengths: Optional[list[Literal["weak", "moderate", "strong"]]] = None
    jet: Optional[str] = None


class EnsoSnowStation(StrictModel):
    max_distance_km: float = Field(gt=0)
    below_base_ft: float = Field(ge=0)
    above_summit_ft: float = Field(ge=0)
    min_day_share: float = Field(gt=0, le=1)
    min_winters: int = Field(ge=1)
    elements: list[Literal["SNOW", "WESD"]] = Field(min_length=1)
    wesd_min_gain_mm: float = Field(ge=0)


class EnsoSnowModel(StrictModel):
    min_mean_mm: float = Field(ge=0)


class EnsoSnowSignal(StrictModel):
    min_winters: int = Field(ge=1)
    median_pct: float = Field(ge=0)
    side_share: float = Field(gt=0.5, le=1)
    labels: dict[Literal["snowier", "leaner", "none"], str]


class EnsoSnowDefs(StrictModel):
    """El Niño and La Niña snow block (docs/map/ENSO_SNOW.md, pipeline/ensosnow.py)."""

    first_season: str = Field(pattern=r"^\d{4}/\d{2}$")
    groups: list[EnsoSnowGroup] = Field(min_length=1)
    station: EnsoSnowStation
    model: EnsoSnowModel
    min_winters: int = Field(ge=1)
    signal: EnsoSnowSignal
    percentiles: tuple[float, float]
    basis_labels: dict[Literal["snowfall", "snow_water", "model"], str]
    method: str

    @model_validator(mode="after")
    def _check(self) -> "EnsoSnowDefs":
        if not 0 <= self.percentiles[0] < self.percentiles[1] <= 100:
            raise ValueError("enso_snow.percentiles: two values, low < high, within 0..100")
        if set(self.signal.labels) != {"snowier", "leaner", "none"}:
            raise ValueError("enso_snow.signal.labels: give snowier, leaner and none")
        if len({g.id for g in self.groups}) != len(self.groups):
            raise ValueError("enso_snow.groups: ids must be unique")
        return self


class SnowkiteLabel(StrictModel):
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    label: str = Field(min_length=1)


class SnowkiteSurface(SnowkiteLabel):
    color: str = Field(pattern=HEX_COLOR)


class SnowkiteLimits(StrictModel):
    name_max_chars: int = Field(default=80, ge=20)
    text_max_chars: int = Field(default=240, ge=40)
    hazard_max_chars: int = Field(default=200, ge=40)
    hazards_max: int = Field(default=8, ge=1)
    access_field_max_chars: int = Field(default=160, ge=40)
    months_note_max_chars: int = Field(default=160, ge=20)
    summary_max_chars: int = Field(default=600, ge=80)


class SnowkiteOutlines(StrictModel):
    max_points: int = Field(default=60, ge=4)      # points in one ring
    max_rings: int = Field(default=12, ge=1)       # rings in one outline
    note_max_chars: int = Field(default=240, ge=40)


class SnowkiteVideo(StrictModel):
    """The video pins (data/raw/snowkite/videos_*.yaml): their color and limits. The pink stands apart from every
    other map color (tests/pipeline/test_snowkite.py checks it against each color in config and the map styles)."""

    color: str = Field(pattern=HEX_COLOR)
    label: str = Field(min_length=1)
    title_max_chars: int = Field(default=200, ge=40)
    place_max_chars: int = Field(default=100, ge=20)
    # A title with none of these words earns a warning: a video is listed only when it names snowkiting.
    title_words: list[str] = Field(min_length=1)

    @field_validator("title_words")
    @classmethod
    def _words(cls, v: list[str]) -> list[str]:
        return [w.strip().lower() for w in v if w.strip()]


class SnowkiteIdealList(SnowkiteLabel):
    color: str = Field(pattern=HEX_COLOR)
    shape: Literal["ring", "square", "triangle"]


class SnowkiteIdealMark(StrictModel):
    size_px: float = Field(default=15, ge=8, le=32)
    stroke_px: float = Field(default=2.4, ge=1, le=5)
    second_tier_scale: float = Field(default=0.78, ge=0.5, le=1)


class SnowkiteIdealWeights(StrictModel):
    """The most each input adds to a score; together they make 100."""

    wind: float = Field(gt=0)
    surface: float = Field(gt=0)
    terrain: float = Field(gt=0)
    access: float = Field(gt=0)
    season: float = Field(gt=0)

    @model_validator(mode="after")
    def _hundred(self) -> "SnowkiteIdealWeights":
        total = self.wind + self.surface + self.terrain + self.access + self.season
        if abs(total - 100) > 1e-6:
            raise ValueError(f"snowkite.ideal.weights: they add up to {total:g}; a score is out of 100")
        return self


class SnowkiteIdeal(StrictModel):
    """Ideal zones (ROADMAP item 25; docs/map/SNOWKITE.md "Ideal zones"): the build of the computed zones and their
    marks. A list color meets the contrast of every other snowkite color and stands apart from the other lists;
    SnowkiteDefs checks it against the surface colors and the video pink."""

    match_km: float = Field(default=8, gt=0, le=100)
    tiers: list[SnowkiteLabel] = Field(min_length=1, max_length=2)
    split_over_kb: float = Field(default=700, ge=0)
    outline_max_points: int = Field(default=40, ge=4)
    lists: list[SnowkiteIdealList] = Field(min_length=1)
    mark: SnowkiteIdealMark = Field(default_factory=SnowkiteIdealMark)
    weights: SnowkiteIdealWeights
    rider_kg: float = Field(default=80, gt=0)
    surfaces: list[SnowkiteLabel] = Field(min_length=1)
    bands: list[SnowkiteLabel] = Field(min_length=1)
    classes: list[SnowkiteLabel] = Field(min_length=1)
    sizes: list[SnowkiteLabel] = Field(min_length=1)
    wind_basis: list[SnowkiteLabel] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> "SnowkiteIdeal":
        from .color import contrast
        for name in ("tiers", "lists", "surfaces", "bands", "classes", "sizes", "wind_basis"):
            ids = [x.id for x in getattr(self, name)]
            dup = sorted({i for i in ids if ids.count(i) > 1})
            if dup:
                raise ValueError(f"snowkite.ideal.{name}: ids listed twice: {dup}")
        for i, a in enumerate(self.lists):
            c = contrast(a.color, EVENTS_SURFACE)
            if c < EVENTS_MIN_CONTRAST:
                raise ValueError(f"snowkite.ideal list {a.id}: color {a.color} has {c:.2f}:1 contrast on {EVENTS_SURFACE}; "
                                 f"needs {EVENTS_MIN_CONTRAST}:1")
            for b in self.lists[i + 1:]:
                d = delta_e(a.color, b.color)
                if d < EVENTS_MIN_DELTA_E:
                    raise ValueError(f"snowkite.ideal lists {a.id} and {b.id}: colors are {d:.1f} apart (OKLab x 100); "
                                     f"keep them {EVENTS_MIN_DELTA_E} or more apart")
        return self

    def labels(self, name: str) -> dict[str, str]:
        return {x.id: x.label for x in getattr(self, name)}


class SnowkiteBox(StrictModel):
    south: float = Field(ge=-90, le=90)
    north: float = Field(ge=-90, le=90)
    west: float = Field(ge=-180, le=180)
    east: float = Field(ge=-180, le=180)

    @model_validator(mode="after")
    def _order(self) -> "SnowkiteBox":
        if self.south >= self.north or self.west >= self.east:
            raise ValueError("a box runs south to north and west to east")
        return self

    def contains(self, lat: float, lon: float) -> bool:
        return self.south <= lat <= self.north and self.west <= lon <= self.east


class SnowkiteRegions(StrictModel):
    lower48: SnowkiteBox
    alaska: SnowkiteBox


class SnowkiteDefs(StrictModel):
    """Snowkite layer (data/raw/snowkite, ROADMAP item 24; docs/map/SNOWKITE.md)."""

    ideal: Optional[SnowkiteIdeal] = None   # ideal zones (ROADMAP item 25); None: no ideal build

    @model_validator(mode="after")
    def _ideal_colors(self) -> "SnowkiteDefs":
        """An ideal list color stands apart from every surface color and from the video pink."""
        for lst in (self.ideal.lists if self.ideal is not None else []):
            for name, color in [(f"surface {s.id}", s.color) for s in self.surfaces] + [("the video pin", self.video.color)]:
                d = delta_e(lst.color, color)
                if d < EVENTS_MIN_DELTA_E:
                    raise ValueError(f"snowkite.ideal list {lst.id}: color is {d:.1f} from {name} (OKLab x 100); "
                                     f"keep it {EVENTS_MIN_DELTA_E} or more apart")
        return self

    kinds: list[SnowkiteLabel] = Field(min_length=1)
    surfaces: list[SnowkiteSurface] = Field(min_length=1)
    month_order: list[int] = Field(min_length=12, max_length=12)
    limits: SnowkiteLimits = Field(default_factory=SnowkiteLimits)
    regions: SnowkiteRegions
    outlines: SnowkiteOutlines = Field(default_factory=SnowkiteOutlines)
    video: SnowkiteVideo
    source_words: list[str] = Field(min_length=1)
    event_discipline: str = "snowkiting"
    event_zone_km: float = Field(default=60, gt=0)
    # The terrain model's numbers (pipeline/snowkite_terrain.py reads them straight from the file) and the expedition rules.
    terrain: dict[str, Any] = Field(default_factory=dict)
    expeditions: dict[str, Any] = Field(default_factory=dict)

    @field_validator("source_words")
    @classmethod
    def _words(cls, v: list[str]) -> list[str]:
        return [w.strip().lower() for w in v if w.strip()]

    @model_validator(mode="after")
    def _check(self) -> "SnowkiteDefs":
        from .color import contrast
        from .schemas.snowkite import SURFACES, ZONE_KINDS
        for name, items in (("kinds", self.kinds), ("surfaces", self.surfaces)):
            ids = [x.id for x in items]
            dup = sorted({i for i in ids if ids.count(i) > 1})
            if dup:
                raise ValueError(f"snowkite.{name}: ids listed twice: {dup}")
        if sorted(x.id for x in self.kinds) != sorted(ZONE_KINDS):
            raise ValueError(f"snowkite.kinds: give exactly the zone kinds {list(ZONE_KINDS)}")
        if sorted(x.id for x in self.surfaces) != sorted(SURFACES):
            raise ValueError(f"snowkite.surfaces: give exactly the surfaces {list(SURFACES)}")
        if sorted(self.month_order) != list(range(1, 13)):
            raise ValueError("snowkite.month_order: every month 1 to 12 once")
        for s in self.surfaces:
            c = contrast(s.color, EVENTS_SURFACE)
            if c < EVENTS_MIN_CONTRAST:
                raise ValueError(f"snowkite surface {s.id}: color {s.color} has {c:.2f}:1 contrast on {EVENTS_SURFACE}; "
                                 f"needs {EVENTS_MIN_CONTRAST}:1")
        c = contrast(self.video.color, EVENTS_SURFACE)
        if c < EVENTS_MIN_CONTRAST:
            raise ValueError(f"snowkite.video: color {self.video.color} has {c:.2f}:1 contrast on {EVENTS_SURFACE}; needs {EVENTS_MIN_CONTRAST}:1")
        for s in self.surfaces:
            d = delta_e(self.video.color, s.color)
            if d < EVENTS_MIN_DELTA_E:
                raise ValueError(f"snowkite.video: color is {d:.1f} from surface {s.id} (OKLab x 100); keep it {EVENTS_MIN_DELTA_E} or more apart")
        for i, a in enumerate(self.surfaces):
            for b in self.surfaces[i + 1:]:
                d = delta_e(a.color, b.color)
                if d < EVENTS_MIN_DELTA_E:
                    raise ValueError(f"snowkite surfaces {a.id} and {b.id}: colors are {d:.1f} apart (OKLab x 100); "
                                     f"keep them {EVENTS_MIN_DELTA_E} or more apart")
        return self


class FreestyleSize(SnowkiteLabel):
    short: str = Field(min_length=1, max_length=3)   # the letters on the park mark


class FreestyleColors(StrictModel):
    park: str = Field(pattern=HEX_COLOR)
    offsnow: str = Field(pattern=HEX_COLOR)
    club: str = Field(pattern=HEX_COLOR)


class FreestyleLimits(StrictModel):
    name_max_chars: int = Field(default=80, ge=20)
    text_max_chars: int = Field(default=200, ge=40)
    summary_max_chars: int = Field(default=320, ge=80)
    fact_note_max_chars: int = Field(default=240, ge=40)
    note_max_chars: int = Field(default=400, ge=80)


class FreestyleDefs(StrictModel):
    """Freestyle layer (data/raw/freestyle, ROADMAP item 27; docs/map/FREESTYLE.md)."""

    difficulties: list[FreestyleSize] = Field(min_length=1)       # smallest first
    uphill_methods: list[SnowkiteLabel] = Field(min_length=1)
    quick_uphill: str = "rope_tow"                                 # the one tap uphill chip
    feature_styles: list[SnowkiteLabel] = Field(min_length=1)
    venue_kinds: list[SnowkiteLabel] = Field(min_length=1)
    club_kinds: list[SnowkiteLabel] = Field(min_length=1)
    club_disciplines: list[SnowkiteLabel] = Field(min_length=1)
    colors: FreestyleColors
    limits: FreestyleLimits = Field(default_factory=FreestyleLimits)
    regions: SnowkiteRegions
    event_disciplines: list[str] = Field(min_length=1)
    offsnow_km: float = Field(default=80, gt=0, le=500)
    offsnow_max: int = Field(default=8, ge=1)

    @model_validator(mode="after")
    def _check(self) -> "FreestyleDefs":
        from .color import contrast
        from .schemas.freestyle import CLUB_KINDS, DIFFICULTIES, FEATURE_STYLES, UPHILL_METHODS, VENUE_KINDS
        exact = (("difficulties", self.difficulties, DIFFICULTIES), ("uphill_methods", self.uphill_methods, UPHILL_METHODS),
                 ("feature_styles", self.feature_styles, FEATURE_STYLES), ("venue_kinds", self.venue_kinds, VENUE_KINDS),
                 ("club_kinds", self.club_kinds, CLUB_KINDS))
        for name, items, ids in exact + (("club_disciplines", self.club_disciplines, None),):
            got = [x.id for x in items]
            dup = sorted({i for i in got if got.count(i) > 1})
            if dup:
                raise ValueError(f"freestyle.{name}: ids listed twice: {dup}")
            if ids is not None and sorted(got) != sorted(ids):
                raise ValueError(f"freestyle.{name}: give exactly the ids {list(ids)}")
        if [x.id for x in self.difficulties] != list(DIFFICULTIES):
            raise ValueError(f"freestyle.difficulties: list them smallest first, as {list(DIFFICULTIES)}")
        if self.quick_uphill not in UPHILL_METHODS:
            raise ValueError(f"freestyle.quick_uphill: '{self.quick_uphill}' is no uphill method")
        if len(set(self.event_disciplines)) != len(self.event_disciplines):
            raise ValueError("freestyle.event_disciplines: a discipline is listed twice")
        colors = self.colors.model_dump()
        for k, c in colors.items():
            ratio = contrast(c, EVENTS_SURFACE)
            if ratio < EVENTS_MIN_CONTRAST:
                raise ValueError(f"freestyle.colors.{k}: {c} has {ratio:.2f}:1 contrast on {EVENTS_SURFACE}; "
                                 f"needs {EVENTS_MIN_CONTRAST}:1")
        keys = list(colors)
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                d = delta_e(colors[a], colors[b])
                if d < EVENTS_MIN_DELTA_E:
                    raise ValueError(f"freestyle.colors {a} and {b}: {d:.1f} apart (OKLab x 100); "
                                     f"keep them {EVENTS_MIN_DELTA_E} or more apart")
        return self

    def labels(self, name: str) -> dict[str, str]:
        return {x.id: x.label for x in getattr(self, name)}


class Definitions(StrictModel):
    version: int
    snow: SnowDefs
    density: DensityDefs
    season: SeasonDefs
    display: DisplayDefs
    reports: ReportDefs
    staleness: StalenessDefs
    operator_scale: OperatorScaleDefs
    access: AccessDefs
    submissions: SubmissionsDefs = Field(default_factory=SubmissionsDefs)
    matching: MatchingDefs
    openskimap: OpenSkiMapDefs
    ownership: OwnershipDefs = Field(default_factory=OwnershipDefs)
    professionalism: ProfessionalismDefs
    lucrativeness: LucrativenessDefs
    career: CareerDefs
    rent: RentDefs
    transit: TransitDefs
    routing: RoutingDefs
    trailmap: TrailmapDefs
    heat: HeatDefs
    webcams: WebcamDefs = Field(default_factory=WebcamDefs)
    jobs: JobsDefs = Field(default_factory=JobsDefs)
    passes: PassesDefs = Field(default_factory=PassesDefs)
    housing_search: HousingSearchDefs = Field(default_factory=HousingSearchDefs)
    events: Optional[EventsDefs] = None   # Events and competitions (ROADMAP item 22)
    jetstream: Optional[JetstreamDefs] = None   # Jet stream layer (docs/map/JETSTREAM.md)
    snowkite: Optional[SnowkiteDefs] = None   # Snowkite layer (docs/map/SNOWKITE.md)
    freestyle: Optional[FreestyleDefs] = None   # Freestyle layer (docs/map/FREESTYLE.md)
    enso_snow: Optional[EnsoSnowDefs] = None   # El Niño and La Niña snow block (docs/map/ENSO_SNOW.md)
    # Phase 3 climate ETL block; validated by pipeline/climate/definitions.py.
    climate: Optional[dict[str, Any]] = None

    @model_validator(mode="after")
    def _freestyle_events(self) -> "Definitions":
        """The freestyle layer's event disciplines are disciplines of the events config."""
        if self.freestyle is not None and self.events is not None:
            known = set(self.events.discipline_group())
            bad = [d for d in self.freestyle.event_disciplines if d not in known]
            if bad:
                raise ValueError(f"freestyle.event_disciplines: {bad} are no disciplines of events.groups")
        return self


# ------------------------------------------------------------------- clusters
class MembershipRule(StrictModel):
    tier_b_radius_km: float = Field(gt=0)
    require_state_match: bool = True
    fallback_id_prefix: Slug = "other"
    fallback_name_prefix: str = "Other"


class PolygonRule(StrictModel):
    buffer_km: float = Field(gt=0)
    arc_segments: int = Field(ge=8)
    coordinate_decimals: int = Field(ge=3, le=7)


class ClusterDef(StrictModel):
    id: Slug
    name: str = Field(min_length=1)
    states: list[StateCode] = Field(min_length=1)
    polygon: Optional[Geometry] = None
    sources: list[Slug] = Field(default_factory=list)


class ClustersConfig(StrictModel):
    version: int
    membership: MembershipRule
    polygon: PolygonRule
    clusters: list[ClusterDef] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> "ClustersConfig":
        ids = [c.id for c in self.clusters]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate cluster ids: {dupes}")
        prefix = self.membership.fallback_id_prefix + "-"
        clash = [i for i in ids if i.startswith(prefix)]
        if clash:
            raise ValueError(f"cluster ids may not use the fallback prefix '{prefix}': {clash}")
        return self

    def by_id(self) -> dict[str, ClusterDef]:
        return {c.id: c for c in self.clusters}


class Config(StrictModel):
    definitions: Definitions
    clusters: ClustersConfig


def _load_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping at the top level")
    return data


def load_definitions(path: Path) -> Definitions:
    return Definitions.model_validate(_load_yaml(path))


def load_clusters(path: Path) -> ClustersConfig:
    return ClustersConfig.model_validate(_load_yaml(path))


def load_config(config_dir: Path | None = None) -> Config:
    config_dir = config_dir or REPO_ROOT / "config"
    return Config(
        definitions=load_definitions(config_dir / "definitions.yaml"),
        clusters=load_clusters(config_dir / "clusters.yaml"),
    )
