#!/usr/bin/env python3
"""Eén meting van alle zeestraten, bedoeld om elk uur via een workflow te draaien.

Staat volledig los van de YouTube-teller: leest en schrijft alleen in de map vessel/.
Alleen de standaardbibliotheek. Zie vessel/README.md.
"""
import hashlib
import json
import os
import re
import statistics as st
import time
import urllib.error
import urllib.parse
import urllib.request
from bisect import bisect_left
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import model
from straits import STRAITS

HERE = Path(__file__).resolve().parent
STATE, DATA = HERE / "state.json", HERE / "data.json"
TOKEN = os.environ.get("OPENWATERS_TOKEN", "")
AGENT = os.environ.get("VESSEL_USER_AGENT") or "strait-transit-counter/2.0"

AIS = "https://ais.openwaters.io/v1/vessels"
PW = ("https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/"
      "Daily_Chokepoints_Data/FeatureServer/0/query")
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/markets"

H = 3600
# Zo lang na de tellijn is een schip nog in het zoekgebied te vinden, ook als de ontvangst
# ophoudt: dan staat zijn laatste positie er nog.
REACH = 3 * H
LOOKBACK = 6 * H
DEDUPE = 48 * H  # PortWatch telt hetzelfde schip pas na 48 uur opnieuw
AREA_GAP, TRACK_GAP = 3.2, 5.5  # limieten zonder token: 20 gebieden, 12 sporen per minuut
BUDGET = 25 * 60  # seconden voor alle zeestraten samen
KEEP_LOG = 200


def fetch(url, params=None, ais=False):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    h = {"User-Agent": AGENT}
    if ais and TOKEN:
        h["Authorization"] = "Bearer " + TOKEN
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=40) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if i == 2 or not (e.code == 429 or e.code >= 500):
                raise
        except OSError:
            if i == 2:
                raise
        time.sleep(15 * (i + 1))


