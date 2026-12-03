"""Freestyle layer: data/raw/freestyle/*.yaml (contract: docs/map/FREESTYLE.md; ROADMAP item 27).

One file per research lane lists its sources and its records: terrain parks (``parks``), off snow progression venues
(``venues``) and freeski and snowboard clubs and teams (``clubs``). Every displayed value is a cited block (source_id,
as_of, confidence); a value no source gives is null or left out. Every field but ``id``, ``resort_id`` and ``name`` of
a park is optional. Text limits, the coordinate boxes and the vocabulary labels live in config/definitions.yaml
``freestyle`` and are checked by pipeline/freestyle.py, which also runs every check that needs another file or the
build (unique ids across files, resort ids, sources used).
"""
from __future__ import annotations

import datetime as dt
from typing import Literal, Optional, Union

from pydantic import Field, ValidationInfo, field_validator, model_validator

from .common import Slug, Source, StateCode, StrictModel, check_source_ref
from .events import Cited, SourcedText, SourcedUrl, _clean, _http_url, _null_values

Scope = Literal["park", "resort"]
Difficulty = Literal["extra_small", "small", "medium", "large", "extra_large", "pro"]
DIFFICULTIES: tuple[str, ...] = Difficulty.__args__  # type: ignore[attr-defined]   # smallest first
UphillMethod = Literal["chairlift", "rope_tow", "t_bar", "j_bar", "platter", "magic_carpet", "gondola", "hike", "mixed"]
UPHILL_METHODS: tuple[str, ...] = UphillMethod.__args__  # type: ignore[attr-defined]
FeatureStyle = Literal["slopestyle", "streetstyle", "jib", "big_air", "halfpipe", "boardercross", "natural", "transition"]
FEATURE_STYLES: tuple[str, ...] = FeatureStyle.__args__  # type: ignore[attr-defined]
VenueKind = Literal["trampoline", "foam_pit", "airbag", "dry_slope", "water_ramp", "indoor_snow", "indoor_ramps",
                    "skatepark", "gymnastics"]
VENUE_KINDS: tuple[str, ...] = VenueKind.__args__  # type: ignore[attr-defined]
ClubKind = Literal["club", "team", "academy", "college_team", "shop_team"]
CLUB_KINDS: tuple[str, ...] = ClubKind.__args__  # type: ignore[attr-defined]
Precision = Literal["venue", "town"]
OverviewStatus = Literal["draft", "reviewed"]
VocabId = Field(pattern=r"^[a-z][a-z0-9_]*$")

# Cited blocks with a `value`: a null value reads as the block left out.
PARK_VALUE_KEYS = ("theme", "difficulty", "halfpipe", "jump_shape", "feature_style", "limits", "insurance", "park_pass",
                   "night", "website")
PARK_CITED_KEYS = ("theme", "difficulty", "size", "halfpipe", "uphill", "jump_shape", "feature_style", "limits",
                   "insurance", "park_pass", "builder", "night", "website")
SIZE_COUNTS = ("features", "acres", "length_ft", "jumps", "rails")


def _unique(v: list, what: str) -> list:
    if len(set(v)) != len(v):
        raise ValueError(f"a {what} is listed twice")
    return v


def _text(v):
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValueError("expected text")
    return _clean(v)


class DifficultyBlock(Cited):
    """The size labels the resort gives the park's features."""

    value: list[Difficulty] = Field(min_length=1)

    @field_validator("value")
    @classmethod
    def _labels(cls, v: list[str]) -> list[str]:
        return _unique(v, "size label")


class StyleBlock(Cited):
    value: list[FeatureStyle] = Field(min_length=1)

    @field_validator("value")
    @classmethod
    def _styles(cls, v: list[str]) -> list[str]:
        return _unique(v, "feature style")


class SizeBlock(Cited):
    """Counts a source states, as one block with one source. Every count is optional; the note may stand alone."""

    features: Optional[int] = Field(default=None, ge=0, le=2000)
    acres: Optional[float] = Field(default=None, gt=0, le=5000)
    length_ft: Optional[int] = Field(default=None, gt=0, le=30000)
    jumps: Optional[int] = Field(default=None, ge=0, le=500)
    rails: Optional[int] = Field(default=None, ge=0, le=1000)

    @field_validator("features", "length_ft", "jumps", "rails", mode="before")
    @classmethod
    def _whole(cls, v):
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or float(v) != int(v):
            raise ValueError("expected a whole number")
        return int(v)

    @field_validator("acres", mode="before")
    @classmethod
    def _number(cls, v):
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("expected a number of acres")
        return v

    def has_value(self) -> bool:
        return any(getattr(self, k) is not None for k in SIZE_COUNTS) or bool(self.note)


