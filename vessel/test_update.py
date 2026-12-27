"""cd vessel && python3 -m unittest"""
import math
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

import model
import update as u
from straits import STRAITS

NOW = u.day_start(date(2026, 12, 28)) + 12 * 3600
S = STRAITS[0]
GATE = S["gate"]


def at(nm, gate=GATE):
    a = math.radians(gate[2])
    return [gate[1] + nm * math.sin(a) / 60 / math.cos(math.radians(gate[0])),
            gate[0] + nm * math.cos(a) / 60]


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def ship(mmsi, nm, cog, typ=70, age=60, sog=12, now=NOW):
    return {"id": mmsi, "geometry": {"coordinates": at(nm)}, "properties": {
        "type": typ, "sog": sog, "cog": cog, "seen": iso(now - age)}}


def track(t0, a, b):
    return {"geometry": {"type": "LineString", "coordinates": [at(a), at(b)]},
            "properties": {"times": [iso(t0), iso(t0 + 1800)]}}


def fresh():
    return {"seen": [], "runs": [], "days": {}, "sides": {}}


def run(state, ships, now, crossing_at=None):
    def fake(url, params=None, ais=False):
        if "track" not in url:
            return {"features": ships}
        if crossing_at is None:
            raise OSError("weg")
        return track(crossing_at - 900, -3, 3)
    with mock.patch.object(u, "fetch", fake), mock.patch.object(u.time, "sleep"):
        return u.measure(S, state, now, float("inf"))


BACKGROUND = [ship(i, 20, 308) for i in range(10, 20)]


class Geometry(unittest.TestCase):
    def test_every_gate_both_ways(self):
        for s in STRAITS:
            if not s.get("gate"):
                continue
            g = s["gate"]
            a, b = at(-2, g), at(2, g)
            self.assertEqual(model.find_crossing((0, a[1], a[0]), (1800, b[1], b[0]), g)[1], "E")
            self.assertEqual(model.find_crossing((0, b[1], b[0]), (1800, a[1], a[0]), g)[1], "W")
            self.assertIsNone(model.find_crossing((0, a[1], a[0]), (60, b[1], b[0]), g))
            la, lo, c, d = s["box"]
            self.assertTrue(la < g[0] < c and lo < g[1] < d)


class Counting(unittest.TestCase):
    def test_to_check(self):
        fs = [ship(1, 20, 128), ship(2, -20, 308), ship(3, 20, 308), ship(4, 20, 128, typ=30),
              ship(5, 20, 128, age=8 * 3600), ship(6, 20, 128, sog=0), ship(7, 100, 128)]
        self.assertEqual({x[0] for x in u.to_check({}, fs, GATE, NOW)}, {1, 2})

    def test_anchored_ship_that_changed_side_is_checked(self):
        sides = {}
        u.to_check(sides, [ship(1, -5, 128)], GATE, NOW)
        self.assertEqual(u.to_check(sides, [ship(1, -4, 128)], GATE, NOW), [])
        self.assertEqual(len(u.to_check(sides, [ship(1, 5, 0, sog=0)], GATE, NOW)), 1)

    def test_counts_once_across_runs(self):
        s = fresh()
        log = run(s, [ship(1, 20, 128, typ=80)] + BACKGROUND, NOW, NOW - 3600)
        self.assertEqual((log["new"], log["tracks"], "err" in log), (1, 1, False))
        log = run(s, [ship(1, 30, 128, typ=80)] + BACKGROUND, NOW + 3600, NOW - 3600)
        self.assertEqual((log["new"], log["tracks"]), (0, 0))
        u.roll_up(s, NOW)
        d = s["days"]["2026-12-28"]
        self.assertEqual((d["E"], d["tanker"]), (1, 1))

    def test_failed_track_is_retried_and_gives_no_coverage(self):
        s = fresh()
        self.assertIn("err", run(s, [ship(1, 20, 128)] + BACKGROUND, NOW))
        self.assertEqual(s["runs"], [])
        self.assertEqual(run(s, [ship(1, 20, 128)] + BACKGROUND, NOW, NOW - 3600)["new"], 1)

    def test_truncated_area_is_split(self):
        calls = []

        def fake(url, params=None, ais=False):
            calls.append(params["bbox"])
            return {"truncated": len(calls) == 1, "features": [{"id": len(calls)}]}
        with mock.patch.object(u, "fetch", fake), mock.patch.object(u.time, "sleep"):
            self.assertEqual(set(u.area((0, 0, 2, 4))), {2, 3})
        self.assertEqual(calls[1:], ["0,0,2,2.0", "0,2.0,2,4"])

    def test_crossings_outside_coverage_do_not_count(self):
        s = fresh()
        s["runs"] = [[round(NOW), 50, 2]]
        s["seen"] = [["a", round(NOW - 5 * 3600), "E", "C"], ["b", round(NOW - 3600), "W", "C"]]
        u.roll_up(s, NOW)
        d = s["days"]["2026-12-28"]
        self.assertEqual((d["E"], d["W"], d["cover"]), (0, 1, 0.125))

    def test_hourly_runs_cover_whole_day_and_total_stays_fixed(self):
        s = fresh()
        day = u.day_start(date(2026, 12, 28))
        s["seen"] = [[str(i), round(day + i * 400), "E", "C"] for i in range(216)]
        for h in range(1, 24 * 9):
            s["runs"].append([round(day + h * 3600), 50, 2])
            u.roll_up(s, day + h * 3600)
        self.assertEqual((s["days"]["2026-12-28"]["cover"], s["days"]["2026-12-28"]["E"]), (1, 216))

    def test_old_state_is_kept(self):
        old = {"start": "2026-12-27", "seen": [["a", 1, "E", "C"]], "runs": [[1, 5]],
               "days": {"2026-12-27": 1}, "pw_first": {"2026-12-27": 5}}
        new = u.migrate(old, NOW)
        self.assertEqual(new["straits"]["malacca"]["seen"], old["seen"])
        self.assertEqual(new["pw_first"]["malacca"], {"2026-12-27": 5})
        self.assertEqual(u.migrate(new, NOW), new)


