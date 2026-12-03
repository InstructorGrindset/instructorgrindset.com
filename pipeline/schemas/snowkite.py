"""Snowkite zones: data/raw/snowkite/zones_<lane>.yaml (contract: docs/map/SNOWKITE.md; ROADMAP item 24).

One file per research lane lists its sources and its zones. Every displayed value is a cited block (source_id, as_of,
confidence); a value no source gives is null. Text limits, the coordinate boxes and the vocabulary labels live in
config/definitions.yaml ``snowkite`` and are checked by pipeline/snowkite.py, which also runs every check that needs
another file or the build (unique ids across files, event ids, sources used).
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from .common import Confidence, Slug, Source, StateCode, StrictModel, check_source_ref
from .events import Cited, SourcedText, SourcedUrl, _clean, _null_values

ZoneKind = Literal["lake", "reservoir", "plateau", "valley", "glacier", "prairie", "dunes", "alpine_basin", "river",
                   "other"]
ZONE_KINDS: tuple[str, ...] = ZoneKind.__args__  # type: ignore[attr-defined]
Surface = Literal["frozen_lake", "open_snowfield", "glacier", "alpine_basin", "prairie", "frozen_river", "dunes_snow"]
SURFACES: tuple[str, ...] = Surface.__args__  # type: ignore[attr-defined]
ZoneStatus = Literal["established", "candidate"]
Precision = Literal["spot", "area", "region"]
ReportStatus = Literal["draft", "reviewed"]

CITED_KEYS = ("elevation_ft", "months", "wind", "snow_ice", "terrain", "website", "access")


class Location(Cited):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    precision: Precision


class Elevation(Cited):
    value: int = Field(ge=-300, le=20500)

    @field_validator("value", mode="before")
    @classmethod
    def _int(cls, v):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("expected a number of feet")
        if float(v) != int(v):
            raise ValueError("give whole feet")
        return int(v)


class Months(Cited):
    """The months a zone is usable, 1 to 12; the note says how a source words the season."""

    value: list[int] = Field(min_length=1, max_length=12)

    @field_validator("value")
    @classmethod
    def _months(cls, v: list[int]) -> list[int]:
        if any(isinstance(m, bool) or not 1 <= m <= 12 for m in v):
            raise ValueError("months are numbers 1 to 12")
        if len(set(v)) != len(v):
            raise ValueError("a month is listed twice")
        return v


class Access(Cited):
    """Road, parking, fees and permit as one block with one source. Every field is optional; one at least is set."""

    road: Optional[str] = None
    parking: Optional[str] = None
    fees: Optional[str] = None
    permit: Optional[str] = None

    @field_validator("road", "parking", "fees", "permit", mode="before")
    @classmethod
    def _text(cls, v):
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("expected text")
        return _clean(v)

    @model_validator(mode="after")
    def _some(self) -> "Access":
        if not any((self.road, self.parking, self.fees, self.permit)):
            raise ValueError("access gives none of road, parking, fees and permit; leave it null instead")
        return self


class Report(StrictModel):
    """The zone report's summary: editorial text drafted from the cited sources. Only `reviewed` renders."""

    status: ReportStatus
    summary: str = Field(min_length=1)
    source_ids: list[Slug] = Field(min_length=1)
    reviewed_date: Optional[dt.date] = None   # set by python -m pipeline.review apply
    review_note: Optional[str] = None         # the owner's note from a review (pipeline/review.py)

    @field_validator("summary")
    @classmethod
    def _summary(cls, v: str) -> str:
        v = _clean(v)
        if not v:
            raise ValueError("summary is empty")
        return v

    @field_validator("source_ids")
    @classmethod
    def _sources(cls, v: list[str], info: ValidationInfo) -> list[str]:
        for s in v:
            check_source_ref(s, info)
        if len(set(v)) != len(v):
            raise ValueError("a source is listed twice")
        return v