def epoch(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def utc_day(t):
    return datetime.fromtimestamp(t, timezone.utc).date()


def day_start(d):
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()


def commercial(t):
    """AIS-typen 70-79 (vracht) en 80-89 (tanker): het dichtst bij wat PortWatch telt."""
    return t is not None and 70 <= t <= 89


def ship_id(mmsi):
    """De repo is openbaar: bewaar geen scheepsnummers, alleen een kenmerk tegen dubbeltellen."""
    return hashlib.sha256(f"malakka:{mmsi}".encode()).hexdigest()[:10]


# --- tellen ------------------------------------------------------------------

def area(box, depth=0):
    """Alle schepen in een vak; splitst zolang het antwoord is afgekapt (max. 500)."""
    d = fetch(AIS, {"bbox": ",".join(map(str, box)), "kind": "vessel",
                    "max_age": "6h", "max_age_moving": "6h"}, ais=True)
    time.sleep(AREA_GAP)
    if not d.get("truncated"):
        return {f["id"]: f for f in d["features"]}
    if depth == 6:
        raise RuntimeError("Te veel schepen in één vak")
    a, b, c, e = box
    if c - a > e - b:
        m = round((a + c) / 2, 4)
        halves = (a, b, m, e), (m, b, c, e)
    else:
        m = round((b + e) / 2, 4)
        halves = (a, b, c, m), (a, m, c, e)
    return {**area(halves[0], depth + 1), **area(halves[1], depth + 1)}


def to_check(sides, features, gate, now):
    """Welke schepen kunnen de lijn gepasseerd zijn? Geeft [(mmsi, kenmerk, type, kant)].

    Bekend schip: als het nu aan de andere kant ligt. Onbekend schip: als het van de lijn
    af vaart en er kort geleden geweest kan zijn. De rest wordt alleen onthouden.
    """
    out, hour = [], int(now // H)
    for f in features:
        p = f["properties"]
        if not f.get("geometry") or not commercial(p.get("type")):
            continue
        seen = epoch(p["seen"])
        if not now - LOOKBACK - 600 <= seen <= now + 300:
            continue
        lon, lat = f["geometry"]["coordinates"][:2]
        s, _ = model.project(lat, lon, gate)
        if abs(s) < 0.3:
            continue  # precies op de lijn: volgende keer beslissen
        side, key, mmsi = (1 if s > 0 else -1), ship_id(int(f["id"])), int(f["id"])
        old = sides.get(key)
        if old:
            check = old[0] != side
        else:
            sog, cog = p.get("sog") or 0, p.get("cog")
            away = cog is None or (abs((cog - gate[2] + 180) % 360 - 180) < 90) == (s > 0)
            recent = now - seen + abs(s) / max(sog, 12) * H < REACH + H
            check = sog > 2 and away and recent
        if check:
            out.append((mmsi, key, p["type"], side))
        else:
            sides[key] = [side, hour]
    return out


def crossings_in(doc, gate):
    g = doc.get("geometry")
    if not g or g["type"] != "LineString":
        return []
    pts = [(epoch(t), c[1], c[0])
           for t, c in zip(doc["properties"]["times"], g["coordinates"])]
    return [c for c in (model.find_crossing(a, b, gate) for a, b in zip(pts, pts[1:])) if c]


def measure(s, state, now, deadline):
    """Meet één zeestraat. Geeft een logregel; 'err' betekent: telt niet als dekking."""
    log = {"ships": 0, "moving": 0, "tracks": 0, "new": 0}
    feats = area(s["box"])
    log["ships"] = sum(commercial(f["properties"].get("type")) for f in feats.values())
    fresh = log["moving"] = sum(
        1 for f in feats.values() if commercial(f["properties"].get("type"))
        and (f["properties"].get("sog") or 0) > 3
        and now - epoch(f["properties"]["seen"]) < 1800)
    usual = [r[1] for r in state["runs"] if len(r) > 2]
    if fresh < 2 or (len(usual) >= 12 and fresh < 0.4 * st.median(usual)):
        log["err"] = "veel minder schepen in beeld dan normaal"
        return log
    failed, hour = 0, int(now // H)
    for mmsi, key, typ, side in to_check(state["sides"], feats.values(), s["gate"], now):
        if any(x[0] == key and now - x[1] < DEDUPE for x in state["seen"]):
            state["sides"][key] = [side, hour]
            continue
        if time.time() > deadline:
            failed += 1
            continue
        frm = datetime.fromtimestamp(now - 12 * H, timezone.utc)
        try:
            doc = fetch(f"{AIS}/{mmsi:09d}/track", {
                "interval": "5m", "from": frm.strftime("%Y-%m-%dT%H:%M:%SZ")}, ais=True)
            log["tracks"] += 1
            for t, direction in crossings_in(doc, s["gate"])[-1:]:
                state["seen"].append([key, round(t), direction, "T" if typ >= 80 else "C"])
                log["new"] += 1
            state["sides"][key] = [side, hour]
        except urllib.error.HTTPError as e:
            failed += e.code != 404
        except OSError:
            failed += 1
        time.sleep(TRACK_GAP)
    if failed:
        log["err"] = f"{failed} vaarsporen niet opgehaald"
    else:
        state["runs"].append([round(now), fresh, 2])
    return log


def is_covered(t, runs):
    """Volgde er binnen REACH een geslaagde meting? runs: oplopende tijden."""
    i = bisect_left(runs, t)
    return i < len(runs) and runs[i] - t <= REACH


def covered_seconds(runs, start, end):
    total, edge = 0.0, start
    for r in runs:
        lo, hi = max(edge, r - REACH), min(end, r)
        if hi > lo:
            total += hi - lo
            edge = hi
    return total


def roll_up(state, now):
    """Dagtotalen uit de passages. Dagen ouder dan het venster liggen vast."""
    runs = [r[0] for r in state["runs"]]
    if runs:
        d = max(utc_day(now - 3 * 86400), utc_day(runs[0] - REACH))
        while d <= utc_day(now):
            a = day_start(d)
            k = {"E": 0, "W": 0, "cargo": 0, "tanker": 0,
                 "cover": round(covered_seconds(runs, a, a + 86400) / 86400, 4)}
            for _, t, direction, kind in state["seen"]:
                if a <= t < a + 86400 and is_covered(t, runs):
                    k[direction] += 1
                    k["tanker" if kind == "T" else "cargo"] += 1
            if k["cover"]:
                state["days"][str(d)] = k
            d += timedelta(days=1)
    # Ruim genoeg bewaren om bovenstaand venster steeds volledig te kunnen herberekenen.
    state["seen"] = [s for s in state["seen"] if s[1] > now - 5 * 86400]
    state["runs"] = [r for r in state["runs"] if r[0] > now - 5 * 86400]
    state["sides"] = {k: v for k, v in state["sides"].items() if v[1] > now // H - 48}


# --- officiële cijfers en markten --------------------------------------------

def get_portwatch(state, now):
    """{zeestraat: {date: totaal}}, met voor afgerekende dagen de eerste publicatie."""
    names = {s["pw"]: s["id"] for s in STRAITS}
    since = str(utc_day(now) - timedelta(days=260))
    rows, off = {s["id"]: {} for s in STRAITS}, 0
    ids = ",".join(f"'{p}'" for p in names)
    while True:
        d = fetch(PW, {"where": f"portid in ({ids}) AND date >= '{since}'",
                       "outFields": "portid,date,n_total", "orderByFields": "date,portid",
                       "resultOffset": off, "resultRecordCount": 1000, "f": "json"})
        if "features" not in d:
            raise RuntimeError(f"{d.get('error', 'onverwacht antwoord')}")
        for f in d["features"]:
            a = f["attributes"]
            if a["n_total"] is not None:
                rows[names[a["portid"]]][a["date"][:10]] = a["n_total"]
        off += len(d["features"])
        if not d.get("exceededTransferLimit") or not d["features"]:
            break
    out = {}
    for sid, r in rows.items():
        last = date.fromisoformat(max(r)) if r else None
        if not r or any(str(last - timedelta(days=i)) not in r for i in range(170)):
            raise RuntimeError(f"ontbrekende dagen bij {sid}")
        first = state["pw_first"].setdefault(sid, {})
        for d, v in r.items():
            if d >= state["start"]:
                first.setdefault(d, v)
        out[sid] = {date.fromisoformat(d): first.get(d, v) for d, v in r.items()}
    return out


MONTHS = r"(\w{3} \d+, \d{4})"


def get_series(ticker):
    d = fetch(KALSHI, {"series_ticker": ticker, "status": "open", "limit": 200})
    time.sleep(0.3)
    iso = lambda x: str(datetime.strptime(x, "%b %d, %Y").date())
    out = []
    for m in d["markets"]:
        text = m["rules_primary"] + " " + m.get("rules_secondary", "")
        g = re.search(f"from {MONTHS} to {MONTHS}", text)
        day = re.match(f"If {MONTHS} is the date", m["rules_primary"])
        if not g or (m.get("strike_type") != "greater" and not day):
            continue
        out.append({"from": iso(g[1]), "to": iso(g[2]), "close": m["close_time"],
                    "strike": iso(day[1]) if day else m["floor_strike"],
                    "bid": float(m.get("yes_bid_dollars") or 0),
                    "ask": float(m.get("yes_ask_dollars") or 0),
                    "volume": round(float(m.get("volume_fp") or 0))})
    return sorted(out, key=lambda m: m["strike"])


def get_markets():
    return {t: get_series(t) for s in STRAITS for t in
            (s["series"], s.get("peak"), s.get("max")) if t}


# --- samenvatten -------------------------------------------------------------

EMPTY = {"E": 0, "W": 0, "cargo": 0, "tanker": 0, "cover": 0}


def summarize(s, state, pw, markets, now):
    days, today = (state or {}).get("days", {}), utc_day(now)
    count = lambda d: days.get(str(d), EMPTY)
    total = lambda k: k["E"] + k["W"]
    pairs = [(total(k), pw[date.fromisoformat(d)]) for d, k in days.items()
             if k["cover"] > 0.98 and date.fromisoformat(d) in pw]
    hist = model.history_params(pw)
    cal = model.calibrate(pairs, noise_prior=hist["sd_day"])

    weekly = markets.get(s["series"], [])
    this = model.monday(today)
    spans = {m["from"]: m["to"] for m in weekly}
    spans.setdefault(str(this), str(this + timedelta(days=6)))
    weeks = []
    for a, b in sorted(spans.items()):
        first, n = date.fromisoformat(a), (date.fromisoformat(b) - date.fromisoformat(a)).days + 1
        ds = [first + timedelta(days=i) for i in range(n)]
        ds = [{"date": str(d), "pw": pw.get(d), "ais": total(count(d)),
               "cover": count(d)["cover"]} for d in ds]
        pick = lambda t: [m for m in markets.get(t, []) if m["from"] == a]
        cut = lambda m, p: {**{k: m[k] for k in ("strike", "bid", "ask", "volume")},
                            "prob": round(p, 4)}
        ms = pick(s["series"])
        f = model.forecast(ds, hist, cal, [m["strike"] for m in ms])
        w = {"from": a, "to": b, "days": ds, "close": ms[0]["close"] if ms else None,
             "final": f["final"], "mean": round(f["mean"]), "low": round(f["low"]),
             "high": round(f["high"]), "markets": [cut(m, f["probs"][m["strike"]]) for m in ms]}
        if s.get("peak"):
            peaks, share = model.simulate_peak([d["pw"] for d in ds], hist)
            w["peak"] = [cut(m, sum(p > m["strike"] for p in peaks) / len(peaks))
                         for m in pick(s["peak"])]
            by_day = dict(zip((d["date"] for d in ds), share))
            w["max"] = [cut(m, by_day.get(m["strike"], 0)) for m in pick(s["max"])]
        weeks.append(w)
    out = {"id": s["id"], "name": s["name"], "live": bool(s.get("gate")), "why": s.get("why"),
           "east": s.get("east"), "west": s.get("west"),
           "cal": {k: round(v, 4) for k, v in cal.items()},
           "rmse": round(hist["week_rmse"]), "weeks": weeks,
           "days": [{"date": str(d), "pw": pw.get(d), **count(d)}
                    for d in (today - timedelta(days=i) for i in range(34, -1, -1))]}
    if state:
        runs = [r[0] for r in state["runs"]]
        last = [x for x in state["seen"] if x[1] > now - 86400 and is_covered(x[1], runs)]
        out["last24"] = {"n": len(last), "E": sum(x[2] == "E" for x in last),
                         "W": sum(x[2] == "W" for x in last),
                         "cover": round(covered_seconds(runs, now - 86400, now) / 86400, 4)}
    return out


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def migrate(state, now):
    """Versie 1 kende alleen Malakka."""
    if "straits" not in state:
        old = {k: state.get(k, d) for k, d in (("seen", []), ("runs", []), ("days", {}))}
        state = {"start": state.get("start", str(utc_day(now))), "straits": {"malacca": old},
                 "pw_first": {"malacca": state.get("pw_first", {})}, "log": []}
    for s in STRAITS:
        if s.get("gate"):
            x = state["straits"].setdefault(s["id"], {})
            for k, d in (("seen", []), ("runs", []), ("days", {}), ("sides", {})):
                x.setdefault(k, d)
    return state


def main():
    now = time.time()
    state = migrate(load(STATE, {}), now)
    old = load(DATA, {})
    entry = {"t": round(now), "by": os.environ.get("GITHUB_EVENT_NAME", "lokaal"),
             "run": os.environ.get("GITHUB_RUN_ID"), "ais": {}}

    def attempt(fn, *a):
        try:
            return fn(*a), None
        except Exception as e:  # een storing bij één bron mag de rest niet tegenhouden
            print("FOUT", fn.__name__, type(e).__name__, e)
            return None, f"{type(e).__name__}: {e}"[:160]

    for s in STRAITS:
        if s.get("gate"):
            x = state["straits"][s["id"]]
            log, err = attempt(measure, s, x, time.time(), now + BUDGET)
            entry["ais"][s["id"]] = log or {"err": err}
            roll_up(x, time.time())
            print(s["id"], entry["ais"][s["id"]], flush=True)
    end = time.time()
    pw, err = attempt(get_portwatch, state, end)
    entry["pw"] = {"err": err} if err else {"last": str(max(max(v) for v in pw.values())),
                                            "rows": sum(len(v) for v in pw.values())}
    markets, err = attempt(get_markets)
    entry["kalshi"] = {"err": err} if err else {"markets": sum(map(len, markets.values()))}
    straits = old.get("straits", [])
    if pw:
        straits = [summarize(s, state["straits"].get(s["id"]), pw[s["id"]], markets or {}, end)
                   for s in STRAITS]
    entry["sec"] = round(time.time() - now)
    state["log"] = (state["log"] + [entry])[-KEEP_LOG:]
    data = {"updated": round(time.time()), "straits": straits, "log": state["log"]}
    STATE.write_text(json.dumps(state, separators=(",", ":")) + "\n")
    DATA.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    print("Klaar in", entry["sec"], "s:", entry["pw"], entry["kalshi"])


if __name__ == "__main__":
    main()
