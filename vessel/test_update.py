"""cd vessel && python3 -m unittest"""
import math
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

import model
import update as u

NOW = u.day_start(date(2026, 12, 28)) + 12 * 3600


def at(nm):
    a = math.radians(model.AXIS_DEG)
    return [model.GATE_LON + nm * math.sin(a) / 60 / math.cos(math.radians(model.GATE_LAT)),
            model.GATE_LAT + nm * math.cos(a) / 60]


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def ship(mmsi, nm, cog, typ=70, age=60, sog=12):
    return {"id": mmsi, "geometry": {"coordinates": at(nm)}, "properties": {
        "type": typ, "sog": sog, "cog": cog, "seen": iso(NOW - age)}}


def track(t0, a, b):
    return {"geometry": {"type": "LineString", "coordinates": [at(a), at(b)]},
            "properties": {"times": [iso(t0), iso(t0 + 1800)]}}


def fresh_state():
    return {"start": "2026-12-28", "seen": [], "runs": [], "days": {}, "pw_first": {}}


class Update(unittest.TestCase):
    def test_candidates(self):
        fs = [ship(1, 20, 128), ship(2, -20, 308), ship(3, 20, 308), ship(4, 20, 128, typ=30),
              ship(5, 20, 128, age=8 * 3600), ship(6, 20, 128, sog=0)]
        self.assertEqual(set(u.candidates(fs, NOW)), {1, 2})

    def run_measure(self, state, now, crossing_at):
        fs = [ship(1, 20, 128, typ=80)] + [ship(i, 20, 308) for i in range(10, 20)]

        def fake(url, params=None, ais=False):
            return track(crossing_at - 900, -3, 3) if "track" in url else {"features": fs}
        with mock.patch.object(u, "fetch", fake), mock.patch.object(u.time, "sleep"):
            return u.measure(state, now)

    def test_counts_once_across_runs(self):
        s = fresh_state()
        self.assertIsNone(self.run_measure(s, NOW, NOW - 3600))
        self.run_measure(s, NOW + 3600, NOW - 3600)
        u.roll_up(s, NOW + 3600)
        self.assertEqual(len(s["seen"]), 1)
        self.assertEqual((s["days"]["2026-12-28"]["E"], s["days"]["2026-12-28"]["tanker"]), (1, 1))

    def test_failed_track_gives_no_coverage(self):
        s = fresh_state()
        fs = [ship(1, 20, 128)] + [ship(i, 20, 308) for i in range(10, 20)]

        def fake(url, params=None, ais=False):
            if "track" in url:
                raise OSError("weg")
            return {"features": fs}
        with mock.patch.object(u, "fetch", fake), mock.patch.object(u.time, "sleep"):
            self.assertIn("niet opgehaald", u.measure(s, NOW))
        self.assertEqual(s["runs"], [])

    def test_crossings_outside_coverage_do_not_count(self):
        s = fresh_state()
        s["runs"] = [[round(NOW), 50]]
        s["seen"] = [["a", round(NOW - 5 * 3600), "E", "C"], ["b", round(NOW - 3600), "W", "C"]]
        u.roll_up(s, NOW)
        d = s["days"]["2026-12-28"]
        self.assertEqual((d["E"], d["W"], d["cover"]), (0, 1, 0.125))

    def test_hourly_runs_cover_whole_day_and_total_stays_fixed(self):
        s = fresh_state()
        day = u.day_start(date(2026, 12, 28))
        s["seen"] = [[str(i), round(day + i * 400), "E", "C"] for i in range(216)]
        for h in range(1, 24 * 9):
            s["runs"].append([round(day + h * 3600), 50])
            u.roll_up(s, day + h * 3600)
        self.assertEqual((s["days"]["2026-12-28"]["cover"], s["days"]["2026-12-28"]["E"]), (1, 216))

    def test_forecast_uses_only_covered_part(self):
        s = fresh_state()
        s["days"]["2026-12-28"] = {"E": 5, "W": 4, "cargo": 9, "tanker": 0, "cover": 0.04}
        pw = {date(2026, 12, 20) - timedelta(days=i): 210 + i % 21 for i in range(600)}
        w = u.summarize(s, pw, [], NOW)["weeks"][0]
        self.assertAlmostEqual(w["mean"], 7 * 220, delta=25)

    def test_first_published_value_is_kept(self):
        s = fresh_state()
        rows = lambda v: {"features": [{"attributes": {"date": str(date(2025, 6, 1) +
                          timedelta(days=i)), "n_total": v}} for i in range(600)]}
        for v in (200, 250):
            with mock.patch.object(u, "fetch", lambda *a, **k: rows(v)):
                pw = u.get_portwatch(s)
        self.assertEqual(pw[date(2026, 12, 28)], 200)
        self.assertEqual(pw[date(2026, 12, 27)], 250)


if __name__ == "__main__":
    unittest.main()