class ZoneIn(StrictModel):
    id: Slug
    name: str = Field(min_length=1)
    status: ZoneStatus
    kind: ZoneKind
    state: StateCode
    location: Optional[Location] = None    # null: no map point yet (the zone lists, searches and reports, no marker)
    elevation_ft: Optional[Elevation] = None
    surface: list[Surface] = Field(default_factory=list)
    months: Optional[Months] = None
    wind: Optional[SourcedText] = None
    snow_ice: Optional[SourcedText] = None
    terrain: Optional[SourcedText] = None
    hazards: list[SourcedText] = Field(default_factory=list)
    access: Optional[Access] = None
    website: Optional[SourcedUrl] = None
    events: list[Slug] = Field(default_factory=list)
    report: Optional[Report] = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean(v) or v

    @field_validator("surface")
    @classmethod
    def _surface(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("a surface is listed twice")
        return v

    @field_validator("hazards", "events", "surface", mode="before")
    @classmethod
    def _lists(cls, v):
        return [] if v is None else v

    @field_validator("events")
    @classmethod
    def _events(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("an event id is listed twice")
        return v

    @model_validator(mode="before")
    @classmethod
    def _empty(cls, data):
        return _null_values(data, CITED_KEYS)

    def cited(self) -> list[Cited]:
        """Every cited block of the zone, for the source checks."""
        out: list[Cited] = [self.location] if self.location is not None else []
        for k in ("elevation_ft", "months", "wind", "snow_ice", "terrain", "access", "website"):
            if getattr(self, k) is not None:
                out.append(getattr(self, k))
        out.extend(self.hazards)
        return out

    def source_ids(self) -> set[str]:
        """The sources a zone cites: its cited blocks and the sources of its report."""
        ids = {c.source_id for c in self.cited()}
        if self.report is not None:
            ids.update(self.report.source_ids)
        return ids


class ZonesBatch(StrictModel):
    batch: str = Field(pattern=r"^snowkite-zones-[a-z0-9]+(?:[-_][a-z0-9]+)*$")
    researched_date: dt.date
    sources: list[Source] = Field(default_factory=list)
    zones: list[ZoneIn] = Field(default_factory=list)

    @field_validator("zones", mode="before")
    @classmethod
    def _lists(cls, v):
        return [] if v is None else v


OutlineMethod = Literal["lake", "open_patch", "none"]


class OutlineIn(StrictModel):
    """One zone's outline in data/raw/snowkite/terrain/zone_outlines.json: rings of [lon, lat] traced from land cover
    and elevation data (`none`: nothing traced, the zone keeps its mark). Point and ring limits and the coordinate
    boxes are config (snowkite.outlines, snowkite.regions), checked by pipeline/snowkite.py."""

    method: OutlineMethod
    rings: list[list[tuple[float, float]]] = Field(default_factory=list)
    acres: Optional[float] = Field(default=None, gt=0)
    note: Optional[str] = None

    @field_validator("rings", mode="before")
    @classmethod
    def _rings(cls, v):
        return [] if v is None else v

    @field_validator("note")
    @classmethod
    def _note(cls, v: Optional[str]) -> Optional[str]:
        return _clean(v)

    @model_validator(mode="after")
    def _shape(self) -> "OutlineIn":
        if self.method == "none":
            if self.rings or self.acres is not None:
                raise ValueError("method none has no rings and no acres")
            return self
        if not self.rings:
            raise ValueError(f"method {self.method} needs at least one ring")
        if self.acres is None:
            raise ValueError(f"method {self.method} needs acres")
        for i, ring in enumerate(self.rings):
            if len(ring) < 3:
                raise ValueError(f"ring {i} has {len(ring)} points; a ring needs 3 or more")
        return self


class OutlinesFile(StrictModel):
    source_ids: list[Slug] = Field(min_length=1)
    as_of: dt.date
    confidence: Literal["estimated"]
    note: Optional[str] = None            # the generator's own notes on the run; not shown
    counts: Optional[dict[str, Any]] = None   # the generator's counts; not shown
    outlines: dict[Slug, OutlineIn] = Field(default_factory=dict)

    @field_validator("source_ids")
    @classmethod
    def _sources(cls, v: list[str], info: ValidationInfo) -> list[str]:
        for s in v:
            check_source_ref(s, info)
        if len(set(v)) != len(v):
            raise ValueError("a source is listed twice")
        return v


# ---------------------------------------------------------------- videos (data/raw/snowkite/videos_<lane>.yaml)

VIDEO_ID_RE = r"[A-Za-z0-9_-]{11}"


class VideoLocation(Location):
    """The point of the place a video names, from a source (Wikipedia coordinates), never guessed."""


class VideoIn(StrictModel):
    """One YouTube video found by the scan. Titles are kept as shown; no channel or person is recorded (an unknown
    key such as `channel` is an error). The map shows a pin and a link, never a player."""

    id: str = Field(pattern=rf"^yt-{VIDEO_ID_RE}$")
    url: str
    title: str = Field(min_length=1)
    place: str = Field(min_length=1)
    state: StateCode
    zone_id: Optional[Slug] = None
    location: Optional[VideoLocation] = None
    year: Optional[int] = Field(default=None, ge=1995, le=2035)
    accessed_date: dt.date
    confidence: Confidence = "estimated"
    note: Optional[str] = None

    @field_validator("title", "place", "note")
    @classmethod
    def _text(cls, v: Optional[str]) -> Optional[str]:
        return _clean(v)

    @field_validator("url")
    @classmethod
    def _watch_url(cls, v: str) -> str:
        v = (v or "").strip()
        if not re.fullmatch(rf"https://(www\.)?youtube\.com/watch\?v={VIDEO_ID_RE}", v):
            raise ValueError("url must be https://www.youtube.com/watch?v=<11 character video id> and nothing else")
        return v

    @model_validator(mode="before")
    @classmethod
    def _empty(cls, data):
        if isinstance(data, dict) and isinstance(data.get("location"), dict) and data["location"].get("lat") is None \
                and data["location"].get("lon") is None:
            data = dict(data)
            data["location"] = None
        return data

    @model_validator(mode="after")
    def _id_matches(self) -> "VideoIn":
        if self.url.rsplit("v=", 1)[-1] != self.id[3:]:
            raise ValueError(f"id {self.id} does not match the video id in the url")
        return self


class VideosBatch(StrictModel):
    batch: str = Field(pattern=r"^snowkite-videos-[a-z0-9]+(?:[-_][a-z0-9]+)*$")
    researched_date: dt.date
    sources: list[Source] = Field(default_factory=list)
    videos: list[VideoIn] = Field(default_factory=list)

    @field_validator("videos", mode="before")
    @classmethod
    def _lists(cls, v):
        return [] if v is None else v


# ---------------------------------------------------------------- ideal zones (data/raw/snowkite/terrain/groups_<region>.json)

COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
Share = Annotated[float, Field(ge=0, le=1)]
# A kite size for one month: [smallest, largest] in square metres, a text for wind too light to size, or null.
KiteSize = Union[tuple[float, float], str, None]


class GroupModel(BaseModel):
    """Base of the terrain file models. pipeline/snowkite_terrain.py writes these files and another run may add
    fields, so an unknown key is ignored. Every key the build reads is required: a file without it fails the build."""

    model_config = ConfigDict(extra="ignore")


class IdealListEntry(GroupModel):
    score: float = Field(ge=0, le=100)
    rank: int = Field(ge=1)
    tier: Optional[str]            # outstanding | good | null (ranked, below the tiers)


class IdealScore(GroupModel):
    total: float = Field(ge=0, le=100)
    wind: float = Field(ge=0)
    surface: float = Field(ge=0)
    terrain: float = Field(ge=0)
    access: float = Field(ge=0)
    season: float = Field(ge=0)
    freeride_terrain: Optional[float] = Field(ge=0)


class IdealFace(GroupModel):
    relief_m: float = Field(gt=0)
    upslope_share: Share
    aspect: Literal[COMPASS]  # type: ignore[valid-type]
    slope_deg: float = Field(ge=0, le=90)


class IdealStation(GroupModel):
    name: str = Field(min_length=1)
    km: float = Field(ge=0)
    stations: Optional[int] = Field(default=None, ge=1)


class IdealWind(GroupModel):
    usable: list[Optional[Share]]
    from_: list[Optional[Literal[COMPASS]]] = Field(alias="from")  # type: ignore[valid-type]


class IdealKite(GroupModel):
    flat: list[KiteSize]
    on_slope: Optional[list[KiteSize]]


class IdealAccess(GroupModel):
    road_km: float = Field(ge=0)
    airport: Optional[str]
    airport_km: Optional[float] = Field(ge=0)


class IdealLandNote(GroupModel):
    unit: str = Field(min_length=1)
    type: Optional[str] = None
    relation: Literal["inside", "near"]
    km: float = Field(ge=0)


class IdealZoneIn(GroupModel):
    """One computed zone. Records inherit as_of, confidence and source_ids from the file header."""

    id: Slug
    name: str = Field(min_length=1)
    state: StateCode
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    lists: dict[str, IdealListEntry] = Field(min_length=1)
    score: IdealScore
    acres: float = Field(gt=0)
    expanse_acres: float = Field(gt=0)
    size: Optional[str]
    surface: str
    band: str
    classes: list[str]
    elev_m: tuple[float, float, float]
    freeride_face: Optional[IdealFace]
    season: list[int]
    prevailing: Optional[Literal[COMPASS]]  # type: ignore[valid-type]
    wind_basis: str
    station: Optional[IdealStation]
    wind: IdealWind
    kite_m2: IdealKite
    access: IdealAccess
    land_note: Optional[IdealLandNote]
    outline: list[tuple[float, float]] = Field(min_length=3)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean(v) or v

    @field_validator("season")
    @classmethod
    def _season(cls, v: list[int]) -> list[int]:
        if any(isinstance(m, bool) or not 1 <= m <= 12 for m in v) or len(set(v)) != len(v):
            raise ValueError("season months are numbers 1 to 12, each once")
        return v


class GroupsFile(GroupModel):
    region: str = Field(min_length=1)
    as_of: dt.date
    confidence: Literal["estimated"]
    source_ids: list[Slug] = Field(min_length=1)
    months: list[int] = Field(min_length=1, max_length=12)
    lists: dict[str, dict[str, Any]]      # per list: ranked (the zones of the region in the list), kept, tier counts
    groups: list[IdealZoneIn]

    @field_validator("source_ids")
    @classmethod
    def _sources(cls, v: list[str], info: ValidationInfo) -> list[str]:
        for s in v:
            check_source_ref(s, info)
        if len(set(v)) != len(v):
            raise ValueError("a source is listed twice")
        return v

    @field_validator("months")
    @classmethod
    def _months(cls, v: list[int]) -> list[int]:
        if any(isinstance(m, bool) or not 1 <= m <= 12 for m in v) or len(set(v)) != len(v):
            raise ValueError("months are numbers 1 to 12, each once")
        return v
