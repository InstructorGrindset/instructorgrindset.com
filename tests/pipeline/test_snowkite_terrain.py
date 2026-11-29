"""Open snowkite ground (pipeline/snowkite_terrain.py): the pure raster and kite size parts on synthetic arrays."""

from __future__ import annotations

import math
import struct
import zlib

import pytest

np = pytest.importorskip("numpy")

from pipeline import snowkite_terrain as st  # noqa: E402

CFG = st.SNOWKITE_TERRAIN


def plane(h: int, w: int, px_m: float, slope_deg: float, faces_deg: float):
    """A tilted plane whose downhill direction is ``faces_deg`` (rows from the north)."""
    rows, cols = np.mgrid[0:h, 0:w]
    east, north = cols * px_m, -rows * px_m
    a = math.radians(faces_deg)
    return 1000.0 - math.tan(math.radians(slope_deg)) * (east * math.sin(a) + north * math.cos(a))


def cover_of(h: int, w: int, name: str = "grass"):
    cover = np.zeros((h, w, len(st.COVER_NAMES)), np.float32)
    cover[:, :, st.COVER_NAMES.index(name)] = 1.0
    return cover


# ------------------------------------------------------------------ slope and aspect
@pytest.mark.parametrize("slope,faces", [(5, 0), (12, 90), (20, 180), (8, 270), (15, 45), (3, 225)])
def test_slope_and_aspect_of_a_tilted_plane(slope, faces):
    s, a = st.slope_aspect(plane(20, 24, 100.0, slope, faces), 100.0)
    assert np.allclose(s, slope, atol=1e-6)
    assert np.allclose(st.angle_between(a, faces), 0, atol=1e-6)


def test_steepest_neighbor_slope_sees_a_cliff_the_gradient_smooths():
    z = np.zeros((7, 7))
    z[:, 4:] = 100.0                                     # a 100 m step between two columns 100 m apart
    assert st.steepest_neighbor_slope(z, 100.0)[3, 3] == pytest.approx(45.0)
    assert st.slope_aspect(z, 100.0)[0][3, 3] == pytest.approx(math.degrees(math.atan(0.5)))


# ------------------------------------------------------------------ patches
def test_label_patches_joins_edges_and_keeps_corners_apart():
    mask = np.array([
        [1, 1, 0, 0, 1],
        [0, 1, 0, 1, 1],
        [0, 0, 1, 0, 0],      # touches both blocks at corners only
        [1, 0, 1, 0, 1],
        [1, 1, 1, 0, 1],
    ], bool)
    labels, count = st.label_patches(mask)
    assert count == 4
    assert (labels > 0).tolist() == mask.tolist()
    assert labels[0, 0] == labels[1, 1] != labels[0, 4]
    assert labels[0, 4] == labels[1, 3]
    assert labels[2, 2] == labels[4, 0] == labels[3, 2]          # a U shape that merges late
    assert labels[3, 4] == labels[4, 4] != labels[2, 2]
    assert sorted(np.unique(labels).tolist()) == [0, 1, 2, 3, 4]


def test_grow_widens_a_mask_by_a_square():
    mask = np.zeros((7, 9), bool)
    mask[3, 4] = True
    assert st.grow(mask, 2).sum() == 25 and st.grow(mask, 2)[1:6, 2:7].all() and not mask[2, 4]
    mask[0, 0] = True
    assert st.grow(mask, 1).sum() == 9 + 4


def test_label_patches_handles_empty_and_full():
    assert st.label_patches(np.zeros((3, 4), bool))[1] == 0
    labels, count = st.label_patches(np.ones((3, 4), bool))
    assert count == 1 and (labels == 1).all()


def test_outline_and_simplify_trace_the_outer_ring():
    mask = np.zeros((6, 8), bool)
    mask[1:5, 2:7] = True
    mask[2, 4] = False                                   # a hole is ignored
    ring = st.outline(mask)
    assert len(ring) == 18 and len(set(ring)) == 18
    simple = st.simplify_ring(ring, 40)
    assert sorted(simple) == [(2.0, 1.0), (2.0, 5.0), (7.0, 1.0), (7.0, 5.0)]
    rr, cc = np.mgrid[0:60, 0:60]
    disc = (rr - 30) ** 2 + (cc - 30) ** 2 <= 25 ** 2
    assert 8 <= len(st.simplify_ring(st.outline(disc), 12)) <= 12


# ------------------------------------------------------------------ wind
def test_wind_extents_follow_the_wind_direction():
    rows, cols = np.mgrid[0:10, 0:40]                    # 4 km east to west, 1 km north to south
    east, north = cols.ravel() * 100.0, -rows.ravel() * 100.0
    assert st.wind_extents(east, north, 270.0, 100.0) == pytest.approx((4000.0, 1000.0))    # west wind: along the long side
    assert st.wind_extents(east, north, 0.0, 100.0) == pytest.approx((1000.0, 4000.0))      # north wind: across it
    along, across = st.wind_extents(east, north, 315.0, 0.0)
    assert along == pytest.approx(across) == pytest.approx((3900 + 900) / math.sqrt(2))


def test_upslope_share_counts_ground_facing_the_wind():
    aspects = np.array([270, 300, 215, 330, 331, 90, 180, 0])
    assert st.upslope_share(aspects, 270.0, 60.0) == pytest.approx(4 / 8)
    assert st.upslope_share(np.array([350, 10, 60, 61]), 0.0, 60.0) == pytest.approx(3 / 4)
    assert st.upslope_share(np.array([]), 0.0, 60.0) is None
    assert st.aspect_histogram(np.array([0, 350, 44, 90, 200])) == [2, 1, 1, 0, 1, 0, 0, 0]


def test_tree_shadow_lies_downwind_only():
    tree = np.zeros((9, 15), bool)
    tree[4, 5] = True
    west = st.tree_shadow(tree, 270.0, 100.0, 300.0)     # wind from the west: shadow to the east
    assert np.flatnonzero(west[4]).tolist() == [6, 7, 8] and west.sum() == 3
    north = st.tree_shadow(tree, 0.0, 100.0, 300.0)      # wind from the north: shadow to the south
    assert np.flatnonzero(north[:, 5]).tolist() == [5, 6, 7] and north.sum() == 3


def test_runout_reaches_below_steep_ground_only():
    z = np.tile(np.array([0] * 14 + [100, 300, 500, 500], float), (5, 1))
    steep = st.steepest_neighbor_slope(z, 100.0) >= 30.0
    assert steep[2].tolist() == [False] * 13 + [True] * 4 + [False]
    out = st.runout_mask(z, steep, 100.0, 1000.0, 20.0)
    # the 500 m top would reach 500 / tan(20) = 1.37 km; the rule caps the reach at 1 km (10 pixels from column 16)
    assert out[2, 6:14].all() and not out[2, :6].any()
    assert not out[2, 17]                                # the plateau on top lies under nothing
    assert not st.runout_mask(z, np.zeros_like(steep), 100.0, 1000.0, 20.0).any()


# ------------------------------------------------------------------ ground, metrics, classes
def test_ground_mask_rules():
    h, w = 12, 12
    cover = cover_of(h, w)
    cover[0, :, :] = 0
    cover[0, :, st.TREE] = 1.0                           # a row of trees along the north edge
    cover[5, 5, :] = 0
    cover[5, 5, st.WATER] = 1.0
    cover[6, 6, :] = 0
    cover[6, 6, st.BUILT] = 1.0
    flat = np.full((h, w), 1500.0)
    g = st.ground(flat, cover, 100.0, False, CFG)
    assert not g["kiteable"][0].any() and not g["kiteable"][5, 5] and not g["kiteable"][6, 6]
    assert g["kiteable"].sum() == h * w - w - 2
    shadow = st.tree_shadow(g["tree"], 0.0, 100.0, CFG["tree_shadow_m"])
    assert shadow[1:4].all() and not shadow[4:].any()                    # north wind: 300 m south of the trees
    assert st.ground(flat, cover, 100.0, True, CFG)["kiteable"][5, 5]             # lake ice counts when reliable
    lake_only = st.ground(flat, cover, 100.0, True, CFG, snow_ok=False)["kiteable"]
    assert lake_only.sum() == 1 and lake_only[5, 5]
    sea = st.ground(np.zeros((h, w)), cover, 100.0, True, CFG)["kiteable"]
    assert not sea[5, 5]                                                 # water at sea level is the sea
    box = st.cell_box({"lat": 47.0, "lon": -88.0, "step": 0.25})          # Lake Superior
    level = np.full((h, w), 179.0)
    level[0, 0] = 300.0
    great = st.open_water_mask(level, box[0], box[1], box[2])
    assert great.sum() == h * w - 1 and not great[0, 0]
    assert not st.ground(level, cover, 100.0, True, CFG, open_water=great)["kiteable"][5, 5]
    assert not st.open_water_mask(level, *st.cell_box({"lat": 47.0, "lon": -110.0, "step": 0.25})[:3]).any()
    too_steep = st.ground(plane(h, w, 100.0, 27, 180), cover_of(h, w), 100.0, False, CFG)
    assert not too_steep["kiteable"].any()


