#!/usr/bin/env python3
"""Eenmalige meting van de Straat van Malakka, bedoeld om elk uur via een workflow te draaien.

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

HERE = Path(__file__).resolve().parent
STATE, DATA = HERE / "state.json", HERE / "data.json"
TOKEN = os.environ.get("OPENWATERS_TOKEN", "")
AGENT = os.environ.get("VESSEL_USER_AGENT") or "malacca-transit-counter/1.0"

AIS = "https://ais.openwaters.io/v1/vessels"
BOXES = ("1.2,101.4,1.95,102.8", "1.95,101.4,2.75,102.8")  # max. 500 schepen per vraag
PW = ("https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/"
      "Daily_Chokepoints_Data/FeatureServer/0/query")
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/markets"

H = 3600
# Na de tellijn blijft een schip minstens ~3 uur vindbaar: de ontvangst houdt een stuk
# verderop op en tot het elders weer gehoord wordt, staat zijn laatste positie hier.
REACH = 3 * H
LOOKBACK = 6 * H
DEDUPE = 48 * H  # PortWatch telt hetzelfde schip pas na 48 uur opnieuw
TRACK_GAP = 5.5  # limiet zonder token: 12 sporen per minuut
MAX_SECONDS = 720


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


def candidates(features, now):
    """Vaart een schip van de lijn af, dan kan het net gepasseerd zijn. [(mmsi, type)]"""
    out = {}
    for f in features:
        p = f["properties"]
        if not f.get("geometry") or not commercial(p.get("type")) or (p.get("sog") or 0) <= 2:
            continue
        if not now - LOOKBACK - 600 <= epoch(p["seen"]) <= now + 300:
            continue
        lon, lat = f["geometry"]["coordinates"][:2]
        s, _ = model.project(lat, lon)
        cog = p.get("cog")
        if cog is None or (s > 0) == (38 <= cog <= 218):
            out[int(f["id"])] = p["type"]
    return out


def crossings_in(doc):
    g = doc.get("geometry")
    if not g or g["type"] != "LineString":
        return []
    pts = [(epoch(t), c[1], c[0])
           for t, c in zip(doc["properties"]["times"], g["coordinates"])]
    return [c for c in (model.find_crossing(a, b) for a, b in zip(pts, pts[1:])) if c]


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


def measure(state, now):
    """Haal posities en sporen op; vul state['seen'] aan. Geeft een melding of None."""
    feats = {}
    for box in BOXES:
        d = fetch(AIS, {"bbox": box, "kind": "vessel", "max_age_moving": "6h"}, ais=True)
        if d.get("truncated"):
            raise RuntimeError("Te veel schepen in één antwoord; vakken verkleinen")
        for f in d["features"]:
            feats[f["id"]] = f
    fresh = sum(1 for f in feats.values() if (f["properties"].get("sog") or 0) > 3
                and now - epoch(f["properties"]["seen"]) < 1800)
    begin, failed = time.time(), 0
    for mmsi, typ in candidates(feats.values(), now).items():
        key = ship_id(mmsi)
        if any(s[0] == key and now - s[1] < DEDUPE for s in state["seen"]):
            continue
        if time.time() - begin > MAX_SECONDS:
            failed += 1
            continue
        frm = datetime.fromtimestamp(now - 12 * H, timezone.utc)
        try:
            doc = fetch(f"{AIS}/{mmsi:09d}/track", {
                "interval": "5m", "from": frm.strftime("%Y-%m-%dT%H:%M:%SZ")}, ais=True)
            for t, direction in crossings_in(doc)[-1:]:
                state["seen"].append([key, round(t), direction, "T" if typ >= 80 else "C"])
        except urllib.error.HTTPError as e:
            failed += e.code != 404
        except OSError:
            failed += 1
        time.sleep(TRACK_GAP)
    usual = [r[1] for r in state["runs"]]
    if fresh <= 5 or (len(usual) >= 12 and fresh < 0.4 * st.median(usual)):
        return "Veel minder schepen in beeld dan normaal; deze meting telt niet mee"
    if failed:
        return f"{failed} vaarsporen niet opgehaald; deze meting telt niet mee"
    state["runs"].append([round(now), fresh])
    return None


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


def get_portwatch(state):
    rows, off = {}, 0
    while True:
        d = fetch(PW, {"where": "portid='chokepoint5' AND date >= '2024-06-01'",
                       "outFields": "date,n_total", "orderByFields": "date",
                       "resultOffset": off, "resultRecordCount": 1000, "f": "json"})
        if "features" not in d:
            raise RuntimeError(f"PortWatch: {d.get('error', 'onverwacht antwoord')}")
        for f in d["features"]:
            a = f["attributes"]
            if a["n_total"] is not None:
                rows[a["date"][:10]] = a["n_total"]
        off += len(d["features"])
        if not d.get("exceededTransferLimit") or not d["features"]:
            break
    if len(rows) < 450:
        raise RuntimeError("PortWatch gaf te weinig dagen terug")
    # Kalshi rekent af op de eerste publicatie: latere correcties overschrijven die niet.
    for d, v in rows.items():
        if d >= state["start"]:
            state["pw_first"].setdefault(d, v)
    return {date.fromisoformat(d): state["pw_first"].get(d, v) for d, v in rows.items()}


def get_markets():
    d = fetch(KALSHI, {"series_ticker": "KXMALACCAWEEKLY", "status": "open", "limit": 200})
    out = []
    for m in d["markets"]:
        g = re.search(r"from (\w{3} \d+, \d{4}) to (\w{3} \d+, \d{4})", m["rules_primary"])
        if not g or m.get("strike_type") != "greater":
            continue
        a, b = (str(datetime.strptime(x, "%b %d, %Y").date()) for x in g.groups())
        out.append({"from": a, "to": b, "strike": m["floor_strike"], "close": m["close_time"],
                    "bid": float(m.get("yes_bid_dollars") or 0),
                    "ask": float(m.get("yes_ask_dollars") or 0),
                    "volume": float(m.get("volume_fp") or 0)})
    return out


def summarize(state, pw, markets, now):
    days = state["days"]
    today = utc_day(now)
    count = lambda d: days.get(str(d), {"E": 0, "W": 0, "cargo": 0, "tanker": 0, "cover": 0})
    total = lambda k: k["E"] + k["W"]
    pairs = [(total(k), pw[date.fromisoformat(d)]) for d, k in days.items()
             if k["cover"] > 0.98 and date.fromisoformat(d) in pw]
    cal, hist = model.calibrate(pairs), model.history_params(pw)

    spans = {m["from"]: m["to"] for m in markets}
    this = model.monday(today)
    spans.setdefault(str(this), str(this + timedelta(days=6)))
    weeks = []
    for a, b in sorted(spans.items()):
        first, n = date.fromisoformat(a), (date.fromisoformat(b) - date.fromisoformat(a)).days + 1
        ds = [first + timedelta(days=i) for i in range(n)]
        ds = [{"date": str(d), "pw": pw.get(d), "ais": total(count(d)),
               "cover": count(d)["cover"]} for d in ds]
        ms = sorted((m for m in markets if m["from"] == a), key=lambda m: m["strike"])
        f = model.forecast(ds, hist, cal, [m["strike"] for m in ms])
        weeks.append({"from": a, "to": b, "days": ds, "close": ms[0]["close"] if ms else None,
                      "final": f["final"], "mean": round(f["mean"]),
                      "low": round(f["low"]), "high": round(f["high"]),
                      "markets": [{**{k: m[k] for k in ("strike", "bid", "ask", "volume")},
                                   "prob": round(f["probs"][m["strike"]], 4)} for m in ms]})
    runs = [r[0] for r in state["runs"]]
    last = [s for s in state["seen"] if s[1] > now - 86400 and is_covered(s[1], runs)]
    return {
        "cal": {k: round(v, 4) for k, v in cal.items()},
        "last24": {"n": len(last), "E": sum(s[2] == "E" for s in last),
                   "W": sum(s[2] == "W" for s in last),
                   "cover": round(covered_seconds(runs, now - 86400, now) / 86400, 4)},
        "weeks": weeks,
        "days": [{"date": str(d), "pw": pw.get(d), **count(d)}
                 for d in (today - timedelta(days=i) for i in range(34, -1, -1))]}


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def main():
    now = time.time()
    state = load(STATE, {"start": str(utc_day(now)), "seen": [], "runs": [], "days": {},
                         "pw_first": {}})
    old = load(DATA, {})
    errors, ok = {}, dict(old.get("ok", {}))

    def attempt(name, fn):
        try:
            result = fn()
        except Exception as e:  # een storing bij één bron mag de rest niet tegenhouden
            errors[name] = f"{type(e).__name__}: {e}"[:200]
            print("FOUT", name, errors[name])
            return None
        ok[name] = round(now)
        return result

    note = attempt("ais", lambda: measure(state, now))
    if note:
        errors["ais"] = note
        ok["ais"] = old.get("ok", {}).get("ais")
    roll_up(state, now)
    pw = attempt("portwatch", lambda: get_portwatch(state))
    markets = attempt("kalshi", get_markets)
    body = {k: old[k] for k in ("cal", "last24", "weeks", "days") if k in old}
    if pw:
        body = summarize(state, pw, markets or [], now)
    data = {"updated": round(now), "ok": ok, "errors": errors, **body}
    STATE.write_text(json.dumps(state, separators=(",", ":")) + "\n")
    DATA.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    print("Klaar:", len(state["seen"]), "passages in geheugen, laatste 24 uur",
          body.get("last24"), "fouten:", errors)


if __name__ == "__main__":
    main()
