"""ISD station wind fetcher (pipeline/climate/isd_wind.py): the pure parts, no network."""

from __future__ import annotations

from pipeline.climate import isd_wind as w


def test_select_stations_keeps_us_stations_that_cover_the_seasons():
    rows = [
        {"USAF": "726810", "WBAN": "24131", "STATION NAME": "BOISE AIR TERMINAL ", "CTRY": "US", "STATE": "ID", "ICAO": "KBOI",
         "LAT": "+43.567", "LON": "-116.241", "ELEV(M)": "+0858.0", "BEGIN": "19310101", "END": "20250825"},
        {"USAF": "1", "WBAN": "2", "STATION NAME": "ENDED", "CTRY": "US", "STATE": "ID", "ICAO": "", "LAT": "+43.0", "LON": "-116.0",
         "ELEV(M)": "+0900.0", "BEGIN": "19500101", "END": "20200101"},
        {"USAF": "3", "WBAN": "4", "STATION NAME": "NEW", "CTRY": "US", "STATE": "ID", "ICAO": "", "LAT": "+43.0", "LON": "-116.0",
         "ELEV(M)": "+0900.0", "BEGIN": "20190101", "END": "20250825"},
        {"USAF": "5", "WBAN": "6", "STATION NAME": "TEXAS", "CTRY": "US", "STATE": "TX", "ICAO": "", "LAT": "+31.0", "LON": "-100.0",
         "ELEV(M)": "+0300.0", "BEGIN": "19500101", "END": "20250825"},
        {"USAF": "7", "WBAN": "8", "STATION NAME": "NO PLACE", "CTRY": "US", "STATE": "ID", "ICAO": "", "LAT": "", "LON": "",
         "ELEV(M)": "", "BEGIN": "19500101", "END": "20250825"},
        {"USAF": "9", "WBAN": "0", "STATION NAME": "NO HEIGHT", "CTRY": "US", "STATE": "MT", "ICAO": "", "LAT": "+46.0", "LON": "-112.0",
         "ELEV(M)": "-0999.0", "BEGIN": "19500101", "END": "20250825"},
    ]
    kept = w.select_stations(rows)
    assert [s["id"] for s in kept] == ["726810-24131", "9-0"]
    assert kept[0] == {"id": "726810-24131", "name": "BOISE AIR TERMINAL", "state": "ID", "icao": "KBOI", "lat": 43.567,
                       "lon": -116.241, "elev_m": 858.0}
    assert kept[1]["elev_m"] is None and kept[1]["icao"] is None


def test_seasons_and_expected_observations():
    assert not w.in_season(2015, 5) and w.in_season(2015, 11) and w.in_season(2020, 2)
    assert w.in_season(2025, 5) and not w.in_season(2025, 11) and not w.in_season(2020, 7)
    assert w.expected_observations() == (10 * 212 + 3) * 3          # ten seasons, three leap years, three hours a day


def test_add_lines_tallies_speed_direction_and_calms():
    lines = [
        "2020 01 01 17    33   -11 10218   270    57     8 -9999 -9999",      # 5.7 m/s from the west
        "2020 01 01 18    33   -11 10218   270    57     8 -9999 -9999",      # not a sampled hour
        "2020 01 01 20    33   -11 10218     0     0     8 -9999 -9999",      # calm
        "2020 01 01 23    33   -11 10218   350    21     8 -9999 -9999",      # 2.1 m/s: under the direction floor
        "2020 01 02 17    33   -11 10218 -9999 -9999     8 -9999 -9999",      # missing
        "2020 01 02 20    33   -11 10218    10   150     8 -9999 -9999",      # 15 m/s from the north: the open bin
        "2020 07 01 17    33   -11 10218   270    57     8 -9999 -9999",      # July
        "2015 03 01 17    33   -11 10218   270    57     8 -9999 -9999",      # before the first season
        "2019 12 31 23    33   -11 10218   135    30     8 -9999 -9999",      # December, 3.0 m/s from the south east
    ]
    counts = w.empty_counts()
    w.add_lines(counts, lines)
    jan, dec = w.MONTHS.index(1), w.MONTHS.index(12)
    assert counts["n"][jan] == 4 and counts["calm"][jan] == 1 and sum(counts["n"]) == 5
    assert counts["speed"][jan][0] == 1 and counts["speed"][jan][2] == 1 and counts["speed"][jan][5] == 1 and counts["speed"][jan][12] == 1
    assert counts["dir"][jan] == [1, 0, 0, 0, 0, 0, 1, 0]
    assert counts["n"][dec] == 1 and counts["speed"][dec][3] == 1 and counts["dir"][dec][3] == 1