def test_patch_metrics_and_classes_on_a_windward_slope():
    h, w = 30, 40
    elev = plane(h, w, 100.0, 15, 270)                   # faces west, 15 degrees
    cover = cover_of(h, w)
    g = st.ground(elev, cover, 100.0, False, CFG)
    sel = np.zeros((h, w), bool)
    sel[5:25, 5:35] = True
    m = st.patch_metrics(sel, elev, cover, g, np.zeros((h, w), bool), 100.0, 270.0, 90.0, CFG)
    assert m["acres"] == pytest.approx(600 * 100 * 100 / st.ACRE_M2)
    assert m["slope_share"] == pytest.approx([0, 0, 1])
    assert m["relief_m"] == pytest.approx(29 * 100 * math.tan(math.radians(15)))
    assert (m["along_m"], m["across_m"]) == pytest.approx((3000.0, 2000.0))
    assert m["shape_ratio"] == pytest.approx(2 / 3)
    assert m["upslope_share"] == 1.0 and m["upslope_share_second"] == 0.0
    assert m["aspect_10_25"][6] == 600 and m["north_east_share"] == 0.0
    assert m["classes"] == ["freeride"] and m["surface"] == "land"
    assert m["flat_core_acres"] == 0.0 and m["flat_core_rc"] is None
    face = m["freeride_face"]
    assert face["qualifies"] and face["aspect"] == "W" and face["upslope_share"] == 1.0
    assert face["acres"] == pytest.approx(m["acres"]) and face["relief_m"] == pytest.approx(m["relief_m"])
    assert sel[face["rc"]] and face["slope_deg"] == pytest.approx(15.0)
    lee = st.patch_metrics(sel, elev, cover, g, np.zeros((h, w), bool), 100.0, 90.0, 270.0, CFG)     # wind from behind
    assert lee["classes"] == [] and not lee["freeride_face"]["qualifies"]


def test_patch_metrics_find_the_flat_core():
    h, w = 30, 60
    elev = plane(h, w, 100.0, 15, 270)
    elev[:, 30:] = elev[:, 30][:, None]                  # a flat bench east of the slope
    cover = cover_of(h, w)
    g = st.ground(elev, cover, 100.0, False, CFG)
    sel = np.zeros((h, w), bool)
    sel[5:25, 5:55] = True
    m = st.patch_metrics(sel, elev, cover, g, np.zeros((h, w), bool), 100.0, 270.0, 90.0, CFG)
    assert m["flat_core_acres"] == pytest.approx(20 * 24 * 100 * 100 / st.ACRE_M2)
    assert 5 <= m["flat_core_rc"][0] < 25 and 31 <= m["flat_core_rc"][1] < 55
    assert m["classes"] == ["beginner", "freeride"]


def test_classify_and_size_rating():
    base = {"acres": 500.0, "slope_share": [0.9, 0.1, 0.0], "tree_shadow_share": 0.02, "relief_m": 20.0, "upslope_share": None}
    assert st.classify(base) == ["beginner"]
    assert st.classify({**base, "tree_shadow_share": 0.4}) == ["advanced"]            # flat but turbulent
    assert st.classify({**base, "acres": 100.0}) == ["advanced"]                     # flat but tight
    assert st.classify({**base, "slope_share": [0.3, 0.6, 0.1]}) == ["advanced"]
    mixed = {**base, "slope_share": [0.3, 0.3, 0.4], "relief_m": 400.0, "upslope_share": 0.5,
             "flat_core_acres": 300.0, "flat_core_shadow_share": 0.0}
    assert st.classify(mixed) == ["beginner", "freeride"]
    assert st.classify({**mixed, "upslope_share": 0.2, "flat_core_acres": 0.0}) == ["advanced"]
    assert [st.size_rating(a) for a in (39, 40, 160, 640, 2500, 25000)] == [None, "minimum", "enough", "good", "excellent", "expedition"]


# ------------------------------------------------------------------ kite size
def test_kite_size_calibration():
    lo, typical, hi = st.kite_size_m2(13.5 * st.MPH, 0.0, 0.0)
    assert typical == pytest.approx(10.5)
    assert 8.5 < lo < 9.5 and 11.5 < hi < 12.5
    assert 8.0 < st.kite_size_m2(15 * st.MPH)[1] < 9.0 and 13.0 < st.kite_size_m2(12 * st.MPH)[1] < 14.0
    assert 0.25 < st.kite_pull_fraction() < 0.35
    assert st.kite_size_m2(6.0, rider_kg=100.0)[1] == pytest.approx(st.kite_size_m2(6.0)[1] * 1.25)
    with pytest.raises(ValueError):
        st.kite_size_m2(0.0)


def test_kite_size_is_monotonic_in_wind_slope_and_elevation():
    winds = [st.kite_size_m2(v, 5.0, 1500.0)[1] for v in (3, 4, 6, 8, 11)]
    assert winds == sorted(winds, reverse=True) and len(set(winds)) == 5
    slopes = [st.kite_size_m2(6.0, s, 1500.0)[1] for s in (0, 3, 10, 20, 25)]
    assert slopes == sorted(slopes) and len(set(slopes)) == 5
    heights = [st.kite_size_m2(6.0, 5.0, e)[1] for e in (0, 1000, 2000, 3000)]
    assert heights == sorted(heights) and len(set(heights)) == 4
    assert st.air_density(0) == pytest.approx(1.225)
    assert st.air_density(3000) == pytest.approx(0.909, abs=0.002)


# ------------------------------------------------------------------ wind histograms
def test_band_share_and_median_cut_bins_in_proportion():
    sh = [0.1, 0.1, 0.2, 0.2, 0.2, 0.1, 0.1]            # bins 0-1 ... 5-6, 6 and above
    assert st.band_share(sh, 3, 5) == pytest.approx(0.4)
    assert st.band_share(sh, 2.5, 4.5) == pytest.approx(0.1 + 0.2 + 0.1)
    assert st.band_share(sh, 5, math.inf) == pytest.approx(0.2) and st.band_share(sh, 5, 11) == pytest.approx(0.1)
    assert st.band_share(None, 3, 11) is None
    assert st.median_in_band(sh, 3, 5) == pytest.approx(4.0)
    assert st.median_in_band(sh, 2, 5) == pytest.approx(3.5)
    assert st.median_in_band([1, 0, 0], 1, 2) is None
    assert st.shares([2, 6]) == [0.25, 0.75] and st.shares([0, 0]) is None and st.shares(None) is None
    assert st.median_usable_wind([0, 0, 0, 10, 10, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0], list(range(16)), 3, 11) == pytest.approx(4.0)


def test_scale_shares_slows_the_wind_and_keeps_the_total():
    free = [0.0] * 21
    free[10], free[20] = 0.5, 0.5                        # half the hours at 10 to 11 m/s, half at 20 and above
    out = st.scale_shares(free, 0.5, 13)
    assert sum(out) == pytest.approx(1.0)
    assert out[5] == pytest.approx(0.5) and out[10] == pytest.approx(0.5)          # 5 to 5.5 and 10 and above
    spread = st.scale_shares([0, 0, 1.0, 0], 2.0, 8)     # 2 to 3 m/s becomes 4 to 6 m/s
    assert spread[4] == pytest.approx(0.5) and spread[5] == pytest.approx(0.5)
    assert st.scale_shares([0.2, 0.8, 0.0], 0.65, 13)[:2] == pytest.approx([0.2 + 0.8 * 0.35 / 0.65, 0.8 * 0.3 / 0.65])
    assert st.scale_shares(None, 0.65, 13) is None
    assert sum(st.scale_shares([1 / 21] * 21, 0.65, 13)) == pytest.approx(1.0)


