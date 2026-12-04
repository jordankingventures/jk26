"""
YouTube View Tracker — fetch_kalshi_markets.py
Draait via GitHub Actions, geen authenticatie nodig: Kalshi's GET /events en
GET /markets zijn publiek toegankelijk (geen API-key, geen orders -- puur
lezen). Losstaand van kalshi_daily_mm.py / kalshi_auto_taylor.py, die wel de
prive-trading-key gebruiken om daadwerkelijk orders te plaatsen.

Haalt de actuele Kalshi-views-markten op met hun live YES/NO-prijzen per
bracket: weekly (series KXYTVIEWSW, "Highest daily view count this week", 1
event per artiest) en monthly (series KXYTVIEWSHIGH, "Highest daily view
count" in een kalendermaand, per artiest 1 event per open maand), en
schrijft dat naar data/kalshi_markets.json.
De Kalshi-tab in index.html vergelijkt dat client-side met de eigen
min/max-voorspelling voor de lopende week (geen logica hier -- puur de
ruwe marktdata wegschrijven, 1 bron van waarheid voor die berekening).
"""

import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API_BASE = "https://api.elections.kalshi.com/trade-api/v2"
SERIES_TICKER = "KXYTVIEWSW"
MONTHLY_SERIES_TICKER = "KXYTVIEWSHIGH"
DAILY_SERIES_TICKER = "KXYTVIEWSD"  # "Global daily views on <datum>", per artiest 1 event per dag
OUT_FILE = "data/kalshi_markets.json"
USER_AGENT = "Mozilla/5.0 (compatible; PersonalViewTracker/1.0)"

# Event-ticker-prefix (bv. "TAY" in KXYTVIEWSW-TAY26SEP27) -> onze eigen
# artiest-sleutel. Kalshi's weergavenaam wijkt soms af van de onze (bv.
# "NBA YoungBoy" vs "YoungBoy Never Broke Again"), dus matchen we op dit
# vaste prefix i.p.v. op naam.
EVENT_PREFIX_TO_ARTIST = {
    "ARI": "ariana",
    "BAD": "badbunny",
    "DRA": "drake",
    "FUE": "fuerzaregida",
    "FUT": "future",
    "JUS": "bieber",
    "KAT": "katseye",
    "KEN": "kendrick",
    "MOR": "wallen",
    "OLI": "olivia",
    "POS": "postmalone",
    "TAT": "tatemcrae",
    "TAY": "taylor",
    "WEE": "weeknd",
    "YE": "kanye",
    "YOU": "youngboy",
}


def get_json(path, params):
    url = f"{API_BASE}{path}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


def artist_key_for_event_ticker(event_ticker, series=SERIES_TICKER):
    """'KXYTVIEWSW-TAY26SEP27' -> 'TAY' -> 'taylor' (of None als onbekend)."""
    if not event_ticker.startswith(series + "-"):
        return None
    suffix = event_ticker[len(series) + 1:]
    m = re.match(r"^([A-Z]+)\d", suffix)
    if not m:
        return None
    return EVENT_PREFIX_TO_ARTIST.get(m.group(1))


def fetch_events(series=SERIES_TICKER):
    data = get_json("/events", {"series_ticker": series, "status": "open", "limit": 200})
    return data.get("events", [])


