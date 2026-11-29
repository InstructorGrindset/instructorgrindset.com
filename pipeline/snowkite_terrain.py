"""Open snowkite ground inside the promising ERA5 cells, and the zones it forms (docs/map/SNOWKITE.md, phase 25).

ERA5 says where wind, snow and lake ice are reliable on a grid of about 31 km. It cannot see terrain or trees, and
its 10 m wind is far too calm on mountain plateaus. This module looks inside each promising cell at about 100 to
170 m, measures the open, low angle, treeless ground a kiter could use, gives each patch its own wind, and joins the
patches into zones with a score. Everything here is our own deduction from public rasters: every number is a model
estimate (``confidence: estimated``) and every threshold sits in ``SNOWKITE_TERRAIN`` below with its reasoning.

Data route (each source allows small reads over large areas):

* Elevation: AWS Terrain Tiles, terrarium PNG, read with the project's own PNG reader (pipeline/png.py) as
  pipeline/terrain.py does. Zoom 10 south of 56 N (pixels of 100 to 130 m) and zoom 9 north of it (105 to 170 m).
  Zoom 7 (about 1 km) gives the surroundings of a patch out to 25 km.
* Land cover: ESA WorldCover 2021 v200 (10 m cloud optimized GeoTIFF, 3 degree files). The reader parses the TIFF
  directory itself and fetches overview 3 (80 m pixels, about 5 MB per file) with one HTTP range request. Each
  terrain pixel gets the share of each class among the overview pixels inside it. WorldCover defines tree cover as
  10 percent canopy or more.
* Climate: the monthly ERA5 surface extract (10 m wind, gust, snow, lake ice; pipeline/climate/era5_surface.py)
  and the free air winds at 850 to 600 hPa over high terrain (pipeline/climate/era5_levels.py).
* Measured wind: NOAA ISD weather stations (pipeline/climate/isd_wind.py).
* Roads, towns and parks: Natural Earth 10 m North America roads, populated places, airports and National Park
  Service units (public domain).

The model, step by step:

1. Snow. A lake cell (ERA5 lake cover of 30 percent or more) reads no snow, so its land takes the mean snow of
   the land cells within 50 km. A cell that passes on lake ice but whose own snow falls short takes the snow of
   its passing land neighbours within 50 km. A cell with no ERA5 lake takes its lake ice from cells within 50 km.
2. Candidate cells: a month with reliable surface (snow or lake ice on 60 percent of days) and usable 10 m wind
   (3 to 11 m/s in 55 percent of sampled hours), or ground at 1,800 m or more in the lower 48 (1,200 m in Alaska)
   with reliable snow, whatever the 10 m wind.
3. Kiteable pixels: under 25 degrees, tree share at most 20 percent, not built; water only where lake ice is
   reliable; Great Lakes water excluded. Patches are the connected kiteable areas of one cell of 40 acres or
   more, labelled apart by terrain position (basin, bench, crest, from the 1 km heights) and lake ice apart from
   land, so a valley floor, the plateau above it and a lake each carry their own wind and surface. Ground well
   above the ERA5 model surface counts as snow covered in a cold month (``snow_at_height``).
4. Exposure. A patch that stands above its surroundings feels the free air. ``standing`` is the mean of three
   heights: patch above the mean ground within 10 km, within 25 km, and above the ERA5 model surface. Exposure =
   standing / 300 m (0 to 1) x (1 - shelter), where shelter grows with the steepest rise to higher ground within
   10 km upwind: none at 1 in 20, complete at 1 in 10 (the ten heights rule).
5. Patch wind per month. Model wind = (1 - exposure) x the cell's 10 m wind + exposure x the free air wind at the
   patch's pressure height (interpolated between levels, never under the model surface) x drag, the drag fading
   from none at the model surface to 0.65 at 500 m above it. Measured wind (NOAA ISD stations) then enters in two
   ways. ``station``: a station within 30 km, on the same terrain position and within 200 m of the patch height
   replaces the model wind (several are weighted by distance; a lake takes basin stations). ``era5_corrected``:
   elsewhere every speed is multiplied by the ratio the stations of the same class measured against the model
   (class = terrain position x height against the model surface x rugged or smooth cell x Alaska or lower 48;
   the ratio of upper quartile speeds, 0.7 to 2.5). ``era5`` or ``era5_free_air``: a class with no bias keeps the
   model wind. The candidate gate is applied per patch and month to this wind. ``station_bias.json`` holds the
   comparison.
6. Patch metrics: size, slope classes, relief, extents along and across the wind, tree turbulence shadow, steep
   ground reach, aspect, the largest flat core and the best freeride face.
7. Zones (``groups_<region>.json``): patches of the same kind within 300 m of each other in a cell, and patches
   that touch across cell edges, are joined inside blocks of 2 x 2 cells (0.5 degrees), so an entry stays a place
   and never a whole state; ``expanse_acres`` keeps the full connected acreage. Access is the distance to the
   nearest highway class road. A zone is named from the nearest Natural Earth town ("14 km S of Rawlins").
8. Score, 100 points, weights from docs/map/snowkite-criteria.md section 8 (season means over the months in season):

       wind 35    = 21 x min(1, (usable share + ideal share) / 1.3)
                    + 7 x gust term (1 at a gust ratio of 1.5 or less, 0 at 2.0)
                    + 7 x direction term (share of hours in the best 90 degree sector: 0 at 0.25, 1 at 0.60)
       surface 20 = 8 x mean surface share, December to March
                    + 6 x surface type (lake ice 1.0, glacier 0.9, grass, bare or tundra 0.8, crop 0.7, shrub 0.5)
                    + 6 x (lake: mean ice share in season; land: share of days without thaw in season)
       terrain 20 = 10 x root(size x shape) + 6 x (1 - tree shadow share / 0.30)
                    + 4 x (1 - share under steep ground / 0.10)
                    size  = low angle acres on a log scale, 0 at 40 acres, 1 at 25,000
                    shape = min(1, narrower extent of the main patch / 2 km) x min(1, share of its box filled / 0.5)
       access 15  = 15 x (1 at 1 km or less from a highway class road, 0 at 100 km, linear in log distance)
       season 10  = 10 x min(1, months in season / 4)

   Gates: at least two months in season, 160 acres, less than a quarter of the zone under steep ground, a road
   distance. Three lists, each ranked on its own: ``flat_ice`` (lake and reservoir ice), ``flat_land`` (land with
   a beginner or advanced class) and ``freeride`` (land with a face of 150 m relief whose wind blows up 40 percent
   of it). The freeride list scores the face in place of the flat terrain term: 6 x relief (log, to 1,000 m)
   + 5 x face area (log, to 2,500 acres) + 5 x upslope share + 4 x clear of steep ground. One zone is kept per
   0.25 degree block and list; the others are recorded as ``also_in_block``. ``outstanding`` is the top tenth of
   a list, ``good`` the top 35 percent. ``expedition_potential`` (0 to 100) ignores access: 40 x connected
   expanse (log, 2,500 to 2.5 million acres) + 30 x months in season / 7 + 30 x wind (usable share and direction).
   ``land_note`` names the National Park Service unit a zone lies in or near; it is a hook, never a rule.
9. Kite size: see ``kite_size_m2``; reported inside 4 to 15 square metres, else as a light or strong wind note.

Commands::

    python -m pipeline.snowkite_terrain fetch [--cells all|N] [--workers 4]
    python -m pipeline.snowkite_terrain calibrate            # the established zones through the model
    python -m pipeline.snowkite_terrain outlines             # zone_outlines.json for the established zones
    python -m pipeline.snowkite_terrain expeditions          # expeditions.json from the last fetch's cache
    python -m pipeline.snowkite_terrain outline-quicklook --zone mille-lacs-lake-mn --out /tmp/x.png
    python -m pipeline.snowkite_terrain quicklook --lat 41.8 --lon -107.9 --out /tmp/x.png [--half 0.2]
    python -m pipeline.snowkite_terrain summary

``fetch`` needs numpy; the build does not import this module's raster code. Downloads are cached under
``data/raw/snowkite/terrain/download/`` (gitignored). The committed extract in ``data/raw/snowkite/terrain/`` is
``groups_<region>.json``, ``station_bias.json``, ``cells_processed.json``, ``cell_elevation.json``,
``calibration.json``, ``zone_outlines.json`` and ``source.json``. ``patches_<region>.json`` is written only by
``fetch --patches`` and is not committed.

Zone outlines (docs/map/SNOWKITE.md, "Zone outlines"). A lake, reservoir or river zone gets the WorldCover water
body at its point or the nearest within 10 km, read at 40 m on pixels of about 55 m, cut at 25 km from the point
when the water is larger than that (a bay of a big lake); a channel narrower than about 150 m does not join two
water bodies. A zone whose only surfaces are frozen lake or river counts as a water zone whatever its kind. Any
other zone gets the connected open ground under 25 degrees at its point or the nearest of 40 acres within 3 km,
cut at 8 km from the point. A zone whose point stands for a region gets the largest open ground of the
fitting terrain position within 15 km, ground the model finds in season first, with a note saying so; a water
zone with such a point gets none. Rings keep at most 60 points; holes
and islands are dropped. A zone with no point gets no outline.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import functools
import json
import math
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Any, Optional, Sequence

try:  # numpy is a fetch time dependency only
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

from pipeline import png
from pipeline import terrain as tt
from pipeline.geo import haversine_km, point_in_ring

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "raw" / "snowkite" / "terrain"
DOWNLOAD_DIR = OUT_DIR / "download"
ERA5_EXTRACT = ROOT / "data" / "raw" / "climate" / "era5_surface" / "us_cells_dec_mar.json"    # every US cell
ISD_EXTRACT = ROOT / "data" / "raw" / "climate" / "isd_wind" / "us_station_wind_monthly.json"
SURFACE_MONTHLY = ROOT / "data" / "raw" / "climate" / "era5_surface" / "us_cells_monthly.json"
LEVELS_EXTRACT = ROOT / "data" / "raw" / "climate" / "era5_levels" / "us_high_cells_monthly.json"
ZONES_GLOB = "data/raw/snowkite/zones_*.yaml"
NATURAL_EARTH_URL = "https://naturalearth.s3.amazonaws.com/10m_cultural/{name}.zip"
USER_AGENT = "SnowsportsCareerMapResearch/1.0"
WORLDCOVER_URL = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/{name}"
ACRE_M2 = 4046.8564224
MPH = 0.44704

CONFIG_PATH = ROOT / "config" / "definitions.yaml"


def load_config(path: Path = CONFIG_PATH) -> tuple[dict[str, Any], dict[str, Any]]:
    """(snowkite.terrain, snowkite.expeditions) of config/definitions.yaml: every number of the model."""
    import yaml  # noqa: PLC0415

    block = yaml.safe_load(path.read_text(encoding="utf-8"))["snowkite"]
    return block["terrain"], block.get("expeditions") or {}


# Every number of the model lives in config/definitions.yaml under snowkite.terrain, with its reasoning.
SNOWKITE_TERRAIN, SNOWKITE_EXPEDITIONS = load_config()

SECTORS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
REGION_OF_STATE = {
    "AK": "alaska",
    "WA": "pacific", "OR": "pacific", "CA": "pacific", "NV": "pacific",
    "MT": "rockies", "WY": "rockies", "ID": "rockies", "CO": "rockies", "UT": "rockies", "NM": "rockies", "AZ": "rockies",
    "ME": "northeast", "NH": "northeast", "VT": "northeast", "NY": "northeast", "MA": "northeast", "CT": "northeast",
    "RI": "northeast", "PA": "northeast", "NJ": "northeast",
}
# WorldCover class code -> column of the cover share array
COVER_NAMES = ["nodata", "tree", "shrub", "grass", "crop", "built", "bare", "ice", "water", "wetland", "mangrove", "moss"]
COVER_CODES = {0: 0, 10: 1, 20: 2, 30: 3, 40: 4, 50: 5, 60: 6, 70: 7, 80: 8, 90: 9, 95: 10, 100: 11}
TREE, BUILT, ICE, WATER = 1, 5, 7, 8


# ============================================================================ kite size (pure Python)
def air_density(elev_m: float) -> float:
    """Air density (kg/m3) at a height in the ICAO standard atmosphere (15 C and 1013.25 hPa at sea level, 6.5 K
    per km). Winter air is colder and so a few percent denser than this; the model ignores that."""
    return 1.225 * (1.0 - 2.25577e-5 * max(-500.0, min(elev_m, 11000.0))) ** 4.25588


def kite_pull_fraction(cfg: Optional[dict] = None) -> float:
    """The kite pull, as a share of rider weight, that the calibration implies on flat firm snow."""
    k = (cfg or SNOWKITE_TERRAIN)["kite"]
    return (0.5 * 1.225 * k["calibration_wind_ms"] ** 2 * k["calibration_area_m2"] * k["lift_coefficient"]
            / (k["rider_kg"] * 9.80665))


def kite_size_m2(wind_ms: float, slope_deg: float = 0.0, elev_m: float = 0.0, rider_kg: Optional[float] = None,
                 cfg: Optional[dict] = None) -> tuple[float, float, float]:
    """(small, typical, large) kite area in square metres. A model, never a recommendation.

    Physics. A kite pulls with F = 1/2 x rho x V^2 x A x C (air density, wind speed, flat area, a lumped
    coefficient). Riding needs a pull that is a share of rider weight: a base share on the flat (ski friction and
    edging) plus, on a climb, the weight component along the track, m g sin(slope) x ``traverse_factor`` (riders
    tack up a slope instead of climbing the fall line). Solving for A:

        A = A_cal x (rho_0 / rho) x (V_cal / V)^2 x (1 + traverse_factor x sin(slope) / base_share) x (m / m_cal)

    Calibration. One point fixes the scale: flat firm snow at sea level, an 80 kg rider, 13.5 mph, 10.5 m2 (the
    middle of "12 to 15 mph, about 9 to 12 m2"). With C = 1 that is a base pull of about 0.30 of rider weight. The
    returned range is the typical area plus and minus ``range`` (15 percent), so 13.5 mph gives 8.9 to 12.1 m2.
    Honest limits: the inverse square law is steeper than shop charts (it gives 13.3 m2 at 12 mph and 8.5 m2 at
    15 mph), because a moving rider adds apparent wind; soft or deep snow needs more area; gusts call for less.
    """
    c = cfg or SNOWKITE_TERRAIN
    k = c["kite"]
    if wind_ms <= 0:
        raise ValueError("wind speed must be positive")
    mass = k["rider_kg"] if rider_kg is None else rider_kg
    base = kite_pull_fraction(c)
    climb = k["traverse_factor"] * math.sin(math.radians(max(0.0, slope_deg)))
    typical = (k["calibration_area_m2"] * (1.225 / air_density(elev_m)) * (k["calibration_wind_ms"] / wind_ms) ** 2
               * (1.0 + climb / base) * (mass / k["rider_kg"]))
    return typical * (1 - k["range"]), typical, typical * (1 + k["range"])


def kite_report(wind_ms: Optional[float], slope_deg: float = 0.0, elev_m: float = 0.0,
                cfg: Optional[dict] = None) -> Any:
    """What to show for a kite size: [small, large] square metres inside the quiver riders fly (``min_m2`` to
    ``max_m2``), or a note when the model asks for more or less than that. None without a wind."""
    if not wind_ms:
        return None
    k = (cfg or SNOWKITE_TERRAIN)["kite"]
    lo, typical, hi = kite_size_m2(wind_ms, slope_deg, elev_m, cfg=cfg)
    if typical > k["max_m2"]:
        return "light wind: largest kites"
    if typical < k["min_m2"]:
        return "strong wind: smallest kites"
    return [round(max(lo, k["min_m2"]), 1), round(min(hi, k["max_m2"]), 1)]


# ============================================================================ ERA5 cells
def histogram_share(hist: Sequence[float], edges: Sequence[float], lo: float, hi: Optional[float] = None) -> float:
    """Share of a histogram in bins whose lower edge is in [lo, hi) (bins are [edge k, edge k+1), last one open)."""
    total = sum(hist)
    if not total:
        return 0.0
    return sum(n for n, e in zip(hist, edges) if e >= lo and (hi is None or e < hi)) / total


def median_usable_wind(speed_hist: Sequence[float], edges: Sequence[float], lo: float, hi: float) -> Optional[float]:
    """Median speed (m/s) of the hours inside [lo, hi), interpolated inside the 1 m/s bin."""
    bins = [(e, n) for n, e in zip(speed_hist, edges) if lo <= e < hi]
    total = sum(n for _, n in bins)
    if not total:
        return None
    run = 0.0
    for e, n in bins:
        if n and run + n >= total / 2:
            return e + (total / 2 - run) / n
        run += n
    return None


def top_directions(dir_hist: Sequence[float]) -> tuple[int, int]:
    """Sector index (0 = N, clockwise) with the most hours, and the runner up."""
    order = sorted(range(len(dir_hist)), key=lambda k: (-dir_hist[k], k))
    return order[0], order[1]


# ============================================================================ raster maths (numpy, pure)
def slope_aspect(elev: Any, px_m: float) -> tuple[Any, Any]:
    """(slope in degrees, aspect in degrees) of a height grid with rows from the north and square pixels of
    ``px_m`` metres. Aspect is the compass direction the ground faces (downhill), 0 = north, 90 = east."""
    dz_drow, dz_dx = np.gradient(np.asarray(elev, dtype=np.float64), px_m)
    dz_dn = -dz_drow
    slope = np.degrees(np.arctan(np.hypot(dz_dx, dz_dn)))
    aspect = (np.degrees(np.arctan2(-dz_dx, -dz_dn)) + 360.0) % 360.0
    return slope, aspect


def shifted(a: Any, dr: int, dc: int, fill: Any = 0) -> Any:
    """out[r, c] = a[r + dr, c + dc], ``fill`` where that falls outside."""
    h, w = a.shape
    out = np.full_like(a, fill)
    r0, r1 = max(0, -dr), min(h, h - dr)
    c0, c1 = max(0, -dc), min(w, w - dc)
    if r0 < r1 and c0 < c1:
        out[r0:r1, c0:c1] = a[r0 + dr:r1 + dr, c0 + dc:c1 + dc]
    return out


def grow(mask: Any, radius: int) -> Any:
    """A boolean grid with every true pixel grown into the (2 radius + 1) square around it."""
    out = np.asarray(mask, dtype=bool)
    for axis in (0, 1):
        wide = out.copy()
        for d in range(1, radius + 1):
            wide |= shifted(out, d, 0, False) | shifted(out, -d, 0, False) if axis == 0 else shifted(out, 0, d, False) | shifted(out, 0, -d, False)
        out = wide
    return out


def steepest_neighbor_slope(elev: Any, px_m: float) -> Any:
    """Steepest slope (degrees) from each pixel to any of its 8 neighbours."""
    z = np.asarray(elev, dtype=np.float64)
    best = np.zeros_like(z)
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr or dc:
                other = shifted(z, dr, dc, np.nan)
                best = np.fmax(best, np.abs(other - z) / (px_m * math.hypot(dr, dc)))
    return np.degrees(np.arctan(best))


def label_patches(mask: Any) -> tuple[Any, int]:
    """Connected areas of a boolean grid (edge neighbours only). Returns (labels, count); 0 is background."""
    mask = np.asarray(mask, dtype=bool)
    h, w = mask.shape
    labels = np.zeros((h, w), np.int32)
    parent = [0]

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    prev: list[tuple[int, int, int]] = []
    for r in range(h):
        d = np.diff(np.concatenate(([0], mask[r].astype(np.int8), [0])))
        cur = []
        j = 0
        for s, e in zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()):
            while j < len(prev) and prev[j][1] <= s:
                j += 1
            lab, k = 0, j
            while k < len(prev) and prev[k][0] < e:
                root = find(prev[k][2])
                if lab == 0:
                    lab = root
                elif root != lab:
                    lo, hi = min(root, lab), max(root, lab)
                    parent[hi] = lo
                    lab = lo
                k += 1
            if lab == 0:
                parent.append(len(parent))
                lab = len(parent) - 1
            cur.append((s, e, lab))
            labels[r, s:e] = lab
            j = max(j, k - 1)
        prev = cur
    roots = np.array([find(a) for a in range(len(parent))], dtype=np.int32)
    uniq = np.unique(roots[1:]) if len(parent) > 1 else np.array([], dtype=np.int32)
    lookup = np.zeros(len(parent), np.int32)
    lookup[uniq] = np.arange(1, len(uniq) + 1, dtype=np.int32)
    return lookup[roots][labels], int(len(uniq))


def wind_extents(east_m: Any, north_m: Any, from_deg: float, px_m: float = 0.0) -> tuple[float, float]:
    """(extent along the wind, extent across the wind) in metres of a set of pixel centres, each ``px_m`` wide."""
    a = math.radians(from_deg)
    along = np.asarray(east_m) * math.sin(a) + np.asarray(north_m) * math.cos(a)
    across = np.asarray(east_m) * math.cos(a) - np.asarray(north_m) * math.sin(a)
    return float(np.ptp(along)) + px_m, float(np.ptp(across)) + px_m


def angle_between(a_deg: Any, b_deg: float) -> Any:
    """Smallest angle (0 to 180) between compass directions."""
    return np.abs((np.asarray(a_deg, dtype=np.float64) - b_deg + 180.0) % 360.0 - 180.0)


def upslope_share(aspect_deg: Any, from_deg: float, tolerance_deg: float) -> Optional[float]:
    """Share of the given ground that faces the wind within the tolerance, so the wind blows up it."""
    a = np.asarray(aspect_deg)
    if a.size == 0:
        return None
    return float(np.mean(angle_between(a, from_deg) <= tolerance_deg))


def aspect_histogram(aspect_deg: Any) -> list[int]:
    """Pixels per facing sector (N, NE, ..., NW)."""
    a = np.asarray(aspect_deg)
    return np.bincount((np.floor((a + 22.5) / 45.0).astype(np.int64)) % 8, minlength=8).tolist()


def tree_shadow(tree: Any, from_deg: float, px_m: float, reach_m: float) -> Any:
    """Pixels within ``reach_m`` downwind of a tree pixel (the tree pixels themselves excluded)."""
    tree = np.asarray(tree, dtype=bool)
    out = np.zeros_like(tree)
    a = math.radians(from_deg)
    steps = max(1, int(math.ceil(reach_m / px_m * 2)))
    seen = set()
    for k in range(1, steps + 1):
        dist = min(reach_m, k * px_m / 2) / px_m          # pixels toward the wind
        dr, dc = int(round(-math.cos(a) * dist)), int(round(math.sin(a) * dist))
        if (dr, dc) == (0, 0) or (dr, dc) in seen:
            continue
        seen.add((dr, dc))
        out |= shifted(tree, dr, dc, False)
    return out & ~tree


def runout_mask(elev: Any, steep: Any, px_m: float, reach_m: float, alpha_deg: float) -> Any:
    """Pixels with a steep pixel within ``reach_m`` whose line of sight rises at ``alpha_deg`` or more."""
    steep = np.asarray(steep, dtype=bool)
    out = np.zeros(steep.shape, bool)
    if not steep.any():
        return out
    z = np.asarray(elev, dtype=np.float32)
    zs = np.where(steep, z, np.float32(-1e9))
    radius = int(reach_m // px_m)
    tan_a = math.tan(math.radians(alpha_deg))
    for dr in range(-radius, radius + 1):
        for dc in range(-radius, radius + 1):
            dist = math.hypot(dr, dc) * px_m
            if 0 < dist <= reach_m:
                out |= shifted(zs, dr, dc, np.float32(-1e9)) - z >= tan_a * dist
    return out


def outline(mask: Any) -> list[tuple[int, int]]:
    """Outer boundary ring of one connected area as pixel corner points (x, y), clockwise on screen, open."""
    m = np.pad(np.asarray(mask, dtype=bool), 1)
    rr, cc = np.nonzero(m)
    nxt: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def add(sel: Any, x0: Any, y0: Any, x1: Any, y1: Any) -> None:
        for a, b, c, d in zip(x0[sel].tolist(), y0[sel].tolist(), x1[sel].tolist(), y1[sel].tolist()):
            nxt.setdefault((a, b), []).append((c, d))

    add(~m[rr - 1, cc], cc, rr, cc + 1, rr)                # top edge, heading east
    add(~m[rr, cc + 1], cc + 1, rr, cc + 1, rr + 1)        # right edge, heading south
    add(~m[rr + 1, cc], cc + 1, rr + 1, cc, rr + 1)        # bottom edge, heading west
    add(~m[rr, cc - 1], cc, rr + 1, cc, rr)                # left edge, heading north
    if not len(rr):
        return []
    start = (int(cc[0]), int(rr[0]))                       # top left corner of the first pixel: on the outer ring
    ring = [start]
    cur, heading = start, (1, 0)
    for _ in range(4 * len(rr) + 8):
        options = nxt[cur]
        if len(options) == 1:
            new = options[0]
        else:   # two areas touch at a corner: turn right to stay on the same pixel block
            right = (-heading[1], heading[0])
            new = next((o for o in options if (o[0] - cur[0], o[1] - cur[1]) == right), options[0])
        heading = (new[0] - cur[0], new[1] - cur[1])
        cur = new
        if cur == start:
            break
        ring.append(cur)
    return [(x - 1, y - 1) for x, y in ring]


def _dp(points: Any, tol: float) -> list[int]:
    keep = [0, len(points) - 1]
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        p, q = points[a], points[b]
        seg = q - p
        length = math.hypot(seg[0], seg[1])
        rel = points[a + 1:b] - p
        d = np.abs(rel[:, 0] * seg[1] - rel[:, 1] * seg[0]) / length if length else np.hypot(rel[:, 0], rel[:, 1])
        k = int(np.argmax(d))
        if d[k] > tol:
            mid = a + 1 + k
            keep.append(mid)
            stack += [(a, mid), (mid, b)]
    return sorted(keep)


def simplify_ring(ring: Sequence[tuple[float, float]], max_points: int, tol: float = 0.75) -> list[tuple[float, float]]:
    """Douglas Peucker on a closed ring, the tolerance growing until at most ``max_points`` corners remain."""
    pts = np.asarray(ring, dtype=np.float64)
    if len(pts) <= 4:
        return [tuple(p) for p in pts.tolist()]
    far = int(np.argmax(np.hypot(pts[:, 0] - pts[0, 0], pts[:, 1] - pts[0, 1])))
    halves = [np.vstack([pts[:far + 1]]), np.vstack([pts[far:], pts[:1]])]
    while True:
        out: list[tuple[float, float]] = []
        for half in halves:
            idx = _dp(half, tol)
            out += [tuple(half[k].tolist()) for k in idx[:-1]]
        if len(out) <= max_points:
            return out
        tol *= 1.4


def size_rating(acres: float, cfg: Optional[dict] = None) -> Optional[str]:
    best = None
    for name, floor in sorted((cfg or SNOWKITE_TERRAIN)["size_acres"].items(), key=lambda kv: kv[1]):
        if acres >= floor:
            best = name
    return best


SIZE_POINTS = {"minimum": 1, "enough": 2, "good": 3, "excellent": 4, "expedition": 5}


def classify(m: dict, cfg: Optional[dict] = None) -> list[str]:
    """Rider classes of a patch from its metrics (``acres``, ``slope_share`` [flat, rolling, steep],
    ``tree_shadow_share``, ``relief_m``, ``upslope_share``, optional ``flat_core_acres`` and
    ``flat_core_shadow_share``). A patch can carry several."""
    c = cfg or SNOWKITE_TERRAIN
    flat, rolling, steep = m["slope_share"]
    out = []
    b, a, f = c["beginner"], c["advanced"], c["freeride"]
    beginner = ((flat >= b["min_flat_share"] and m["acres"] >= b["min_acres"]
                 and m["tree_shadow_share"] <= b["max_tree_shadow_share"])
                or (m.get("flat_core_acres", 0.0) >= b["min_acres"]
                    and m.get("flat_core_shadow_share", 1.0) <= b["max_tree_shadow_share"]))
    if beginner:
        out.append("beginner")
    # advanced: rolling ground, or low angle ground that is too tight or too turbulent for a first day
    if rolling >= a["min_rolling_share"] or (not beginner and flat + rolling >= a["min_low_angle_share"]):
        out.append("advanced")
    face = m.get("freeride_face")
    if ((m["relief_m"] >= f["min_relief_m"] and steep >= f["min_steep_share"]
         and (m.get("upslope_share") or 0.0) >= f["min_upslope_share"]) or (face and face.get("qualifies"))):
        out.append("freeride")
    return out


# ============================================================================ grids and downloads
def zoom_for(lat: float, cfg: Optional[dict] = None) -> int:
    c = cfg or SNOWKITE_TERRAIN
    return c["zoom_low_lat"] if abs(lat) < c["zoom_split_lat"] else c["zoom_high_lat"]


def pixel_m(lat: float, z: int) -> float:
    return 40075016.686 * math.cos(math.radians(lat)) / (256 << z)


def px_x(lon: float, z: int) -> float:
    return tt.tile_x(lon, z) * 256


def px_y(lat: float, z: int) -> float:
    return tt.tile_y(lat, z) * 256


def lon_of_px(x: float, z: int) -> float:
    return x / (256 << z) * 360.0 - 180.0


def lat_of_px(y: float, z: int) -> float:
    return tt.lat_of_tile_y(y / 256, z)


def http_get(url: str, start: Optional[int] = None, end: Optional[int] = None, attempts: int = 6) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    if start is not None:
        headers["Range"] = f"bytes={start}-{end}"
    req = urllib.request.Request(url, headers=headers)
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
            if start is not None and len(data) != end - start + 1:
                raise IOError(f"short read {len(data)} of {end - start + 1}")
            return data
        except urllib.error.HTTPError as err:
            if err.code in (403, 404):
                raise FileNotFoundError(url) from err
            if attempt == attempts - 1:
                raise
        except Exception:  # noqa: BLE001 - network hiccups: retry with backoff
            if attempt == attempts - 1:
                raise
        time.sleep(min(30, 2 ** attempt))
    raise RuntimeError("unreachable")


def _save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{time.time_ns()}.part")
    tmp.write_bytes(data)
    tmp.replace(path)


def tile_bytes(z: int, x: int, y: int) -> bytes:
    path = DOWNLOAD_DIR / "terrarium" / str(z) / str(x) / f"{y}.png"
    if path.is_file():
        return path.read_bytes()
    data = http_get(tt.TILE_URL.format(z=z, x=x, y=y))
    _save(path, data)
    return data


@functools.lru_cache(maxsize=48)
def tile_heights(z: int, x: int, y: int) -> Any:
    """256 x 256 heights (m) of a terrarium tile; the sea floor keeps its negative height."""
    w, h, ch, depth, px = png.decode(tile_bytes(z, x, y))
    if (w, h, ch, depth) != (256, 256, 3, 8):
        raise ValueError(f"unexpected terrain tile {z}/{x}/{y}: {w}x{h}, {ch} channels, {depth} bit")
    rgb = np.frombuffer(px, dtype=np.uint8).reshape(256, 256, 3).astype(np.float32)
    return rgb[:, :, 0] * 256.0 + rgb[:, :, 1] + rgb[:, :, 2] / 256.0 - 32768.0


def elevation_window(z: int, x0: int, y0: int, x1: int, y1: int) -> Any:
    """Heights of the global pixel box [x0, x1) x [y0, y1) at zoom z."""
    out = np.zeros((y1 - y0, x1 - x0), np.float32)
    for ty in range(y0 // 256, (y1 - 1) // 256 + 1):
        for tx in range(x0 // 256, (x1 - 1) // 256 + 1):
            t = tile_heights(z, tx, ty)
            ax, bx = max(x0, tx * 256), min(x1, tx * 256 + 256)
            ay, by = max(y0, ty * 256), min(y1, ty * 256 + 256)
            out[ay - y0:by - y0, ax - x0:bx - x0] = t[ay - ty * 256:by - ty * 256, ax - tx * 256:bx - tx * 256]
    return out


# ---------------------------------------------------------------------------- WorldCover COG reader
def parse_tiff_ifds(buf: bytes) -> list[dict]:
    """Image directories of a classic little or big endian TIFF whose header lies inside ``buf``: width, height,
    tile size, compression, predictor and the tile byte offsets and counts."""
    bo = {b"II": "<", b"MM": ">"}.get(buf[:2])
    if bo is None or struct.unpack(bo + "H", buf[2:4])[0] != 42:
        raise ValueError("not a classic TIFF")
    sizes = {1: (1, "B"), 2: (1, "c"), 3: (2, "H"), 4: (4, "I"), 16: (8, "Q")}
    (off,) = struct.unpack(bo + "I", buf[4:8])
    out = []
    while off:
        (n,) = struct.unpack(bo + "H", buf[off:off + 2])
        tags: dict[int, Any] = {}
        for k in range(n):
            e = buf[off + 2 + 12 * k:off + 14 + 12 * k]
            tag, typ, cnt = struct.unpack(bo + "HHI", e[:8])
            if tag not in (256, 257, 259, 317, 322, 323, 324, 325) or typ not in sizes:
                continue
            size, code = sizes[typ]
            if size * cnt <= 4:
                raw = e[8:8 + size * cnt]
            else:
                (at,) = struct.unpack(bo + "I", e[8:12])
                raw = buf[at:at + size * cnt]
                if len(raw) < size * cnt:
                    raise ValueError("TIFF header longer than the bytes read")
            tags[tag] = struct.unpack(bo + code * cnt, raw)
        out.append({"width": tags[256][0], "height": tags[257][0], "compression": tags.get(259, (1,))[0],
                    "predictor": tags.get(317, (1,))[0], "tile_w": tags[322][0], "tile_h": tags[323][0],
                    "offsets": list(tags[324]), "counts": list(tags[325])})
        (off,) = struct.unpack(bo + "I", buf[off + 2 + 12 * n:off + 6 + 12 * n])
    return out


def assemble_tiles(ifd: dict, blob: bytes, blob_start: int) -> Any:
    """The full 8 bit image of one directory from the bytes that hold its deflate tiles."""
    if ifd["compression"] not in (8, 32946) or ifd["predictor"] != 1:
        raise ValueError(f"unsupported TIFF compression {ifd['compression']} predictor {ifd['predictor']}")
    tw, th = ifd["tile_w"], ifd["tile_h"]
    across, down = -(-ifd["width"] // tw), -(-ifd["height"] // th)
    full = np.zeros((down * th, across * tw), np.uint8)
    for k, (o, n) in enumerate(zip(ifd["offsets"], ifd["counts"])):
        if n:
            tile = np.frombuffer(zlib.decompress(blob[o - blob_start:o - blob_start + n]), np.uint8).reshape(th, tw)
            full[(k // across) * th:(k // across + 1) * th, (k % across) * tw:(k % across + 1) * tw] = tile
    return full[:ifd["height"], :ifd["width"]]


def worldcover_name(lat0: int, lon0: int) -> str:
    """File of the 3 degree tile whose south west corner is (lat0, lon0)."""
    return (f"ESA_WorldCover_10m_2021_v200_{'N' if lat0 >= 0 else 'S'}{abs(lat0):02d}"
            f"{'E' if lon0 >= 0 else 'W'}{abs(lon0):03d}_Map.tif")


def worldcover_fetch(lat0: int, lon0: int, level: int) -> Optional[Path]:
    """Download one overview of a WorldCover file (header, then one range request). None when the file does not
    exist (open sea)."""
    name = worldcover_name(lat0, lon0)
    blob_path = DOWNLOAD_DIR / "worldcover" / f"{name}.L{level}.bin"
    meta_path = DOWNLOAD_DIR / "worldcover" / f"{name}.L{level}.json"
    if meta_path.is_file():
        return blob_path if json.loads(meta_path.read_text())["exists"] else None
    url = WORLDCOVER_URL.format(name=name)
    try:
        head = http_get(url, 0, 131071)
    except FileNotFoundError:
        _save(meta_path, json.dumps({"exists": False}).encode())
        return None
    except IOError:
        head = http_get(url)          # a file shorter than the header read
    ifd = parse_tiff_ifds(head)[level]
    used = [(o, n) for o, n in zip(ifd["offsets"], ifd["counts"]) if n]
    start = min(o for o, _ in used)
    end = max(o + n for o, n in used) - 1
    blob = head[start:end + 1] if end < len(head) else http_get(url, start, end)
    _save(blob_path, blob)
    _save(meta_path, json.dumps({"exists": True, "start": start, "ifd": ifd}).encode())
    return blob_path


@functools.lru_cache(maxsize=6)
def worldcover_level(lat0: int, lon0: int, level: int) -> Any:
    path = worldcover_fetch(lat0, lon0, level)
    if path is None:
        return None
    meta = json.loads(path.with_suffix(".json").read_text())
    return assemble_tiles(meta["ifd"], path.read_bytes(), meta["start"])


def worldcover_tiles(west: float, south: float, east: float, north: float) -> list[tuple[int, int]]:
    return [(la, lo) for la in range(math.floor(south / 3) * 3, math.floor((north - 1e-9) / 3) * 3 + 1, 3)
            for lo in range(math.floor(west / 3) * 3, math.floor((east - 1e-9) / 3) * 3 + 1, 3)]


def cover_shares(z: int, x0: int, y0: int, x1: int, y1: int, level: int, loader: Any = None) -> Any:
    """Share of each land cover class (``COVER_NAMES``) inside every pixel of the global pixel box. Pixels with no
    land cover sample at all count as nodata."""
    load = loader or worldcover_level
    w, h, nk = x1 - x0, y1 - y0, len(COVER_NAMES)
    counts = np.zeros(w * h * nk, np.int64)
    lut = np.zeros(256, np.int64)
    for code, k in COVER_CODES.items():
        lut[code] = k
    west, east = lon_of_px(x0, z), lon_of_px(x1, z)
    north, south = lat_of_px(y0, z), lat_of_px(y1, z)
    for lat0, lon0 in worldcover_tiles(west, south, east, north):
        img = load(lat0, lon0, level)
        if img is None:
            continue
        size = img.shape[0]
        step = 3.0 / size
        c0, c1 = max(0, int((west - lon0) / step)), min(size, int((east - lon0) / step) + 1)
        r0, r1 = max(0, int((lat0 + 3 - north) / step)), min(size, int((lat0 + 3 - south) / step) + 1)
        if c0 >= c1 or r0 >= r1:
            continue
        lons = lon0 + (np.arange(c0, c1) + 0.5) * step
        lats = lat0 + 3 - (np.arange(r0, r1) + 0.5) * step
        ix = np.floor((lons + 180.0) / 360.0 * (256 << z)).astype(np.int64) - x0
        rad = np.radians(lats)
        iy = np.floor((1 - np.log(np.tan(rad) + 1 / np.cos(rad)) / math.pi) / 2 * (256 << z)).astype(np.int64) - y0
        okx, oky = (ix >= 0) & (ix < w), (iy >= 0) & (iy < h)
        block = lut[img[r0:r1, c0:c1][np.ix_(oky, okx)]]
        idx = (iy[oky][:, None] * w + ix[okx][None, :]) * nk + block
        counts += np.bincount(idx.ravel(), minlength=w * h * nk)
    counts = counts.reshape(h, w, nk).astype(np.float32)
    total = counts.sum(axis=2, keepdims=True)
    shares = counts / np.maximum(total, 1)
    shares[:, :, 0] = np.where(total[:, :, 0] > 0, shares[:, :, 0], 1.0)
    return shares


# ============================================================================ coarse terrain (zoom 7, about 1 km)
COARSE_ZOOM = 7
CELL_ELEVATION = OUT_DIR / "cell_elevation.json"


def cell_elevation(extract: dict, log: Any = print) -> dict:
    """Lowest, mean and highest ground (m, the sea counted as 0) of every US ERA5 cell, from the zoom 7 tiles
    (pixels of about 1 km). The free air wind fetcher and the high terrain candidate rule read this."""
    grid, cells = extract["grid"], extract["cells"]
    z, half = COARSE_ZOOM, grid["step_deg"] / 2
    boxes = []
    for r, c in zip(cells["row"], cells["col"]):
        lat, lon = grid["lat_max"] - grid["step_deg"] * r, grid["lon_min"] + grid["step_deg"] * c
        boxes.append((round(px_x(lon - half, z)), round(px_y(lat + half, z)), round(px_x(lon + half, z)),
                      round(px_y(lat - half, z))))
    tiles = sorted({(z, tx, ty) for x0, y0, x1, y1 in boxes for ty in range(y0 // 256, (y1 - 1) // 256 + 1)
                    for tx in range(x0 // 256, (x1 - 1) // 256 + 1)})
    with cf.ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(lambda t: len(tile_bytes(*t)), tiles))
    out = []
    for r, c, state, (x0, y0, x1, y1) in zip(cells["row"], cells["col"], cells["state"], boxes):
        e = np.maximum(elevation_window(z, x0, y0, x1, y1), 0.0)
        out.append([r, c, state, int(round(float(e.min()))), int(round(float(e.mean()))), int(round(float(e.max())))])
    body = {"source_id": "aws-terrain-tiles", "as_of": dt.date.today().isoformat(), "confidence": "estimated",
            "note": f"Ground height per ERA5 0.25 degree cell from the terrarium tiles at zoom {z} (about 1 km pixels).",
            "grid": grid, "columns": ["row", "col", "state", "min_m", "mean_m", "max_m"], "cells": out}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    CELL_ELEVATION.write_text(json.dumps(body, separators=(",", ":")) + "\n", encoding="utf-8")
    log(f"wrote {CELL_ELEVATION.name}: {len(out)} cells")
    return body


# ============================================================================ wind histograms (pure Python)
def shares(hist: Optional[Sequence[float]]) -> Optional[list[float]]:
    """A histogram as shares of its total; None when it is missing or empty."""
    total = sum(hist) if hist else 0
    return [v / total for v in hist] if total else None


def band_share(sh: Optional[Sequence[float]], lo: float, hi: float) -> Optional[float]:
    """Share of 1 m/s bins (bin k = [k, k + 1), the last one open) inside [lo, hi), a bin cut by an edge counted
    in proportion. The open last bin counts only when the band reaches past it."""
    if sh is None:
        return None
    total, last = 0.0, len(sh) - 1
    for k, v in enumerate(sh):
        if k == last:
            total += v if lo <= k and hi == math.inf else 0.0
        else:
            total += v * max(0.0, min(k + 1, hi) - max(k, lo))
    return total


def median_in_band(sh: Optional[Sequence[float]], lo: float, hi: float) -> Optional[float]:
    """Median speed of the hours inside [lo, hi), linear inside a bin."""
    inside = band_share(sh, lo, hi)
    if not inside:
        return None
    run = 0.0
    for k, v in enumerate(sh[:-1]):
        a, b = max(k, lo), min(k + 1, hi)
        if b <= a or not v:
            continue
        part = v * (b - a)
        if run + part >= inside / 2:
            return a + (inside / 2 - run) / v
        run += part
    return None


def scale_shares(sh: Optional[Sequence[float]], factor: float, n_out: int) -> Optional[list[float]]:
    """Shares after every speed is multiplied by ``factor``, on ``n_out`` 1 m/s bins (last one open)."""
    if sh is None:
        return None
    out = [0.0] * n_out
    last = len(sh) - 1
    for k, v in enumerate(sh):
        if not v:
            continue
        a = k * factor
        if k == last:
            out[min(n_out - 1, int(a))] += v
            continue
        b = (k + 1) * factor
        j = int(a)
        while j < b:
            out[min(n_out - 1, j)] += v * (min(j + 1, b) - max(j, a)) / (b - a)
            j += 1
    return out


def blend_shares(a: Optional[Sequence[float]], b: Optional[Sequence[float]], weight_b: float) -> Optional[list[float]]:
    """(1 - weight) x a + weight x b; whichever exists when the other is missing."""
    if a is None or b is None:
        only = a if b is None else b
        return None if only is None else list(only)
    return [(1 - weight_b) * x + weight_b * y for x, y in zip(a, b)]


def free_air_shares(levels: Sequence[dict], height_m: float, month: int) -> tuple[Optional[list[float]], Optional[list[float]]]:
    """(speed shares, direction shares) of the free air at a height, interpolated between the pressure levels of
    a cell (``levels``: dicts with ``height_m``, ``speed`` and ``dir`` per month). The nearest level is used
    outside their range."""
    have = sorted((lv for lv in levels if lv["speed"][month] is not None), key=lambda lv: lv["height_m"])
    if not have:
        return None, None
    below = [lv for lv in have if lv["height_m"] <= height_m]
    above = [lv for lv in have if lv["height_m"] > height_m]
    if not below or not above:
        lv = below[-1] if below else above[0]
        return list(lv["speed"][month]), (list(lv["dir"][month]) if lv["dir"][month] else None)
    lo, hi = below[-1], above[0]
    w = (height_m - lo["height_m"]) / (hi["height_m"] - lo["height_m"])
    return blend_shares(lo["speed"][month], hi["speed"][month], w), blend_shares(lo["dir"][month], hi["dir"][month], w)


def exposure_weight(standing_m: float, shelter: float, cfg: Optional[dict] = None) -> float:
    """0 (feels the model's 10 m wind) to 1 (stands in the free air): height above the surroundings over
    ``full_standing_m``, cut by the upwind shelter share."""
    e = (cfg or SNOWKITE_TERRAIN)["exposure"]
    return max(0.0, min(1.0, standing_m / e["full_standing_m"])) * (1.0 - max(0.0, min(1.0, shelter)))


def wind_stats(sh: Optional[Sequence[float]], cfg: Optional[dict] = None) -> Optional[dict]:
    """Usable share, ideal share, too strong share and the median usable speed of speed shares."""
    if sh is None:
        return None
    c = cfg or SNOWKITE_TERRAIN
    lo, hi = c["usable_wind_ms"]
    return {"usable": band_share(sh, lo, hi), "ideal": band_share(sh, *c["ideal_wind_ms"]),
            "strong": band_share(sh, hi, math.inf), "median_ms": median_in_band(sh, lo, hi)}


def best_quadrant_share(direction: Optional[Sequence[float]]) -> Optional[float]:
    """Share of hours inside the best 90 degree sector (two neighbouring 45 degree sectors)."""
    if direction is None:
        return None
    n = len(direction)
    return max(direction[k] + direction[(k + 1) % n] for k in range(n))


def patch_wind(cell: dict, exposure: float, elev_m: float, cfg: Optional[dict] = None, ratio: float = 1.0) -> dict:
    """Model wind of a patch per month: ``speed`` (shares on the cell's 10 m bins) and ``dir`` (8 shares), None
    for a month the cell has no wind for. (1 - exposure) x 10 m wind + exposure x free air wind x drag, the drag
    fading in with height above the model surface; then every speed x ``ratio`` (the station bias of the class)."""
    c = cfg or SNOWKITE_TERRAIN
    e = c["exposure"]
    model = cell.get("model_elev_m")
    lookup = elev_m if model is None else max(elev_m, model)
    clear = 1.0 if model is None else max(0.0, min(1.0, (elev_m - model) / e["free_air_depth_m"]))
    drag = 1.0 - (1.0 - e["drag_factor"]) * clear
    speed, direction = [], []
    for m in range(len(cell["months"])):
        s10, d10 = cell["wind10"][m], cell["dir10"][m]
        if s10 is None:
            speed.append(None)
            direction.append(None)
            continue
        sf, df = free_air_shares(cell.get("levels") or [], lookup, m) if exposure > 0 else (None, None)
        if sf is None:
            sp = list(s10)
            direction.append(list(d10) if d10 else None)
        else:
            sp = blend_shares(s10, scale_shares(sf, drag, len(s10)), exposure)
            direction.append(blend_shares(d10, df, exposure) if d10 else df)
        speed.append(scale_shares(sp, ratio, len(sp)) if ratio != 1.0 else sp)
    return {"speed": speed, "dir": direction}


def quantile_speed(sh: Optional[Sequence[float]], q: float) -> Optional[float]:
    """Speed (m/s) under which the share ``q`` of the hours falls, linear inside a 1 m/s bin."""
    if sh is None:
        return None
    run = 0.0
    for k, v in enumerate(sh):
        if v and run + v >= q:
            return k + (q - run) / v
        run += v
    return float(len(sh))


def bias_class(band: str, above_model_m: float, relief_m: Optional[float], cfg: Optional[dict] = None, state: str = "") -> str:
    """Class of a place for the station bias: terrain position | below, level or above the model surface |
    rugged or smooth cell | ak (Alaska) or l48."""
    b = (cfg or SNOWKITE_TERRAIN)["bias"]
    low, high = b["above_model_m"]
    height = "below" if above_model_m < low else "above" if above_model_m > high else "level"
    rough = "rugged" if relief_m is not None and relief_m >= b["rugged_relief_m"] else "smooth"
    return f"{band}|{height}|{rough}|{'ak' if state == 'AK' else 'l48'}"


def bias_ratio(table: Optional[dict], key: str, cfg: Optional[dict] = None) -> float:
    """Speed ratio to apply to a class (``ratio_applied`` of the station comparison): the class itself when it has
    enough stations, else the same terrain position and ruggedness at any height, else 1."""
    b = (cfg or SNOWKITE_TERRAIN)["bias"]
    band, _, rough, where = key.split("|")
    for k in (key, f"{band}|*|{rough}|{where}"):
        row = (table or {}).get(k)
        if row and row["n"] >= b["min_stations"] and row.get("ratio_applied") is not None:
            return row["ratio_applied"]
    return 1.0


def class_ratio(ratio: Optional[float], usable_measured: float, usable_model: float, usable_scaled: float,
                cfg: Optional[dict] = None) -> float:
    """The ratio a class applies: the measured over model speed ratio held to the bounds, but 1 when it lies inside
    the dead band or when scaling by it moves the class's usable share away from the measured one. The gate reads
    the usable share, so a correction has to help there."""
    b = (cfg or SNOWKITE_TERRAIN)["bias"]
    if ratio is None:
        return 1.0
    r = max(b["bounds"][0], min(b["bounds"][1], ratio))
    if abs(r - 1.0) < b["dead_band"] or abs(usable_scaled - usable_measured) >= abs(usable_model - usable_measured):
        return 1.0
    return r


def station_wind(stations: Sequence[dict], lat: float, lon: float, band: str, elev_m: float, n_months: int,
                 cfg: Optional[dict] = None) -> Optional[tuple[list, list, dict]]:
    """Measured wind for a place from the stations that speak for it (near, same terrain position, about the same
    height; a lake takes basin stations): (speed shares per month, direction shares per month, the nearest
    station's name, distance and observation count). Months without enough observations stay None."""
    s = (cfg or SNOWKITE_TERRAIN)["station"]
    want = "basin" if band == "lake" else band
    near = []
    for st in stations:
        if st["band"] != want or abs(st["elev_m"] - elev_m) > s["max_elev_diff_m"]:
            continue
        km = haversine_km(lat, lon, st["lat"], st["lon"])
        if km <= s["max_km"]:
            near.append((km, st))
    if not near:
        return None
    speed, direction = [None] * n_months, [None] * n_months
    for m in range(n_months):
        have = [(1.0 / max(km, 1.0), st) for km, st in near if st["n"][m] >= s["min_month_obs"] and st["speed"][m] is not None]
        if have:
            speed[m] = _weighted([(w, st["speed"][m]) for w, st in have])
            direction[m] = _weighted([(w, st["dir"][m]) for w, st in have])
    km, st = min(near, key=lambda t: t[0])
    return speed, direction, {"name": st["name"], "id": st["id"], "km": round(km, 1), "observations": sum(st["n"]),
                              "stations": len(near)}


def season_months(usable: Sequence[Optional[float]], surface: Sequence[Optional[float]], cfg: Optional[dict] = None) -> list[int]:
    """Indices of the months where both the usable wind share and the surface share pass their gates."""
    c = cfg or SNOWKITE_TERRAIN
    return [m for m, (u, s) in enumerate(zip(usable, surface))
            if u is not None and s is not None and u >= c["min_usable_wind_share"] and s >= c["min_snow_day_share"]]


def pooled(arrays: Sequence[Optional[Sequence[float]]], months: Sequence[int]) -> Optional[list[float]]:
    """Mean of the given months' share arrays (months with none are skipped)."""
    have = [arrays[m] for m in months if arrays[m] is not None]
    return [sum(col) / len(have) for col in zip(*have)] if have else None


# ============================================================================ monthly climate per cell
def build_cells(surface: dict, levels: Optional[dict], elevation: Optional[dict], cfg: Optional[dict] = None) -> dict:
    """{(row, col): cell record} from the monthly surface extract, the free air extract and the cell heights,
    with the snow and ice fixes applied (``fix_surface``) and the candidate rule evaluated."""
    c = cfg or SNOWKITE_TERRAIN
    grid, cs, months = surface["grid"], surface["cells"], surface["months"]
    heights = {(r, col): (lo, mean, top) for r, col, _s, lo, mean, top in elevation["cells"]} if elevation else {}
    free: dict[tuple[int, int], list[dict]] = {}
    if levels:
        order = [levels["months"].index(mo) if mo in levels["months"] else None for mo in months]
        lc = levels["cells"]
        for i, key in enumerate(zip(lc["row"], lc["col"])):
            free[key] = [{"height_m": levels["level_height_m"][k], "hpa": levels["levels_hpa"][k],
                          "speed": [shares(lc["speed"][i][j][o]) if o is not None else None for o in order],
                          "dir": [shares(lc["dir"][i][j][o]) if o is not None else None for o in order]}
                         for j, k in enumerate(lc["levels"][i])]
    days = surface.get("month_days")
    out = {}
    for i, key in enumerate(zip(cs["row"], cs["col"])):
        n = len(months)
        direction = [cs["dir"][i][m] for m in range(n)]
        gust = []
        for m in range(n):
            hours = sum(direction[m]) if direction[m] else 0
            g = cs["gust_ratio_x100_sum"][i][m]
            gust.append(g / 100.0 / hours if hours and g is not None else None)
        ice_hist = cs["ice"][i]
        low, mean, top = heights.get(key, (None, None, None))
        out[key] = {
            "row": key[0], "col": key[1], "state": cs["state"][i], "step": grid["step_deg"],
            "lat": grid["lat_max"] - grid["step_deg"] * key[0], "lon": grid["lon_min"] + grid["step_deg"] * key[1],
            "months": list(months), "lake_cover": cs["lake_cover_pct"][i], "model_elev_m": cs["elevation_m"][i],
            "sea_share": max(0.0, 100.0 - cs["land_pct"][i] - cs["lake_cover_pct"][i]) if cs.get("land_pct") else 0.0,
            "min_m": low, "mean_m": mean, "max_m": top,
            "wind10": [shares(cs["speed"][i][m]) for m in range(n)], "dir10": [shares(d) for d in direction], "gust": gust,
            "snow": [histogram_share(cs["snow"][i][m], surface["snow_edges_m_we"], c["min_snow_we_m"]) for m in range(n)],
            "ice": ([histogram_share(ice_hist[m], surface["ice_edges_m"], c["min_lake_ice_m"]) for m in range(n)]
                    if ice_hist else None),
            "thaw": [cs["thaw_days"][i][m] / days[m] if days and days[m] else None for m in range(n)],
            "temp_c": ([t / 10.0 / days[m] if days and days[m] and t is not None else None for m, t in enumerate(cs["temp_c_x10_sum"][i])]
                       if cs.get("temp_c_x10_sum") else [None] * n),
            "levels": free.get(key, []),
        }
    b = c["bias"]
    for cell in out.values():
        # Rugged for the station bias: the cell's own relief, or a basin ringed by mountains: higher ground within
        # the radius in most compass sectors. Plains beside a mountain front are ringed on one side only.
        cell["relief_wide_m"] = cell["enclosed_sectors"] = None
        if cell["mean_m"] is None:
            continue
        dr = int(b["relief_radius_km"] / (111.2 * cell["step"])) + 1
        dc = int(b["relief_radius_km"] / (111.2 * cell["step"] * max(0.1, math.cos(math.radians(cell["lat"]))))) + 1
        rise = [0.0] * 8
        for r in range(cell["row"] - dr, cell["row"] + dr + 1):
            for col in range(cell["col"] - dc, cell["col"] + dc + 1):
                h = heights.get((r, col))
                if h is None or (r, col) == (cell["row"], cell["col"]):
                    continue
                lat2, lon2 = grid["lat_max"] - grid["step_deg"] * r, grid["lon_min"] + grid["step_deg"] * col
                if haversine_km(cell["lat"], cell["lon"], lat2, lon2) <= b["relief_radius_km"]:
                    k = int(((bearing_deg(cell["lat"], cell["lon"], lat2, lon2) + 22.5) % 360) // 45)
                    rise[k] = max(rise[k], h[2] - cell["mean_m"])
        cell["enclosed_sectors"] = sum(v >= b["enclosed_rise_m"] for v in rise)
        own = cell["max_m"] - cell["min_m"]
        cell["relief_wide_m"] = max(own, b["rugged_relief_m"]) if cell["enclosed_sectors"] >= b["enclosed_sectors"] else own
    fix_surface(out, c)
    for cell in out.values():
        cell.update(candidate_rule(cell, c))
    return out


def neighbours(cells: dict, cell: dict, km: float) -> list[dict]:
    """The other cells whose centers lie within ``km`` of a cell's center."""
    step = cell["step"]
    dr = int(km / (111.2 * step)) + 1
    dc = int(km / (111.2 * step * max(0.1, math.cos(math.radians(cell["lat"]))))) + 1
    out = []
    for r in range(cell["row"] - dr, cell["row"] + dr + 1):
        for col in range(cell["col"] - dc, cell["col"] + dc + 1):
            other = cells.get((r, col))
            if other is not None and other is not cell and haversine_km(cell["lat"], cell["lon"], other["lat"], other["lon"]) <= km:
                out.append(other)
    return out


def fix_surface(cells: dict, cfg: Optional[dict] = None) -> None:
    """Adds ``land_snow`` and ``lake_ice`` (shares per month) with their origin to every cell: see step 1 of the
    module docstring."""
    c = cfg or SNOWKITE_TERRAIN
    gate, ice_gate, lake = c["min_snow_day_share"], c["min_ice_day_share"], c["lake_cell_cover_pct"]
    for cell in cells.values():
        n = len(cell["months"])
        near = neighbours(cells, cell, c["neighbour_km"])
        land = [o for o in near if o["lake_cover"] < lake]
        cell["land_snow"], cell["snow_from"] = list(cell["snow"]), "own"
        cell["lake_ice"], cell["ice_from"] = (list(cell["ice"]) if cell["ice"] else [0.0] * n), "own"
        if cell["ice"] is None:
            icy = [o for o in near if o["ice"] is not None]
            if icy:
                cell["lake_ice"] = [sum(o["ice"][m] for o in icy) / len(icy) for m in range(n)]
                cell["ice_from"] = "neighbours"
            else:
                cell["ice_from"] = "none"
        if cell["lake_cover"] >= lake:
            if land:
                cell["land_snow"] = [sum(o["snow"][m] for o in land) / len(land) for m in range(n)]
                cell["snow_from"] = "neighbours (lake cell)"
            continue
        for m in range(n):
            if cell["snow"][m] < gate and cell["lake_ice"][m] >= ice_gate:
                good = [o["snow"][m] for o in land if o["snow"][m] >= gate]
                if good:
                    cell["land_snow"][m] = sum(good) / len(good)
                    cell["snow_from"] = "neighbours (ice cell)"


def snow_at_height(cell: dict, elev_m: float, cfg: Optional[dict] = None) -> list[float]:
    """Land snow share per month for ground at ``elev_m``: the cell's share, raised where the ground stands well
    above the model surface and the lapse cooled month is cold (``snow_at_height`` in the config)."""
    s = (cfg or SNOWKITE_TERRAIN)["snow_at_height"]
    out = list(cell["land_snow"])
    if cell.get("model_elev_m") is None or elev_m - cell["model_elev_m"] < s["min_above_model_m"]:
        return out
    above_km = (elev_m - cell["model_elev_m"]) / 1000.0
    for m, t in enumerate(cell.get("temp_c") or []):
        if t is not None and t - s["lapse_c_per_km"] * above_km <= s["cold_c"] and out[m] >= s["min_cell_share"]:
            out[m] = max(out[m], s["share"])
    return out


def candidate_rule(cell: dict, cfg: Optional[dict] = None) -> dict:
    """``candidate`` (by ``wind``, ``terrain`` or both), ``snow_ok`` and ``ice_ok`` (some month passes) and a
    ``score`` for ordering (best month of usable 10 m wind share x surface share)."""
    c = cfg or SNOWKITE_TERRAIN
    lo, hi = c["usable_wind_ms"]
    gate, ice_gate = c["min_snow_day_share"], c["min_ice_day_share"]
    usable = [band_share(s, lo, hi) or 0.0 for s in cell["wind10"]]
    surface = [max(s, i) for s, i in zip(cell["land_snow"], cell["lake_ice"])]
    ok = [s >= gate or i >= ice_gate for s, i in zip(cell["land_snow"], cell["lake_ice"])]
    snow_low = any(s >= gate for s in cell["land_snow"])
    snow_ok = snow_low or (cell["max_m"] is not None and any(s >= gate for s in snow_at_height(cell, cell["max_m"], c)))
    ice_ok = any(i >= ice_gate for i in cell["lake_ice"])
    by_wind = any(o and u >= c["min_usable_wind_share"] for o, u in zip(ok, usable))
    floor = c["high_terrain_m"]["alaska" if cell["state"] == "AK" else "lower48"]
    by_terrain = bool(cell["max_m"] is not None and cell["max_m"] >= floor and snow_ok and cell["levels"])
    return {"candidate": [k for k, v in (("wind", by_wind), ("terrain", by_terrain)) if v],
            "snow_ok": snow_ok, "snow_high_only": snow_ok and not snow_low, "ice_ok": ice_ok, "usable10": usable,
            "score": max(u * s for u, s in zip(usable, surface))}


def load_cells(cfg: Optional[dict] = None) -> tuple[dict, dict]:
    """(cells, surface extract) from the committed extracts; the free air extract and cell heights are optional."""
    surface = json.loads(SURFACE_MONTHLY.read_text(encoding="utf-8"))
    levels = json.loads(LEVELS_EXTRACT.read_text(encoding="utf-8")) if LEVELS_EXTRACT.is_file() else None
    elevation = json.loads(CELL_ELEVATION.read_text(encoding="utf-8")) if CELL_ELEVATION.is_file() else None
    return build_cells(surface, levels, elevation, cfg), surface


# ============================================================================ measured wind (ISD stations)
STATION_BIAS = OUT_DIR / "station_bias.json"


def load_stations(months: Sequence[int]) -> list[dict]:
    """Stations of the ISD extract with their counts as shares, months in the given order."""
    if not ISD_EXTRACT.is_file():
        return []
    d = json.loads(ISD_EXTRACT.read_text(encoding="utf-8"))
    order = [d["months"].index(mo) if mo in d["months"] else None for mo in months]
    s = d["stations"]
    return [{"id": s["id"][i], "name": s["name"][i], "state": s["state"][i], "lat": s["lat"][i], "lon": s["lon"][i],
             "elev_m": s["elev_m"][i],
             "n": [s["n"][i][o] if o is not None else 0 for o in order],
             "speed": [shares(s["speed"][i][o]) if o is not None else None for o in order],
             "dir": [shares(s["dir"][i][o]) if o is not None else None for o in order]}
            for i in range(len(s["id"]))]


def station_comparison(cells: dict, surface: dict, stations: list[dict], cfg: Optional[dict] = None) -> dict:
    """Measured wind against ERA5 and against the model at every station that has a cell: per station its terrain
    position, exposure and the usable shares and upper quartile speeds over the core months, and per class the
    medians. Each station gains ``band`` and a usable ``elev_m``."""
    c = cfg or SNOWKITE_TERRAIN
    grid, months = surface["grid"], surface["months"]
    lo, hi = c["usable_wind_ms"]
    core = [m for m, mo in enumerate(months) if mo in c["bias"]["core_months"]]
    rows = []
    for st in stations:
        cell = cells.get((round((grid["lat_max"] - st["lat"]) / grid["step_deg"]), round((st["lon"] - grid["lon_min"]) / grid["step_deg"])))
        if cell is None or cell["model_elev_m"] is None:
            continue
        ctx = coarse_context(COARSE_ZOOM, int(px_x(st["lon"], COARSE_ZOOM)), int(px_y(st["lat"], COARSE_ZOOM)), 1, 1, c)
        elev = st["elev_m"] if st["elev_m"] is not None else float(ctx["coarse"][ctx["rows"][0], ctx["cols"][0]])
        st["elev_m"] = elev
        st["band"] = BANDS[int(terrain_bands(ctx, cell["model_elev_m"], c)[0, 0])]
        n = len(months)
        free_dir = pooled([free_air_shares(cell["levels"], elev, m)[1] for m in range(n)], core) if cell["levels"] else None
        first = free_dir or pooled(cell["dir10"], core) or pooled(cell["dir10"], range(n))
        stand = standing_and_shelter(ctx, np.array([0]), np.array([0]), np.array([elev]), top_directions(first)[0] * 45.0 if first else 270.0,
                                     cell["model_elev_m"], c)
        exposure = exposure_weight(stand["standing_m"], stand["shelter"], c) if cell["levels"] else 0.0
        wind = patch_wind(cell, exposure, elev, c)
        ok = lambda m: st["n"][m] >= c["station"]["min_month_obs"] and st["speed"][m] is not None and cell["wind10"][m] is not None  # noqa: E731
        use = [m for m in core if ok(m)] or [m for m in range(n) if ok(m)]
        if not use:
            continue
        measured = _weighted([(st["n"][m], st["speed"][m]) for m in use])
        era5 = _weighted([(st["n"][m], cell["wind10"][m]) for m in use])
        model = _weighted([(st["n"][m], wind["speed"][m]) for m in use])
        relief = cell.get("relief_wide_m")
        rows.append({"id": st["id"], "name": st["name"], "state": st["state"], "lat": st["lat"], "lon": st["lon"],
                     "elev_m": elev, "band": st["band"], "above_model_m": elev - cell["model_elev_m"], "relief_m": relief,
                     "exposure": exposure, "class": bias_class(st["band"], elev - cell["model_elev_m"], relief, c, st["state"]),
                     "usable": [band_share(x, lo, hi) for x in (measured, era5, model)],
                     "q75_ms": [quantile_speed(x, 0.75) for x in (measured, era5, model)], "_model": model})
    med = lambda v: float(np.median(v)) if len(v) else None  # noqa: E731
    classes: dict[str, dict] = {}
    in_class = lambda r, key: all(a in ("*", b) for a, b in zip(key.split("|"), r["class"].split("|")))  # noqa: E731
    any_height = lambda k: "|".join([k.split("|")[0], "*"] + k.split("|")[2:])  # noqa: E731
    for key in sorted({r["class"] for r in rows} | {any_height(r["class"]) for r in rows}):
        height = key.split("|")[1]
        group = [r for r in rows if in_class(r, key)]
        classes[key] = {"n": len(group),
                        "ratio_era5": med([r["q75_ms"][0] / r["q75_ms"][1] for r in group if r["q75_ms"][1]]),
                        "ratio_model": med([r["q75_ms"][0] / r["q75_ms"][2] for r in group if r["q75_ms"][2]]),
                        "usable_measured": med([r["usable"][0] for r in group]),
                        "usable_era5": med([r["usable"][1] for r in group]),
                        "usable_model": med([r["usable"][2] for r in group])}
    n_bins = len(surface["speed_edges_ms"])
    for key, row in classes.items():      # the ratio each class applies: only when it helps the usable share
        group = [r for r in rows if in_class(r, key)]
        r0 = row["ratio_model"]
        bounded = None if r0 is None else max(c["bias"]["bounds"][0], min(c["bias"]["bounds"][1], r0))
        scaled = med([band_share(scale_shares(r["_model"], bounded, n_bins), lo, hi) for r in group]) if bounded else None
        row["usable_scaled"] = scaled
        row["ratio_applied"] = class_ratio(r0, row["usable_measured"], row["usable_model"], scaled, c) if scaled is not None else 1.0
    for r in rows:    # what the class correction leaves at each station
        ratio = bias_ratio(classes, r["class"], c)
        fixed = scale_shares(r.pop("_model"), ratio, n_bins) if ratio != 1.0 else r.pop("_model")
        r["usable"].append(band_share(fixed, lo, hi))
        r["ratio_applied"] = ratio
    for key, row in classes.items():
        row["usable_corrected"] = med([r["usable"][3] for r in rows if in_class(r, key)])
    return {"classes": classes, "stations": rows}


def attach_stations(cells: dict, stations: list[dict], cfg: Optional[dict] = None) -> None:
    """Give every cell the stations (those with a terrain position) that could speak for a patch in it."""
    c = cfg or SNOWKITE_TERRAIN
    reach = c["station"]["max_km"] + 25.0
    for cell in cells.values():
        cell["stations"] = []
    for st in stations:
        if "band" not in st:
            continue
        probe_cell = {"lat": st["lat"], "lon": st["lon"], "step": 0.25,
                      "row": round((72.0 - st["lat"]) / 0.25), "col": round((st["lon"] + 170.0) / 0.25)}
        home = cells.get((probe_cell["row"], probe_cell["col"]))
        for cell in neighbours(cells, probe_cell, reach) + ([home] if home else []):
            cell["stations"].append(st)


def load_model(cfg: Optional[dict] = None, recompute: bool = False, log: Any = print) -> tuple[dict, dict, dict]:
    """(cells, surface extract, config with the station bias table). The station comparison is read from
    ``station_bias.json`` when present, else computed (and written when ``recompute``)."""
    c = dict(cfg or SNOWKITE_TERRAIN)
    cells, surface = load_cells(c)
    stations = load_stations(surface["months"])
    table = None
    if stations and STATION_BIAS.is_file() and not recompute:
        saved = json.loads(STATION_BIAS.read_text(encoding="utf-8"))
        table = saved["classes"]
        known = {r["id"]: r for r in saved["stations"]}
        for st in stations:
            if st["id"] in known:
                st["band"], st["elev_m"] = known[st["id"]]["band"], known[st["id"]]["elev_m"]
    elif stations:
        grid = surface["grid"]
        tiles = set()
        for st in stations:
            x, y = int(px_x(st["lon"], COARSE_ZOOM)), int(px_y(st["lat"], COARSE_ZOOM))
            tiles |= {(COARSE_ZOOM, tx, ty) for tx in range((x - 60) // 256, (x + 60) // 256 + 1) for ty in range((y - 60) // 256, (y + 60) // 256 + 1)}
        with cf.ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(lambda t: len(tile_bytes(*t)), sorted(tiles)))
        result = station_comparison(cells, surface, stations, c)
        table = result["classes"]
        if recompute:
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            STATION_BIAS.write_text(json.dumps({
                "as_of": dt.date.today().isoformat(), "confidence": "estimated",
                "source_ids": ["noaa-isd-lite", "era5-arco-surface", "era5-arco-levels", "aws-terrain-tiles"],
                "note": "Measured station wind against ERA5 10 m wind and against the model wind (10 m wind blended with "
                        "the free air by exposure), December to March where the station has data. ratio = measured upper "
                        "quartile speed over the other's; usable = share of hours at 3 to 11 m/s, in the order measured, "
                        "ERA5, model, model after the class correction. Classes: terrain position | height against the "
                        "model surface | rugged or smooth cell | Alaska or lower 48; * = any height.",
                "classes": _r(table, 3), "stations": _r(result["stations"], 3)}, separators=(",", ":")) + "\n", encoding="utf-8")
            log(f"station comparison: {len(result['stations'])} stations, {len(table)} classes")
    c["_bias"] = table
    attach_stations(cells, stations, c)
    return cells, surface, c


# ============================================================================ roads and places (Natural Earth)
def read_dbf(data: bytes, wanted: Sequence[str]) -> list[dict]:
    """The wanted text fields of every record of a dBASE file."""
    n, header_len, record_len = struct.unpack("<IHH", data[4:12])
    fields, pos, at = {}, 32, 1
    while data[pos] != 0x0D:
        name = data[pos:pos + 11].split(b"\0")[0].decode("ascii")
        fields[name] = (at, data[pos + 16])
        at += data[pos + 16]
        pos += 32
    out = []
    for k in range(n):
        rec = data[header_len + k * record_len:header_len + (k + 1) * record_len]
        out.append({name: rec[fields[name][0]:fields[name][0] + fields[name][1]].decode("utf-8", "replace").strip()
                    for name in wanted})
    return out


def read_shp(data: bytes) -> list[Any]:
    """Shapes of a shapefile in record order: an (n, 2) lon lat array per part for polylines (a list of parts per
    record), a (lon, lat) tuple for points, None for an empty shape."""
    out: list[Any] = []
    pos = 100
    while pos + 8 <= len(data):
        (words,) = struct.unpack(">i", data[pos + 4:pos + 8])
        body = data[pos + 8:pos + 8 + 2 * words]
        pos += 8 + 2 * words
        (kind,) = struct.unpack("<i", body[:4])
        if kind == 1:
            out.append(struct.unpack("<2d", body[4:20]))
        elif kind in (3, 5):
            parts_n, points_n = struct.unpack("<2i", body[36:44])
            starts = list(struct.unpack(f"<{parts_n}i", body[44:44 + 4 * parts_n])) + [points_n]
            pts = np.frombuffer(body, dtype="<f8", count=2 * points_n, offset=44 + 4 * parts_n).reshape(points_n, 2)
            out.append([pts[starts[k]:starts[k + 1]] for k in range(parts_n)])
        else:
            out.append(None)
    return out


def resample_line(points: Any, spacing_km: float) -> Any:
    """Points every ``spacing_km`` or closer along a lon lat line, both ends kept."""
    pts = np.asarray(points, dtype=np.float64)
    if len(pts) < 2:
        return pts
    mid = np.radians((pts[1:, 1] + pts[:-1, 1]) / 2)
    seg = np.hypot((pts[1:, 0] - pts[:-1, 0]) * np.cos(mid), pts[1:, 1] - pts[:-1, 1]) * 111.2
    along = np.concatenate(([0.0], np.cumsum(seg)))
    n = max(2, int(math.ceil(along[-1] / spacing_km)) + 1)
    at = np.linspace(0.0, along[-1], n)
    return np.column_stack([np.interp(at, along, pts[:, 0]), np.interp(at, along, pts[:, 1])])


def nearest_km(lons: Any, lats: Any, to_lons: Any, to_lats: Any, chunk: int = 512) -> Any:
    """Distance (km) from every (lon, lat) to the nearest of the target points; inf with no targets."""
    lons, lats = np.asarray(lons, dtype=np.float64), np.asarray(lats, dtype=np.float64)
    out = np.full(lons.shape, np.inf)
    if not len(to_lons):
        return out
    tl, ta = np.asarray(to_lons, dtype=np.float64), np.asarray(to_lats, dtype=np.float64)
    flat_lon, flat_lat, flat_out = lons.ravel(), lats.ravel(), out.ravel()
    for a in range(0, len(flat_lon), chunk):
        lo, la = flat_lon[a:a + chunk, None], flat_lat[a:a + chunk, None]
        dx = (tl[None, :] - lo) * np.cos(np.radians(la))
        flat_out[a:a + chunk] = (np.hypot(dx, ta[None, :] - la) * 111.2).min(axis=1)
    return flat_out.reshape(lons.shape)


def natural_earth_zip(name: str) -> Any:
    import zipfile  # noqa: PLC0415

    path = DOWNLOAD_DIR / "naturalearth" / f"{name}.zip"
    if not path.is_file():
        _save(path, http_get(NATURAL_EARTH_URL.format(name=name)))
    return zipfile.ZipFile(path)


ROADS_CACHE = DOWNLOAD_DIR / "naturalearth" / "roads_points.npz"
PLACES_CACHE = DOWNLOAD_DIR / "naturalearth" / "places.json"


def prepare_access(cfg: Optional[dict] = None, log: Any = print) -> None:
    """Download the Natural Earth roads, places and airports once and cache road points every 300 m (class 0 =
    numbered highway, 1 = other paved road) and the place and airport lists."""
    a = (cfg or SNOWKITE_TERRAIN)["access"]
    if not ROADS_CACHE.is_file():
        z = natural_earth_zip("ne_10m_roads_north_america")
        attrs = read_dbf(z.read("ne_10m_roads_north_america.dbf"), ["class", "type"])
        shapes = read_shp(z.read("ne_10m_roads_north_america.shp"))
        lon, lat, cls = [], [], []
        for rec, parts in zip(attrs, shapes):
            if parts is None or rec["type"] not in a["paved_types"]:
                continue
            kind = 0 if rec["class"] in a["highway_classes"] else 1
            for part in parts:
                pts = resample_line(part, 0.3)
                lon.append(pts[:, 0])
                lat.append(pts[:, 1])
                cls.append(np.full(len(pts), kind, np.int8))
        ROADS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(ROADS_CACHE, lon=np.concatenate(lon).astype(np.float32),
                            lat=np.concatenate(lat).astype(np.float32), cls=np.concatenate(cls))
        log(f"roads: {sum(len(x) for x in lon)} points")
    if not PLACES_CACHE.is_file():
        z = natural_earth_zip("ne_10m_populated_places")
        places = [[p["NAME"], p["ADM1NAME"], float(p["LONGITUDE"]), float(p["LATITUDE"])]
                  for p in read_dbf(z.read("ne_10m_populated_places.dbf"), ["NAME", "ADM0_A3", "ADM1NAME", "LATITUDE", "LONGITUDE"])
                  if p["ADM0_A3"] in ("USA", "CAN")]
        z = natural_earth_zip("ne_10m_airports")
        names = read_dbf(z.read("ne_10m_airports.dbf"), ["name", "iata_code"])
        airports = [[n["name"], n["iata_code"], pt[0], pt[1]] for n, pt in zip(names, read_shp(z.read("ne_10m_airports.shp")))
                    if pt is not None and -170 <= pt[0] <= -60 and 24 <= pt[1] <= 72]
        _save(PLACES_CACHE, json.dumps({"places": places, "airports": airports}).encode())


_ROADS: Optional[dict] = None


def roads() -> dict:
    """Road points in memory, indexed by half degree bins."""
    global _ROADS  # noqa: PLW0603
    if _ROADS is None:
        if not ROADS_CACHE.is_file():
            _ROADS = {"lon": np.zeros(0), "lat": np.zeros(0), "cls": np.zeros(0, np.int8), "bins": {}}
            return _ROADS
        with np.load(ROADS_CACHE) as z:
            lon, lat, cls = z["lon"].astype(np.float64), z["lat"].astype(np.float64), z["cls"]
        key = (np.floor(lon * 2).astype(np.int64) + 1000) * 10000 + np.floor(lat * 2).astype(np.int64) + 1000
        order = np.argsort(key, kind="stable")
        lon, lat, cls, key = lon[order], lat[order], cls[order], key[order]
        uniq, start = np.unique(key, return_index=True)
        ends = list(start[1:]) + [len(key)]
        _ROADS = {"lon": lon, "lat": lat, "cls": cls,
                  "bins": {int(k): (int(a), int(b)) for k, a, b in zip(uniq.tolist(), start.tolist(), ends)}}
    return _ROADS


def roads_near(west: float, south: float, east: float, north: float, kind: int) -> tuple[Any, Any]:
    """Road points of a class (0 = highway only, 1 = any paved road) in the half degree bins around a box; the
    search widens until some are found (1, 3, 8 then 24 degrees)."""
    r = roads()
    for pad in (0.5, 1.5, 4.0, 12.0):
        idx = []
        for bx in range(math.floor((west - pad) * 2), math.floor((east + pad) * 2) + 1):
            for by in range(math.floor((south - pad) * 2), math.floor((north + pad) * 2) + 1):
                span = r["bins"].get((bx + 1000) * 10000 + by + 1000)
                if span:
                    idx.append(np.arange(span[0], span[1]))
        if idx:
            sel = np.concatenate(idx)
            if kind == 0:
                sel = sel[r["cls"][sel] == 0]
            if len(sel):
                return r["lon"][sel], r["lat"][sel]
    return np.zeros(0), np.zeros(0)


PARKS_CACHE = DOWNLOAD_DIR / "naturalearth" / "parks.json"


def load_parks() -> list[dict]:
    """National Park Service units of Natural Earth (name, type, rings, bounding box); cached."""
    if PARKS_CACHE.is_file():
        return json.loads(PARKS_CACHE.read_text(encoding="utf-8"))
    out = []
    try:
        z = natural_earth_zip("ne_10m_parks_and_protected_lands")
        base = "ne_10m_parks_and_protected_lands_scale_rank"
        for rec, parts in zip(read_dbf(z.read(base + ".dbf"), ["unit_name", "unit_type"]), read_shp(z.read(base + ".shp"))):
            if not parts:
                continue
            rings = [[[round(float(x), 3), round(float(y), 3)] for x, y in part[::max(1, len(part) // 400)]] for part in parts]
            xs, ys = [x for r in rings for x, _ in r], [y for r in rings for _, y in r]
            out.append({"name": rec["unit_name"], "type": rec["unit_type"], "rings": rings, "box": [min(xs), min(ys), max(xs), max(ys)]})
    except Exception:  # noqa: BLE001 - the layer is optional
        return []
    _save(PARKS_CACHE, json.dumps(out).encode())
    return out


def land_note(lat: float, lon: float, parks: Sequence[dict], cfg: Optional[dict] = None) -> Optional[dict]:
    """The park unit a point lies in (an odd number of the unit's rings contain it), else the nearest unit within
    ``land_note_km``, else None. A hook for the land rules, never a rule itself."""
    reach = (cfg or SNOWKITE_TERRAIN)["land_note_km"]
    pad = reach / 111.0 / max(0.2, math.cos(math.radians(lat)))
    best = None
    for park in parks:
        x0, y0, x1, y1 = park["box"]
        if not (x0 - pad <= lon <= x1 + pad and y0 - reach / 111.0 <= lat <= y1 + reach / 111.0):
            continue
        if sum(point_in_ring(lon, lat, ring) for ring in park["rings"]) % 2:
            return {"unit": park["name"], "type": park["type"], "relation": "inside", "km": 0}
        km = min(haversine_km(lat, lon, y, x) for ring in park["rings"] for x, y in ring)
        if km <= reach and (best is None or km < best["km"]):
            best = {"unit": park["name"], "type": park["type"], "relation": "near", "km": round(km)}
    return best


def compass(from_lat: float, from_lon: float, to_lat: float, to_lon: float) -> str:
    """Sector (N, NE, ...) of the bearing from one point to another."""
    dx = (to_lon - from_lon) * math.cos(math.radians((from_lat + to_lat) / 2))
    return SECTORS[int(((math.degrees(math.atan2(dx, to_lat - from_lat)) + 360 + 22.5) % 360) // 45)]


def nearest_named(lat: float, lon: float, items: Sequence[Sequence[Any]]) -> Optional[dict]:
    """The nearest of ``[name, extra, lon, lat]`` items: name, extra, km and the sector the point lies in from it."""
    best, best_km = None, math.inf
    for item in items:
        if abs(item[3] - lat) > 6:
            continue
        km = haversine_km(lat, lon, item[3], item[2])
        if km < best_km:
            best, best_km = item, km
    if best is None:
        return None
    return {"name": best[0], "extra": best[1], "km": round(best_km), "bearing": compass(best[3], best[2], lat, lon)}


def access_points(road_km: Optional[float], cfg: Optional[dict] = None) -> Optional[float]:
    """0 to 1: 1 at ``full_km`` or nearer to a highway class road, 0 at ``zero_km``, linear in log distance."""
    if road_km is None:
        return None
    a = (cfg or SNOWKITE_TERRAIN)["access"]
    d = max(road_km, a["full_km"])
    return max(0.0, 1.0 - math.log(d / a["full_km"]) / math.log(a["zero_km"] / a["full_km"]))


# ============================================================================ analysis
def box_mean(a: Any, radius: int) -> Any:
    """Mean over the (2 radius + 1) square around every pixel, the square cut at the edges."""
    a = np.asarray(a, dtype=np.float64)
    h, w = a.shape
    total = np.zeros((h + 1, w + 1))
    total[1:, 1:] = a.cumsum(axis=0).cumsum(axis=1)
    r0, r1 = np.clip(np.arange(h) - radius, 0, h), np.clip(np.arange(h) + radius + 1, 0, h)
    c0, c1 = np.clip(np.arange(w) - radius, 0, w), np.clip(np.arange(w) + radius + 1, 0, w)
    s = total[r1][:, c1] - total[r0][:, c1] - total[r1][:, c0] + total[r0][:, c0]
    return s / ((r1 - r0)[:, None] * (c1 - c0)[None, :])


def coarse_context(z: int, wx0: int, wy0: int, w: int, h: int, cfg: Optional[dict] = None, loader: Any = None) -> dict:
    """The zoom 7 surroundings of a window (origin wx0, wy0 at zoom z, w x h pixels): heights, their mean within
    the near and far distance, and the coarse row and column of every window row and column."""
    e = (cfg or SNOWKITE_TERRAIN)["exposure"]
    shift = z - COARSE_ZOOM
    px = pixel_m(lat_of_px(wy0 + h / 2, z), COARSE_ZOOM)
    pad = int(math.ceil(e["far_km"] * 1000 / px)) + 1
    cx0, cy0 = (wx0 >> shift) - pad, (wy0 >> shift) - pad
    cx1, cy1 = ((wx0 + w - 1) >> shift) + pad + 1, ((wy0 + h - 1) >> shift) + pad + 1
    coarse = np.maximum((loader or elevation_window)(COARSE_ZOOM, cx0, cy0, cx1, cy1), 0.0).astype(np.float64)
    return {"coarse": coarse, "px_m": px,
            "near": box_mean(coarse, max(1, round(e["near_km"] * 1000 / px))),
            "far": box_mean(coarse, max(1, round(e["far_km"] * 1000 / px))),
            "rows": ((wy0 + np.arange(h)) >> shift) - cy0, "cols": ((wx0 + np.arange(w)) >> shift) - cx0}


BANDS = ["basin", "bench", "crest", "lake"]


def terrain_bands(ctx: dict, model_elev_m: Optional[float], cfg: Optional[dict] = None) -> Any:
    """Terrain position of every window pixel from the 1 km heights: 0 basin, 1 bench, 2 crest (how far the
    ground stands above the mean of its surroundings and the model surface, against ``exposure.bands_m``)."""
    e = (cfg or SNOWKITE_TERRAIN)["exposure"]
    parts = [ctx["coarse"] - ctx["near"], ctx["coarse"] - ctx["far"]]
    if model_elev_m is not None:
        parts.append(ctx["coarse"] - model_elev_m)
    band = np.digitize(sum(parts) / len(parts), e["bands_m"]).astype(np.int8)
    return band[ctx["rows"]][:, ctx["cols"]]


def standing_and_shelter(ctx: dict, rr: Any, cc: Any, z_fine: Any, from_deg: float, model_elev_m: Optional[float],
                         cfg: Optional[dict] = None) -> dict:
    """How far a set of pixels stands above its surroundings and how sheltered it is from ``from_deg``."""
    e = (cfg or SNOWKITE_TERRAIN)["exposure"]
    cr, ccol = ctx["rows"][rr], ctx["cols"][cc]
    z = np.asarray(z_fine, dtype=np.float64)
    above_near = float(np.mean(z - ctx["near"][cr, ccol]))
    above_far = float(np.mean(z - ctx["far"][cr, ccol]))
    parts = [above_near, above_far]
    above_model = None
    if model_elev_m is not None:
        above_model = float(z.mean() - model_elev_m)
        parts.append(above_model)
    a = math.radians(from_deg)
    hmax, wmax = ctx["coarse"].shape
    tan = np.zeros(len(z))
    for k in range(1, int(e["shelter_reach_km"] * 1000 // ctx["px_m"]) + 1):
        r2 = np.clip(cr + int(round(-math.cos(a) * k)), 0, hmax - 1)
        c2 = np.clip(ccol + int(round(math.sin(a) * k)), 0, wmax - 1)
        tan = np.maximum(tan, (ctx["coarse"][r2, c2] - z) / (k * ctx["px_m"]))
    shelter = float(np.mean(np.clip((tan - e["shelter_zero_tan"]) / (e["shelter_full_tan"] - e["shelter_zero_tan"]), 0.0, 1.0)))
    return {"above_near_m": above_near, "above_far_m": above_far, "above_model_m": above_model,
            "standing_m": sum(parts) / len(parts), "shelter": shelter}


def open_water_mask(elev: Any, z: int, x0: int, y0: int, cfg: Optional[dict] = None) -> Any:
    """Pixels at the stored level of a Great Lake inside the configured box (window origin = global pixel x0, y0)."""
    ow = (cfg or SNOWKITE_TERRAIN)["open_water"]
    h, w = elev.shape
    west, south, east, north = ow["box"]
    lons = np.array([lon_of_px(x0 + k + 0.5, z) for k in range(w)])
    lats = np.array([lat_of_px(y0 + k + 0.5, z) for k in range(h)])
    inside = ((lats >= south) & (lats <= north))[:, None] & ((lons >= west) & (lons <= east))[None, :]
    level = np.zeros(elev.shape, bool)
    if inside.any():
        for value in ow["levels_m"].values():
            level |= np.abs(elev - value) <= ow["tolerance_m"]
    return inside & level


def ground(elev: Any, cover: Any, px_m: float, ice_ok: bool, cfg: Optional[dict] = None,
           snow_ok: bool = True, open_water: Any = None) -> dict:
    """Every per pixel layer of a window: slope, aspect, the kiteable mask and its ingredients. Water counts only
    when the cell's lake ice is reliable (``ice_ok``); land counts only when its snow is (``snow_ok``)."""
    c = cfg or SNOWKITE_TERRAIN
    slope, aspect = slope_aspect(elev, px_m)
    tree = cover[:, :, TREE] >= c["tree_obstacle_share"]
    water = cover[:, :, WATER] >= c["water_pixel_share"]
    sea = water & (elev <= 0.5)
    if open_water is not None:
        sea |= water & open_water
    glacier = cover[:, :, ICE] >= c["ice_pixel_share"]
    kiteable = ((cover[:, :, TREE] <= c["max_tree_share"]) & (cover[:, :, BUILT] <= c["max_built_share"])
                & (cover[:, :, 0] < 0.5) & (slope < c["max_kite_slope_deg"]) & ~sea & np.where(water, ice_ok, snow_ok))
    steep = steepest_neighbor_slope(elev, px_m) >= c["steep_deg"]
    return {"slope": slope, "aspect": aspect, "tree": tree, "water": water, "glacier": glacier, "kiteable": kiteable,
            "steep": steep, "runout": runout_mask(elev, steep, px_m, c["runout_reach_m"], c["runout_alpha_deg"])}


def _center_pixel(rr: Any, cc: Any) -> tuple[int, int]:
    k = int(np.argmin((rr - rr.mean()) ** 2 + (cc - cc.mean()) ** 2))
    return int(rr[k]), int(cc[k])


def best_face(sel: Any, elev: Any, g: dict, shadow: Any, px_m: float, from_deg: float, cfg: Optional[dict] = None) -> Optional[dict]:
    """The best freeride face of a patch: connected 10 to 25 degree ground. Among the three largest faces of at
    least ``face.min_acres`` the one that meets the freeride rule (relief and upslope share) wins, then the
    largest area facing the wind. ``rc`` is a pixel of the face near its center."""
    c = cfg or SNOWKITE_TERRAIN
    _, s2, s3 = c["slope_classes_deg"]
    f = c["freeride"]
    labels, count = label_patches(sel & (g["slope"] >= s2) & (g["slope"] < s3))
    if not count:
        return None
    sizes = np.bincount(labels.ravel())
    sizes[0] = 0
    best = None
    for k in np.argsort(sizes)[::-1][:3].tolist():
        acres = sizes[k] * px_m * px_m / ACRE_M2
        if acres < c["face"]["min_acres"]:
            break
        rr, cc = np.nonzero(labels == k)
        z, aspect = elev[rr, cc], g["aspect"][rr, cc]
        up = upslope_share(aspect, from_deg, c["upslope_tolerance_deg"])
        relief = float(z.max() - z.min())
        face = {"rc": _center_pixel(rr, cc), "acres": float(acres), "relief_m": relief, "upslope_share": up,
                "aspect": SECTORS[int(np.argmax(aspect_histogram(aspect)))], "slope_deg": float(np.median(g["slope"][rr, cc])),
                "north_east_share": float(np.mean((aspect >= 337.5) | (aspect < 112.5))),
                "tree_shadow_share": float(np.mean(shadow[rr, cc])), "runout_share": float(np.mean(g["runout"][rr, cc])),
                "qualifies": bool(relief >= f["min_relief_m"] and up >= f["min_upslope_share"])}
        key = (face["qualifies"], acres * up)
        if best is None or key > best[0]:
            best = (key, face)
    return best[1] if best else None


def patch_metrics(sel: Any, elev: Any, cover: Any, g: dict, shadow: Any, px_m: float, from_deg: float, second_deg: float,
                  cfg: Optional[dict] = None) -> dict:
    """Metrics of one patch (``sel`` = boolean mask over the window; ``shadow`` = tree turbulence shadow for the
    patch's wind direction)."""
    c = cfg or SNOWKITE_TERRAIN
    rr, cc = np.nonzero(sel)
    slope, aspect, z = g["slope"][rr, cc], g["aspect"][rr, cc], elev[rr, cc]
    s1, s2, s3 = c["slope_classes_deg"]
    n = len(rr)
    flat, rolling = float(np.mean(slope < s1)), float(np.mean((slope >= s1) & (slope < s2)))
    steep_sel = (slope >= s2) & (slope < s3)
    along, across = wind_extents(cc * px_m, -rr * px_m, from_deg, px_m)
    sloped = slope >= s1
    faces = aspect[sloped]
    cov = cover[rr, cc].mean(axis=0)
    m = {
        "pixels": n, "acres": n * px_m * px_m / ACRE_M2,
        "slope_share": [flat, rolling, float(np.mean(steep_sel))],
        "slope_median_deg": float(np.median(slope)),
        "typical_slope_deg": float(np.median(slope[sloped])) if sloped.mean() >= 0.05 else float(np.median(slope)),
        "relief_m": float(z.max() - z.min()), "elev_m": float(z.mean()), "elev_min_m": float(z.min()), "elev_max_m": float(z.max()),
        "along_m": along, "across_m": across, "shape_ratio": across / along,
        "tree_shadow_share": float(np.mean(shadow[rr, cc])),
        "runout_share": float(np.mean(g["runout"][rr, cc])),
        "aspect_10_25": aspect_histogram(aspect[steep_sel]) if steep_sel.any() else None,
        "upslope_share": upslope_share(aspect[steep_sel], from_deg, c["upslope_tolerance_deg"]),
        "upslope_share_second": upslope_share(aspect[steep_sel], second_deg, c["upslope_tolerance_deg"]),
        "north_east_share": float(np.mean((faces >= 337.5) | (faces < 112.5))) if faces.size else None,
        "cover": {name: float(cov[k]) for k, name in enumerate(COVER_NAMES) if k and cov[k] >= 0.005},
        "glacier_share": float(np.mean(g["glacier"][rr, cc])), "water_share": float(np.mean(g["water"][rr, cc])),
    }
    # the largest connected piece of ground under the first slope class inside the patch
    r_a, r_b, c_a, c_b = rr.min(), rr.max() + 1, cc.min(), cc.max() + 1
    box = (slice(r_a, r_b), slice(c_a, c_b))
    core_labels, count = label_patches(sel[box] & (g["slope"][box] < s1))
    m["flat_core_acres"], m["flat_core_shadow_share"], m["flat_core_rc"] = 0.0, None, None
    if count:
        sizes = np.bincount(core_labels.ravel())
        sizes[0] = 0
        cr, ccol = np.nonzero(core_labels == int(np.argmax(sizes)))
        m["flat_core_acres"] = float(sizes.max() * px_m * px_m / ACRE_M2)
        m["flat_core_shadow_share"] = float(np.mean(shadow[box][cr, ccol]))
        center = _center_pixel(cr, ccol)
        m["flat_core_rc"] = (center[0] + int(r_a), center[1] + int(c_a))
    face = best_face(sel[box], elev[box], {k: g[k][box] for k in ("slope", "aspect", "runout")}, shadow[box], px_m, from_deg, c)
    if face:
        face["rc"] = (face["rc"][0] + int(r_a), face["rc"][1] + int(c_a))
    m["freeride_face"] = face
    m["steep_above"] = m["runout_share"] > 0
    m["surface"] = "lake_ice" if m["water_share"] >= 0.5 else "glacier" if m["glacier_share"] >= 0.5 else "land"
    m["classes"] = classify(m, c)
    return m


def analyse_window(z: int, x0: int, y0: int, x1: int, y1: int, cell: dict, cfg: Optional[dict] = None,
                   snow_rule: bool = True) -> dict:
    """Layers and patches of the global pixel box [x0, x1) x [y0, y1) with the climate of ``cell``. A margin is
    read around the box so shadows, slopes and steep ground just outside count. Every patch of the minimum size
    is returned with its wind, months in season and metrics, whether or not it passes the gate."""
    c = cfg or SNOWKITE_TERRAIN
    px = pixel_m(lat_of_px((y0 + y1) / 2, z), z)
    margin = int(math.ceil(max(c["runout_reach_m"], c["tree_shadow_m"]) / px)) + 2
    wx0, wy0 = x0 - margin, y0 - margin
    elev = elevation_window(z, wx0, wy0, x1 + margin, y1 + margin)
    cover = cover_shares(z, wx0, wy0, x1 + margin, y1 + margin, c["worldcover_level"])
    h, w = elev.shape
    open_water = open_water_mask(elev, z, wx0, wy0, c)
    if cell.get("sea_share", 0.0) >= c["sea"]["min_cell_share_pct"]:
        open_water |= elev < c["sea"]["max_elev_m"]
    g = ground(elev, cover, px, cell["ice_ok"], c, cell["snow_ok"] if snow_rule else True, open_water)
    inner = np.zeros(elev.shape, bool)
    inner[margin:-margin, margin:-margin] = True
    ctx = coarse_context(z, wx0, wy0, w, h, c)
    # ground is labelled apart by terrain position (basin, bench, crest) and lake ice apart from land
    kind = np.where(g["water"], len(BANDS) - 1, terrain_bands(ctx, cell["model_elev_m"], c))
    labels, count = np.zeros(elev.shape, np.int32), 0
    cluster, clusters = np.zeros(elev.shape, np.int32), 0
    gap = max(1, round(c["zone_gap_m"] / px))
    for k in range(len(BANDS)):
        part = g["kiteable"] & inner & (kind == k)
        if part.any():
            sub, n_sub = label_patches(part)
            labels[part] = sub[part] + count
            count += n_sub
            near, n_near = label_patches(grow(part, gap))      # patches closer than the zone gap share a cluster
            cluster[part] = near[part] + clusters
            clusters += n_near
    sizes = np.bincount(labels.ravel(), minlength=count + 1)
    min_px = c["min_patch_acres"] * ACRE_M2 / (px * px)
    wanted = [k for k in np.flatnonzero(sizes >= min_px).tolist() if k]
    patches = []
    if wanted:
        step = c["access"]["grid_step_px"]
        grid_lon = np.array([lon_of_px(wx0 + k + 0.5, z) for k in range(0, w, step)])
        grid_lat = np.array([lat_of_px(wy0 + k + 0.5, z) for k in range(0, h, step)])
        glon, glat = np.meshgrid(grid_lon, grid_lat)
        road_grid = [nearest_km(glon, glat, *roads_near(grid_lon[0], grid_lat[-1], grid_lon[-1], grid_lat[0], kind))
                     for kind in (0, 1)]
        shadows: dict[int, Any] = {}
        n_months = len(cell["months"])
        core_months = [m for m, mo in enumerate(cell["months"]) if mo in c["score"]["surface"]["core_months"]]
    for k in wanted:
        sel = labels == k
        rr, cc = np.nonzero(sel)
        z_px = elev[rr, cc]
        elev_mean = float(z_px.mean())
        band = int(kind[rr[0], cc[0]])
        surface = cell["lake_ice"] if band == len(BANDS) - 1 else snow_at_height(cell, elev_mean, c)
        # a first wind direction for the shelter test: the free air at the patch height, else the 10 m wind
        free_dir = pooled([free_air_shares(cell["levels"], elev_mean, m)[1] for m in range(n_months)], core_months) if cell["levels"] else None
        first = free_dir or pooled(cell["dir10"], core_months) or pooled(cell["dir10"], range(n_months))
        first_deg = top_directions(first)[0] * 45.0 if first else 270.0
        sub = slice(None, None, max(1, len(rr) // 600))
        stand = standing_and_shelter(ctx, rr[sub], cc[sub], z_px[sub], first_deg, cell["model_elev_m"], c)
        exposure = exposure_weight(stand["standing_m"], stand["shelter"], c) if cell["levels"] else 0.0
        relief = cell.get("relief_wide_m")
        above = elev_mean - cell["model_elev_m"] if cell.get("model_elev_m") is not None else 0.0
        ratio = bias_ratio(c.get("_bias"), bias_class("basin" if band == len(BANDS) - 1 else BANDS[band], above, relief, c,
                                                      cell["state"]), c)
        wind = patch_wind(cell, exposure, elev_mean, c, ratio)
        basis = "era5_corrected" if ratio != 1.0 else "era5_free_air" if exposure > 0.05 else "era5"
        center = _center_pixel(rr, cc)
        center_lon, center_lat = lon_of_px(center[1] + wx0 + 0.5, z), lat_of_px(center[0] + wy0 + 0.5, z)
        measured = station_wind(cell.get("stations") or [], center_lat, center_lon, BANDS[band], elev_mean, n_months, c)
        station = None
        if measured and any(s is not None and wind["speed"][m] is not None for m, s in enumerate(measured[0])):
            for m in range(n_months):
                if measured[0][m] is not None and wind["speed"][m] is not None:
                    wind["speed"][m], wind["dir"][m] = measured[0][m], measured[1][m] or wind["dir"][m]
            basis, station = "station", measured[2]
        stats = [wind_stats(s, c) for s in wind["speed"]]
        usable = [s["usable"] if s else None for s in stats]
        season = season_months(usable, surface, c)
        pool = pooled(wind["dir"], season or core_months) or first
        d1, d2 = top_directions(pool) if pool else (6, 7)
        if d1 not in shadows:
            shadows[d1] = tree_shadow(g["tree"], d1 * 45.0, px, c["tree_shadow_m"])
        m = patch_metrics(sel, elev, cover, g, shadows[d1], px, d1 * 45.0, d2 * 45.0, c)
        to_lonlat = lambda rc: (lon_of_px(rc[1] + wx0 + 0.5, z), lat_of_px(rc[0] + wy0 + 0.5, z))  # noqa: E731
        m["lon"], m["lat"] = center_lon, center_lat
        if m["flat_core_rc"]:
            m["flat_core_lon"], m["flat_core_lat"] = to_lonlat(m.pop("flat_core_rc"))
        else:
            m.pop("flat_core_rc")
        if m["freeride_face"]:
            m["freeride_face"]["lon"], m["freeride_face"]["lat"] = to_lonlat(m["freeride_face"].pop("rc"))
        r_a, r_b, c_a, c_b = rr.min(), rr.max() + 1, cc.min(), cc.max() + 1
        ring = simplify_ring(outline(sel[r_a:r_b, c_a:c_b]), c["max_outline_points"])
        m["outline"] = [[round(lon_of_px(x + c_a + wx0, z), 4), round(lat_of_px(y + r_a + wy0, z), 4)] for x, y in ring]
        gx, gy = cc + wx0, rr + wy0
        # pixels on the box edge, keyed so the neighbour box produces the same key (for joining across cells)
        m["_border"] = ([f"{band}v{z}:{x0}:{y}" for y in gy[gx == x0].tolist()] + [f"{band}v{z}:{x1}:{y}" for y in gy[gx == x1 - 1].tolist()]
                        + [f"{band}h{z}:{y0}:{x}" for x in gx[gy == y0].tolist()] + [f"{band}h{z}:{y1}:{x}" for x in gx[gy == y1 - 1].tolist()])
        m["edge"] = bool(m["_border"])
        m["_border"].append(f"c{z}:{x0}:{y0}:{int(cluster[rr[0], cc[0]])}")
        m["label"] = k
        m["band"] = BANDS[band]
        m["exposure"] = {"weight": exposure, **stand}
        m["wind_basis"], m["station"], m["bias_ratio"] = basis, station, ratio
        m["dir"], m["dir2"] = d1, d2
        m["dir_share"], m["dir2_share"] = (pool[d1], pool[d2]) if pool else (None, None)
        m["wind_speed"], m["wind_dir"] = wind["speed"], wind["dir"]
        m["usable"], m["surface_share"], m["season"] = usable, list(surface), season
        m["road_km"], m["paved_km"] = (float(grid[rr // step, cc // step].min()) for grid in road_grid)
        patches.append(m)
    core = (slice(margin, -margin), slice(margin, -margin))
    return {"z": z, "px_m": px, "margin": margin, "elev": elev, "cover": cover, "ground": g, "labels": labels,
            "patches": patches, "x0": wx0, "y0": wy0,
            "open_share": float(g["kiteable"][core].mean()), "tree_share": float(cover[core][:, :, TREE].mean()),
            "flat_open_share": float((g["kiteable"][core] & (g["slope"][core] < c["slope_classes_deg"][0])).mean())}


def cell_box(cell: dict, cfg: Optional[dict] = None) -> tuple[int, int, int, int, int]:
    """(zoom, x0, y0, x1, y1): the global pixel box of an ERA5 cell. Neighbouring cells share their edges."""
    z = zoom_for(cell["lat"], cfg)
    half = cell["step"] / 2
    return (z, round(px_x(cell["lon"] - half, z)), round(px_y(cell["lat"] + half, z)),
            round(px_x(cell["lon"] + half, z)), round(px_y(cell["lat"] - half, z)))


def process_cell(cell: dict, cfg: Optional[dict] = None) -> dict:
    """Patches of a cell, largest first, each with its id, cell and state. Patches with no month in season are
    counted and dropped."""
    c = cfg or SNOWKITE_TERRAIN
    z, x0, y0, x1, y1 = cell_box(cell, c)
    res = analyse_window(z, x0, y0, x1, y1, cell, c)
    out, failed = [], 0
    for k, m in enumerate(sorted(res["patches"], key=lambda p: -p["acres"]), 1):
        if not m["season"]:
            failed += 1
            continue
        m.update({"id": f"r{cell['row']}c{cell['col']}-{k}", "cell": [cell["row"], cell["col"]], "state": cell["state"],
                  "gust": cell["gust"], "thaw": cell["thaw"], "snow_from": cell["snow_from"], "ice_from": cell["ice_from"]})
        out.append(m)
    return {"cell": {k: cell[k] for k in ("row", "col", "state", "candidate", "score", "max_m")},
            "patches": out, "failed": failed, "open_share": res["open_share"],
            "tree_share": res["tree_share"], "flat_open_share": res["flat_open_share"], "px_m": res["px_m"]}


def _process_group(args: tuple[list[dict], dict]) -> list[dict]:
    cells, cfg = args
    return [process_cell(cell, cfg) for cell in cells]


# ============================================================================ zones
def union_touching(patches: Sequence[dict], allow: Any = None) -> list[int]:
    """Root index of every patch after joining patches that share a cell edge key in ``_border`` (and, when
    ``allow`` is given, only pairs it accepts)."""
    parent = list(range(len(patches)))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    seen: dict[str, list[int]] = {}
    for k, p in enumerate(patches):
        for key in p.get("_border", []):
            for other in seen.setdefault(key, []):
                if allow is None or allow(patches[other], p):
                    a, b = find(other), find(k)
                    if a != b:
                        parent[max(a, b)] = min(a, b)
            if k not in seen[key]:
                seen[key].append(k)
    return [find(k) for k in range(len(patches))]


def convex_hull(points: Sequence[Sequence[float]]) -> list[list[float]]:
    """Convex hull (Andrew's monotone chain), counter clockwise, open."""
    pts = sorted({(float(x), float(y)) for x, y in points})
    if len(pts) <= 2:
        return [list(p) for p in pts]

    def half(seq: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for p in seq:
            while len(out) >= 2 and ((out[-1][0] - out[-2][0]) * (p[1] - out[-2][1])
                                     - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0])) <= 0:
                out.pop()
            out.append(p)
        return out

    lower, upper = half(pts), half(pts[::-1])
    return [list(p) for p in lower[:-1] + upper[:-1]]


def _weighted(items: Sequence[tuple[float, Optional[Sequence[float]]]]) -> Optional[list[float]]:
    have = [(w, a) for w, a in items if a is not None]
    total = sum(w for w, _ in have)
    return [sum(w * a[k] for w, a in have) / total for k in range(len(have[0][1]))] if have and total else None


def _mean(values: Sequence[Optional[float]]) -> Optional[float]:
    have = [v for v in values if v is not None]
    return sum(have) / len(have) if have else None


def log_term(value: Optional[float], floor: float, full: float) -> float:
    """0 at ``floor`` or less, 1 at ``full`` or more, linear in the logarithm between."""
    if not value or value <= floor:
        return 0.0
    return min(1.0, math.log(value / floor) / math.log(full / floor))


def score_zone(g: dict, cfg: Optional[dict] = None) -> dict:
    """The 100 point score of a zone, its freeride variant, its expedition potential and its gates (formula in
    the module docstring). ``g`` needs: ``months``, ``season`` (month indices), per month ``usable``, ``ideal``,
    ``gust``, ``quadrant``, ``surface_share``, ``thaw``; and ``surface``, ``cover``, ``exposure``,
    ``low_angle_acres``, ``min_extent_m``, ``fill``, ``tree_shadow_share``, ``runout_share``, ``road_km``,
    ``acres``, ``expanse_acres``, ``freeride_face``."""
    c = cfg or SNOWKITE_TERRAIN
    sc = c["score"]
    season = g["season"]
    over = lambda key: _mean([g[key][m] for m in season])  # noqa: E731
    w = sc["wind"]
    usable, ideal, gust, quadrant = over("usable"), over("ideal"), over("gust"), over("quadrant")
    wind, dir_term = None, 0.0
    if usable is not None:
        if gust is not None:   # the exposed share of the zone gets an open terrain gust factor
            gust = (1 - g["exposure"]) * gust + g["exposure"] * c["exposure"]["exposed_gust_ratio"]
        gust_term = 1.0 if gust is None else max(0.0, min(1.0, (w["gust_zero"] - gust) / (w["gust_zero"] - w["gust_full"])))
        dir_term = 0.0 if quadrant is None else max(0.0, min(1.0, (quadrant - w["direction_zero"]) / (w["direction_full"] - w["direction_zero"])))
        wind = (w["usable"] * min(1.0, (usable + (ideal or 0.0)) / w["usable_full_at"]) + w["gust"] * gust_term
                + w["direction"] * dir_term)
    s = sc["surface"]
    core = [m for m, mo in enumerate(g["months"]) if mo in s["core_months"]]
    persistence = _mean([g["surface_share"][m] for m in core])
    if g["surface"] in s["type_value"]:
        kind = s["type_value"][g["surface"]]
    else:
        named = {k: v for k, v in g["cover"].items() if k in s["type_value"]}
        kind = sum(s["type_value"][k] * v for k, v in named.items()) / sum(named.values()) if named else 0.5
    thaw = over("thaw")
    reliability = over("surface_share") if g["surface"] == "lake_ice" else (None if thaw is None else 1.0 - thaw)
    surface = None
    if persistence is not None and season:
        surface = s["persistence"] * persistence + s["type"] * kind + s["reliability"] * (reliability or 0.0)
    t = sc["terrain"]
    size = log_term(g["low_angle_acres"], t["area_floor_acres"], t["area_full_acres"])
    shape = min(1.0, g["min_extent_m"] / t["shape_full_m"]) * min(1.0, g["fill"] / t["shape_full_fill"])
    clean = t["obstacles"] * max(0.0, 1.0 - g["tree_shadow_share"] / t["shadow_zero"])
    terrain = t["area"] * math.sqrt(size * shape) + clean + t["avalanche"] * max(0.0, 1.0 - g["runout_share"] / t["runout_zero"])
    face, f = g.get("freeride_face"), sc["freeride"]
    face_terrain = None
    if face and face["qualifies"]:
        face_terrain = (f["relief"] * log_term(face["relief_m"], f["relief_floor_m"] / 1.5, f["relief_full_m"])
                        + f["area"] * log_term(face["acres"], f["area_floor_acres"] / 1.5, f["area_full_acres"])
                        + f["upslope"] * (face["upslope_share"] or 0.0)
                        + f["avalanche"] * max(0.0, 1.0 - face["runout_share"] / t["runout_zero"]))
    reach = access_points(g["road_km"], c)
    access = None if reach is None else sc["access"] * reach
    months = sc["season"]["points"] * min(1.0, len(season) / sc["season"]["full_months"])
    gates = {"season": len(season) >= c["min_season_months"], "size": g["acres"] >= sc["gates"]["min_acres"],
             "avalanche": g["runout_share"] < sc["gates"]["max_runout_share"], "access": access is not None,
             "inputs": wind is not None and surface is not None}
    parts = {"wind": wind, "surface": surface, "terrain": terrain, "access": access, "season": months}
    base = sum(v or 0.0 for k, v in parts.items() if k != "terrain")
    x = sc["expedition"]
    expedition = (x["expanse"] * log_term(g["expanse_acres"], x["expanse_floor_acres"], x["expanse_full_acres"])
                  + x["season"] * min(1.0, len(season) / len(g["months"]))
                  + x["wind"] * (0.7 * min(1.0, (usable or 0.0) / 0.8) + 0.3 * dir_term)) if season else 0.0
    return {"total": round(base + terrain, 1),
            **{k: (None if v is None else round(v, 1)) for k, v in parts.items()},
            "freeride_terrain": None if face_terrain is None else round(face_terrain, 1),
            "freeride_total": None if face_terrain is None else round(base + face_terrain, 1),
            "expedition_potential": round(expedition, 1),
            "gates_failed": [k for k, ok in gates.items() if not ok]}


LISTS = ("flat_ice", "flat_land", "freeride")


def list_scores(zone: dict) -> dict[str, float]:
    """The lists a zone belongs to, with its score in each: ``flat_ice`` (lake and reservoir ice), ``flat_land``
    (land or glacier with a beginner or advanced class), ``freeride`` (land with a qualifying freeride face). A
    zone that fails a gate is in none."""
    score, out = zone["score"], {}
    if score["gates_failed"]:
        return out
    if zone["surface"] == "lake_ice":
        out["flat_ice"] = score["total"]
        return out
    if "beginner" in zone["classes"] or "advanced" in zone["classes"]:
        out["flat_land"] = score["total"]
    if score.get("freeride_total") is not None:
        out["freeride"] = score["freeride_total"]
    return out


def rank_lists(zones: list[dict], cfg: Optional[dict] = None) -> dict[str, list[dict]]:
    """Rank the zones inside each list. One zone is kept per block of ``lists.block_deg`` degrees and list (the
    best); the others of the block are recorded on it as ``also_in_block``. Each kept zone gains
    ``lists[name] = {score, rank, tier}``: outstanding for the top tenth of the list, good to the top 35 percent."""
    c = cfg or SNOWKITE_TERRAIN
    step, tiers = c["score"]["lists"]["block_deg"], c["score"]["tiers"]
    for zone in zones:
        zone["lists"], zone["also_in_block"] = {}, {}
    out = {}
    for name in LISTS:
        best: dict[tuple[int, int], dict] = {}
        members = [(zone, list_scores(zone).get(name)) for zone in zones]
        for zone, score in sorted([t for t in members if t[1] is not None], key=lambda t: (-t[1], t[0]["id"])):
            block = (math.floor(zone["lat"] / step), math.floor(zone["lon"] / step))
            if block in best:
                best[block]["also_in_block"].setdefault(name, []).append(zone["id"])
            else:
                best[block] = zone
                zone["lists"][name] = {"score": score}
        kept = sorted(best.values(), key=lambda zone: (-zone["lists"][name]["score"], zone["id"]))
        top, good = math.ceil(len(kept) * tiers["outstanding"]), math.ceil(len(kept) * tiers["good"])
        for k, zone in enumerate(kept):
            zone["lists"][name].update(rank=k + 1, tier="outstanding" if k < top else "good" if k < good else None)
        out[name] = kept
    return out


def build_zones(patches: list[dict], months: Sequence[int], cfg: Optional[dict] = None, places: Optional[dict] = None) -> list[dict]:
    """One zone per group of touching patches inside a block of cells. Patches gain ``group``, ``expanse_acres``
    and ``size``."""
    c = cfg or SNOWKITE_TERRAIN
    block = c["zone_block_cells"]
    same_block = lambda a, b: (a["cell"][0] // block, a["cell"][1] // block) == (b["cell"][0] // block, b["cell"][1] // block)  # noqa: E731
    wide, local = union_touching(patches), union_touching(patches, same_block)
    expanse: dict[int, float] = {}
    for k, p in enumerate(patches):
        expanse[wide[k]] = expanse.get(wide[k], 0.0) + p["acres"]
    members: dict[int, list[dict]] = {}
    for k, p in enumerate(patches):
        p.pop("_border", None)
        p["expanse_acres"] = expanse[wide[k]]
        p["expanse"] = patches[wide[k]]["id"]
        p["size"] = size_rating(p["expanse_acres"], c)
        p["group"] = "z-" + patches[local[k]]["id"]
        members.setdefault(local[k], []).append(p)
    n = len(months)
    s1, s2, _ = c["slope_classes_deg"]
    zones = []
    for root, ps in members.items():
        ps.sort(key=lambda p: -p["acres"])
        acres = sum(p["acres"] for p in ps)
        wsum = lambda key: sum(p["acres"] * p[key] for p in ps) / acres  # noqa: E731
        speed = [_weighted([(p["acres"], p["wind_speed"][m]) for p in ps]) for m in range(n)]
        direction = [_weighted([(p["acres"], p["wind_dir"][m]) for p in ps]) for m in range(n)]
        stats = [wind_stats(s, c) for s in speed]
        surface_share = [sum(p["acres"] * p["surface_share"][m] for p in ps) / acres for m in range(n)]
        usable = [s["usable"] if s else None for s in stats]
        season = season_months(usable, surface_share, c)
        water = wsum("water_share")
        surface = "lake_ice" if water >= 0.5 else "glacier" if wsum("glacier_share") >= 0.5 else "land"
        slope_share = [sum(p["acres"] * p["slope_share"][k] for p in ps) / acres for k in range(3)]
        cover: dict[str, float] = {}
        for p in ps:
            for name, v in p["cover"].items():
                cover[name] = cover.get(name, 0.0) + v * p["acres"] / acres
        cores = [p for p in ps if p["flat_core_acres"] >= c["beginner"]["min_acres"]
                 and (p["flat_core_shadow_share"] or 0.0) <= c["beginner"]["max_tree_shadow_share"]]
        core = max(cores, key=lambda p: p["flat_core_acres"], default=None)
        faces = [p for p in ps if p["freeride_face"]]
        face_of = max(faces, key=lambda p: (p["freeride_face"]["qualifies"], p["freeride_face"]["acres"] * p["freeride_face"]["upslope_share"]), default=None)
        face = face_of["freeride_face"] if face_of else None
        classes = []
        if core:
            classes.append("beginner")
        a = c["advanced"]
        if slope_share[1] >= a["min_rolling_share"] or (not core and slope_share[0] + slope_share[1] >= a["min_low_angle_share"]):
            classes.append("advanced")
        if (face and face["qualifies"]) or any("freeride" in p["classes"] for p in ps if p["acres"] >= 0.2 * acres):
            classes.append("freeride")
        pool = pooled(direction, season or range(n))
        d1 = top_directions(pool)[0] if pool else None
        elev = sum(p["acres"] * p["elev_m"] for p in ps) / acres
        medians = [s["median_ms"] if s else None for s in stats]
        face_slope = face["slope_deg"] if face else None
        zone = {
            "id": "z-" + patches[root]["id"], "state": ps[0]["state"], "lat": ps[0]["lat"], "lon": ps[0]["lon"],
            "acres": acres, "expanse_acres": expanse[wide[root]], "size": size_rating(expanse[wide[root]], c),
            "patch_count": len(ps), "cells": sorted({tuple(p["cell"]) for p in ps}),
            "surface": surface, "band": ps[0]["band"], "classes": classes, "cover": cover,
            "elev_m": [min(p["elev_min_m"] for p in ps), elev, max(p["elev_max_m"] for p in ps)],
            "slope_share": slope_share, "low_angle_acres": acres * (slope_share[0] + slope_share[1]),
            "min_extent_m": min(ps[0]["along_m"], ps[0]["across_m"]),
            "fill": ps[0]["acres"] * ACRE_M2 / (ps[0]["along_m"] * ps[0]["across_m"]),
            "wind_basis": ps[0].get("wind_basis", "era5"), "station": ps[0].get("station"),
            "exposure": wsum("exposure_weight"), "standing_m": wsum("standing_m"), "shelter": wsum("shelter"),
            "tree_shadow_share": wsum("tree_shadow_share"), "runout_share": wsum("runout_share"),
            "steep_above": any(p["steep_above"] for p in ps),
            "beginner_core": ({"lat": core["flat_core_lat"], "lon": core["flat_core_lon"], "acres": core["flat_core_acres"],
                               "tree_shadow_share": core["flat_core_shadow_share"], "patch": core["id"]} if core else None),
            "freeride_face": ({**face, "patch": face_of["id"]} if face else None),
            "months": list(months), "season": season,
            "usable": usable, "ideal": [s["ideal"] if s else None for s in stats],
            "strong": [s["strong"] if s else None for s in stats], "median_ms": medians,
            "from": [SECTORS[top_directions(d)[0]] if d else None for d in direction],
            "from_share": [max(d) if d else None for d in direction],
            "quadrant": [best_quadrant_share(d) for d in direction],
            "gust": [_mean([p["gust"][m] for p in ps]) for m in range(n)],
            "thaw": [_mean([p["thaw"][m] for p in ps]) for m in range(n)],
            "surface_share": surface_share,
            "prevailing": SECTORS[d1] if d1 is not None else None,
            "kite_flat": [kite_report(v, 0.0, elev, c) for v in medians],
            "kite_slope_deg": face_slope,
            "kite_on_slope": [kite_report(v, face_slope, face_of["elev_m"], c) for v in medians] if face else None,
            "road_km": min(p["road_km"] for p in ps), "paved_km": min(p["paved_km"] for p in ps),
            "snow_from": ps[0]["snow_from"], "ice_from": ps[0]["ice_from"],
            "outline": [[round(x, 4), round(y, 4)] for x, y in convex_hull([pt for p in ps for pt in p["outline"]])],
            "member_ids": [p["id"] for p in ps],
        }
        for key in ("road_km", "paved_km"):
            if not math.isfinite(zone[key]):
                zone[key] = None
        zone["place"] = zone["airport"] = zone["name"] = None
        if places:
            zone["place"] = nearest_named(zone["lat"], zone["lon"], places["places"])
            zone["airport"] = nearest_named(zone["lat"], zone["lon"], places["airports"])
            if zone["place"]:
                at = zone["place"]
                zone["name"] = at["name"] if at["km"] < 2 else f"{at['km']} km {at['bearing']} of {at['name']}"
        zone["score"] = score_zone(zone, c)
        zones.append(zone)
    rank_lists(zones, c)
    return zones


def _r(v: Any, digits: int = 2) -> Any:
    if v is None or isinstance(v, (str, bool)):
        return v
    if isinstance(v, (list, tuple)):
        return [_r(x, digits) for x in v]
    if isinstance(v, dict):
        return {k: _r(x, digits) for k, x in v.items()}
    return round(v, digits) if digits else round(v)


def zone_record(zn: dict, cfg: Optional[dict] = None) -> dict:
    """The compact committed record of a zone: what the map needs. Monthly arrays follow the file's ``months``."""
    face, core = zn["freeride_face"], zn["beginner_core"]
    score = zn["score"]
    return {
        "id": zn["id"], "name": zn["name"], "state": zn["state"], "lat": round(zn["lat"], 4), "lon": round(zn["lon"], 4),
        "lists": zn["lists"], "also_in_block": zn["also_in_block"] or None,
        "score": {k: score[k] for k in ("total", "wind", "surface", "terrain", "access", "season", "freeride_terrain")},
        "expedition_potential": score["expedition_potential"],
        "acres": round(zn["acres"]), "expanse_acres": round(zn["expanse_acres"]), "size": zn["size"],
        "surface": zn["surface"], "band": zn["band"], "classes": zn["classes"], "elev_m": _r(zn["elev_m"], 0),
        "tree_shadow_share": _r(zn["tree_shadow_share"]), "runout_share": _r(zn["runout_share"]),
        "beginner_core": ({"lat": round(core["lat"], 4), "lon": round(core["lon"], 4), "acres": round(core["acres"])} if core else None),
        "freeride_face": ({"lat": round(face["lat"], 4), "lon": round(face["lon"], 4), "acres": round(face["acres"]),
                           "relief_m": round(face["relief_m"]), "upslope_share": _r(face["upslope_share"]),
                           "aspect": face["aspect"], "slope_deg": _r(face["slope_deg"], 1),
                           "solar": "north and east" if face["north_east_share"] >= 0.5 else "south and west",
                           "runout_share": _r(face["runout_share"])} if face and face["qualifies"] else None),
        "season": [zn["months"][m] for m in zn["season"]], "prevailing": zn["prevailing"],
        "wind_basis": zn["wind_basis"], "station": zn["station"] if zn["wind_basis"] == "station" else None,
        "wind": {"usable": _r(zn["usable"]), "median_ms": _r(zn["median_ms"], 1), "from": zn["from"], "gust_ratio": _r(zn["gust"], 1)},
        "surface_share": _r(zn["surface_share"]),
        "kite_m2": {"flat": zn["kite_flat"], "slope_deg": _r(zn["kite_slope_deg"], 1) if face and face["qualifies"] else None,
                    "on_slope": zn["kite_on_slope"] if face and face["qualifies"] else None},
        "access": {"road_km": _r(zn["road_km"], 1), "airport": zn["airport"]["name"] if zn.get("airport") else None,
                   "airport_km": zn["airport"]["km"] if zn.get("airport") else None},
        "land_note": zn.get("land_note"),
        "outline": zn["outline"][:40],
    }


def patch_record(p: dict) -> dict:
    """The compact committed record of a patch."""
    hist = p["aspect_10_25"]
    total = sum(hist) if hist else 0
    e = p["exposure"]
    return {
        "id": p["id"], "group": p["group"], "cell": p["cell"], "state": p["state"],
        "lat": round(p["lat"], 4), "lon": round(p["lon"], 4),
        "acres": round(p["acres"]), "expanse_acres": round(p["expanse_acres"]), "edge": p["edge"], "size": p["size"],
        "classes": p["classes"], "surface": p["surface"], "band": p["band"],
        "slope_share": _r(p["slope_share"], 3), "slope_median_deg": round(p["slope_median_deg"], 1),
        "flat_core_acres": round(p["flat_core_acres"]), "relief_m": round(p["relief_m"]),
        "elev_m": [round(p["elev_min_m"]), round(p["elev_m"]), round(p["elev_max_m"])],
        "exposure": {"weight": _r(e["weight"]), "standing_m": _r(e["standing_m"], 0), "shelter": _r(e["shelter"])},
        "wind": {"from": SECTORS[p["dir"]], "from_share": _r(p["dir_share"]), "second": SECTORS[p["dir2"]],
                 "second_share": _r(p["dir2_share"]), "usable": _r(p["usable"]),
                 "along_m": round(p["along_m"]), "across_m": round(p["across_m"]), "shape_ratio": round(p["shape_ratio"], 2)},
        "season": [p["months"][m] for m in p["season"]],
        "tree_shadow_share": round(p["tree_shadow_share"], 3),
        "steep_above": p["steep_above"], "runout_share": round(p["runout_share"], 3),
        "aspect_10_25": [round(v / total, 2) for v in hist] if total else None,
        "upslope_share": _r(p["upslope_share"]), "upslope_share_second": _r(p["upslope_share_second"]),
        "north_east_share": _r(p["north_east_share"]),
        "cover": {k: round(v, 2) for k, v in p["cover"].items()},
        "road_km": _r(p["road_km"] if math.isfinite(p["road_km"]) else None, 1),
        "outline": p["outline"],
    }


# ============================================================================ commands
def needed_downloads(cells: list[dict], cfg: dict) -> tuple[set, set]:
    tiles, covers = set(), set()
    far = cfg["exposure"]["far_km"] * 1000
    for cell in cells:
        z, x0, y0, x1, y1 = cell_box(cell, cfg)
        px = pixel_m(cell["lat"], z)
        m = int(math.ceil(max(cfg["runout_reach_m"], cfg["tree_shadow_m"]) / px)) + 2
        for ty in range((y0 - m) // 256, (y1 + m - 1) // 256 + 1):
            for tx in range((x0 - m) // 256, (x1 + m - 1) // 256 + 1):
                tiles.add((z, tx, ty))
        shift = z - COARSE_ZOOM
        pad = int(math.ceil(far / pixel_m(cell["lat"], COARSE_ZOOM))) + 2
        for ty in range((((y0 - m) >> shift) - pad) // 256, (((y1 + m) >> shift) + pad) // 256 + 1):
            for tx in range((((x0 - m) >> shift) - pad) // 256, (((x1 + m) >> shift) + pad) // 256 + 1):
                tiles.add((COARSE_ZOOM, tx, ty))
        covers.update(worldcover_tiles(lon_of_px(x0 - m, z), lat_of_px(y1 + m, z), lon_of_px(x1 + m, z), lat_of_px(y0 - m, z)))
    return tiles, covers


def run_cells(cells: list[dict], workers: int, cfg: dict, log: Any = print) -> list[dict]:
    """Download what the cells need, then process them in worker processes (neighbours grouped per worker)."""
    tiles, covers = needed_downloads(cells, cfg)
    log(f"{len(tiles)} terrain tiles, {len(covers)} WorldCover files")
    t0 = time.time()
    prepare_access(cfg, log)
    with cf.ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(lambda t: len(tile_bytes(*t)), sorted(tiles)))
        list(pool.map(lambda t: worldcover_fetch(t[0], t[1], cfg["worldcover_level"]), sorted(covers)))
    log(f"downloads ready in {time.time() - t0:.0f} s")
    groups: dict[tuple, list[dict]] = {}
    for cell in cells:
        groups.setdefault((math.floor(cell["lat"] / 3), math.floor(cell["lon"] / 3)), []).append(cell)
    results = []
    if workers <= 1:
        for part in map(_process_group, [(g, cfg) for g in groups.values()]):
            results += part
    else:
        with cf.ProcessPoolExecutor(max_workers=workers) as pool:
            for n, part in enumerate(pool.map(_process_group, [(g, cfg) for g in groups.values()]), 1):
                results += part
                if n % 10 == 0 or n == len(groups):
                    log(f"group {n} of {len(groups)}: {len(results)} cells, {time.time() - t0:.0f} s")
    results.sort(key=lambda r: (r["cell"]["row"], r["cell"]["col"]))
    return results


EXPEDITION_INPUTS = DOWNLOAD_DIR / "expedition_inputs.pkl"


def save_expedition_inputs(patches: list[dict], zones: list[dict], months: Sequence[int]) -> None:
    """Cache what the expedition builder needs (every patch and zone in season, slimmed), so `expeditions` reruns
    in seconds without the terrain run."""
    import pickle  # noqa: PLC0415

    keep_p = ("id", "cell", "state", "lat", "lon", "acres", "group", "expanse", "elev_m", "elev_min_m", "elev_max_m", "road_km",
              "surface", "band", "outline")
    keep_z = ("id", "state", "name", "lat", "lon", "acres", "expanse_acres", "surface", "season", "usable", "median_ms", "from",
              "surface_share", "lists", "score", "airport", "road_km", "wind_basis")
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with EXPEDITION_INPUTS.open("wb") as fh:
        pickle.dump({"months": list(months), "patches": [{k: p[k] for k in keep_p} for p in patches],
                     "zones": [{k: z[k] for k in keep_z} for z in zones]}, fh, protocol=4)


SOURCE_IDS = ["aws-terrain-tiles", "esa-worldcover-2021", "era5-arco-surface", "era5-arco-levels", "noaa-isd-lite",
              "natural-earth-10m"]


def fetch(count: Optional[int], workers: int, cfg: Optional[dict] = None, log: Any = print, write_patches: bool = False) -> dict:
    cells_all, surface, c = load_model(cfg, recompute=True, log=log)
    months = surface["months"]
    candidates = sorted((cell for cell in cells_all.values() if cell["candidate"]), key=lambda r: (-r["score"], r["row"], r["col"]))
    cells = candidates if count is None else candidates[:count]
    by_reason = {"wind": sum("wind" in x["candidate"] for x in candidates), "terrain only": sum(x["candidate"] == ["terrain"] for x in candidates)}
    log(f"{len(candidates)} candidate cells {by_reason}, processing {len(cells)}")
    results = run_cells(cells, workers, c, log)
    patches = [p for r in results for p in r["patches"]]
    failed = sum(r["failed"] for r in results)
    for p in patches:
        p["months"] = months
        p["exposure_weight"], p["standing_m"], p["shelter"] = p["exposure"]["weight"], p["exposure"]["standing_m"], p["exposure"]["shelter"]
    places = json.loads(PLACES_CACHE.read_text(encoding="utf-8")) if PLACES_CACHE.is_file() else None
    zones = build_zones(patches, months, c, places)
    ranked = {name: sorted((zn for zn in zones if name in zn["lists"]), key=lambda zn: zn["lists"][name]["rank"]) for name in LISTS}
    parks = load_parks()
    save_expedition_inputs(patches, zones, months)
    basis: dict[str, int] = {}
    for p in patches:
        basis[p["wind_basis"]] = basis.get(p["wind_basis"], 0) + 1
    log(f"{len(patches)} patches in season ({failed} failed the wind and surface gate; wind basis {basis}), {len(zones)} zones, "
        + ", ".join(f"{name} {len(v)}" for name, v in ranked.items()))
    today = dt.date.today().isoformat()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for old in list(OUT_DIR.glob("patches_*.json")) + list(OUT_DIR.glob("groups_*.json")):
        old.unlink()
    header = {"as_of": today, "confidence": "estimated", "source_ids": SOURCE_IDS,
              "note": "Computed by pipeline/snowkite_terrain.py. Every value is a model estimate; records inherit as_of, "
                      "confidence and source_ids from this header. A zone is ranked inside each list it belongs to "
                      "(lists.<name>.rank over the whole country); one zone is kept per 0.25 degree block and list."}
    per_region = c["score"]["lists"]["per_region"]
    region_of = lambda zn: REGION_OF_STATE.get(zn["state"], "midwest")  # noqa: E731
    files, patch_of = {}, {p["id"]: p for p in patches}
    for region in sorted({region_of(zn) for v in ranked.values() for zn in v}):
        kept, counts = {}, {}
        for name in LISTS:
            mine = [zn for zn in ranked[name] if region_of(zn) == region]
            counts[name] = {"ranked": len(mine), "kept": min(len(mine), per_region),
                            "outstanding": sum(zn["lists"][name]["tier"] == "outstanding" for zn in mine),
                            "good": sum(zn["lists"][name]["tier"] == "good" for zn in mine)}
            for zn in mine[:per_region]:
                kept[zn["id"]] = zn
        for zn in kept.values():
            zn["land_note"] = land_note(zn["lat"], zn["lon"], parks, c)
        gpath = OUT_DIR / f"groups_{region}.json"
        gpath.write_text(json.dumps({
            "region": region, **header, "months": months, "lists": counts,
            "cut": f"the best {per_region} zones of each list in the region",
            "groups": [zone_record(zn, c) for zn in sorted(kept.values(), key=lambda zn: (-zn["score"]["total"], zn["id"]))]},
            separators=(",", ":")) + "\n", encoding="utf-8")
        files[region] = {"groups": gpath.name, "zones_kept": len(kept), "lists": counts, "bytes": gpath.stat().st_size}
        if write_patches:   # for inspection; not committed
            ids = [zn["member_ids"][0] for zn in kept.values()][:c["max_patches_per_region"]]
            (OUT_DIR / f"patches_{region}.json").write_text(json.dumps({
                "region": region, **header, "months": months,
                "patches": [patch_record(patch_of[pid]) for pid in ids]}, separators=(",", ":")) + "\n", encoding="utf-8")
    (OUT_DIR / "cells_processed.json").write_text(json.dumps({
        "as_of": today, "confidence": "estimated", "source_ids": SOURCE_IDS,
        "candidates": len(candidates), "processed": len(results), "candidates_by_reason": by_reason,
        "order": "candidates ranked by the best month of usable 10 m wind share x surface share",
        "columns": ["row", "col", "state", "candidate", "max_m", "open_share", "flat_open_share", "tree_share",
                    "patches_in_season", "patches_failed", "patch_acres"],
        "cells": [[r["cell"]["row"], r["cell"]["col"], r["cell"]["state"], "+".join(r["cell"]["candidate"]), r["cell"]["max_m"],
                   round(r["open_share"], 3), round(r["flat_open_share"], 3), round(r["tree_share"], 3), len(r["patches"]),
                   r["failed"], round(sum(p["acres"] for p in r["patches"]))] for r in results],
    }, separators=(",", ":")) + "\n", encoding="utf-8")
    levels_src = json.loads(LEVELS_EXTRACT.with_name("source.json").read_text(encoding="utf-8")) if LEVELS_EXTRACT.is_file() else None
    isd_src = json.loads(ISD_EXTRACT.with_name("source.json").read_text(encoding="utf-8")) if ISD_EXTRACT.is_file() else None
    source = {
        "sources": [
            {"id": "aws-terrain-tiles", "url": "https://registry.opendata.aws/terrain-tiles/",
             "title": "Terrain Tiles on AWS (Mapzen terrarium elevation tiles)", "accessed_date": today,
             "license": "public domain (US sources), attribution in the note",
             "note": (f"Heights from the terrarium tiles at zoom {c['zoom_low_lat']} (zoom {c['zoom_high_lat']} north of "
                      f"{c['zoom_split_lat']:g} N) and zoom {COARSE_ZOOM} for the surroundings, {tt.TILE_URL}. In the United "
                      "States the tiles are built from USGS 3DEP (formerly NED), SRTM and GMTED2010 (courtesy of the U.S. "
                      "Geological Survey) and NOAA ETOPO1, all public domain; ArcticDEM data were created from "
                      "DigitalGlobe, Inc., imagery and funded under National Science Foundation awards 1043681, 1559691 "
                      "and 1542736.")},
            {"id": "esa-worldcover-2021", "url": "https://esa-worldcover.org/en/data-access",
             "title": "ESA WorldCover 10 m 2021 v200", "accessed_date": today, "license": "CC BY 4.0",
             "note": ("Zanaga, D., Van De Kerchove, R., Daems, D., et al. (2022). ESA WorldCover 10 m 2021 v200. "
                      "doi:10.5281/zenodo.7254221. Contains modified Copernicus Sentinel data (2021) processed by the ESA "
                      f"WorldCover consortium. Read as overview {c['worldcover_level']} (80 m pixels) of the cloud optimized "
                      "files at " + WORLDCOVER_URL.format(name="<tile>") + ".")},
            {"id": "era5-arco-surface", "url": "https://cloud.google.com/storage/docs/public-datasets/era5",
             "title": "ERA5 monthly surface extract (data/raw/climate/era5_surface/us_cells_monthly.json)",
             "accessed_date": surface["as_of"], "license": "Copernicus licence (CC BY 4.0 compatible); attribution required",
             "note": "10 m wind, gust, snow, lake ice and thaw days per 0.25 degree cell and month."},
            {"id": "era5-arco-levels", "url": "https://cloud.google.com/storage/docs/public-datasets/era5",
             "title": "ERA5 free air wind extract (data/raw/climate/era5_levels/us_high_cells_monthly.json)",
             "accessed_date": levels_src["source"]["accessed_date"] if levels_src else None,
             "license": "Copernicus licence (CC BY 4.0 compatible); attribution required",
             "note": "Wind at 850 to 600 hPa over cells with ground at 1,200 m or more; blended into exposed patches."},
            {"id": "noaa-isd-lite", "url": "https://www.ncei.noaa.gov/products/land-based-station/integrated-surface-database",
             "title": "NOAA NCEI Integrated Surface Database, ISD-Lite (data/raw/climate/isd_wind/us_station_wind_monthly.json)",
             "accessed_date": isd_src["source"]["accessed_date"] if isd_src else None,
             "license": "public domain (U.S. Government work, NOAA NCEI)",
             "note": "Measured wind at weather stations: replaces the model wind near a station and corrects it elsewhere."},
            {"id": "natural-earth-10m", "url": "https://www.naturalearthdata.com/downloads/10m-cultural-vectors/",
             "title": "Natural Earth 10 m cultural vectors: North America roads, populated places, airports, parks",
             "accessed_date": today, "license": "public domain",
             "note": ("Made with Natural Earth. Read from " + NATURAL_EARTH_URL.format(name="<layer>") + ". Road distance is "
                      "to the nearest numbered highway (Interstate, Federal or State class, paved). Winter plowing is "
                      "assumed for that class and never checked; seasonal closures are unknown to this layer. Land notes "
                      "name National Park Service units only.")},
        ],
        "not_used": ("Hansen Global Forest Change tree cover 2000 (CC BY 4.0, Hansen et al. 2013, Science 342:850) was "
                     "considered for canopy percent; WorldCover overviews are far cheaper to read and newer. US Census "
                     "TIGER roads, Geofabrik OpenStreetMap extracts and the Natural Earth CDN were not reachable from the "
                     "build network; the Natural Earth S3 bucket was. No reachable layer holds reservations."),
        "known_gaps": ["Great Lakes bays that freeze (Green Bay, Chequamegon Bay, Saginaw Bay, Keweenaw Bay, Bays de Noc) "
                       "are excluded with the open lake.",
                       "Low hills under 1,200 m have no free air wind and keep the 10 m wind however exposed.",
                       "Lakes under 30 m in coastal cells are dropped with the sea.",
                       "Gap and outflow winds (Thompson Pass) are missed unless a station measures them.",
                       "Land rules (wilderness, closures) are not applied here; land_note names park units only."],
        "confidence": "estimated", "as_of": today, "months": months,
        "wind_basis_patches": basis,
        "lists": {name: {"ranked": len(v), "outstanding": sum(zn["lists"][name]["tier"] == "outstanding" for zn in v),
                         "good": sum(zn["lists"][name]["tier"] == "good" for zn in v)} for name, v in ranked.items()},
        "patches_note": "patches_<region>.json is no longer committed (nothing reads it); `fetch --patches` writes it.",
        "model": {k: v for k, v in c.items() if not k.startswith("_")}, "regions": files,
    }
    (OUT_DIR / "source.json").write_text(json.dumps(source, indent=2) + "\n", encoding="utf-8")
    return source


def probe(lat: float, lon: float, cells: dict, surface: dict, cfg: Optional[dict] = None, near_km: float = 5.0,
          reach_km: float = 10.0) -> dict:
    """The model's reading of a point, whether or not its cell is a candidate: the cell, the nearest patch of the
    minimum size within ``near_km`` (``patch``) and the patch within ``reach_km`` with the most months in season,
    then the best mean usable wind (``best``), each with its exposure, blended wind and season."""
    c = cfg or SNOWKITE_TERRAIN
    grid = surface["grid"]
    key = (round((grid["lat_max"] - lat) / grid["step_deg"]), round((lon - grid["lon_min"]) / grid["step_deg"]))
    cell = cells.get(key)
    if cell is None:
        return {"cell": None, "reason": "cell outside the monthly surface extract"}
    z = zoom_for(lat, c)
    px = pixel_m(lat, z)
    half = int(reach_km * 1000 / px) + 2
    cx, cy = int(px_x(lon, z)), int(px_y(lat, z))
    res = analyse_window(z, cx - half, cy - half, cx + half, cy + half, cell, c)

    def describe(p: dict, km: float) -> dict:
        return {"km": km, "lat": p["lat"], "lon": p["lon"], "acres": p["acres"], "elev_m": p["elev_m"], "surface": p["surface"],
                "band": p["band"], "classes": p["classes"], "exposure": p["exposure"], "usable": p["usable"],
                "surface_share": p["surface_share"], "season": [cell["months"][m] for m in p["season"]],
                "from": SECTORS[p["dir"]], "road_km": p["road_km"] if math.isfinite(p["road_km"]) else None,
                "wind_basis": p["wind_basis"], "station": p["station"], "bias_ratio": p["bias_ratio"],
                "median_ms": [(wind_stats(s, c) or {}).get("median_ms") for s in p["wind_speed"]]}

    found = []
    for p in res["patches"]:
        rr, cc = np.nonzero(res["labels"] == p["label"])
        found.append((float(np.hypot(rr + res["y0"] - cy, cc + res["x0"] - cx).min()) * px / 1000, p))
    found = [(km, p) for km, p in found if km <= reach_km]
    out = {"cell": {k: cell[k] for k in ("row", "col", "state", "candidate", "model_elev_m", "max_m", "snow_from", "usable10")},
           "point_elev_m": float(res["elev"][cy - res["y0"], cx - res["x0"]]),
           "land_snow": cell["land_snow"], "lake_ice": cell["lake_ice"], "levels": [lv["hpa"] for lv in cell["levels"]],
           "patch": None, "best": None}
    if found:
        km, p = min(found, key=lambda t: t[0])
        if km <= near_km:
            out["patch"] = describe(p, km)
        km, p = max(found, key=lambda t: (len(t[1]["season"]), _mean(t[1]["usable"]) or 0.0, -t[0]))
        out["best"] = describe(p, km)
    return out


def calibrate(cfg: Optional[dict] = None, log: Any = print) -> dict:
    """Run every established zone that has a map point (data/raw/snowkite/zones_*.yaml) through the model and
    write ``calibration.json``: blended usable wind share by month and the months in season at each."""
    import yaml  # noqa: PLC0415

    cells, surface, c = load_model(cfg)
    prepare_access(c, log)
    rows = []
    for path in sorted(ROOT.glob(ZONES_GLOB)):
        for zone in yaml.safe_load(path.read_text(encoding="utf-8")).get("zones", []):
            loc = zone.get("location")
            if not loc or loc.get("lat") is None:
                continue
            got = probe(float(loc["lat"]), float(loc["lon"]), cells, surface, c)
            rows.append({"id": zone["id"], "name": zone["name"], "state": zone.get("state"), "kind": zone.get("kind"),
                         "lat": loc["lat"], "lon": loc["lon"], "precision": loc.get("precision"), **_r(got, 3)})
            log(f"{zone['id']}: {'no patch' if not got.get('best') else got['best']['season']}")
    points = [{"name": name, "lat": lat, "lon": lon, **_r(probe(lat, lon, cells, surface, c), 3)} for name, lat, lon in c["calibration_points"]]
    body = {"as_of": dt.date.today().isoformat(), "confidence": "estimated", "source_ids": SOURCE_IDS,
            "months": surface["months"],
            "note": "Established zones read through the terrain and wind model: `patch` is the nearest open patch within "
                    "5 km of the zone's map point, `best` the patch within 10 km with the most months in season. Many map "
                    "points are a town or a lake center (precision region or area), so `best` is the fairer reading.",
            "zones": rows, "points": points}
    (OUT_DIR / "calibration.json").write_text(json.dumps(body, separators=(",", ":"), default=_json_default) + "\n", encoding="utf-8")
    return body


def _json_default(v: Any) -> Any:
    if isinstance(v, (np.floating, np.integer)):
        return v.item()
    if isinstance(v, dt.date):
        return v.isoformat()
    raise TypeError(type(v))


def quicklook(lat: float, lon: float, half: float, out: Path, cfg: Optional[dict] = None, scale: int = 2,
              snow_rule: bool = False) -> dict:
    """Render the layers around a point to a PNG (the project's own encoder) to check the mask by eye. Colours:
    pale blue = kiteable under 3 degrees, green = 3 to 10, orange = 10 to 25, dark green = trees, grey = other
    ground too steep or built, red = 30 degrees or steeper, purple tint = tree turbulence shadow (10 m wind
    direction), pink tint = under steep ground, blue = water that does not count, black line = patch edge. Land
    shows whatever the cell's snow says unless ``snow_rule`` is set, so the mask of any place can be checked."""
    cells, surface, c = load_model(cfg)
    grid = surface["grid"]
    cell = cells.get((round((grid["lat_max"] - lat) / grid["step_deg"]), round((lon - grid["lon_min"]) / grid["step_deg"])))
    if cell is None:
        raise SystemExit("no ERA5 surface cell at this point")
    z = zoom_for(lat, c)
    x0, x1 = round(px_x(lon - half, z)), round(px_x(lon + half, z))
    y0, y1 = round(px_y(lat + half, z)), round(px_y(lat - half, z))
    res = analyse_window(z, x0, y0, x1, y1, cell, c, snow_rule=snow_rule)
    m = res["margin"]
    core = (slice(m, -m), slice(m, -m))
    pool = pooled(cell["dir10"], range(len(cell["months"])))
    shadow = tree_shadow(res["ground"]["tree"], (top_directions(pool)[0] if pool else 6) * 45.0, res["px_m"], c["tree_shadow_m"])[core]
    g = {k: v[core] for k, v in res["ground"].items()}
    elev, labels = res["elev"][core], res["labels"][core]
    s1, s2, _ = c["slope_classes_deg"]
    dzr, dzc = np.gradient(elev.astype(np.float64), res["px_m"])
    shade = np.clip(0.75 + 1.5 * (dzc + dzr) / math.sqrt(2), 0.45, 1.05)     # light from the north west
    rgb = np.empty(elev.shape + (3,), np.float64)
    rgb[:] = (150, 150, 150)
    rgb[g["tree"]] = (30, 90, 40)
    rgb[g["water"]] = (60, 110, 200)
    k = g["kiteable"]
    rgb[k & (g["slope"] < s1)] = (200, 230, 250)
    rgb[k & (g["slope"] >= s1) & (g["slope"] < s2)] = (150, 215, 130)
    rgb[k & (g["slope"] >= s2)] = (250, 170, 60)
    rgb[k & shadow] = rgb[k & shadow] * 0.6 + np.array((150, 60, 200)) * 0.4
    rgb[k & g["runout"]] = rgb[k & g["runout"]] * 0.6 + np.array((255, 80, 160)) * 0.4
    rgb[g["steep"]] = (210, 30, 30)
    rgb *= shade[:, :, None]
    big = np.bincount(labels.ravel())
    keep = np.isin(labels, np.flatnonzero(big >= c["min_patch_acres"] * ACRE_M2 / res["px_m"] ** 2)) & (labels > 0)
    edge = keep & ((shifted(labels, 1, 0) != labels) | (shifted(labels, 0, 1) != labels))
    rgb[edge] = (0, 0, 0)
    img = np.clip(rgb, 0, 255).astype(np.uint8).repeat(scale, axis=0).repeat(scale, axis=1)
    h, w = img.shape[:2]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(png.encode_rgba(w, h, np.dstack([img, np.full((h, w), 255, np.uint8)]).tobytes()))
    return {"cell": {k2: cell[k2] for k2 in ("row", "col", "state", "candidate", "usable10")},
            "open_share": res["open_share"], "tree_share": res["tree_share"], "px_m": res["px_m"],
            "patches": sorted(res["patches"], key=lambda p: -p["acres"])}


# ============================================================================ expeditions (roadmap item 26)
EXPEDITIONS = OUT_DIR / "expeditions.json"
LEADS = ROOT / "data" / "raw" / "snowkite" / "expedition_leads.yaml"


def dense_ring(outline: Sequence[Sequence[float]], spacing_km: float = 0.5) -> Any:
    """A closed lon lat ring with a point every ``spacing_km`` or closer."""
    pts = [list(p) for p in outline]
    return resample_line(pts + pts[:1], spacing_km) if len(pts) >= 2 else np.asarray(pts, dtype=np.float64)


def ring_gap_km(a: Any, b: Any) -> float:
    """Smallest distance (km) between the points of two dense rings."""
    lat0 = math.radians((float(a[:, 1].mean()) + float(b[:, 1].mean())) / 2)
    dx = (a[:, None, 0] - b[None, :, 0]) * math.cos(lat0)
    dy = a[:, None, 1] - b[None, :, 1]
    return float(np.sqrt(dx * dx + dy * dy).min()) * 111.2


def chain_edges(nodes: Sequence[dict], cfg: Optional[dict] = None) -> list[tuple[int, int, float, float]]:
    """Links between pieces of kiteable ground (``nodes``: ``cell``, ``lat``, ``lon``, ``outline``) that a kiter
    could join: (i, j, km between their centers, gap km). Two pieces link when their outlines come within
    ``touch_km`` (gap 0: the ground continues) or within ``max_gap_km`` (a gap to walk or ski, listed). Anything
    wider breaks the chain: forest, steep ground, open water and unfrozen ground are never part of a piece."""
    x = cfg or SNOWKITE_EXPEDITIONS
    reach = x["max_gap_km"]
    pad = reach / 111.2
    rings = [dense_ring(n["outline"]) for n in nodes]
    boxes = [(r[:, 0].min(), r[:, 1].min(), r[:, 0].max(), r[:, 1].max()) if len(r) else None for r in rings]
    by_cell: dict[tuple[int, int], list[int]] = {}
    for k, n in enumerate(nodes):
        by_cell.setdefault(tuple(n["cell"]), []).append(k)
    edges = []
    for i, n in enumerate(nodes):
        if boxes[i] is None:
            continue
        r, c = n["cell"]
        wide = pad / max(0.2, math.cos(math.radians(n["lat"])))
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                for j in by_cell.get((r + dr, c + dc), ()):
                    if j <= i or boxes[j] is None:
                        continue
                    a, b = boxes[i], boxes[j]
                    if a[0] - wide > b[2] or b[0] - wide > a[2] or a[1] - pad > b[3] or b[1] - pad > a[3]:
                        continue
                    gap = ring_gap_km(rings[i], rings[j])
                    if gap <= reach:
                        edges.append((i, j, haversine_km(n["lat"], n["lon"], nodes[j]["lat"], nodes[j]["lon"]),
                                      0.0 if gap <= x["touch_km"] else gap))
    return edges


def components(n: int, edges: Sequence[tuple]) -> list[list[int]]:
    """Connected groups of node indices, largest first."""
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i, j, *_ in edges:
        a, b = find(i), find(j)
        if a != b:
            parent[max(a, b)] = min(a, b)
    groups: dict[int, list[int]] = {}
    for k in range(n):
        groups.setdefault(find(k), []).append(k)
    return sorted(groups.values(), key=lambda g: (-len(g), g[0]))


def longest_line(members: Sequence[int], edges: Sequence[tuple]) -> list[int]:
    """The longest shortest path through a connected group (two sweeps: the node farthest from a start, then the
    node farthest from that one), as node indices in travel order."""
    import heapq  # noqa: PLC0415

    inside = set(members)
    near: dict[int, list[tuple[int, float]]] = {k: [] for k in members}
    for i, j, km, *_ in edges:
        if i in inside and j in inside:
            near[i].append((j, km))
            near[j].append((i, km))

    def sweep(start: int) -> tuple[int, dict[int, int]]:
        dist, back, heap = {start: 0.0}, {}, [(0.0, start)]
        while heap:
            d, k = heapq.heappop(heap)
            if d > dist[k]:
                continue
            for other, km in near[k]:
                if d + km < dist.get(other, math.inf):
                    dist[other], back[other] = d + km, k
                    heapq.heappush(heap, (d + km, other))
        return max(dist, key=lambda k: (dist[k], -k)), back

    first, _ = sweep(members[0])
    last, back = sweep(first)
    path = [last]
    while path[-1] != first:
        path.append(back[path[-1]])
    return path[::-1]


def stage_km(usable: Optional[float], median_ms: Optional[float], cfg: Optional[dict] = None) -> float:
    """Distance of a sensible day (km): travelling hours x usable wind share x the speed made good, taken as
    ``speed_factor`` x the median usable wind speed, capped at ``max_stage_km``. With a loaded sled, breaks and
    tacks a kiter makes good about half the wind speed over a day's line."""
    x = cfg or SNOWKITE_EXPEDITIONS
    if not usable or not median_ms:
        return 0.0
    return min(x["max_stage_km"], x["daylight_h"] * usable * x["speed_factor"] * median_ms * 3.6)


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dx = (lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    return (math.degrees(math.atan2(dx, lat2 - lat1)) + 360.0) % 360.0


def travel_shares(points: Sequence[Sequence[float]], wind_from_deg: Sequence[Optional[float]], cfg: Optional[dict] = None) -> dict:
    """Share of a line's length travelled upwind, crosswind and downwind. ``points`` are [lon, lat]; leg k runs
    from point k with the wind of ``wind_from_deg[k]``. A leg heading within ``upwind_deg`` of where the wind comes
    from is upwind, beyond ``downwind_deg`` downwind, else crosswind. The line is read in the direction with less
    upwind (``reversed`` says so); ``legs`` lists each leg's kind in that direction."""
    x = cfg or SNOWKITE_EXPEDITIONS

    def one(order: Sequence[int]) -> tuple[dict, list[str]]:
        total = {"upwind": 0.0, "crosswind": 0.0, "downwind": 0.0}
        kinds = []
        for a, b in zip(order, order[1:]):
            km = haversine_km(points[a][1], points[a][0], points[b][1], points[b][0])
            wind = wind_from_deg[a] if wind_from_deg[a] is not None else wind_from_deg[b]
            if wind is None:
                kind = "crosswind"
            else:
                off = float(angle_between(bearing_deg(points[a][1], points[a][0], points[b][1], points[b][0]), wind))
                kind = "upwind" if off <= x["upwind_deg"] else "downwind" if off >= x["downwind_deg"] else "crosswind"
            total[kind] += km
            kinds.append(kind)
        length = sum(total.values()) or 1.0
        return {k: v / length for k, v in total.items()}, kinds

    forward, back = one(range(len(points))), one(range(len(points) - 1, -1, -1))
    flip = back[0]["upwind"] < forward[0]["upwind"] - 1e-9
    shares, kinds = back if flip else forward
    return {**shares, "reversed": flip, "legs": kinds}


def expedition_class(days: float, cfg: Optional[dict] = None) -> Optional[str]:
    """weekend, week or long from the days at the median wind; None under the shortest class."""
    for name, (low, high) in (cfg or SNOWKITE_EXPEDITIONS)["classes"].items():
        if days >= low and (high is None or days < high + 1):
            return name
    return None


def build_expeditions(inputs: dict, cfg: Optional[dict] = None, terrain: Optional[dict] = None, places: Optional[dict] = None,
                      parks: Sequence[dict] = (), log: Any = print) -> list[dict]:
    """Candidate multiday routes from the cached patches and zones: one line per chain of linked ground."""
    x, c = cfg or SNOWKITE_EXPEDITIONS, terrain or SNOWKITE_TERRAIN
    months = inputs["months"]
    zone_of = {z["id"]: z for z in inputs["zones"]}
    nodes = [p for p in inputs["patches"] if p["acres"] >= x["min_patch_acres"]
             and len(zone_of[p["group"]]["season"]) >= c["min_season_months"]]
    edges = chain_edges(nodes, x)
    log(f"{len(nodes)} pieces of ground, {len(edges)} links ({sum(1 for e in edges if e[3] > 0)} across a gap)")
    gap_of = {(min(i, j), max(i, j)): gap for i, j, _, gap in edges}
    # one line per expanse (ground that continues without a gap: a crossing) and one per chain that needs gaps
    solid = [e for e in edges if e[3] == 0]
    expanse_of: dict[int, int] = {}
    work: list[tuple[list[int], list[tuple]]] = []
    for g, members in enumerate(components(len(nodes), solid)):
        work.append((members, solid))
        for k in members:
            expanse_of[k] = g
    work += [(members, edges) for members in components(len(nodes), edges) if len({expanse_of[k] for k in members}) > 1]
    routes, seen = [], set()
    for members, links in work:
        acres = sum(nodes[k]["acres"] for k in members)
        if acres < x["min_chain_acres"]:
            continue
        if len(members) == 1:      # one piece: the line between its two farthest outline points
            ring = dense_ring(nodes[members[0]]["outline"], 1.0)
            dx = (ring[:, None, 0] - ring[None, :, 0]) * math.cos(math.radians(nodes[members[0]]["lat"]))
            far = np.unravel_index(int(np.argmax(dx * dx + (ring[:, None, 1] - ring[None, :, 1]) ** 2)), (len(ring), len(ring)))
            path, points = [members[0], members[0]], [ring[far[0]].tolist(), ring[far[1]].tolist()]
        else:
            path = longest_line(members, links)
            points = [[nodes[k]["lon"], nodes[k]["lat"]] for k in path]
        if (path[0], path[-1], len(path)) in seen or (path[-1], path[0], len(path)) in seen:
            continue
        seen.add((path[0], path[-1], len(path)))
        zones = [zone_of[nodes[k]["group"]] for k in path]
        share_in = [sum(m in z["season"] for z in zones) / len(zones) for m in range(len(months))]
        best = [m for m, v in enumerate(share_in) if v >= 1.0]
        partial = False
        if not best:
            best, partial = [m for m, v in enumerate(share_in) if v >= x["partial_season_share"]], True
        if not best:
            continue
        mean_of = lambda z, key: _mean([z[key][m] for m in best])  # noqa: E731
        usable = [mean_of(z, "usable") for z in zones]
        median = [mean_of(z, "median_ms") for z in zones]
        surface = [mean_of(z, "surface_share") for z in zones]
        winds = []
        for z in zones:
            named = [z["from"][m] for m in best if z["from"][m]]
            winds.append(SECTORS.index(max(set(named), key=named.count)) * 45.0 if named else None)
        travel = travel_shares(points, winds, x)
        if travel["reversed"]:
            path, points, zones, usable, median, surface, winds = (v[::-1] for v in (path, points, zones, usable, median, surface, winds))
        legs = [haversine_km(a[1], a[0], b[1], b[0]) for a, b in zip(points, points[1:])]
        length = sum(legs)
        if length < x["min_route_km"]:
            continue
        along = [0.0]
        for km in legs:
            along.append(along[-1] + km)
        days = 0.0
        for k, (km, kind) in enumerate(zip(legs, travel["legs"])):
            stage = stage_km(usable[k], median[k], x) * (x["upwind_progress"] if kind == "upwind" else 1.0)
            days += km / stage if stage else math.inf
        if not math.isfinite(days):
            continue
        klass = expedition_class(days, x) or "day"
        gaps = [{"km_along": round(along[k]), "gap_km": round(gap_of.get((min(a, b), max(a, b)), 0.0), 1),
                 "lon": round(points[k][0], 3), "lat": round(points[k][1], 3)}
                for k, (a, b) in enumerate(zip(path, path[1:])) if gap_of.get((min(a, b), max(a, b)), 0.0) > 0]
        gap_total = sum(g["gap_km"] for g in gaps)
        roads = [nodes[k]["road_km"] if math.isfinite(nodes[k]["road_km"]) else None for k in path]
        known = [r for r in roads if r is not None]
        low_surface, low_wind = int(np.argmin(surface)), int(np.argmin([u or 0.0 for u in usable]))
        longest_gap = max(gaps, key=lambda g: g["gap_km"], default=None)
        if longest_gap and longest_gap["gap_km"] >= x["weak_gap_km"]:
            weakest = f"a gap of {longest_gap['gap_km']:g} km to cross on foot at km {longest_gap['km_along']}"
        elif surface[low_surface] < x["weak_surface_share"]:
            weakest = f"surface: snow or ice on {surface[low_surface]:.0%} of days near km {round(along[low_surface])}"
        else:
            weakest = f"wind: usable in {usable[low_wind]:.0%} of hours near km {round(along[low_wind])}"
        expanses = {nodes[k]["expanse"] for k in path}
        lake = sum(nodes[k]["surface"] == "lake_ice" for k in path) / len(path)
        kind = "crossing" if not gaps and len(expanses) == 1 else "lake_chain" if lake >= 0.6 else "traverse"
        sc = x["score"]
        wind_mean, surface_mean = _mean(usable) or 0.0, _mean(surface) or 0.0
        parts = {"length": sc["length"] * log_term(length, sc["length_floor_km"], sc["length_full_km"]),
                 "wind": sc["wind"] * min(1.0, wind_mean / sc["wind_full_share"]),
                 "surface": sc["surface"] * surface_mean,
                 "continuity": sc["continuity"] * (1.0 - min(1.0, gap_total / sc["gap_zero_km"])),
                 "travel": sc["travel"] * (1.0 - travel["upwind"])}
        step = max(1, -(-len(points) // x["max_points"]))
        line = points[::step] + ([points[-1]] if (len(points) - 1) % step else [])
        ends = [nearest_named(points[k][1], points[k][0], places["places"]) if places else None for k in (0, -1)]
        label = lambda at: None if not at else at["name"] if at["km"] < 2 else f"{at['km']} km {at['bearing']} of {at['name']}"  # noqa: E731
        notes = []
        for k in range(0, len(points), max(1, len(points) // 20)):
            note = land_note(points[k][1], points[k][0], parks, c)
            if note and note["unit"] not in notes:
                notes.append(note["unit"])
        bail = [{"km_along": round(along[k]), "road_km": round(roads[k], 1)} for k in range(len(path))
                if roads[k] is not None and roads[k] <= x["bail_road_km"]]
        airport = nearest_named(points[0][1], points[0][0], places["airports"]) if places else None
        routes.append({
            "id": "x-" + nodes[path[0]]["id"], "state": nodes[path[0]]["state"], "states": sorted({nodes[k]["state"] for k in path}),
            "name": (f"{label(ends[0])} to {label(ends[1])}" if ends[0] and ends[1] else None),
            "type": kind, "surface": "lake ice" if lake >= 0.6 else "mixed" if lake >= 0.2 else "land",
            "class": klass, "score": {"total": round(sum(parts.values()), 1), **{k: round(v, 1) for k, v in parts.items()}},
            "length_km": round(length), "days_median": round(days, 1), "days_poor_week": round(days / x["poor_week_factor"], 1),
            "stage_km": round(length / days), "months": [months[m] for m in best], "months_partial": partial,
            "wind": {"usable": round(wind_mean, 2), "median_ms": round(_mean(median) or 0.0, 1),
                     "upwind": round(travel["upwind"], 2), "crosswind": round(travel["crosswind"], 2), "downwind": round(travel["downwind"], 2)},
            "surface_share": round(surface_mean, 2), "weakest_link": weakest,
            "gaps": gaps[:12], "gap_km_total": round(gap_total, 1), "pieces": len(path), "chain_acres": round(acres),
            "access": {"start_road_km": _r(roads[0], 1), "end_road_km": _r(roads[-1], 1),
                       "remoteness_km": _r(max(known), 1) if known else None,
                       "bail_outs": bail[::max(1, len(bail) // 6)][:6],
                       "airport": airport["name"] if airport else None, "airport_km": airport["km"] if airport else None},
            "elev_m": [round(min(nodes[k]["elev_min_m"] for k in path)), round(max(nodes[k]["elev_max_m"] for k in path))],
            "land_notes": notes, "zones": list(dict.fromkeys(z["id"] for z in zones))[:12],
            "line": [[round(a, 4), round(b, 4)] for a, b in line],
        })
    routes.sort(key=lambda r: (-r["score"]["total"], r["id"]))
    return routes


def match_leads(routes: Sequence[dict], cfg: Optional[dict] = None) -> list[dict]:
    """Each sourced expedition lead against the computed routes: the best route that passes within
    ``lead_match_km`` of the lead's zone point, or the best route in the lead's state when the lead names no place."""
    import yaml  # noqa: PLC0415

    x = cfg or SNOWKITE_EXPEDITIONS
    if not LEADS.is_file():
        return []
    points = {z["id"]: z.get("location") for z in read_zones()}
    out = []
    for lead in yaml.safe_load(LEADS.read_text(encoding="utf-8")) or []:
        loc = points.get(lead.get("zone_id")) if lead.get("zone_id") else None
        if loc and loc.get("lat") is not None:
            near = [r for r in routes if min(haversine_km(float(loc["lat"]), float(loc["lon"]), p[1], p[0]) for p in r["line"]) <= x["lead_match_km"]]
            how = f"routes passing within {x['lead_match_km']:g} km of the lead's zone point"
        else:
            near = [r for r in routes if set(lead.get("states") or []) & set(r["states"])]
            how = "routes in the lead's state (the lead names no place)"
        if loc and loc.get("lat") is not None:      # the route that passes nearest the point, then the best score
            best = min(near, key=lambda r: (round(min(haversine_km(float(loc["lat"]), float(loc["lon"]), p[1], p[0]) for p in r["line"]) / 10),
                                            -r["score"]["total"]), default=None)
        else:
            best = max(near, key=lambda r: r["score"]["total"], default=None)
        out.append({"id": lead["id"], "name": lead["name"], "states": lead.get("states"), "matched_by": how,
                    "routes_found": len(near), "best_route": best["id"] if best else None,
                    "best_route_summary": (f"{best['name']}: {best['length_km']} km, {best['days_median']} days, {best['type']}, "
                                           f"class {best['class']}" if best else None)})
    return out


def expeditions(cfg: Optional[dict] = None, log: Any = print) -> dict:
    """Write ``expeditions.json`` from the inputs the last ``fetch`` cached."""
    import pickle  # noqa: PLC0415

    x = cfg or SNOWKITE_EXPEDITIONS
    with EXPEDITION_INPUTS.open("rb") as fh:
        inputs = pickle.load(fh)  # noqa: S301 - our own cache
    places = json.loads(PLACES_CACHE.read_text(encoding="utf-8")) if PLACES_CACHE.is_file() else None
    everything = build_expeditions(inputs, x, SNOWKITE_TERRAIN, places, load_parks(), log)
    routes = [r for r in everything if r["class"] != "day"]      # multiday only; one day lines still answer the leads
    region_of = lambda r: REGION_OF_STATE.get(r["state"], "midwest")  # noqa: E731
    counts: dict[str, dict[str, int]] = {}
    for r in routes:
        counts.setdefault(region_of(r), {}).setdefault(r["class"], 0)
        counts[region_of(r)][r["class"]] += 1
    kept = []
    for region in sorted(counts):
        mine = [r for r in routes if region_of(r) == region]
        for rank, r in enumerate(mine[:x["keep_per_region"]], 1):
            kept.append({**r, "region": region, "rank_in_region": rank})
    body = {"as_of": dt.date.today().isoformat(), "confidence": "estimated", "source_ids": SOURCE_IDS,
            "note": "Candidate multiday snowkite routes computed by pipeline/snowkite_terrain.py from the open ground, wind and "
                    "surface model. Every route is a computed estimate drawn through the centers of linked pieces of open "
                    "ground: nobody has scouted it. Fences, power lines, thin ice, open leads, land rules and avalanche "
                    "terrain between the pieces are unknown to the data.",
            "months": inputs["months"], "rules": x,
            "routes_found": len(routes), "routes_by_region_and_class": counts, "routes_kept": len(kept),
            "cut": f"the best {x['keep_per_region']} routes of each region by score",
            "one_day_lines_found": len(everything) - len(routes),
            "leads": match_leads(everything, x), "routes": kept}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    EXPEDITIONS.write_text(json.dumps(body, separators=(",", ":")) + "\n", encoding="utf-8")
    log(f"wrote {EXPEDITIONS.name}: {len(routes)} routes, {len(kept)} kept, {counts}")
    return body


# ============================================================================ zone outlines
ZONE_OUTLINES = OUT_DIR / "zone_outlines.json"


def disc(shape: tuple[int, int], row: float, col: float, radius: float) -> Any:
    """Boolean grid: pixels whose centers lie within ``radius`` pixels of (row, col)."""
    rr, cc = np.ogrid[0:shape[0], 0:shape[1]]
    return (rr - row) ** 2 + (cc - col) ** 2 <= radius * radius


def opened(mask: Any, radius: int) -> Any:
    """Morphological opening by a square of (2 radius + 1) pixels: necks and specks narrower than that go."""
    mask = np.asarray(mask, dtype=bool)
    return grow(~grow(~mask, radius), radius) & mask


def trace_component(mask: Any, row: int, col: int, search_px: float, max_points: int, min_pixels: int = 1) -> Optional[dict]:
    """The connected area of ``mask`` that contains (row, col), or the nearest one of at least ``min_pixels``
    within ``search_px``: its outer ring as pixel corner points (x, y) simplified to ``max_points`` (holes and
    islands dropped), its pixel count, its distance from the point in pixels and its own mask. None when no
    area lies in reach."""
    labels, count = label_patches(mask)
    if not count:
        return None
    sizes = np.bincount(labels.ravel(), minlength=count + 1)
    inside = 0 <= row < labels.shape[0] and 0 <= col < labels.shape[1]
    k, dist = (int(labels[row, col]), 0.0) if inside else (0, 0.0)
    if not k or sizes[k] < min_pixels:
        rr, cc = np.nonzero((labels > 0) & (sizes[labels] >= min_pixels))
        if not len(rr):
            return None
        d = np.hypot(rr - row, cc - col)
        nearest = int(np.argmin(d))
        k, dist = int(labels[rr[nearest], cc[nearest]]), float(d[nearest])
        if dist > search_px:
            return None
    sel = labels == k
    rr, cc = np.nonzero(sel)
    r0, c0 = int(rr.min()), int(cc.min())
    ring = simplify_ring(outline(sel[r0:rr.max() + 1, c0:cc.max() + 1]), max_points)
    return {"ring": [(x + c0, y + r0) for x, y in ring], "pixels": int(sizes[k]), "distance_px": dist, "mask": sel}


def region_outline(zone: dict, model: tuple[dict, dict, dict]) -> dict:
    """Outline for a zone whose point stands for a region: the fitting open ground near the approximate point."""
    cells, surface, c = model
    o = c["outlines"]
    lat, lon = float(zone["location"]["lat"]), float(zone["location"]["lon"])
    none = {"method": "none", "rings": [], "acres": None}
    surfaces = zone.get("surface") or []
    if zone.get("kind") in o["lake_kinds"] or (bool(surfaces) and all(x in o["water_surfaces"] for x in surfaces)):
        return {**none, "note": "The map point stands for a broad region and the zone is a water body: no outline is traced, "
                                "since the nearest water to an approximate point may be another lake."}
    grid = surface["grid"]
    cell = cells.get((round((grid["lat_max"] - lat) / grid["step_deg"]), round((lon - grid["lon_min"]) / grid["step_deg"])))
    if cell is None:
        return {**none, "note": "The map point stands for a broad region and lies outside the snow climate cells."}
    z = zoom_for(lat, c)
    px = pixel_m(lat, z)
    half = int(o["region_reach_km"] * 1000 / px)
    cx, cy = int(px_x(lon, z)), int(px_y(lat, z))
    res = analyse_window(z, cx - half, cy - half, cx + half, cy + half, cell, c, snow_rule=False)
    bands = o["region_bands"].get(zone.get("kind") or "other", o["region_bands"]["other"])
    reach = o["region_max_km"].get(zone.get("kind") or "other", o["region_max_km"]["other"])
    fits = [p for p in res["patches"] if p["band"] in bands and o["region_min_acres"] <= p["acres"] <= o["region_max_acres"]
            and len(p["season"]) >= c["min_season_months"] and haversine_km(lat, lon, p["lat"], p["lon"]) <= reach]
    if not fits:
        return {**none, "note": (f"The map point stands for a broad region; no open ground of the fitting kind, in season, of "
                                 f"{o['region_min_acres']:g} to {o['region_max_acres']:g} acres lies within {reach:g} km of it.")}
    best = max(fits, key=lambda p: (-bands.index(p["band"]), p["acres"]))
    km = haversine_km(lat, lon, best["lat"], best["lon"])
    return {"method": "open_patch", "rings": [best["outline"]], "acres": round(best["acres"]),
            "note": (f"The map point is approximate (a region). The outline is the nearest open ground that fits: {best['band']} "
                     f"ground at about {round(best['elev_m'])} m, {km:.0f} km from the point.")}


def zone_outline(zone: dict, cfg: Optional[dict] = None, detail: bool = False, model: Optional[tuple] = None) -> dict:
    """The outline record of one established zone (method, rings, acres, note). ``detail`` adds the window
    layers for a quicklook."""
    c = cfg or SNOWKITE_TERRAIN
    o = c["outlines"]
    loc = zone.get("location") or {}
    if loc.get("lat") is None or loc.get("lon") is None:
        return {"method": "none", "rings": [], "acres": None, "note": "The zone has no map point."}
    if loc.get("precision") == "region":
        if model is not None:
            return region_outline(zone, model)
        return {"method": "none", "rings": [], "acres": None,
                "note": "The map point stands for a broad region (a town or a range), so no outline is traced."}
    lat, lon = float(loc["lat"]), float(loc["lon"])
    surfaces = zone.get("surface") or []
    lake = zone.get("kind") in o["lake_kinds"] or (bool(surfaces) and all(x in o["water_surfaces"] for x in surfaces))
    z = o["lake_zoom"] if lake else zoom_for(lat, c)
    px = pixel_m(lat, z)
    reach_km = o["lake_reach_km"] if lake else o["open_reach_km"]
    radius = reach_km * 1000 / px
    half = int(math.ceil(radius)) + 2
    cx, cy = int(px_x(lon, z)), int(px_y(lat, z))
    x0, y0 = cx - half, cy - half
    layers: dict[str, Any] = {}
    if lake:
        cover = cover_shares(z, x0, y0, cx + half + 1, cy + half + 1, o["lake_worldcover_level"])
        mask = cover[:, :, WATER] >= c["water_pixel_share"]
        search, min_pixels = o["lake_search_km"] * 1000 / px, 1
        layers = {"water": mask, "tree": cover[:, :, TREE] >= c["tree_obstacle_share"]}
    else:
        elev = elevation_window(z, x0, y0, cx + half + 1, cy + half + 1)
        cover = cover_shares(z, x0, y0, cx + half + 1, cy + half + 1, c["worldcover_level"])
        g = ground(elev, cover, px, True, c, True, open_water_mask(elev, z, x0, y0, c))
        mask = g["kiteable"]
        search, min_pixels = o["open_search_km"] * 1000 / px, int(math.ceil(c["min_patch_acres"] * ACRE_M2 / (px * px)))
        layers = {"water": g["water"], "tree": g["tree"], "open": mask}
    inside = disc(mask.shape, half, half, radius)
    found = None
    if lake:   # the body at the point with its arms, without the other bodies that hang on it by a narrow channel
        wide = opened(mask, o["channel_px"]) & inside
        core = trace_component(wide, half, half, search, o["max_points"], min_pixels)
        if core is not None:
            body = mask & inside & ~(wide & ~core["mask"])
            rr, cc = np.nonzero(core["mask"])
            found = trace_component(body, int(rr[0]), int(cc[0]), 0, o["max_points"])
            found["distance_px"] = core["distance_px"]
    if found is None:
        found = trace_component(mask & inside, half, half, search, o["max_points"], min_pixels)
    if found is None:
        what = (f"water within {o['lake_search_km']:g} km" if lake
                else f"open ground of {c['min_patch_acres']:g} acres within {o['open_search_km']:g} km")
        out = {"method": "none", "rings": [], "acres": None, "note": f"No {what} of the map point in the land cover data."}
    else:
        rr, cc = np.nonzero(found["mask"])
        cut = bool((np.hypot(rr - half, cc - half) >= radius - 1.5).any())
        acres = found["pixels"] * px * px / ACRE_M2
        ring = [[round(lon_of_px(x + x0, z), 5), round(lat_of_px(y + y0, z), 5)] for x, y in found["ring"]]
        away = found["distance_px"] * px / 1000
        if lake:
            note = "Water body at the map point" if away < 0.05 else f"Nearest water body, {away:.1f} km from the map point"
            note += (f"; a larger water body, so only the bay or basin within {reach_km:g} km of the point is outlined."
                     if cut else "; islands are left out.")
        else:
            note = (f"Open ground under {c['max_kite_slope_deg']:g} degrees "
                    + ("at the map point" if away < 0.05 else f"nearest the map point ({away:.1f} km away)")
                    + (f", cut at {reach_km:g} km from the point: the open ground continues beyond." if cut
                       else f", all of it within {reach_km:g} km of the point."))
        out = {"method": "lake" if lake else "open_patch", "rings": [ring], "acres": round(acres), "note": note}
        layers["ring_px"] = found["ring"]
    if detail:
        out["_layers"] = {**layers, "center": half, "px_m": px}
    return out


def read_zones() -> list[dict]:
    """Every zone of data/raw/snowkite/zones_*.yaml, in file order."""
    import yaml  # noqa: PLC0415

    zones = []
    for path in sorted(ROOT.glob(ZONES_GLOB)):
        zones += (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("zones") or []
    return zones


def outlines(cfg: Optional[dict] = None, log: Any = print) -> dict:
    """Trace every established zone and write ``zone_outlines.json`` (cheap to rerun: downloads are cached)."""
    model = load_model(cfg)
    c = model[2]
    prepare_access(c, log)
    out, counts = {}, {}
    for zone in read_zones():
        rec = zone_outline(zone, c, model=model)
        out[zone["id"]] = rec
        counts[rec["method"]] = counts.get(rec["method"], 0) + 1
        log(f"{zone['id']}: {rec['method']} {rec['acres'] or ''}")
    body = {"source_ids": ["esa-worldcover-2021", "aws-terrain-tiles"], "as_of": dt.date.today().isoformat(),
            "confidence": "estimated",
            "note": "Outlines traced from land cover and elevation data by pipeline/snowkite_terrain.py (command outlines). "
                    "lake: the WorldCover water body at or nearest the zone point; open_patch: the connected open ground "
                    "under 25 degrees at or nearest the point, cut at a reach; none: no outline.",
            "counts": counts, "outlines": out}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ZONE_OUTLINES.write_text(json.dumps(body, separators=(",", ":")) + "\n", encoding="utf-8")
    log(f"wrote {ZONE_OUTLINES.name}: {counts}")
    return body


def draw_line(img: Any, x0: float, y0: float, x1: float, y1: float, colour: tuple[int, int, int]) -> None:
    n = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
    xs = np.clip(np.round(np.linspace(x0, x1, n)).astype(int), 0, img.shape[1] - 1)
    ys = np.clip(np.round(np.linspace(y0, y1, n)).astype(int), 0, img.shape[0] - 1)
    img[ys, xs] = colour


def outline_quicklook(zone_id: str, out: Path, cfg: Optional[dict] = None, max_side: int = 1100) -> dict:
    """Render a zone's window and its traced ring (red) with the zone point (black cross) to a PNG."""
    zone = next(zn for zn in read_zones() if zn["id"] == zone_id)
    rec = zone_outline(zone, cfg, detail=True)
    layers = rec.pop("_layers", None)
    if layers is None:
        return rec
    water = layers["water"]
    step = max(1, -(-max(water.shape) // max_side))
    img = np.empty(water.shape + (3,), np.uint8)
    img[:] = (205, 205, 195)
    if "open" in layers:
        img[layers["open"]] = (235, 240, 245)
    img[layers["tree"]] = (70, 120, 80)
    img[water] = (120, 165, 225)
    img = img[::step, ::step].copy()
    ring = layers.get("ring_px") or []
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
        draw_line(img, ax / step, ay / step, bx / step, by / step, (220, 20, 20))
    k = layers["center"] / step
    draw_line(img, k - 6, k, k + 6, k, (0, 0, 0))
    draw_line(img, k, k - 6, k, k + 6, (0, 0, 0))
    h, w = img.shape[:2]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(png.encode_rgba(w, h, np.dstack([img, np.full((h, w), 255, np.uint8)]).tobytes()))
    return rec


def summary() -> None:
    src = json.loads((OUT_DIR / "source.json").read_text(encoding="utf-8"))
    print(src["lists"])
    for region, meta in src["regions"].items():
        print(f"{region}: {meta['zones_kept']} zones kept, {meta['bytes']} bytes")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m pipeline.snowkite_terrain")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--cells", default="all", help="how many of the best cells, or all")
    f.add_argument("--workers", type=int, default=4)
    f.add_argument("--patches", action="store_true", help="also write patches_<region>.json (not committed)")
    sub.add_parser("calibrate")
    sub.add_parser("cell-elevation")
    sub.add_parser("outlines")
    sub.add_parser("expeditions")
    oq = sub.add_parser("outline-quicklook")
    oq.add_argument("--zone", required=True)
    oq.add_argument("--out", type=Path, required=True)
    q = sub.add_parser("quicklook")
    q.add_argument("--lat", type=float, required=True)
    q.add_argument("--lon", type=float, required=True)
    q.add_argument("--half", type=float, default=0.2, help="half size of the box in degrees")
    q.add_argument("--out", type=Path, required=True)
    sub.add_parser("summary")
    args = ap.parse_args(argv)
    if np is None:
        print("ERROR: numpy is required (pip install numpy)", file=sys.stderr)
        return 1
    if args.cmd == "fetch":
        src = fetch(None if args.cells == "all" else int(args.cells), args.workers, write_patches=args.patches)
        print(json.dumps(src["regions"]))
    elif args.cmd == "calibrate":
        calibrate()
    elif args.cmd == "cell-elevation":
        cell_elevation(json.loads(ERA5_EXTRACT.read_text(encoding="utf-8")))
    elif args.cmd == "outlines":
        outlines()
    elif args.cmd == "expeditions":
        expeditions()
    elif args.cmd == "outline-quicklook":
        print(json.dumps({k: v for k, v in outline_quicklook(args.zone, args.out).items() if k != "rings"}))
    elif args.cmd == "quicklook":
        res = quicklook(args.lat, args.lon, args.half, args.out)
        print(json.dumps({"cell": res["cell"], "open_share": round(res["open_share"], 3), "px_m": round(res["px_m"], 1),
                          "patches": [{"acres": round(p["acres"]), "classes": p["classes"], "exposure": _r(p["exposure"]),
                                       "usable": _r(p["usable"]), "season": p["season"]} for p in res["patches"][:6]]},
                         default=_json_default))
    else:
        summary()
    return 0


if __name__ == "__main__":
    sys.exit(main())