def level(height, speed_bin, sector=6, months=2):
    speed = [0.0] * 21
    speed[speed_bin] = 1.0
    direction = [0.0] * 8
    direction[sector] = 1.0
    return {"height_m": height, "hpa": 0, "speed": [speed] * months, "dir": [direction] * months}


def test_free_air_interpolates_between_levels():
    levels = [level(1500, 6), level(3000, 12, sector=7)]
    speed, direction = st.free_air_shares(levels, 2250, 0)
    assert speed[6] == pytest.approx(0.5) and speed[12] == pytest.approx(0.5)
    assert direction[6] == pytest.approx(0.5) and direction[7] == pytest.approx(0.5)
    assert st.free_air_shares(levels, 500, 0)[0][6] == 1.0 and st.free_air_shares(levels, 4000, 0)[0][12] == 1.0
    assert st.free_air_shares([], 2000, 0) == (None, None)
    assert st.blend_shares([1, 0], [0, 1], 0.25) == [0.75, 0.25]
    assert st.blend_shares(None, [0, 1], 0.5) == [0, 1] and st.blend_shares([1, 0], None, 0.5) == [1, 0]


def test_exposure_weight():
    assert st.exposure_weight(-50, 0.0) == 0.0
    assert st.exposure_weight(150, 0.0) == pytest.approx(0.5)
    assert st.exposure_weight(600, 0.0) == 1.0
    assert st.exposure_weight(300, 0.5) == pytest.approx(0.5) and st.exposure_weight(300, 1.0) == 0.0


def cell_of(**over):
    calm = [0.5, 0.3, 0.2] + [0.0] * 10                  # all under 3 m/s
    cell = {"row": 100, "col": 200, "state": "UT", "step": 0.25, "lat": 47.0, "lon": -120.0, "months": [12, 1],
            "lake_cover": 0.0, "model_elev_m": 2000, "min_m": 1500, "mean_m": 2200, "max_m": 3100,
            "wind10": [calm, calm], "dir10": [[0, 0, 0, 0, 1.0, 0, 0, 0]] * 2, "gust": [1.6, 1.6],
            "snow": [0.9, 0.9], "ice": None, "thaw": [0.1, 0.1], "levels": [level(3000, 10)]}
    cell.update(over)
    return cell


def test_snow_at_height_raises_cold_ground_above_the_model_surface():
    cell = cell_of(land_snow=[0.3, 0.1], temp_c=[1.0, 1.0])
    assert st.snow_at_height(cell, 2100.0) == [0.3, 0.1]                 # 100 m above the model surface: too little
    assert st.snow_at_height(cell, 2400.0) == [0.3, 0.1]                 # 1.0 - 2.6 = -1.6 C: too warm
    assert st.snow_at_height(cell, 2500.0) == [0.85, 0.1]                # -2.25 C; the second month has too little snow
    assert st.snow_at_height(cell_of(land_snow=[0.95, 0.1], temp_c=[-9.0, None]), 3000.0) == [0.95, 0.1]


def test_patch_wind_drag_fades_near_the_model_surface_and_takes_a_ratio():
    cell = cell_of()                                     # model surface at 2,000 m, free air 10 to 11 m/s
    high = st.wind_stats(st.patch_wind(cell, 1.0, 2600.0)["speed"][0])["median_ms"]       # 500 m and more above: x 0.65
    level = st.wind_stats(st.patch_wind(cell, 1.0, 2000.0)["speed"][0])["median_ms"]      # at the model surface: no drag again
    half = st.wind_stats(st.patch_wind(cell, 1.0, 2250.0)["speed"][0])["median_ms"]
    assert 6.5 <= high <= 7.15 and 10.0 <= level <= 11.0 and high < half < level
    below = st.patch_wind(cell, 1.0, 1500.0)["speed"][0]                                  # under the surface: read at it
    assert below == st.patch_wind(cell, 1.0, 2000.0)["speed"][0]
    calm = st.patch_wind(cell, 0.0, 2000.0)["speed"][0]
    doubled = st.patch_wind(cell, 0.0, 2000.0, ratio=2.0)["speed"][0]
    assert st.quantile_speed(doubled, 0.75) == pytest.approx(2 * st.quantile_speed(calm, 0.75))
    assert st.quantile_speed([0.5, 0.5], 0.75) == pytest.approx(1.5) and st.quantile_speed(None, 0.5) is None


def test_bias_class_and_ratio():
    assert st.bias_class("basin", -300, 1200) == "basin|below|rugged|l48"
    assert st.bias_class("bench", 20, 200, state="AK") == "bench|level|smooth|ak" and st.bias_class("crest", 400, None) == "crest|above|smooth|l48"
    table = {"basin|below|rugged|l48": {"n": 30, "ratio_applied": 1.6}, "basin|level|rugged|l48": {"n": 3, "ratio_applied": 2.5},
             "basin|*|rugged|l48": {"n": 40, "ratio_applied": 1.4}, "basin|level|smooth|l48": {"n": 200, "ratio_applied": 1.0}}
    assert st.bias_ratio(table, "basin|below|rugged|l48") == 1.6
    assert st.bias_ratio(table, "basin|level|rugged|l48") == 1.4      # too few stations: the position at any height
    assert st.bias_ratio(table, "basin|level|smooth|l48") == 1.0
    assert st.bias_ratio(table, "basin|below|rugged|ak") == 1.0       # Alaska has its own classes
    assert st.bias_ratio(table, "crest|level|smooth|l48") == 1.0 and st.bias_ratio(None, "basin|below|rugged|l48") == 1.0
    # the class ratio: bounded, dropped inside the dead band, dropped when it moves the usable share away
    assert st.class_ratio(1.45, 0.43, 0.27, 0.50) == 1.45             # 0.27 -> 0.50 against 0.43 measured: closer
    assert st.class_ratio(1.35, 0.59, 0.57, 0.70) == 1.0              # 0.57 -> 0.70 against 0.59: farther
    assert st.class_ratio(1.12, 0.71, 0.60, 0.70) == 1.0              # inside the dead band
    assert st.class_ratio(4.0, 0.60, 0.10, 0.55) == 2.5 and st.class_ratio(0.78, 0.49, 0.66, 0.59) == 0.78
    assert st.class_ratio(None, 0.5, 0.5, 0.5) == 1.0


def test_station_wind_takes_fitting_stations_weighted_by_distance():
    def station(name, lat, lon, band, elev, speed_bin, n=(900, 50)):
        speed = [0.0] * 13
        speed[speed_bin] = 1.0
        return {"id": name, "name": name, "lat": lat, "lon": lon, "band": band, "elev_m": elev, "n": list(n),
                "speed": [speed, speed], "dir": [[0, 0, 1.0, 0, 0, 0, 0, 0]] * 2}

    stations = [station("near", 45.0, -110.05, "basin", 1500, 4), station("far", 45.0, -110.25, "basin", 1550, 8),
                station("high", 45.0, -110.02, "basin", 2100, 2), station("crest", 45.0, -110.02, "crest", 1500, 2),
                station("away", 45.0, -111.0, "basin", 1500, 2)]
    speed, direction, info = st.station_wind(stations, 45.0, -110.0, "lake", 1480.0, 2)
    near_km, far_km = 3.93, 19.66
    assert speed[0][4] == pytest.approx((1 / near_km) / (1 / near_km + 1 / far_km), abs=0.01) and speed[0][8] == pytest.approx(1 - speed[0][4])
    assert speed[1] is None and direction[0][2] == pytest.approx(1.0)        # the second month has too few observations
    assert info["name"] == "near" and info["stations"] == 2 and info["observations"] == 950 and info["km"] == pytest.approx(3.9, abs=0.1)
    assert st.station_wind(stations, 45.0, -110.0, "crest", 2400.0, 2) is None
    assert st.station_wind([], 45.0, -110.0, "basin", 1500.0, 2) is None