def fetch_all_markets(series=SERIES_TICKER):
    markets = []
    cursor = None
    while True:
        params = {"series_ticker": series, "status": "open", "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        data = get_json("/markets", params)
        markets.extend(data.get("markets", []))
        cursor = data.get("cursor")
        if not cursor:
            break
    return markets


def to_float(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def bracket_from_market(m):
    return {
        "ticker": m["ticker"],
        "floor_strike": m.get("floor_strike"),
        "label": m.get("yes_sub_title"),
        "yes_bid": to_float(m.get("yes_bid_dollars")),
        "yes_ask": to_float(m.get("yes_ask_dollars")),
        "no_bid": to_float(m.get("no_bid_dollars")),
        "no_ask": to_float(m.get("no_ask_dollars")),
    }


def month_of_event(event):
    """'Ariana Grande: September 2026' -> '2026-09' (of None)."""
    sub = (event.get("sub_title") or "").split(":")[-1].strip()
    try:
        return datetime.strptime(sub, "%B %Y").strftime("%Y-%m")
    except ValueError:
        return None


def fetch_monthly(artists):
    """Voegt per artiest 'monthly' toe: lijst open maand-events (vroegste sluiting eerst)."""
    events = fetch_events(MONTHLY_SERIES_TICKER)
    by_ticker = {}
    for e in events:
        key = artist_key_for_event_ticker(e["event_ticker"], MONTHLY_SERIES_TICKER)
        if not key:
            print(f"WAARSCHUWING: onbekend artiest-prefix voor maand-event {e['event_ticker']}")
            continue
        entry = {
            "event_ticker": e["event_ticker"],
            "title": e.get("title"),
            "month": month_of_event(e),
            "close_time": None,
            "brackets": [],
        }
        by_ticker[e["event_ticker"]] = (key, entry)

    for m in fetch_all_markets(MONTHLY_SERIES_TICKER):
        hit = by_ticker.get(m["event_ticker"])
        if not hit:
            continue
        hit[1]["close_time"] = m.get("close_time")
        hit[1]["brackets"].append(bracket_from_market(m))

    for key, entry in by_ticker.values():
        entry["brackets"].sort(key=lambda b: b["floor_strike"] if b["floor_strike"] is not None else 0)
        artists.setdefault(key, {"artist_name": (entry["title"] or "").split(":")[0].strip(), "brackets": []})
        artists[key].setdefault("monthly", []).append(entry)
    for a in artists.values():
        if "monthly" in a:
            a["monthly"].sort(key=lambda x: x["close_time"] or "")


MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6, "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}


def event_end_date(event_ticker):
    """'KXYTVIEWSW-TAY26NOV08' -> '2026-11-08' (laatste dag van de weekmarkt), of None."""
    m = re.search(r"(\d{2})([A-Z]{3})(\d{2})$", event_ticker or "")
    if not m or m.group(2) not in MONTHS:
        return None
    return f"20{m.group(1)}-{MONTHS[m.group(2)]:02d}-{m.group(3)}"


def fetch_daily(artists):
    """Voegt per artiest 'daily' toe: open dag-events (oudste dag eerst). Kalshi zet
    deze niet altijd open (en maar voor een deel van de artiesten)."""
    by_ticker = {}
    for e in fetch_events(DAILY_SERIES_TICKER):
        key = artist_key_for_event_ticker(e["event_ticker"], DAILY_SERIES_TICKER)
        date = event_end_date(e["event_ticker"])
        if not key or not date:
            print(f"WAARSCHUWING: dag-event niet herkend: {e['event_ticker']}")
            continue
        by_ticker[e["event_ticker"]] = (key, {"event_ticker": e["event_ticker"], "title": e.get("title"),
                                              "date": date, "close_time": None, "brackets": []})
    if not by_ticker:
        return 0
    for m in fetch_all_markets(DAILY_SERIES_TICKER):
        hit = by_ticker.get(m["event_ticker"])
        if not hit:
            continue
        hit[1]["close_time"] = m.get("close_time")
        hit[1]["brackets"].append(bracket_from_market(m))
    for key, entry in by_ticker.values():
        entry["brackets"].sort(key=lambda b: b["floor_strike"] if b["floor_strike"] is not None else 0)
        artists.setdefault(key, {"artist_name": (entry["title"] or "").split(":")[0].strip(), "brackets": []})
        artists[key].setdefault("daily", []).append(entry)
    for a in artists.values():
        if "daily" in a:
            a["daily"].sort(key=lambda x: x["date"])
    return len(by_ticker)


def main():
    events = fetch_events()
    markets = fetch_all_markets()

    # Per artiest kunnen op maandag/dinsdag TWEE weekmarkten tegelijk open staan (de
    # vorige week sluit pas dinsdag 10:00 ET, de nieuwe opent maandag). Vroeger
    # werden hun brackets op 1 hoop gegooid (dubbele strikes, prijzen van beide
    # weken door elkaar). Nu per event gescheiden: de nieuwste week is de hoofdmarkt,
    # de vorige (nog open) week staat onder "previous_week".
    by_artist = {}
    for e in events:
        key = artist_key_for_event_ticker(e["event_ticker"])
        if not key:
            print(f"WAARSCHUWING: onbekend artiest-prefix voor event {e['event_ticker']}")
            continue
        by_artist.setdefault(key, {})[e["event_ticker"]] = {
            "artist_name": (e.get("title") or "").split(":")[0].strip(),
            "event_ticker": e["event_ticker"],
            "title": e.get("title"),
            "close_time": None,  # hieronder gevuld vanuit de markets van dit event
            "brackets": [],
        }

    unmatched = 0
    for m in markets:
        key = artist_key_for_event_ticker(m["event_ticker"])
        entry = by_artist.get(key, {}).get(m["event_ticker"]) if key else None
        if not entry:
            unmatched += 1
            continue
        entry["close_time"] = m.get("close_time")
        entry["brackets"].append(bracket_from_market(m))

    artists = {}
    for key, evs in by_artist.items():
        for entry in evs.values():
            entry["brackets"].sort(key=lambda b: b["floor_strike"] if b["floor_strike"] is not None else 0)
        # nieuwste week laatst: sorteren op einddatum uit het ticker (anders op sluittijd)
        ordered = sorted(evs.values(), key=lambda x: (event_end_date(x["event_ticker"]) or "", x["close_time"] or ""))
        latest = dict(ordered[-1])
        if len(ordered) > 1:
            latest["previous_week"] = ordered[-2]
        artists[key] = latest

    fetch_monthly(artists)
    try:
        print(f"{fetch_daily(artists)} open dagmarkten")
    except Exception as exc:  # week- en maandprijzen mogen hier niet op stuklopen
        print(f"WAARSCHUWING: dagmarkten niet opgehaald: {exc}")

    out = {
        "series_ticker": SERIES_TICKER,
        "monthly_series_ticker": MONTHLY_SERIES_TICKER,
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "artists": artists,
    }

    with open(OUT_FILE, "w") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
        f.write("\n")

    total_brackets = sum(len(a["brackets"]) for a in artists.values())
    print(f"{len(artists)} artiesten, {total_brackets} brackets totaal.")
    if unmatched:
        print(f"({unmatched} markt(en) genegeerd, geen bekend artiest-prefix)")


if __name__ == "__main__":
    main()