def history(level, spread):
    return {date(2026, 12, 20) - timedelta(days=i): level + (i * 7) % (2 * spread + 1) - spread
            for i in range(200)}


class Forecast(unittest.TestCase):
    def test_uses_only_covered_part(self):
        s = fresh()
        s["days"]["2026-12-28"] = {"E": 5, "W": 4, "cargo": 9, "tanker": 0, "cover": 0.04}
        w = u.summarize(S, s, history(220, 10), {}, NOW)["weeks"][0]
        self.assertAlmostEqual(w["mean"], 7 * 220, delta=25)

    def test_calibration_corrects_a_biased_counter(self):
        h = model.history_params(history(220, 10))
        cal = model.calibrate([(400, 220)] * 14, h["sd_day"])
        self.assertAlmostEqual(cal["ratio"], 0.55, delta=0.02)
        f = model.forecast([{"pw": None, "ais": 380, "cover": 1}] * 7, h, cal)
        self.assertAlmostEqual(f["mean"], 7 * 209, delta=35)

    def test_published_week_is_final(self):
        h = model.history_params(history(220, 10))
        f = model.forecast([{"pw": 200, "ais": 0, "cover": 0}] * 7, h, model.calibrate([]),
                           [1399, 1400])
        self.assertEqual(f["probs"], {1399: 1.0, 1400: 0.0})

    def test_peak(self):
        h = model.history_params(history(3, 2))
        peaks, share = model.simulate_peak([None] * 7, h, 4000)
        self.assertAlmostEqual(sum(share), 1, places=6)
        self.assertTrue(all(abs(x - 1 / 7) < 0.03 for x in share))
        peaks, share = model.simulate_peak([5, 5, 1, 1, 1, 1, 1], h, 50)
        self.assertEqual((set(peaks), share[:2]), ({5}, [0.5, 0.5]))

    def test_market_parsing(self):
        ms = {"markets": [
            {"rules_primary": "If ... is above 16 from Dec 21, 2026 to Dec 27, 2026, then",
             "strike_type": "greater", "floor_strike": 16, "close_time": "x"},
            {"rules_primary": "If Dec 25, 2026 is the date with the highest", "strike_type":
             "custom", "rules_secondary": "from Dec 21, 2026 to Dec 27, 2026.", "close_time": "x"}]}
        for i, want in enumerate((16, "2026-12-25")):
            with mock.patch.object(u, "fetch", lambda *a: {"markets": [ms["markets"][i]]}), \
                    mock.patch.object(u.time, "sleep"):
                m = u.get_series("X")[0]
            self.assertEqual((m["strike"], m["from"], m["to"]), (want, "2026-12-21", "2026-12-27"))


if __name__ == "__main__":
    unittest.main()
