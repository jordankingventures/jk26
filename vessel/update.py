#!/usr/bin/env python3
"""Eén meting van alle zeestraten, bedoeld om elk uur via een workflow te draaien.

Staat volledig los van de YouTube-teller: leest en schrijft alleen in de map vessel/.
Alleen de standaardbibliotheek. Zie vessel/README.md.
"""
import csv
import hashlib
import io
import json
import math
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
STATE, DATA, MAP = HERE / "state.json", HERE / "data.json", HERE / "map.json"
LIVE = STRAITS
TOKEN = os.environ.get("OPENWATERS_TOKEN", "")
AGENT = os.environ.get("VESSEL_USER_AGENT") or "strait-transit-counter/2.0"

AIS = "https://ais.openwaters.io/v1/vessels"
PW = ("https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/"
      "Daily_Chokepoints_Data/FeatureServer/0/query")
PW_CSV = ("https://portwatch.imf.org/api/download/v1/items/"
          "3da2b9ca97684916b75c4013f95d18ab/csv?layers=0")
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/markets"

H = 3600
# Zo lang na de tellijn is een schip nog in het zoekgebied te vinden, ook als de ontvangst
# ophoudt: dan staat zijn laatste positie er nog.
REACH = 3 * H
LOOKBACK = 6 * H
DEDUPE = 48 * H  # PortWatch telt hetzelfde schip pas na 48 uur opnieuw
AREA_GAP, TRACK_GAP = 3.2, 5.5  # limieten zonder token: 20 gebieden, 12 sporen per minuut
BUDGET = 25 * 60  # seconden voor alle zeestraten samen
FORMAT = 3  # ophogen als data.json van vorm verandert, samen met V in index.html
KEEP_LOG = 200
KEEP_MAP = 72 * H
KEEP_MEASUREMENTS = 14  # dagen
KEEP_WEEKS = 5  # op de pagina
PW_FIRST = "2026-12-21"  # vanaf hier de eerste publicatie vasthouden, zoals Kalshi afrekent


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


# --- geschiedenis, om later te zien welke schepen PortWatch anders telt ---------

HISTORY = HERE / "history"
PASSAGE = ["strait", "date", "hour", "direction", "type", "length", "draught", "speed", "imo"]
MEASUREMENT = ["strait", "time", "ships", "moving", "tracks", "new", "error"]
KINDS = ["n_container", "n_dry_bulk", "n_general_cargo", "n_roro", "n_tanker"]
PUBLISHED = ["strait", "date", "fetched", "n_total", *KINDS]


def bucket(x, edges):
    """Klasse als '100-150'; leeg als het schip niets of nul opgeeft."""
    if not x or x < 0:
        return ""
    lo = max((e for e in edges if e <= x), default=0)
    hi = min((e for e in edges if e > x), default=None)
    return f"{lo}-{hi}" if hi else f"{lo}+"


def passage(sid, t, direction, p, doc=None):
    """Eén anonieme regel per doorvaart: klassen en het uur, geen naam, nummer of positie."""
    speed = ""
    if doc:
        q = doc["properties"]
        near = [(abs(epoch(a) - t), v) for a, v in zip(q["times"], q.get("sog") or [])
                if v is not None]
        speed = round(min(near)[1]) if near else ""
    at = datetime.fromtimestamp(t, timezone.utc)
    return [sid, str(at.date()), at.hour, direction, p.get("type"),
            bucket(p.get("length"), (50, 100, 150, 200, 250, 300)),
            bucket(p.get("draught"), (4, 6, 8, 10, 12, 15)), speed, int(bool(p.get("imo")))]


def append_csv(name, header, rows):
    if not rows:
        return
    HISTORY.mkdir(exist_ok=True)
    path = HISTORY / name
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerows(([header] if new else []) + rows)