class UphillBlock(Cited):
    """How riders get back up: the method, the lift's name and what a source says about laps."""

    method: Optional[UphillMethod] = None
    name: Optional[str] = None
    lap_note: Optional[str] = None

    @field_validator("name", "lap_note", mode="before")
    @classmethod
    def _texts(cls, v):
        return _text(v)

    def has_value(self) -> bool:
        return bool(self.method or self.name or self.lap_note)


class BuilderBlock(Cited):
    """The park building company or crew: an organization, never a person."""

    name: str = Field(min_length=1)
    url: Optional[str] = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = _clean(v)
        if not v:
            raise ValueError("name is empty")
        return v

    @field_validator("url")
    @classmethod
    def _url(cls, v: Optional[str]) -> Optional[str]:
        return _http_url(v) if v else None


class NightBlock(Cited):
    value: bool

    @field_validator("value", mode="before")
    @classmethod
    def _bool(cls, v):
        if not isinstance(v, bool):
            raise ValueError("expected true or false")
        return v


class Overview(StrictModel):
    """The cultural overview: editorial text drafted from the cited sources. Only `reviewed` renders."""

    status: OverviewStatus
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
        return _unique(v, "source")


class ParkIn(StrictModel):
    id: Slug
    resort_id: Slug
    name: str = Field(min_length=1)
    scope: Scope = "park"     # resort: counts and facts a source gives for all of the resort's parks together
    theme: Optional[SourcedText] = None
    difficulty: Optional[DifficultyBlock] = None
    size: Optional[SizeBlock] = None
    halfpipe: Optional[SourcedText] = None
    uphill: Optional[UphillBlock] = None
    jump_shape: Optional[SourcedText] = None
    feature_style: Optional[StyleBlock] = None
    limits: Optional[SourcedText] = None       # a limit, removal or closure the operator states
    insurance: Optional[SourcedText] = None    # only when the source itself ties a limit to liability or insurance
    park_pass: Optional[SourcedText] = None
    builder: Optional[BuilderBlock] = None
    night: Optional[NightBlock] = None
    website: Optional[SourcedUrl] = None
    overview: Optional[Overview] = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean(v) or v

    @field_validator("scope", mode="before")
    @classmethod
    def _scope(cls, v):
        return "park" if v is None else v

    @model_validator(mode="before")
    @classmethod
    def _empty(cls, data):
        """A cited block that holds nothing reads as left out: a null value, an empty list, a size with no count and
        no note, an uphill with no method, name or lap note, a builder with no name."""
        data = _null_values(data, PARK_VALUE_KEYS)
        if not isinstance(data, dict):
            return data
        for k in ("difficulty", "feature_style"):
            if isinstance(data.get(k), dict) and data[k].get("value") == []:
                data[k] = None
        b = data.get("size")
        if isinstance(b, dict) and all(b.get(k) is None for k in SIZE_COUNTS) and not b.get("note"):
            data["size"] = None
        b = data.get("uphill")
        if isinstance(b, dict) and not any(b.get(k) for k in ("method", "name", "lap_note")):
            data["uphill"] = None
        b = data.get("builder")
        if isinstance(b, dict) and not b.get("name"):
            data["builder"] = None
        return data

    def cited(self) -> list[Cited]:
        """Every cited block of the park, for the source checks."""
        return [getattr(self, k) for k in PARK_CITED_KEYS if getattr(self, k) is not None]

    def source_ids(self) -> set[str]:
        ids = {c.source_id for c in self.cited()}
        if self.overview is not None:
            ids.update(self.overview.source_ids)
        return ids


class VenueLocation(Cited):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    precision: Precision


def _null_location(data):
    """A location with no coordinates reads as left out."""
    if isinstance(data, dict) and isinstance(data.get("location"), dict) and data["location"].get("lat") is None \
            and data["location"].get("lon") is None:
        data = dict(data)
        data["location"] = None
    return data


def _note_list(data):
    """`note` holds sourced facts worth showing: one cited block or a list of them. `more`, the field's first name,
    reads the same. Blocks with a null value are left out."""
    if isinstance(data, dict) and ("note" in data or "more" in data):
        data = dict(data)
        blocks: list = []
        for key in ("note", "more"):
            m = data.pop(key, None)
            m = [] if m is None else [m] if isinstance(m, dict) else m
            if not isinstance(m, list):
                raise ValueError(f"{key}: expected a cited block or a list of cited blocks")
            blocks += [b for b in m if not (isinstance(b, dict) and "value" in b and b["value"] is None)]
        data["note"] = blocks
    return data