def test_land_note_names_the_unit_a_point_is_in_or_near():
    parks = [{"name": "Test NP", "type": "National Park", "box": [-111.0, 44.0, -110.0, 45.0],
              "rings": [[[-111.0, 44.0], [-110.0, 44.0], [-110.0, 45.0], [-111.0, 45.0]]]}]
    assert st.land_note(44.5, -110.5, parks) == {"unit": "Test NP", "type": "National Park", "relation": "inside", "km": 0}
    near = st.land_note(45.1, -110.0, parks)
    assert near["relation"] == "near" and near["km"] == 11
    assert st.land_note(46.0, -110.0, parks) is None and st.land_note(44.5, -110.5, []) is None


def test_patch_wind_blends_the_free_air_in_by_exposure():
    cell = cell_of()
    sheltered = st.patch_wind(cell, 0.0, 3000.0)
    assert st.wind_stats(sheltered["speed"][0])["usable"] == 0.0
    exposed = st.patch_wind(cell, 1.0, 3000.0)           # 10 to 11 m/s x 0.65 = 6.5 to 7.15 m/s: all usable
    stats = st.wind_stats(exposed["speed"][0])
    assert stats["usable"] == pytest.approx(1.0) and 6.5 <= stats["median_ms"] <= 7.15
    assert exposed["dir"][0][6] == pytest.approx(1.0)
    half = st.patch_wind(cell, 0.5, 3000.0)
    assert st.wind_stats(half["speed"][1])["usable"] == pytest.approx(0.5)
    assert half["dir"][0][4] == pytest.approx(0.5) and half["dir"][0][6] == pytest.approx(0.5)
    calm = cell["wind10"][0]
    assert st.patch_wind(cell_of(wind10=[None, calm]), 1.0, 3000.0)["speed"][0] is None
    assert st.patch_wind(cell_of(levels=[]), 1.0, 3000.0)["speed"][0] == calm
    assert st.season_months([0.6, 0.5, None, 0.9], [0.7, 0.9, 0.9, 0.5]) == [0]
    assert st.best_quadrant_share([0.3, 0.1, 0, 0, 0, 0, 0.2, 0.4]) == pytest.approx(0.7)
    assert st.pooled([[1, 0], None, [0, 1]], [0, 1, 2]) == [0.5, 0.5] and st.pooled([None], [0]) is None


# ------------------------------------------------------------------ monthly climate per cell
def surface_extract(cells: list[dict]) -> dict:
    return {"grid": {"step_deg": 0.25, "lat_max": 72.0, "lon_min": -170.0}, "months": [12, 1], "month_days": [310, 310],
            "snow_edges_m_we": [0, 0.005, 0.02, 0.05, 0.1, 0.3], "ice_edges_m": [0, 0.1, 0.2, 0.3, 0.5],
            "cells": {k: [c[k] for c in cells] for k in ("row", "col", "state", "lake_cover_pct", "elevation_m", "speed", "dir",
                                                           "gust_ratio_x100_sum", "snow", "ice", "thaw_days", "temp_c_x10_sum", "land_pct")}}


def surface_cell(row, col, state="MN", lake=0.0, windy=True, snowy=True, icy=None, elevation=400):
    speed = [0, 0, 10, 20, 20, 20, 10, 5, 5, 5, 3, 2, 0] if windy else [50, 30, 10, 5, 5, 0, 0, 0, 0, 0, 0, 0, 0]
    ice = None if icy is None else ([0, 10, 20, 30, 40] if icy else [80, 20, 0, 0, 0])
    return {"row": row, "col": col, "state": state, "lake_cover_pct": lake, "elevation_m": elevation,
            "speed": [speed, speed], "dir": [[1, 2, 3, 4, 5, 6, 90, 40]] * 2, "gust_ratio_x100_sum": [22650, 22650],
            "snow": [[0, 10, 40, 30, 20, 0] if snowy else [70, 20, 10, 0, 0, 0]] * 2,
            "ice": None if ice is None else [ice, ice], "thaw_days": [31, 62], "temp_c_x10_sum": [-15500, -31000],
            "land_pct": 100.0 - lake - (30.0 if state == "AK" else 0.0)}


def test_build_cells_fixes_lake_snow_and_applies_the_candidate_rule():
    surface = surface_extract([
        surface_cell(100, 200, snowy=True),                              # land, snow, wind, no ERA5 lake
        surface_cell(100, 201, lake=60.0, snowy=False, icy=True),        # a lake cell: no snow of its own
        surface_cell(100, 202, snowy=False, icy=True),                   # ice passes, snow fails: neighbour snow
        surface_cell(100, 240, snowy=False, icy=False),                  # far away, nothing passes
        surface_cell(130, 235, state="UT", windy=False, elevation=2300), # calm high ground
        surface_cell(130, 260, state="UT", windy=False, elevation=1500), # calm low ground
    ])
    elevation = {"cells": [[130, 235, "UT", 1800, 2400, 3200], [130, 260, "UT", 1300, 1500, 1700]]}
    levels = {"months": [12, 1], "levels_hpa": [750, 700], "level_height_m": [2466, 3012],
              "cells": {"row": [130], "col": [235], "levels": [[0, 1]],
                        "speed": [[[[0] * 10 + [5] + [0] * 10] * 2] * 2], "dir": [[[[0, 0, 0, 0, 0, 0, 9, 0]] * 2] * 2]}}
    cells = st.build_cells(surface, levels, elevation)
    land, lake, icy, far, high, low = (cells[k] for k in [(100, 200), (100, 201), (100, 202), (100, 240), (130, 235), (130, 260)])
    assert land["snow"] == pytest.approx([0.9, 0.9]) and land["snow_from"] == "own" and land["candidate"] == ["wind"]
    assert land["ice"] is None and land["ice_from"] == "neighbours" and land["lake_ice"] == pytest.approx([0.9, 0.9])
    assert land["gust"] == pytest.approx([1.5, 1.5]) and land["thaw"] == pytest.approx([0.1, 0.2])
    assert land["temp_c"] == pytest.approx([-5.0, -10.0])
    assert lake["snow"] == pytest.approx([0.1, 0.1]) and lake["land_snow"] == pytest.approx([0.5, 0.5])   # mean of both land neighbours
    assert lake["snow_from"] == "neighbours (lake cell)" and lake["candidate"] == ["wind"] and lake["ice_ok"] and not lake["snow_ok"]
    assert icy["land_snow"] == pytest.approx([0.9, 0.9]) and icy["snow_from"] == "neighbours (ice cell)" and icy["snow_ok"]
    assert far["candidate"] == [] and far["land_snow"] == pytest.approx([0.1, 0.1]) and far["ice_from"] == "own"
    assert high["candidate"] == ["terrain"] and len(high["levels"]) == 2 and high["levels"][1]["speed"][0][10] == 1.0
    assert low["candidate"] == [] and low["levels"] == []
    assert (land["lat"], land["lon"]) == (47.0, -120.0)
    assert lake["sea_share"] == 0.0 and st.build_cells(surface_extract([surface_cell(40, 30, state="AK")]), None, None)[(40, 30)]["sea_share"] == 30.0
    assert {(c["row"], c["col"]) for c in st.neighbours(cells, land, 50.0)} == {(100, 201), (100, 202)}