def save_published(kinds, now):
    """Officiële cijfers per soort. Een revisie komt er als extra regel bij."""
    path, last = HISTORY / "portwatch.csv", {}
    if path.exists():
        with path.open(newline="") as f:
            last = {(r[0], r[1]): r[3:] for r in list(csv.reader(f))[1:]}
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    append_csv(path.name, PUBLISHED, [
        [sid, d, stamp, *v] for sid, r in kinds.items() for d, v in sorted(r.items())
        if d >= PW_FIRST and last.get((sid, d)) != [str(x) for x in v]])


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


def crossings_in(doc, gate, max_gap=model.MAX_GAP_S):
    g = doc.get("geometry")
    if not g or g["type"] != "LineString":
        return []
    pts = [(epoch(t), c[1], c[0])
           for t, c in zip(doc["properties"]["times"], g["coordinates"])]
    return [c for c in (model.find_crossing(a, b, gate, max_gap) for a, b in zip(pts, pts[1:])) if c]


def map_frame(s, feats, now):
    """Varende schepen per kaartvak en richting: [[rij, kolom, mee, tegen]].

    Alleen aantallen: AISHub staat doorgeven van losse posities niet toe.
    """
    cells = {}
    for f in feats:
        p = f["properties"]
        if (not f.get("geometry") or not commercial(p.get("type")) or (p.get("sog") or 0) <= 3
                or p.get("cog") is None or now - epoch(p["seen"]) > H):
            continue
        lon, lat = f["geometry"]["coordinates"][:2]
        k = int((lat - s["box"][0]) // s["cell"]), int((lon - s["box"][1]) // s["cell"])
        along = abs((p["cog"] - s["gate"][2] + 180) % 360 - 180) < 90
        cells.setdefault(k, [0, 0])[0 if along else 1] += 1
    return [[*k, *v] for k, v in sorted(cells.items())]


NO_RECEPTION = "geen ontvangst aan beide kanten"


def heard_both_sides(feats, gate, now):
    sides = {model.project(*f["geometry"]["coordinates"][1::-1], gate)[0] > 0 for f in feats
             if f.get("geometry") and now - epoch(f["properties"]["seen"]) < REACH}
    return len(sides) == 2


def measure(s, state, now, deadline, frames, passages=None):
    """Meet één zeestraat. Geeft een logregel; 'err' betekent: telt niet als dekking."""
    log = {"ships": 0, "moving": 0, "tracks": 0, "new": 0}
    feats = area(s["box"])
    log["ships"] = sum(commercial(f["properties"].get("type")) for f in feats.values())
    fresh = log["moving"] = sum(
        1 for f in feats.values() if commercial(f["properties"].get("type"))
        and (f["properties"].get("sog") or 0) > 3
        and now - epoch(f["properties"]["seen"]) < 1800)
    usual = [r[1] for r in state["runs"] if len(r) > 2]
    if not heard_both_sides(feats.values(), s["gate"], now):
        # Zonder schepen voor en na de lijn valt er niets te tellen: geen dekking.
        to_check(state["sides"], feats.values(), s["gate"], now)
        log["err"] = NO_RECEPTION
        return log
    if not s.get("weak") and (fresh < 2 or (len(usual) >= 12 and fresh < 0.4 * st.median(usual))):
        log["err"] = "veel minder schepen in beeld dan normaal"
        return log
    frames.append([round(now), map_frame(s, feats.values(), now)])
    failed, hour = 0, int(now // H)
    props = {int(f["id"]): f["properties"] for f in feats.values()}
    for mmsi, key, typ, side in to_check(state["sides"], feats.values(), s["gate"], now):
        if any(x[0] == key and now - x[1] < DEDUPE for x in state["seen"]):
            state["sides"][key] = [side, hour]
            continue
        if time.time() > deadline:
            failed += 1
            continue
        gap = s.get("gap", 12) * H
        frm = datetime.fromtimestamp(now - max(12 * H, 2 * gap * bool(s.get("weak"))),
                                     timezone.utc)
        try:
            doc = fetch(f"{AIS}/{mmsi:09d}/track", {
                "interval": "5m", "from": frm.strftime("%Y-%m-%dT%H:%M:%SZ")}, ais=True)
            log["tracks"] += 1
            for t, direction in crossings_in(doc, s["gate"], gap)[-1:]:
                state["seen"].append([key, round(t), direction, "T" if typ >= 80 else "C"])
                log["new"] += 1
                if passages is not None:
                    passages.append(passage(s["id"], t, direction, props[mmsi], doc))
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


def roll_up(state, now, keep=48):
    """Dagtotalen, en per dag de metingen: [tijd, mee, tegen, schepen varend in beeld].

    Een doorvaart hoort bij de eerste meting erna, zodat de metingen precies optellen tot
    het dagtotaal. Dagen ouder dan het venster liggen vast.
    """
    runs = [r[0] for r in state["runs"]]
    moving = {r[0]: r[1] for r in state["runs"]}
    if runs:
        state["last"] = runs[-1]
        d = max(utc_day(now - 3 * 86400), utc_day(runs[0] - REACH))
        while d <= utc_day(now):
            a = day_start(d)
            k = {"E": 0, "W": 0, "cargo": 0, "tanker": 0,
                 "cover": round(covered_seconds(runs, a, a + 86400) / 86400, 4)}
            rows = {t: [t, 0, 0, moving[t]] for t in runs if a <= t < a + 86400}
            for _, t, direction, kind in state["seen"]:
                if a <= t < a + 86400 and is_covered(t, runs):
                    k[direction] += 1
                    k["tanker" if kind == "T" else "cargo"] += 1
                    x = runs[bisect_left(runs, t)]
                    row = rows.setdefault(x, [x, 0, 0, moving[x]])
                    row[1 if direction == "E" else 2] += 1
            if k["cover"]:
                state["days"][str(d)] = k
                state["meas"][str(d)] = [rows[t] for t in sorted(rows)]
            d += timedelta(days=1)
    old = str(utc_day(now) - timedelta(days=KEEP_MEASUREMENTS))
    state["meas"] = {d: v for d, v in state["meas"].items() if d > old}
    # Ruim genoeg bewaren om bovenstaand venster steeds volledig te kunnen herberekenen.
    state["seen"] = [s for s in state["seen"] if s[1] > now - 5 * 86400]
    state["runs"] = [r for r in state["runs"] if r[0] > now - 5 * 86400]
    state["sides"] = {k: v for k, v in state["sides"].items() if v[1] > now // H - keep}


# --- officiële cijfers en markten --------------------------------------------

def pw_from_api(since):
    names = {s["pw"]: s["id"] for s in LIVE}
    rows, off = {s["id"]: {} for s in LIVE}, 0
    ids = ",".join(f"'{p}'" for p in names)
    while True:
        d = fetch(PW, {"where": f"portid in ({ids}) AND date >= '{since}'",
                       "outFields": ",".join(["portid", "date", "n_total", *KINDS]), "orderByFields": "date,portid",
                       "resultOffset": off, "resultRecordCount": 1000, "f": "json"})
        if "features" not in d:  # drukte komt terug als gewoon antwoord met een foutmelding
            raise RuntimeError(f"PortWatch: {d.get('error', 'onverwacht antwoord')}")
        for f in d["features"]:
            a = f["attributes"]
            if a["n_total"] is not None:
                rows[names[a["portid"]]][a["date"][:10]] = [a["n_total"], *(a[k] for k in KINDS)]
        off += len(d["features"])
        if not d.get("exceededTransferLimit") or not d["features"]:
            return rows


def pw_from_csv(since):
    """Dezelfde dataset als download (9 MB), voor als de database vol zit."""
    names = {s["pw"]: s["id"] for s in LIVE}
    rows = {s["id"]: {} for s in LIVE}
    req = urllib.request.Request(PW_CSV, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=90) as r:
        for x in csv.DictReader(io.TextIOWrapper(r, "utf-8-sig")):
            d = x["date"][:10].replace("/", "-")
            if x["portid"] in names and d >= since and x["n_total"]:
                rows[names[x["portid"]]][d] = [int(x["n_total"]),
                                                   *(int(x[k] or 0) for k in KINDS)]
    return rows


def get_portwatch(state, now):
    """({zeestraat: {date: totaal}}, bron, nieuw opgehaalde rijen per soort), met voor afgerekende dagen de eerste publicatie.

    PortWatch zit vaak vol. Zonder antwoord gelden de laatst bekende cijfers, zodat de
    pagina toch ververst. Vanaf dinsdag hoort de vorige week er te zijn: dan volhouden.
    """
    today = utc_day(now)
    since = str(today - timedelta(days=60))
    known = state.setdefault("pw_last", {})
    have = min((max(v) for v in known.values()), default="") if len(known) == len(LIVE) else ""
    due = not have or (today.weekday() >= 1
                       and have < str(model.monday(today) - timedelta(days=1)))
    rows, via, error = None, "database", None
    for i in range(4 if due else 1):
        if i:
            time.sleep(20)
        try:
            rows = pw_from_api(since)
            break
        except (RuntimeError, OSError) as e:
            error = e
    if rows is None and due:
        try:
            rows, via = pw_from_csv(since), "download"
        except (OSError, KeyError, ValueError) as e:
            error = e
    if rows is not None:
        for sid, r in rows.items():
            last = date.fromisoformat(max(r)) if r else None
            if not r or any(str(last - timedelta(days=i)) not in r for i in range(28)):
                rows, error = None, RuntimeError(f"ontbrekende dagen bij {sid}")
                break
    if rows is None:
        if not have:
            raise error
        rows, via = {}, "bewaard"
    for sid, r in rows.items():
        merged = {**known.get(sid, {}), **{d: v[0] for d, v in r.items()}}
        known[sid] = {d: v for d, v in sorted(merged.items()) if d >= since}
    out = {}
    for sid, r in known.items():
        first = state["pw_first"].setdefault(sid, {})
        for d, v in r.items():
            if d >= PW_FIRST:
                first.setdefault(d, v)
        out[sid] = {date.fromisoformat(d): first.get(d, v) for d, v in r.items()}
    return out, via, rows


MONTHS = r"(\w{3} \d+, \d{4})"


def get_series(ticker):
    """Open weekmarkten met de prijs om nu direct Yes of No te kopen (laatprijzen)."""
    d = fetch(KALSHI, {"series_ticker": ticker, "status": "open", "limit": 200})
    time.sleep(0.3)
    iso = lambda x: str(datetime.strptime(x, "%b %d, %Y").date())
    price = lambda x: float(x) if x and 0 < float(x) < 1 else None  # anders: geen aanbod
    out = []
    for m in d["markets"]:
        g = re.search(f"from {MONTHS} to {MONTHS}",
                      m["rules_primary"] + " " + m.get("rules_secondary", ""))
        day = re.match(f"If {MONTHS} is the date", m["rules_primary"])
        if g and (day or m.get("strike_type") == "greater"):
            out.append({"from": iso(g[1]), "to": iso(g[2]), "close": m["close_time"],
                        "strike": iso(day[1]) if day else m["floor_strike"],
                        "yes": price(m.get("yes_ask_dollars")),
                        "no": price(m.get("no_ask_dollars"))})
    return sorted(out, key=lambda m: m["strike"])


def get_markets():
    return {t: get_series(t) for s in LIVE
            for t in (s["series"], s.get("peak"), s.get("max")) if t}


# --- vergelijken --------------------------------------------------------------

FULL = 0.98  # vanaf dit deel gemeten geldt een dag als volledig
MIN_DAYS = 7  # zoveel vergeleken dagen nodig voor een marge


def deviation(days):
    """Eigen telling tegenover PortWatch, over dagen die volledig gemeten zijn."""
    pairs = [(d["E"] + d["W"], d["pw"]) for d in days
             if d["cover"] > FULL and d["pw"] and d["E"] + d["W"]]
    if not pairs:
        return {"n": 0}
    ratios = [pw / own for own, pw in pairs]
    return {"n": len(pairs), "own": sum(p[0] for p in pairs), "pw": sum(p[1] for p in pairs),
            "low": round(min(ratios), 4), "high": round(max(ratios), 4)}


def week_range(days, dev):
    """Waar het weektotaal van PortWatch op uitkomt, uit wat al geteld is. Geen voorspelling.

    Officiële dagen tellen zoals ze zijn, eigen dagen maal de laagste en hoogste verhouding
    tot PortWatch tot nu toe. Zolang niet alle dagen volledig geteld zijn is er alleen een
    minimum. None: nog niets om op te baseren.
    """
    official = sum(d["pw"] or 0 for d in days)
    if all(d["pw"] is not None for d in days):
        return {"min": official, "max": official, "settled": True}
    own = sum(d["E"] + d["W"] for d in days if d["pw"] is None)
    if dev["n"] < MIN_DAYS:
        return {"min": official, "max": None, "settled": False} if official else None
    full = all(d["pw"] is not None or d["cover"] > FULL for d in days)
    return {"min": official + math.floor(own * dev["low"]), "settled": False,
            "max": official + math.ceil(own * dev["high"]) if full else None}


def side(strike, rng):
    """'yes' of 'no' als 'meer dan strike' buiten de range valt, anders None."""
    if rng and rng["min"] > strike:
        return "yes"
    if rng and rng["max"] is not None and rng["max"] <= strike:
        return "no"
    return None


def peak_side(strike, days):
    """Als side(), voor de hoogste dagwaarde (getal) of de drukste dag (datum)."""
    pw = {d["date"]: d["pw"] for d in days if d["pw"] is not None}
    done, top = len(pw) == len(days), max(pw.values(), default=0)
    if isinstance(strike, str):
        if strike in pw and pw[strike] < top:
            return "no"
        winners = [d for d, v in pw.items() if v == top]
        return "yes" if done and winners == [strike] else None  # gelijkspel: 1/N
    return "yes" if top > strike else "no" if done else None


def summarize(s, state, pw, prices, now):
    today, markets = utc_day(now), prices.get(s["series"], [])
    empty = {"E": 0, "W": 0, "cover": 0}

    def day(d):
        k = state["days"].get(str(d), empty)
        return {"date": str(d), "E": k["E"], "W": k["W"], "cover": k["cover"], "pw": pw.get(d),
                "m": state["meas"].get(str(d), [])}
    counted = [date.fromisoformat(d) for d in sorted(state["days"])]
    dev = deviation([day(d) for d in counted])
    # Deze week, weken met een open markt en de laatste weken waarin geteld is.
    starts = {model.monday(d) for d in [*counted, today]}
    if s.get("weak"):  # hier zijn de officiële cijfers het houvast
        starts |= {model.monday(today) - timedelta(days=7 * i) for i in (1, 2)}
    spans = {str(m): str(m + timedelta(days=6)) for m in sorted(starts)[-KEEP_WEEKS:]}
    spans.update({m["from"]: m["to"] for m in markets})
    weeks = []
    for a, b in sorted(spans.items()):
        first = date.fromisoformat(a)
        ds = [day(first + timedelta(days=i))
              for i in range((date.fromisoformat(b) - first).days + 1)]
        rng = week_range(ds, {"n": 0} if s.get("weak") else dev)
        ms = [m for m in markets if m["from"] == a]
        weeks.append({"from": a, "to": b, "close": ms[0]["close"] if ms else None,
                      "days": ds, "range": rng,
                      "markets": [{"strike": m["strike"], "yes": m["yes"], "no": m["no"],
                                   "side": side(m["strike"], rng)} for m in ms],
                      "extra": [{"title": title, "markets": [
                          {"strike": m["strike"], "yes": m["yes"], "no": m["no"],
                           "side": peak_side(m["strike"], ds)}
                          for m in prices.get(s.get(k), []) if m["from"] == a]}
                          for k, title in (("peak", "Hoogste dagwaarde"), ("max", "Drukste dag"))
                          if s.get(k)]})
    return {**{k: s[k] for k in ("id", "name", "east", "west", "gate", "box", "cell", "zoom")},
            "weak": s.get("weak"), "last": state.get("last"), "line": model.gate_ends(s["gate"]), "dev": dev, "weeks": weeks}


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def migrate(state, now):
    """Versie 1 kende alleen Malakka."""
    if "straits" not in state:
        old = {k: state.get(k, d) for k, d in (("seen", []), ("runs", []), ("days", {}))}
        state = {"start": state.get("start", str(utc_day(now))), "straits": {"malacca": old},
                 "pw_first": {"malacca": state.get("pw_first", {})}, "log": []}
    for s in LIVE:
        x = state["straits"].setdefault(s["id"], {})
        for k, d in (("seen", []), ("runs", []), ("days", {}), ("sides", {}), ("meas", {})):
            x.setdefault(k, d)
    return state


def main():
    now = time.time()
    state = migrate(load(STATE, {}), now)
    old, frames = load(DATA, {}), load(MAP, {})
    entry = {"t": round(now), "by": os.environ.get("GITHUB_EVENT_NAME", "lokaal"),
             "run": os.environ.get("GITHUB_RUN_ID"), "ais": {}}

    def attempt(fn, *a):
        try:
            return fn(*a), None
        except Exception as e:  # een storing bij één bron mag de rest niet tegenhouden
            print("FOUT", fn.__name__, type(e).__name__, e)
            return None, f"{type(e).__name__}: {e}"[:160]

    for s in LIVE:
        x, fr = state["straits"][s["id"]], frames.setdefault(s["id"], [])
        passages = []
        log, err = attempt(measure, s, x, time.time(), now + BUDGET, fr, passages)
        entry["ais"][s["id"]] = log or {"err": err}
        frames[s["id"]] = [f for f in fr if f[0] > now - KEEP_MAP]
        roll_up(x, time.time(), 96 if s.get("weak") else 48)
        month, e = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m"), log or {}
        attempt(append_csv, f"passages-{month}.csv", PASSAGE, passages)
        attempt(append_csv, f"measurements-{month}.csv", MEASUREMENT, [[
            s["id"], datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
            *(e.get(k, "") for k in ("ships", "moving", "tracks", "new")),
            err or e.get("err", "")]])
        print(s["id"], entry["ais"][s["id"]], flush=True)
    end = time.time()
    got, err = attempt(get_portwatch, state, end)
    pw, via, kinds = got or (None, None, None)
    if kinds:
        attempt(save_published, kinds, end)
    entry["pw"] = {"err": err} if err else {"last": str(min(max(v) for v in pw.values())),
                                            "via": via}
    markets, err = attempt(get_markets)
    entry["kalshi"] = {"err": err} if err else {"markets": sum(map(len, markets.values()))}
    straits = old.get("straits", [])
    if pw:
        straits = [summarize(s, state["straits"][s["id"]], pw[s["id"]], markets or {}, end)
                   for s in LIVE]
    entry["sec"] = round(time.time() - now)
    state["log"] = (state["log"] + [entry])[-KEEP_LOG:]
    data = {"v": FORMAT, "updated": round(time.time()), "straits": straits, "log": state["log"]}
    STATE.write_text(json.dumps(state, separators=(",", ":")) + "\n")
    MAP.write_text(json.dumps(frames, separators=(",", ":")) + "\n")
    DATA.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    print("Klaar in", entry["sec"], "s:", entry["pw"], entry["kalshi"])


if __name__ == "__main__":
    main()