class VenueIn(StrictModel):
    """An off snow progression venue: a trampoline or foam pit gym, an airbag, a dry slope, a water ramp, indoor snow,
    or a skatepark a source ties to ski or snowboard training. It sits at a resort of the build (resort_id) or at its
    own sourced point (location)."""

    id: Slug
    name: str = Field(min_length=1)
    resort_id: Optional[Slug] = None
    kind: list[VenueKind] = Field(min_length=1)
    state: StateCode
    town: Optional[str] = None
    location: Optional[VenueLocation] = None
    programs: Optional[SourcedText] = None
    note: list[SourcedText] = Field(default_factory=list)   # sourced facts worth showing about the venue (one block or a list)
    serves_resorts: list[Slug] = Field(default_factory=list)
    website: Optional[SourcedUrl] = None

    @field_validator("name", "town")
    @classmethod
    def _texts(cls, v: Optional[str]) -> Optional[str]:
        return _clean(v)

    @field_validator("kind", mode="before")
    @classmethod
    def _kind_list(cls, v):
        return [v] if isinstance(v, str) else v

    @field_validator("kind")
    @classmethod
    def _kinds(cls, v: list[str]) -> list[str]:
        return _unique(v, "kind")

    @field_validator("serves_resorts", mode="before")
    @classmethod
    def _lists(cls, v):
        return [] if v is None else v

    @field_validator("serves_resorts")
    @classmethod
    def _serves(cls, v: list[str]) -> list[str]:
        return _unique(v, "resort")

    @model_validator(mode="before")
    @classmethod
    def _empty(cls, data):
        return _note_list(_null_location(_null_values(data, ("programs", "website"))))

    @model_validator(mode="after")
    def _place(self) -> "VenueIn":
        if self.resort_id is None and self.location is None:
            raise ValueError("give resort_id (a resort of the build) or a sourced location")
        return self

    def cited(self) -> list[Cited]:
        return [b for b in (self.location, self.programs, *self.note, self.website) if b is not None]

    def source_ids(self) -> set[str]:
        return {c.source_id for c in self.cited()}


class ClubIn(StrictModel):
    """A freeski or snowboard club, team or academy: an organization, never a person. Its home hills are resorts of
    the build (resort_ids); a club with none gives a sourced location."""

    id: Slug
    name: str = Field(min_length=1)
    kind: ClubKind
    disciplines: list[str] = Field(default_factory=list)
    resort_ids: list[Slug] = Field(default_factory=list)
    state: Optional[StateCode] = None
    town: Optional[str] = None
    location: Optional[VenueLocation] = None
    ages: Optional[SourcedText] = None
    sanctioning: Optional[SourcedText] = None
    note: list[SourcedText] = Field(default_factory=list)   # sourced facts worth showing about the club (one block or a list)
    website: Optional[SourcedUrl] = None

    @field_validator("name", "town")
    @classmethod
    def _texts(cls, v: Optional[str]) -> Optional[str]:
        return _clean(v)

    @field_validator("disciplines", "resort_ids", mode="before")
    @classmethod
    def _lists(cls, v):
        return [] if v is None else v

    @field_validator("disciplines")
    @classmethod
    def _disciplines(cls, v: list[str]) -> list[str]:
        import re
        for d in v:
            if not isinstance(d, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", d):
                raise ValueError(f"discipline ids are lowercase words joined by underscores, got {d!r}")
        return _unique(v, "discipline")

    @field_validator("resort_ids")
    @classmethod
    def _resorts(cls, v: list[str]) -> list[str]:
        return _unique(v, "resort")

    @model_validator(mode="before")
    @classmethod
    def _empty(cls, data):
        return _note_list(_null_location(_null_values(data, ("ages", "sanctioning", "website"))))

    @model_validator(mode="after")
    def _place(self) -> "ClubIn":
        if not self.resort_ids and self.location is None:
            raise ValueError("give at least one home hill in resort_ids, or a sourced location")
        if self.location is not None and self.state is None:
            raise ValueError("a club with a location needs its state")
        return self

    def cited(self) -> list[Cited]:
        return [b for b in (self.location, self.ages, self.sanctioning, *self.note, self.website) if b is not None]

    def source_ids(self) -> set[str]:
        return {c.source_id for c in self.cited()}


class FreestyleBatch(StrictModel):
    """One lane file. It may hold parks, venues and clubs; the file name says which the lane researched."""

    batch: str = Field(pattern=r"^freestyle-[a-z0-9]+(?:[-_][a-z0-9]+)*$")
    researched_date: dt.date
    note: Optional[str] = None
    sources: list[Source] = Field(default_factory=list)
    parks: list[ParkIn] = Field(default_factory=list)
    venues: list[VenueIn] = Field(default_factory=list)
    clubs: list[ClubIn] = Field(default_factory=list)

    @field_validator("sources", "parks", "venues", "clubs", mode="before")
    @classmethod
    def _lists(cls, v):
        return [] if v is None else v


Record = Union[ParkIn, VenueIn, ClubIn]