# ------------------------------------------------------------------ roads, places, access
def shapefile(parts_per_record: list[list[list[tuple[float, float]]]]) -> bytes:
    body = b""
    for n, parts in enumerate(parts_per_record, 1):
        pts = [p for part in parts for p in part]
        starts, at = [], 0
        for part in parts:
            starts.append(at)
            at += len(part)
        rec = struct.pack("<i4d2i", 3, 0, 0, 0, 0, len(parts), len(pts)) + struct.pack(f"<{len(parts)}i", *starts)
        rec += b"".join(struct.pack("<2d", *p) for p in pts)
        body += struct.pack(">2i", n, len(rec) // 2) + rec
    return bytes(100) + body


def dbf(fields: list[tuple[str, int]], rows: list[list[str]]) -> bytes:
    record_len = 1 + sum(n for _, n in fields)
    header_len = 32 + 32 * len(fields) + 1
    head = bytes(4) + struct.pack("<IHH", len(rows), header_len, record_len) + bytes(20)
    for name, n in fields:
        head += name.encode().ljust(11, b"\0") + b"C" + bytes(4) + bytes([n]) + bytes(15)
    head += b"\r"
    return head + b"".join(b" " + b"".join(v.encode().ljust(n) for v, (_, n) in zip(row, fields)) for row in rows)


def test_shapefile_and_dbf_readers():
    shapes = st.read_shp(shapefile([[[(-110.0, 45.0), (-109.0, 45.0)]], [[(-108.0, 44.0), (-108.0, 44.5)], [(-107.0, 44.0), (-107.0, 44.1)]]]))
    assert len(shapes) == 2 and len(shapes[1]) == 2
    assert shapes[0][0].tolist() == [[-110.0, 45.0], [-109.0, 45.0]] and shapes[1][1][1].tolist() == [-107.0, 44.1]
    point = bytes(100) + struct.pack(">2i", 1, 10) + struct.pack("<i2d", 1, -111.5, 40.5)
    assert st.read_shp(point) == [(-111.5, 40.5)]
    rows = st.read_dbf(dbf([("class", 10), ("type", 12), ("skip", 3)], [["State", "Secondary", "x"], ["Other", "Unpaved", "y"]]), ["class", "type"])
    assert rows == [{"class": "State", "type": "Secondary"}, {"class": "Other", "type": "Unpaved"}]


def test_resample_line_and_nearest_km():
    line = st.resample_line([(-110.0, 45.0), (-109.0, 45.0)], 0.3)      # 78.6 km at 45 N
    assert line[0].tolist() == [-110.0, 45.0] and line[-1].tolist() == [-109.0, 45.0]
    gaps = np.diff(line[:, 0]) * 111.2 * math.cos(math.radians(45))
    assert gaps.max() <= 0.3 and len(line) == 264
    d = st.nearest_km(np.array([[-110.0, -109.5]]), np.array([[45.1, 46.0]]), line[:, 0], line[:, 1])
    assert d.shape == (1, 2) and d[0, 0] == pytest.approx(11.12, abs=0.01) and d[0, 1] == pytest.approx(111.2, abs=0.1)
    assert np.isinf(st.nearest_km(np.array([0.0]), np.array([0.0]), np.zeros(0), np.zeros(0))).all()
    assert st.compass(45.0, -110.0, 46.0, -110.0) == "N" and st.compass(45.0, -110.0, 44.5, -110.7) == "SW"
    near = st.nearest_named(45.0, -110.0, [["Far", "MT", -112.0, 45.0], ["Near", "WY", -110.0, 44.5], ["Other side", "TX", -110.0, 30.0]])
    assert near == {"name": "Near", "extra": "WY", "km": 56, "bearing": "N"}
    assert st.access_points(0.3) == 1.0 and st.access_points(10.0) == pytest.approx(0.5) and st.access_points(500.0) == 0.0
    assert st.access_points(None) is None


# ------------------------------------------------------------------ exposure from the coarse terrain
def test_box_mean_and_standing_on_a_plateau():
    a = np.arange(20.0).reshape(4, 5)
    assert st.box_mean(a, 1)[1, 1] == pytest.approx(a[0:3, 0:3].mean()) and st.box_mean(a, 1)[0, 0] == pytest.approx(a[0:2, 0:2].mean())
    assert st.box_mean(a, 10) == pytest.approx(np.full((4, 5), a.mean()))

    def loader(z, x0, y0, x1, y1):                       # a 1,000 m plain with a 1,600 m mesa of 6 coarse pixels square
        yy, xx = np.mgrid[y0:y1, x0:x1]
        return np.where((abs(xx - 5000) <= 3) & (abs(yy - 12000) <= 3), 1600.0, 1000.0).astype(np.float32)

    z = 10
    wx0, wy0 = (5000 << 3) - 80, (12000 << 3) - 80
    ctx = st.coarse_context(z, wx0, wy0, 160, 160, CFG, loader)
    assert 800 < ctx["px_m"] < 900 and ctx["rows"][80] == ctx["rows"][87] and ctx["rows"][88] == ctx["rows"][80] + 1
    top = st.standing_and_shelter(ctx, np.array([80, 84]), np.array([80, 84]), np.array([1600.0, 1600.0]), 270.0, 1100.0, CFG)
    assert 400 < top["above_near_m"] < 600 and top["above_far_m"] > top["above_near_m"] and top["above_model_m"] == 500.0
    assert top["shelter"] == 0.0 and st.exposure_weight(top["standing_m"], top["shelter"]) == 1.0
    lee = st.standing_and_shelter(ctx, np.array([80]), np.array([130]), np.array([1000.0]), 270.0, 1100.0, CFG)   # 6 km east of the mesa
    assert lee["shelter"] == 1.0 and lee["standing_m"] < 0                # 600 m higher at 6 km: 1 in 10
    bench = st.standing_and_shelter(ctx, np.array([80]), np.array([150]), np.array([1500.0]), 270.0, 1100.0, CFG)
    assert bench["shelter"] == 0.0                                        # 100 m higher at 4 km: under 1 in 20
    bands = st.terrain_bands(ctx, 1100.0, CFG)
    assert bands.shape == (160, 160) and bands[80, 80] == 2 and bands[80, 20] == 0 and bands[10, 150] == 0
    upwind = st.standing_and_shelter(ctx, np.array([80]), np.array([20]), np.array([1000.0]), 270.0, 1100.0, CFG)
    assert upwind["shelter"] == 0.0


# ------------------------------------------------------------------ kite report
def test_kite_report_stays_inside_the_quiver():
    assert st.kite_report(13.5 * st.MPH) == [8.9, 12.1]
    assert st.kite_report(4.0) == "light wind: largest kites" and st.kite_report(11.0, 0.0, 0.0) == "strong wind: smallest kites"
    lo, hi = st.kite_report(5.2)
    assert hi == 15.0 and 11.5 < lo < 12.5                # the range is cut at the largest kite
    assert st.kite_report(None) is None and st.kite_report(0) is None


# ------------------------------------------------------------------ zones and the score
def zone_patch(pid, cell, acres, border, **over):
    p = {"id": pid, "cell": cell, "state": "WY", "lat": 41.5, "lon": -106.0, "acres": acres, "_border": border,
         "wind_speed": [[0, 0, 0, 0, 0.5, 0.5, 0, 0, 0, 0, 0, 0, 0]] * 4, "wind_dir": [[0, 0, 0, 0, 0, 0.2, 0.6, 0.2]] * 4,
         "surface_share": [0.9, 0.9, 0.9, 0.3], "water_share": 0.0, "glacier_share": 0.0, "slope_share": [0.8, 0.2, 0.0],
         "cover": {"grass": 1.0}, "flat_core_acres": acres * 0.5, "flat_core_shadow_share": 0.0, "flat_core_lat": 41.5,
         "flat_core_lon": -106.0, "freeride_face": None, "classes": ["beginner"], "elev_m": 2200.0, "elev_min_m": 2100.0,
         "elev_max_m": 2300.0, "exposure_weight": 0.0, "standing_m": 0.0, "shelter": 0.0, "tree_shadow_share": 0.0,
         "runout_share": 0.0, "steep_above": False, "gust": [1.4] * 4, "thaw": [0.0] * 4, "road_km": 2.0, "paved_km": 1.0,
         "snow_from": "own", "ice_from": "own", "band": "basin", "along_m": 4000.0, "across_m": 3000.0, "outline": [[-106.1, 41.4], [-105.9, 41.4], [-105.9, 41.6], [-106.1, 41.6]]}
    p.update(over)
    return p


def test_build_zones_joins_inside_a_block_and_scores():
    patches = [
        zone_patch("a", [100, 200], 1000.0, ["v10:5:1"]),
        zone_patch("b", [100, 201], 500.0, ["v10:5:1", "v10:9:4"], road_km=0.5),       # same 2 x 2 block as a
        zone_patch("c", [100, 202], 300.0, ["v10:9:4"], road_km=40.0),                 # next block: joined only in the expanse
        zone_patch("d", [150, 300], 50.0, [], surface_share=[0.9, 0.2, 0.2, 0.2]),     # one month in season, small
    ]
    zones = {z["id"]: z for z in st.build_zones(patches, [12, 1, 2, 3])}
    assert set(zones) == {"z-a", "z-c", "z-d"} and zones["z-a"]["member_ids"] == ["a", "b"]
    za = zones["z-a"]
    assert za["acres"] == 1500.0 and za["expanse_acres"] == 1800.0 and zones["z-c"]["expanse_acres"] == 1800.0
    assert [p["group"] for p in patches] == ["z-a", "z-a", "z-c", "z-d"] and "_border" not in patches[0]
    assert za["season"] == [0, 1, 2] and za["usable"][0] == pytest.approx(1.0) and za["road_km"] == 0.5
    assert za["classes"] == ["beginner"] and za["beginner_core"]["patch"] == "a" and za["prevailing"] == "W"
    assert za["kite_flat"][0] == st.kite_report(5.0, 0.0, 2200.0) and za["kite_on_slope"] is None
    score = za["score"]
    # wind 21 x min(1, (1.0 + 1.0) / 1.3) + 7 (gust 1.4) + 7 x (0.8 - 0.25) / 0.35 capped = 35
    assert score["wind"] == 35.0
    # surface 8 x 0.75 (December to March mean) + 6 x 0.8 (grass) + 6 x 1.0 (no thaw) = 16.8
    assert score["surface"] == pytest.approx(16.8)
    # terrain: size log(1500 / 40) / log(25000 / 40) = 0.563; shape 1 (3 km wide, a third of its box filled over one half -> 0.67)
    fill = 1000 * st.ACRE_M2 / (4000 * 3000)
    area = 10 * math.sqrt(math.log(1500 / 40) / math.log(25000 / 40) * min(1, fill / 0.5))
    assert score["terrain"] == pytest.approx(area + 6 + 4, abs=0.06)
    assert score["access"] == 15.0 and score["season"] == 7.5
    assert score["total"] == pytest.approx(35 + 16.8 + area + 10 + 15 + 7.5, abs=0.11) and score["gates_failed"] == []
    assert score["freeride_total"] is None and 0 < score["expedition_potential"] < 60
    assert zones["z-c"]["score"]["access"] == pytest.approx(15 * (1 - math.log(40) / math.log(100)), abs=0.05)
    assert set(zones["z-d"]["score"]["gates_failed"]) == {"season", "size"} and zones["z-d"]["lists"] == {}
    # a and c lie in different quarter degree blocks only if their points differ: here they share one, so a keeps the block
    assert za["lists"] == {"flat_land": {"score": score["total"], "rank": 1, "tier": "outstanding"}}
    assert zones["z-c"]["lists"] == {} and za["also_in_block"] == {"flat_land": ["z-c"]}
    assert za["wind_basis"] == "era5" and za["name"] is None
    record = st.zone_record(za)
    assert record["season"] == [12, 1, 2] and record["access"]["road_km"] == 0.5 and record["lists"]["flat_land"]["rank"] == 1
    assert len(record["outline"]) == 4 and record["wind"]["from"][0] == "W" and record["freeride_face"] is None


def ranked_zone(zid, lat, lon, total, surface="land", classes=("beginner",), freeride=None, failed=()):
    return {"id": zid, "lat": lat, "lon": lon, "surface": surface, "classes": list(classes),
            "score": {"total": total, "freeride_total": freeride, "gates_failed": list(failed)}}


def test_rank_lists_keeps_one_zone_per_block_and_list():
    zones = [ranked_zone("ice-a", 47.1, -99.1, 90.0, surface="lake_ice"), ranked_zone("ice-b", 47.2, -99.2, 80.0, surface="lake_ice"),
             ranked_zone("ice-c", 47.6, -99.1, 70.0, surface="lake_ice"), ranked_zone("land-a", 47.1, -99.1, 60.0, freeride=75.0),
             ranked_zone("land-b", 44.0, -110.0, 85.0, classes=()), ranked_zone("ride", 44.0, -110.0, 50.0, classes=(), freeride=88.0),
             ranked_zone("bad", 40.0, -105.0, 99.0, failed=("size",))]
    lists = st.rank_lists(zones)
    by = {z["id"]: z for z in zones}
    assert [z["id"] for z in lists["flat_ice"]] == ["ice-a", "ice-c"] and by["ice-a"]["also_in_block"] == {"flat_ice": ["ice-b"]}
    assert by["ice-a"]["lists"]["flat_ice"] == {"score": 90.0, "rank": 1, "tier": "outstanding"}
    assert by["ice-c"]["lists"]["flat_ice"] == {"score": 70.0, "rank": 2, "tier": None} and by["ice-b"]["lists"] == {}
    assert [z["id"] for z in lists["flat_land"]] == ["land-a"]                 # land-b has no flat class
    assert [z["id"] for z in lists["freeride"]] == ["ride", "land-a"]
    assert by["land-a"]["lists"]["freeride"]["rank"] == 2 and by["land-a"]["lists"]["flat_land"]["rank"] == 1
    assert by["bad"]["lists"] == {} and st.list_scores(by["bad"]) == {}
    assert st.log_term(40, 40, 25000) == 0.0 and st.log_term(25000, 40, 25000) == 1.0 and st.log_term(1e9, 40, 25000) == 1.0
    assert st.log_term(1000, 40, 25000) == pytest.approx(0.5) and st.log_term(None, 40, 25000) == 0.0


def test_score_zone_freeride_variant_and_expedition_potential():
    patches = [zone_patch("a", [100, 200], 2000.0, [], classes=["freeride"], slope_share=[0.2, 0.3, 0.5], flat_core_acres=10.0,
                          freeride_face={"qualifies": True, "relief_m": 400.0, "acres": 300.0, "upslope_share": 0.6, "runout_share": 0.0,
                                         "slope_deg": 15.0, "aspect": "W", "north_east_share": 0.1, "lat": 41.5, "lon": -106.0,
                                         "tree_shadow_share": 0.0})]
    (zone,) = st.build_zones(patches, [12, 1, 2, 3])
    score = zone["score"]
    relief = 6 * math.log(400 / 100) / math.log(1000 / 100)
    area = 5 * math.log(300 / (40 / 1.5)) / math.log(2500 / (40 / 1.5))
    assert score["freeride_terrain"] == pytest.approx(relief + area + 5 * 0.6 + 4, abs=0.06)
    assert score["freeride_total"] == pytest.approx(score["total"] - score["terrain"] + score["freeride_terrain"], abs=0.11)
    assert set(zone["lists"]) == {"freeride"} and zone["classes"] == ["freeride"]
    wide = st.score_zone({**zone, "expanse_acres": 2_500_000.0})
    assert wide["expedition_potential"] == pytest.approx(score["expedition_potential"] + 40.0, abs=0.11)
    assert st.zone_record(zone)["freeride_face"]["relief_m"] == 400


def test_convex_hull():
    hull = st.convex_hull([(0, 0), (2, 0), (2, 2), (0, 2), (1, 1), (1, 0), (2, 2)])
    assert sorted(map(tuple, hull)) == [(0.0, 0.0), (0.0, 2.0), (2.0, 0.0), (2.0, 2.0)]
    assert st.convex_hull([(1, 1)]) == [[1.0, 1.0]]


# ------------------------------------------------------------------ grid, land cover reader, joins
def test_cell_boxes_share_edges_and_cover_shares_fill_pixels():
    a = {"lat": 45.0, "lon": -110.0, "step": 0.25}
    b = {"lat": 45.0, "lon": -109.75, "step": 0.25}
    za, ax0, ay0, ax1, ay1 = st.cell_box(a)
    zb, bx0, by0, bx1, by1 = st.cell_box(b)
    assert za == zb == 10 and ax1 == bx0 and (ay0, ay1) == (by0, by1)
    assert st.zoom_for(64.0) == 9
    assert 100 < st.pixel_m(45.0, 10) < 115 and 120 < st.pixel_m(65.0, 9) < 135
    assert st.worldcover_name(39, -108) == "ESA_WorldCover_10m_2021_v200_N39W108_Map.tif"
    assert st.worldcover_tiles(-110.2, 44.9, -109.9, 45.1) == [(42, -111), (45, -111)]

    def loader(lat0, lon0, level):
        img = np.full((4500, 4500), 30, np.uint8)
        img[:, 2250:] = 10                               # trees in the east half of every file
        return img

    shares = st.cover_shares(za, ax0, ay0, ax1, ay1, 3, loader)
    assert shares.shape == (ay1 - ay0, ax1 - ax0, len(st.COVER_NAMES))
    assert np.allclose(shares.sum(axis=2), 1.0)
    split = round(st.px_x(-109.5 - 1e-9, za)) - ax0      # trees start at 109.5 W, east of this cell
    assert split >= ax1 - ax0 and shares[:, :, st.COVER_NAMES.index("grass")].min() == 1.0
    assert st.cover_shares(za, ax0, ay0, ax1, ay1, 3, lambda *_: None)[:, :, 0].min() == 1.0   # no file: nodata


def test_tiff_directory_and_tiles_round_trip():
    tiles = [np.full((16, 16), v, np.uint8) for v in (10, 30, 80, 60)]
    blobs = [zlib.compress(t.tobytes()) for t in tiles]
    n = 8
    data_at = 8 + 2 + 12 * n + 4 + 32
    offsets, pos = [], data_at
    for b in blobs:
        offsets.append(pos)
        pos += len(b)
    arrays_at = 8 + 2 + 12 * n + 4
    entries = [(256, 3, 1, 24), (257, 3, 1, 24), (259, 3, 1, 8), (317, 3, 1, 1), (322, 3, 1, 16), (323, 3, 1, 16),
               (324, 4, 4, arrays_at), (325, 4, 4, arrays_at + 16)]
    head = b"II" + struct.pack("<HI", 42, 8) + struct.pack("<H", n)
    for tag, typ, cnt, val in entries:
        head += struct.pack("<HHI", tag, typ, cnt) + (struct.pack("<HH", val, 0) if typ == 3 else struct.pack("<I", val))
    head += struct.pack("<I", 0) + struct.pack("<4I", *offsets) + struct.pack("<4I", *[len(b) for b in blobs])
    buf = head + b"".join(blobs)
    (ifd,) = st.parse_tiff_ifds(buf)
    assert (ifd["width"], ifd["height"], ifd["tile_w"], ifd["offsets"]) == (24, 24, 16, offsets)
    img = st.assemble_tiles(ifd, buf[data_at:], data_at)
    assert img.shape == (24, 24)
    assert (img[0, 0], img[0, 23], img[23, 0], img[23, 23]) == (10, 30, 80, 60)


def test_union_touching_joins_patches_across_cells():
    patches = [{"_border": ["v10:500:7", "v10:500:8"]}, {"_border": ["v10:500:8", "h10:900:3"]}, {"_border": ["h10:900:3"]},
               {"_border": ["v10:500:9"]}, {}]
    assert st.union_touching(patches) == [0, 0, 0, 3, 4]
    assert st.union_touching(patches, lambda a, b: a is not patches[1] and b is not patches[1]) == [0, 1, 2, 3, 4]


# ------------------------------------------------------------------ zone outlines
def test_trace_component_takes_the_area_at_the_point_or_the_nearest():
    mask = np.zeros((40, 60), bool)
    mask[5:15, 5:25] = True                              # a lake of 200 pixels
    mask[8:11, 10:13] = False                            # with an island
    mask[30:33, 50:53] = True                            # a pond of 9 pixels
    lake = st.trace_component(mask, 6, 6, 5, 60)
    assert lake["pixels"] == 191 and lake["distance_px"] == 0.0
    assert sorted(lake["ring"]) == [(5.0, 5.0), (5.0, 15.0), (25.0, 5.0), (25.0, 15.0)]      # the island leaves no ring
    assert lake["mask"].sum() == 191 and not lake["mask"][31, 51]
    shore = st.trace_component(mask, 20, 10, 10, 60)     # a point on the shore, 6 pixels south of the water
    assert shore["pixels"] == 191 and shore["distance_px"] == pytest.approx(6.0)
    assert st.trace_component(mask, 20, 10, 5, 60) is None                                   # out of reach
    pond = st.trace_component(mask, 29, 49, 10, 60)
    assert pond["pixels"] == 9 and pond["distance_px"] == pytest.approx(math.sqrt(2))
    big_only = st.trace_component(mask, 29, 49, 60, 60, min_pixels=40)                       # the pond is too small
    assert big_only["pixels"] == 191
    assert st.trace_component(mask, 31, 51, 3, 60, min_pixels=40) is None                    # at the pond, lake out of reach
    assert st.trace_component(np.zeros((5, 5), bool), 2, 2, 10, 60) is None


def test_trace_component_keeps_rings_short_and_disc_cuts_a_big_lake():
    rr, cc = np.mgrid[0:200, 0:200]
    wavy = (rr - 100) ** 2 + (cc - 100) ** 2 <= (70 + 8 * np.sin(np.arctan2(rr - 100, cc - 100) * 9)) ** 2
    traced = st.trace_component(wavy, 100, 100, 5, 60)
    assert 20 <= len(traced["ring"]) <= 60 and traced["pixels"] == wavy.sum()
    xs, ys = [p[0] for p in traced["ring"]], [p[1] for p in traced["ring"]]
    assert 20 <= min(xs) < 40 and 160 < max(xs) <= 180 and 20 <= min(ys) < 40 and 160 < max(ys) <= 180
    cut = st.disc(wavy.shape, 100, 40, 30)               # a point near the west shore, reach 30 pixels
    assert cut[100, 40] and cut[100, 70] and not cut[100, 71] and cut.sum() == pytest.approx(math.pi * 900, rel=0.02)
    bay = st.trace_component(wavy & cut, 100, 40, 5, 60)
    assert bay["pixels"] < wavy.sum() / 3 and max(p[0] for p in bay["ring"]) <= 71


def test_opened_cuts_a_narrow_channel():
    mask = np.zeros((30, 60), bool)
    mask[5:25, 5:25] = True                              # a lake
    mask[14:16, 25:35] = True                            # a channel two pixels wide
    mask[2:28, 35:58] = True                             # a much larger lake
    assert st.label_patches(mask)[1] == 1
    wide = st.opened(mask, 2)
    assert st.label_patches(wide)[1] == 2 and wide[10, 10] and wide[10, 45] and not wide[14, 30]
    assert wide[5:25, 5:25].all() and wide.sum() == 400 + 26 * 23


def test_zone_outline_gives_none_without_a_usable_point():
    assert st.zone_outline({"id": "a", "kind": "lake"})["method"] == "none"
    region = st.zone_outline({"id": "b", "kind": "plateau", "location": {"lat": 39.6, "lon": -111.4, "precision": "region"}})
    assert region == {"method": "none", "rings": [], "acres": None,
                      "note": "The map point stands for a broad region (a town or a range), so no outline is traced."}


def test_zone_outline_traces_a_lake_from_the_land_cover(monkeypatch):
    def cover(z, x0, y0, x1, y1, level):
        shares = np.zeros((y1 - y0, x1 - x0, len(st.COVER_NAMES)), np.float32)
        shares[:, :, st.COVER_NAMES.index("grass")] = 1.0
        h, w = shares.shape[:2]
        shares[h // 2 - 20:h // 2 + 20, w // 2 + 10:w // 2 + 70] = 0     # a lake 10 pixels east of the point
        shares[h // 2 - 20:h // 2 + 20, w // 2 + 10:w // 2 + 70, st.WATER] = 1.0
        return shares

    monkeypatch.setattr(st, "cover_shares", cover)
    rec = st.zone_outline({"id": "x", "kind": "other", "surface": ["frozen_lake"],
                           "location": {"lat": 45.0, "lon": -100.0, "precision": "area"}})
    px = st.pixel_m(45.0, 11)
    assert rec["method"] == "lake" and len(rec["rings"]) == 1 and len(rec["rings"][0]) == 4
    assert rec["acres"] == round(40 * 60 * px * px / st.ACRE_M2)
    assert rec["note"].startswith("Nearest water body, 0.5 km from the map point") and "islands" in rec["note"]
    lons = [p[0] for p in rec["rings"][0]]
    assert min(lons) > -100.0 and max(lons) - min(lons) == pytest.approx(60 * 360 / (256 << 11), abs=1e-4)


# ------------------------------------------------------------------ config
def test_config_holds_the_model_and_matches_the_files_on_disk():
    import json

    from pipeline.config import load_config

    terrain, expeditions = st.load_config()
    assert terrain is not None and st.SNOWKITE_TERRAIN == terrain and st.SNOWKITE_EXPEDITIONS == expeditions
    assert load_config(st.ROOT / "config").definitions.snowkite.terrain == terrain        # the build's loader reads the same block
    assert terrain["usable_wind_ms"] == [3.0, 11.0] and terrain["size_acres"]["expedition"] == 25000
    assert terrain["kite"]["calibration_wind_ms"] == pytest.approx(13.5 * st.MPH)
    source = st.OUT_DIR / "source.json"
    if source.is_file():      # the committed zones were computed with exactly these numbers
        assert json.loads(source.read_text(encoding="utf-8"))["model"] == json.loads(json.dumps(terrain))


# ------------------------------------------------------------------ expeditions
def square(lon, lat, size=0.1):
    return [[lon, lat], [lon + size, lat], [lon + size, lat + size], [lon, lat + size]]


def piece(pid, cell, lon, lat, size=0.1, **over):
    p = {"id": pid, "cell": cell, "lat": lat + size / 2, "lon": lon + size / 2, "outline": square(lon, lat, size),
         "acres": 30000.0, "group": "z-" + pid, "expanse": pid, "state": "WY", "elev_m": 2000.0, "elev_min_m": 1950.0,
         "elev_max_m": 2100.0, "road_km": 1.0, "surface": "land", "band": "basin"}
    p.update(over)
    return p


def test_chain_edges_link_touching_ground_and_short_gaps_only():
    nodes = [piece("a", [10, 10], -107.0, 42.0), piece("b", [10, 11], -106.9, 42.0),          # share an edge
             piece("c", [10, 12], -106.79, 42.0),                                             # 0.01 degrees east of b: about 0.8 km
             piece("d", [10, 13], -106.60, 42.0),                                             # 0.09 degrees on: about 7 km
             piece("e", [20, 30], -100.0, 45.0)]
    edges = {(i, j): (km, gap) for i, j, km, gap in st.chain_edges(nodes)}
    assert set(edges) == {(0, 1), (1, 2)}
    assert edges[(0, 1)][1] == 0.0 and edges[(0, 1)][0] == pytest.approx(8.26, abs=0.05)
    assert edges[(1, 2)][1] == pytest.approx(0.83, abs=0.05)
    assert st.components(5, st.chain_edges(nodes)) == [[0, 1, 2], [3], [4]]
    assert st.ring_gap_km(st.dense_ring(square(0, 0)), st.dense_ring(square(0.2, 0))) == pytest.approx(11.12, abs=0.05)


def test_longest_line_runs_end_to_end():
    edges = [(0, 1, 10.0, 0.0), (1, 2, 10.0, 0.0), (2, 3, 10.0, 0.5), (1, 4, 3.0, 0.0), (5, 6, 99.0, 0.0)]
    path = st.longest_line([0, 1, 2, 3, 4], edges)
    assert path in ([0, 1, 2, 3], [3, 2, 1, 0])
    assert st.longest_line([4, 1, 0], edges) in ([4, 1, 0], [0, 1, 4])


def test_stage_rule_and_classes():
    # 8 hours x 0.7 usable x half of 5.5 m/s (9.9 km/h) = 55 km
    assert st.stage_km(0.7, 5.5) == pytest.approx(8 * 0.7 * 0.5 * 5.5 * 3.6)
    assert st.stage_km(1.0, 11.0) == 80.0 and st.stage_km(0.0, 5.0) == 0.0 and st.stage_km(None, 5.0) == 0.0
    assert st.stage_km(0.6, 4.0) < st.stage_km(0.6, 6.0) < st.stage_km(0.8, 6.0)
    assert [st.expedition_class(d) for d in (1.4, 2.0, 3.9, 4.0, 8.9, 9.0, 40.0)] == [None, "weekend", "weekend", "week", "week", "long", "long"]


def test_travel_shares_read_the_line_the_easier_way():
    east = [[-107.0, 42.0], [-106.0, 42.0], [-105.0, 42.0]]                  # heading east
    west_wind = st.travel_shares(east, [270.0, 270.0, 270.0])
    assert west_wind["downwind"] == pytest.approx(1.0) and not west_wind["reversed"] and west_wind["legs"] == ["downwind"] * 2
    east_wind = st.travel_shares(east, [90.0, 90.0, 90.0])                   # into the wind: the line is turned round
    assert east_wind["reversed"] and east_wind["downwind"] == pytest.approx(1.0) and east_wind["upwind"] == 0.0
    north_wind = st.travel_shares(east, [0.0, 0.0, None])
    assert north_wind["crosswind"] == pytest.approx(1.0)
    bent = [[-107.0, 42.0], [-106.0, 42.0], [-106.0, 43.0]]                  # east, then north, wind from the north
    mixed = st.travel_shares(bent, [0.0, 0.0, 0.0])
    assert mixed["reversed"] and mixed["downwind"] == pytest.approx(111.2 / (111.2 + 82.6), abs=0.01) and mixed["upwind"] == 0.0
    assert st.bearing_deg(42.0, -107.0, 42.0, -106.0) == pytest.approx(90.0) and st.bearing_deg(42.0, -107.0, 41.0, -107.0) == pytest.approx(180.0)


def test_build_expeditions_draws_one_line_per_chain():
    months = [12, 1, 2]
    zone = lambda zid, season=(0, 1, 2), usable=0.7: {"id": zid, "season": list(season), "usable": [usable] * 3, "median_ms": [5.5] * 3,  # noqa: E731
                                                     "from": ["W"] * 3, "surface_share": [0.9] * 3}
    patches = [piece(f"p{k}", [10, 10 + k], -107.0 + 0.3 * k, 42.0, size=0.3) for k in range(8)]      # 8 pieces in a row, 25 km each
    patches[3]["outline"] = square(-107.0 + 0.9 + 0.012, 42.0, 0.276)                                 # a gap of about 1 km on both sides
    patches.append(piece("lone", [40, 40], -100.0, 47.0))                                             # too short a line
    patches.append(piece("small", [10, 30], -101.0, 42.0, acres=100.0))                               # too small to be a link
    patches.append(piece("calm", [10, 40], -99.0, 42.0, group="z-calm"))
    zones = [zone("z-" + p["id"]) for p in patches if p["id"] not in ("calm",)] + [zone("z-calm", season=(1,))]
    routes = st.build_expeditions({"months": months, "patches": patches, "zones": zones}, log=lambda *_: None)
    multiday = [r for r in routes if r["class"] != "day"]
    assert len(multiday) == 1 and {r["class"] for r in routes} == {"weekend", "day"}      # the solid stretches alone are one day lines
    r = multiday[0]
    assert r["pieces"] == 8 and r["length_km"] == pytest.approx(7 * 24.8, abs=2) and r["type"] == "traverse" and r["months"] == [12, 1, 2]
    assert r["wind"]["downwind"] == 1.0 and r["line"][0][0] < r["line"][-1][0]                        # west to east with a west wind
    assert r["days_median"] == pytest.approx(r["length_km"] / st.stage_km(0.7, 5.5), abs=0.1) and r["class"] == "weekend"
    assert r["days_poor_week"] == pytest.approx(2 * r["days_median"], abs=0.1)
    assert len(r["gaps"]) == 2 and r["gap_km_total"] == pytest.approx(2.0, abs=0.3) and "gap of" in r["weakest_link"]
    assert r["access"]["start_road_km"] == 1.0 and len(r["access"]["bail_outs"]) <= 6 and r["elev_m"] == [1950, 2100]
    assert r["score"]["total"] == pytest.approx(sum(v for k, v in r["score"].items() if k != "total"), abs=0.3)
    assert r["score"]["travel"] == 15.0 and r["score"]["surface"] == 18.0
