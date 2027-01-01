"""cd vessel && python3 -m unittest"""
import math
import tempfile
import unittest
from datetime import date, datetime, timezone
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
    return {"seen": [], "runs": [], "days": {}, "sides": {}, "meas": {}}


def run(state, ships, now, crossing_at=None):
    def fake(url, params=None, ais=False):
        if "track" not in url:
            return {"features": ships}
        if crossing_at is None:
            raise OSError("weg")
        return track(crossing_at - 900, -3, 3)
    with mock.patch.object(u, "fetch", fake), mock.patch.object(u.time, "sleep"):
        return u.measure(S, state, now, float("inf"), [])


BACKGROUND = [ship(i, 20, 308) for i in range(10, 20)] + [ship(20, -20, 128)]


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


def d(own=0, pw=None, cover=1):
    return {"E": own, "W": 0, "pw": pw, "cover": cover}


class Compare(unittest.TestCase):
    def test_page_and_data_have_same_format(self):
        self.assertIn(f"const V={u.FORMAT};", (u.HERE / "index.html").read_text())

    def test_deviation_uses_only_full_published_days(self):
        x = u.deviation([d(110, 100), d(90, 100), d(5, 100, 0.1), d(100)])
        self.assertEqual((x["n"], x["own"], x["pw"]), (2, 200, 200))
        self.assertEqual(u.deviation([d(5)]), {"n": 0})

    def test_range_and_side(self):
        good = {"n": 7, "low": 0.9, "high": 1.1}
        rng = lambda days, dev=good: u.week_range(days, dev)
        final = rng([d(0, 100)] * 7)
        self.assertEqual(final, {"min": 700, "max": 700, "settled": True})
        self.assertEqual([u.side(k, final) for k in (699, 700)], ["yes", "no"])
        full = rng([d(100)] * 7)
        self.assertEqual((full["min"], full["max"]), (630, 771))  # 770,0000001 naar boven
        self.assertEqual([u.side(k, full) for k in (629, 630, 770, 771)],
                         ["yes", None, None, "no"])
        busy = rng([d(100)] * 3 + [d(0, cover=0)] * 4)
        self.assertEqual((busy["min"], busy["max"], u.side(5000, busy)), (270, None, None))
        # Niet geijkt: eigen telling geeft geen range, officiële dagen wel een minimum.
        self.assertIsNone(rng([d(100)] * 7, {"n": 0}))
        self.assertIsNone(u.side(1, None))
        self.assertEqual(rng([d(0, 100)] * 2 + [d(50)] * 5, {"n": 0})["min"], 200)

    def test_measurements_add_up_to_day_total(self):
        s = fresh()
        day = u.day_start(date(2026, 12, 28))
        s["seen"] = [[str(i), round(day + i * 1000), "EW"[i % 2], "C"] for i in range(170)]
        s["runs"] = [[round(day + h * 3600 + 1380), 50, 2] for h in range(48)]
        u.roll_up(s, day + 47.5 * 3600)
        for k in ("2026-12-28", "2026-12-29"):
            self.assertEqual(sum(r[1] for r in s["meas"][k]), s["days"][k]["E"])
            self.assertEqual(sum(r[2] for r in s["meas"][k]), s["days"][k]["W"])
        self.assertEqual(s["days"]["2026-12-28"]["E"] + s["days"]["2026-12-28"]["W"], 87)

    def test_summary(self):
        s = fresh()
        s["days"]["2026-12-28"] = {"E": 5, "W": 4, "cargo": 9, "tanker": 0, "cover": 0.04}
        ms = [{"from": "2026-12-28", "to": "2027-01-03", "close": "x", "strike": 8,
               "yes": 0.9, "no": None}]
        x = u.summarize(S, s, {date(2026, 12, 29): 200}, {S["series"]: ms}, NOW)
        w = x["weeks"][0]
        self.assertEqual((len(x["weeks"]), len(w["days"]), w["days"][0]["E"]), (1, 7, 5))
        self.assertEqual((w["days"][1]["pw"], w["range"]["min"], w["markets"][0]["side"]),
                         (200, 200, "yes"))

    def test_weak_strait_never_gets_a_range_from_own_count(self):
        h = next(s for s in STRAITS if s["id"] == "hormuz")
        s = fresh()
        for i in range(14, 28):
            s["days"][f"2026-12-{i}"] = {"E": 5, "W": 5, "cargo": 10, "tanker": 0, "cover": 1}
        pw = {date(2026, 12, i): 5 for i in range(14, 21)}
        x = u.summarize(h, s, pw, {}, NOW)
        self.assertEqual(x["dev"]["n"], 7)
        self.assertEqual([w["range"] and w["range"]["min"] for w in x["weeks"]], [35, None, None])

    def test_peak_side(self):
        ds = [{"date": f"2026-12-{21 + i}", "pw": v} for i, v in enumerate([3, 7, 1])]
        self.assertEqual([u.peak_side(k, ds) for k in (6, 7, "2026-12-22", "2026-12-21")],
                         ["yes", "no", "yes", "no"])
        ds.append({"date": "2026-12-24", "pw": None})
        self.assertEqual([u.peak_side(k, ds) for k in (6, 7, "2026-12-22", "2026-12-21")],
                         ["yes", None, None, "no"])

    def test_one_sided_reception_is_no_coverage(self):
        s = fresh()
        one_side = [x for x in BACKGROUND if x["id"] != 20]
        self.assertEqual(run(s, one_side, NOW)["err"], u.NO_RECEPTION)
        self.assertEqual(s["runs"], [])
        u.roll_up(s, NOW)
        self.assertEqual(s["days"], {})

    def test_hormuz_before_and_after(self):
        h = next(s for s in STRAITS if s["id"] == "hormuz")
        dubai, fujairah = (25.4, 55.3), (25.2, 56.45)
        p, q = (0, *dubai), (20 * 3600, *fujairah)
        self.assertEqual(model.find_crossing(p, q, h["gate"], h["gap"] * 3600)[1], "E")
        self.assertIsNone(model.find_crossing(p, q, h["gate"]))
        f = lambda la, lo: {"geometry": {"coordinates": [lo, la]},
                            "properties": {"seen": iso(NOW - 60)}}
        self.assertTrue(u.heard_both_sides([f(*dubai), f(*fujairah)], h["gate"], NOW))
        self.assertFalse(u.heard_both_sides([f(*dubai)], h["gate"], NOW))

    def test_portwatch_busy(self):
        full = lambda n: {s["id"]: {str(date(2026, 12, 20) - u.timedelta(days=i)): [n] * 6
                                    for i in range(40)} for s in u.LIVE}
        busy = mock.Mock(side_effect=RuntimeError("vol"))
        st = {"pw_first": {}}
        with mock.patch.object(u.time, "sleep"), mock.patch.object(u, "pw_from_api", busy), \
                mock.patch.object(u, "pw_from_csv", lambda s: full(5)):
            self.assertEqual(u.get_portwatch(st, NOW)[1], "download")
            self.assertEqual(busy.call_count, 4)
            # maandag: niets nieuws te verwachten, dus één poging en dan de bewaarde cijfers
            pw, via, _ = u.get_portwatch(st, NOW)
            self.assertEqual((via, busy.call_count, pw["suez"][date(2026, 12, 20)]),
                             ("bewaard", 5, 5))

    def test_first_publication_is_kept(self):
        rows = lambda n: {s["id"]: {str(date(2026, 12, 27) - u.timedelta(days=i)): [n] * 6
                                    for i in range(40)} for s in u.LIVE}
        st, tue = {"pw_first": {}}, NOW + 86400
        for n in (5, 9):
            with mock.patch.object(u, "pw_from_api", lambda s: rows(n)):
                pw, *_ = u.get_portwatch(st, tue)
        self.assertEqual((pw["cape"][date(2026, 12, 21)], pw["cape"][date(2026, 12, 20)]), (5, 9))

    def test_history(self):
        doc = {"properties": {"times": [iso(NOW - 600), iso(NOW)], "sog": [11.6, 3]}}
        p = {"type": 70, "length": 150, "draught": 0, "name": "GEHEIM", "mmsi": 123456789}
        row = u.passage("cape", NOW - 500, "E", p, doc)
        self.assertEqual(row[3:], ["E", 70, "150-200", "", 12, 0])
        self.assertEqual((u.bucket(340, (50, 300)), u.bucket(20, (50, 300))), ("300+", "0-50"))
        self.assertNotIn("GEHEIM", str(row))
        self.assertNotIn("123456789", str(row))
        with tempfile.TemporaryDirectory() as d, mock.patch.object(u, "HISTORY", u.Path(d)):
            for n in (5, 5, 6):  # tweede keer ongewijzigd, derde keer een revisie
                u.save_published({"cape": {"2026-12-28": [n] * 6, "2026-12-01": [n] * 6}}, NOW)
            lines = (u.Path(d) / "portwatch.csv").read_text().splitlines()
        self.assertEqual([x.split(",")[3] for x in lines], ["n_total", "5", "6"])

    def test_market_prices(self):
        m = {"rules_primary": "is above 16 from Dec 21, 2026 to Dec 27, 2026, then",
             "strike_type": "greater", "floor_strike": 16, "close_time": "x",
             "yes_ask_dollars": "0.5100", "no_ask_dollars": "1.0000"}
        with mock.patch.object(u, "fetch", lambda *a: {"markets": [m]}), \
                mock.patch.object(u.time, "sleep"):
            x = u.get_series("X")[0]
        self.assertEqual((x["yes"], x["no"], x["from"]), (0.51, None, "2026-12-21"))

    def test_map_has_counts_only(self):
        f = u.map_frame(S, [ship(1, 20, 128), ship(2, 20, 128), ship(3, 20, 308),
                            ship(4, 20, 128, sog=0), ship(5, 20, 128, typ=30)], NOW)
        self.assertEqual([c[2:] for c in f], [[2, 1]])
        for s in u.LIVE:
            p, q = model.gate_ends(s["gate"])
            for e in (p, q):
                along, off = model.project(*e, s["gate"])
                self.assertAlmostEqual(along, 0, delta=0.2)
                self.assertAlmostEqual(abs(off), s["gate"][3], delta=0.2)


if __name__ == "__main__":
    unittest.main()
