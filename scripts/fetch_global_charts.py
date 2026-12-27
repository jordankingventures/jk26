"""
YouTube View Tracker — fetch_global_charts.py
Draait via GitHub Actions (1x per dag), net als fetch_views.py.

Haalt per artiest de dagelijkse "Global Charts"-totalen op via de interne
JSON-API die charts.youtube.com zelf gebruikt om de 28-dagen-grafiek op een
artiestpagina te vullen (POST naar youtubei/v1/browse, geen browser of
API-key nodig -- publiek toegankelijk, ontdekt door het netwerkverkeer van
de site zelf te bekijken). Combineert dat met het eigen dagtotaal uit
data/<artiest>_data.json (final_day_total in het log, al bijgehouden door
fetch_views.py) tot de UCG-factor-historie in data/analysis_data.json.

Venster is bewust kort (WINDOW_DAYS): Kalshi resolveert op de eerst
beschikbare Global Charts-waarde voor een dag, niet op een eventuele latere
herziening (Global Charts verwerkt nieuwe-video-views soms 1-2 dagen
vertraagd, zie de UCG-factor-analyse in de Voorspelling-tab). We willen dus
juist de waarde vastleggen zoals die er kort na publicatie uitziet -- niet
oude dagen blijven overschrijven met een later "definitiever" cijfer dat qua
timing niet meer overeenkomt met wanneer de markt al resolvede.

De entity-ID's hieronder zijn Google Knowledge Graph-ID's (/m/... of /g/...),
niet de YouTube-kanaal-ID's uit fetch_views.py -- charts.youtube.com adresseert
artiesten op deze manier. Eenmalig opgezocht en geverifieerd door de
opgehaalde channelId in de API-respons te vergelijken met de bekende
kanaal-ID per artiest.
"""

import json
import os
import statistics
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from data_status import _pt_day, status_path

USER_AGENT = "Mozilla/5.0 (compatible; PersonalViewTracker/1.0)"
WINDOW_DAYS = 2
MAX_CATCHUP_DAYS = 18
ANALYSIS_FILE = "data/analysis_data.json"

# Zelfde vaste dag-grens als fetch_views.py's DAY_BOUNDARY_TZ, zodat een dag
# hier en daar exact hetzelfde blok uren dekt.
DAY_BOUNDARY_TZ = timezone(timedelta(hours=-10))  # dag begint 00:00 UTC-10

# Datums die bewust NOOIT worden opgeslagen in de UCG-factor-historie, met
# reden erbij (die reden wordt ook meegeschreven naar analysis_data.json,
# zodat 'ie zichtbaar blijft voor wie het bestand inspecteert). Twee soorten
# tot nu toe:
#  - eerste (halve) dag dat de eigen counter voor een artiest live stond: de
#    counter mist dan een deel van de dag terwijl Global Charts de hele dag
#    telt, dus de factor is kunstmatig hoog. (Fase 1 begon al voor de
#    historie in analysis_data.json.)
#  - een specifieke bekende datafout: Taylor Swift's "The Life of a Showgirl:
#    The Encore STATION" is een 24/7-livestream die van 24 t/m 27 sep 2026
#    als gewone video werd meegeteld en het dagtotaal met tientallen miljoenen
#    opblies. fetch_views.py's is_live()-filter (28 sep 2026, ~16:55 UTC)
#    sluit 'm sindsdien uit; 27 sep viel volledig VOOR die fix (hele dag met
#    de oude code opgehaald), dus nog steeds besmet. 28 sep zelf is wel
#    schoon: de fix ging midden op de dag live en de baseline-correctie in
#    fetch_views.py (symmetrische verwijdering uit day_baseline zodra een
#    video niet meer in de scan zit) trekt de al opgebouwde ochtend-groei van
#    de livestream er met terugwerkende kracht weer uit -- geverifieerd via
#    een vloeiende views_today-reeks zonder sprong rond het omslagmoment.
#    Niet terug te rekenen naar een gecorrigeerd dagtotaal voor de wel-
#    besmette dagen (geen per-video-snapshots uit het verleden bewaard), dus
#    die dagen worden helemaal niet opgeslagen i.p.v. een geschat cijfer.
EXCLUDED_DATES = {
    **{key: {"2026-09-07": "Eerste (halve) dag dat de eigen counter live stond -- factor kunstmatig hoog."}
       for key in ("fuerzaregida", "future", "kanye", "katseye", "kendrick",
                   "olivia", "postmalone", "tatemcrae", "weeknd")},
    "taylor": {
        d: "Livestream 'The Life of a Showgirl: The Encore STATION' werd als gewone video meegeteld "
           "en blies het dagtotaal kunstmatig op (voor fetch_views.py's is_live()-fix, actief sinds "
           "28 sep 2026 ~16:55 UTC)."
        for d in ("2026-09-24", "2026-09-25", "2026-09-26", "2026-09-27")
    },
}

# Uitval van het ophalen van de eigen views (31 okt 2026): bij deze artiesten
# ontbrak de uploads-playlist van het Topic-kanaal en crashte fetch_views.py
# (zie ids_without_uploads_playlist). De eerste run na de uitval schrijft de
# hele groei over het gat op de laatste, afgebroken dag -- die dagtotalen
# kloppen dus niet.
_GAT = "Gat in de eigen counter door uitval van fetch_views.py (31 okt 2026)."
for _key, _dates in {"ariana": ("2026-10-30", "2026-10-31"), "kanye": ("2026-10-30", "2026-10-31"),
                     "drake": ("2026-10-31",), "badbunny": ("2026-10-31",), "bieber": ("2026-10-31",),
                     "fuerzaregida": ("2026-10-31",), "katseye": ("2026-10-31",), "kendrick": ("2026-10-31",)}.items():
    EXCLUDED_DATES.setdefault(_key, {}).update({_d: _GAT for _d in _dates})

# 3-5 nov 2026: YouTube liet in een paar dagen honderden video's uit de uploads-
# playlist van de "Topic"-kanalen verdwijnen (Taylor -1.156, The Weeknd -532, ...);
# fetch_views.py volgde die video's toen niet meer, dus de eigen counter
# onderschatte deze dagen (de video's bestaan nog en tellen in Global Charts wel
# mee). Hersteld in fetch_views.py (merge_known_ids) op 5 nov; de dagen
# ervoor/erna zijn niet betrouwbaar.
_TOPIC_GAT = "Eigen counter te laag: Topic-video's waren tijdelijk uit de tracking verdwenen (3-5 nov 2026)."
# De dagtotalen van 3 en 4 nov zijn achteraf bijgeteld (final_day_correction in het
# log) en komen met Global Charts weer op de normale factor uit (gem. afwijking
# 2,7% i.p.v. 15,8%); die dagen doen weer mee. 5 nov blijft uit: dat is nog te
# grof gecorrigeerd (factor ~3% te hoog).
for _key in ("taylor", "wallen", "youngboy", "future", "olivia", "postmalone", "tatemcrae", "weeknd"):
    EXCLUDED_DATES.setdefault(_key, {}).update({_d: _TOPIC_GAT for _d in ("2026-11-05",)})

# Deel 2 van dezelfde uitval: video's die vanaf 31 okt uit de Topic-playlist
# verdwenen (Drake, Kendrick, Bad Bunny, Fuerza Regida, KATSEYE) -- hun eigen
# counter was tot het herstel op 5 nov te laag (Drake/Kendrick bijgeteld in
# fetch_views' log, de andere drie niet). Niet bruikbaar voor de UCG-factor.
_TOPIC_GAT2 = "Eigen counter te laag: Topic-video's waren niet gevolgd (31 okt - 5 nov 2026)."
for _key in ("drake", "kendrick"):  # bijgeteld; 3 en 4 nov kloppen weer (zie hierboven)
    EXCLUDED_DATES.setdefault(_key, {}).update({_d: _TOPIC_GAT2 for _d in ("2026-11-01", "2026-11-02", "2026-11-05")})
for _key in ("badbunny", "fuerzaregida", "katseye"):  # niet gecorrigeerd
    EXCLUDED_DATES.setdefault(_key, {}).update({_d: _TOPIC_GAT2 for _d in ("2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05")})

ARTISTS = {
    "taylor":      {"entity_id": "/m/0dl567",     "data_file": "data/taylor_data.json"},
    "drake":        {"entity_id": "/m/05mt_q",     "data_file": "data/drake_data.json"},
    "wallen":       {"entity_id": "/g/11g7ntnqs5", "data_file": "data/wallen_data.json"},
    "badbunny":     {"entity_id": "/g/11gdq15782", "data_file": "data/badbunny_data.json"},
    "ariana":       {"entity_id": "/m/09gkdy4",    "data_file": "data/ariana_data.json"},
    "youngboy":     {"entity_id": "/g/11g9nh3b7y", "data_file": "data/youngboy_data.json"},
    "bieber":       {"entity_id": "/m/06w2sn5",    "data_file": "data/bieber_data.json"},
    "fuerzaregida": {"entity_id": "/g/11fy19q209", "data_file": "data/fuerzaregida_data.json"},
    "future":       {"entity_id": "/m/0hhwdgn",    "data_file": "data/future_data.json"},
    "kanye":        {"entity_id": "/m/02l840",     "data_file": "data/kanye_data.json"},
    "katseye":      {"entity_id": "/g/11vj6xh7_6", "data_file": "data/katseye_data.json"},
    "kendrick":     {"entity_id": "/m/0g9x698",    "data_file": "data/kendrick_data.json"},
    "olivia":       {"entity_id": "/g/11j0_8y5xw", "data_file": "data/olivia_data.json"},
    "postmalone":   {"entity_id": "/g/11bw82cs0m", "data_file": "data/postmalone_data.json"},
    "tatemcrae":    {"entity_id": "/g/11cs4tyyr8", "data_file": "data/tatemcrae_data.json"},
    "weeknd":       {"entity_id": "/m/0gjdn4c",    "data_file": "data/weeknd_data.json"},
}


def fetch_daily_views(entity_id, start_date, end_date):
    """{datum: viewCount} voor [start_date, end_date] via charts.youtube.com's interne browse-API."""
    body = {
        "context": {
            "client": {
                "clientName": "WEB_MUSIC_ANALYTICS",
                "clientVersion": "2.0",
                "hl": "en",
                "gl": "US",
                "experimentIds": [],
                "experimentsToken": "",
                "theme": "MUSIC",
            }
        },
        "browseId": "FEmusic_analytics_insights_artist",
        "query": (
            "perspective=ARTIST&entity_params_entity=ARTIST"
            f"&artist_params_id={urllib.parse.quote(entity_id, safe='')}"
            f"&date_params_start_time={start_date}T00:00:00Z"
            f"&date_params_end_time={end_date}T00:00:00Z"
            "&date_params_interval=DAY"
        ),
    }
    req = urllib.request.Request(
        "https://charts.youtube.com/youtubei/v1/browse?alt=json",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read())
    content = data["contents"]["sectionListRenderer"]["contents"][0]["musicAnalyticsSectionRenderer"]["content"]
    date_views = content.get("dates", [{}])[0].get("dateViews", [])
    return {d["date"]: int(d["viewCount"]) for d in date_views}


def own_counter_by_date(data_file):
    """Datum (UTC-10) -> definitief dagtotaal, uit het log dat fetch_views.py bijhoudt."""
    if not os.path.exists(data_file):
        return {}
    data = json.loads(open(data_file).read())
    result = {}
    for entry in data.get("log", []):
        total = entry.get("final_day_total")
        if total is None:
            continue
        ts = datetime.strptime(entry["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        date_key = ts.astimezone(DAY_BOUNDARY_TZ).strftime("%Y-%m-%d")
        result[date_key] = total
    return result


def floor1000(n):
    return (n // 1000) * 1000


def merge_artist(analysis, key, info, gc_by_date, fresh_from=None):
    """Voegt {datum: GC-waarde} voor een artiest samen met de bestaande punten in
    `analysis`. Datums vanaf `fresh_from` (het gebruikelijke 2-dagen-venster) zijn
    "vers": die worden bijgewerkt en gewoon opgeslagen. Oudere datums worden alleen
    AANGEVULD als ze nog ontbreken (bestaande punten blijven als eerst-beschikbare
    waarde staan) en krijgen "backfill": true, omdat ze later zijn opgehaald en dus
    mogelijk al door YouTube herzien zijn (zie ook backfill_global_charts.py, dat
    fresh_from=None gebruikt: alles is dan backfill).
    Retourneert (aantal toegevoegd/bijgewerkt, totaal aantal punten)."""
    counter_by_date = own_counter_by_date(info["data_file"])
    existing_points = analysis["ucg_factor"].get(key, {}).get("points", [])
    excluded = EXCLUDED_DATES.get(key, {})
    points_by_date = {p["date"]: p for p in existing_points}
    for d in excluded:
        points_by_date.pop(d, None)

    # Alle officiele Global Charts-waarden bewaren, ook die van dagen die niet in de
    # UCG-factor-historie meedoen (uitgesloten of zonder betrouwbare eigen counter):
    # de officiele cijfers zelf kloppen wel, en de pagina toont ze in "Deze week
    # bekend & voorspeld" en gebruikt ze voor de Kalshi-maandrange.
    official = analysis.setdefault("official", {}).setdefault(key, {})
    for date, gc_raw in gc_by_date.items():
        if date not in official or (fresh_from is not None and date >= fresh_from):
            official[date] = floor1000(gc_raw)
    analysis["official"][key] = dict(sorted(official.items()))

    updated = 0
    for date, gc_raw in gc_by_date.items():
        if date in excluded:
            continue
        fresh = fresh_from is not None and date >= fresh_from
        if not fresh and date in points_by_date:
            continue
        counter_raw = counter_by_date.get(date)
        if counter_raw is None:
            continue  # eigen counter heeft deze dag nog niet afgesloten
        gc = floor1000(gc_raw)
        counter = floor1000(counter_raw)
        if counter == 0:
            continue
        point = {
            "date": date,
            "own_counter": counter,
            "global_charts": gc,
            "factor": gc / counter,
        }
        if not fresh:
            point["backfill"] = True
        points_by_date[date] = point
        updated += 1

    points = sorted(points_by_date.values(), key=lambda p: p["date"])
    factors = [p["factor"] for p in points]
    analysis["ucg_factor"][key] = {
        **analysis["ucg_factor"].get(key, {}),  # overige velden (bv. points_old_boundary) behouden
        "points": points,
        "min": min(factors) if factors else None,
        "max": max(factors) if factors else None,
        "avg": sum(factors) / len(factors) if factors else None,
        "excluded_dates": excluded,
    }
    return updated, len(points)


# Verstoorde dagen: de publieke teller liep platformbreed achter of haalde in
# (mediaan over de artiesten van werkelijk/verwacht - 1 over een hele dag (00:00-00:00 UTC-10),
# zelfde definitie als "Alle artiesten" in het tabblad Pattern). Op zo'n dag
# klopt eigen counter x UCG niet, dus telt hij niet mee in de UCG-factorrange.
DISTURBED_DEV = 0.05          # zelfde grens als in index.html
DISTURBED_MIN_ARTISTS = 7     # zelfde als ROLL_MIN_ARTISTS in index.html
DISTURBED_RECHECK_DAYS = 9    # oudere dagen blijven staan zoals ze zijn


def platform_deviations(rolls):
    """{datum: mediane dagafwijking} uit een reeks "roll"-lijsten (1 per artiest)."""
    per_day = {}
    for roll in rolls:
        days = {}
        for row in roll:
            slot, actual, expected = row[:3]
            if actual is None or not expected:
                continue
            day = _pt_day(datetime.fromtimestamp(slot * 60, timezone.utc)).isoformat()
            days.setdefault(day, []).append((actual, expected))
        for day, blocks in days.items():
            if len(blocks) == 12:  # alleen volledig gemeten dagen
                per_day.setdefault(day, []).append(sum(a for a, _ in blocks) / sum(e for _, e in blocks) - 1)
    return {day: statistics.median(devs) for day, devs in per_day.items() if len(devs) >= DISTURBED_MIN_ARTISTS}


def update_disturbed_days(analysis):
    """Legt verstoorde dagen vast in analysis["disturbed_days"]; de statusbestanden
    bewaren maar 2 weken, dus zonder dit zou een oude verstoorde dag later weer
    stilletjes meetellen."""
    rolls = []
    for info in ARTISTS.values():
        try:
            with open(status_path(info["data_file"])) as f:
                rolls.append(json.load(f).get("roll", []))
        except (OSError, ValueError):
            continue
    disturbed = analysis.get("disturbed_days", {})
    oldest = (datetime.now(timezone.utc) - timedelta(days=DISTURBED_RECHECK_DAYS)).strftime("%Y-%m-%d")
    for day, dev in platform_deviations(rolls).items():
        if day < oldest:
            continue
        if abs(dev) > DISTURBED_DEV:
            disturbed[day] = round(dev, 4)
        else:
            disturbed.pop(day, None)
    # Feestdagen ("special_days") hebben een ander kijkpatroon, geen tellerfout.
    for day in analysis.get("special_days", {}):
        disturbed.pop(day, None)
    analysis["disturbed_days"] = dict(sorted(disturbed.items()))


def main():
    analysis = json.loads(open(ANALYSIS_FILE).read()) if os.path.exists(ANALYSIS_FILE) else {"note": "", "ucg_factor": {}}
    analysis.setdefault("ucg_factor", {})

    now = datetime.now(timezone.utc)
    end_date = now.strftime("%Y-%m-%d")
    fresh_from = (now - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    # Oudste datum waarvoor de eigen counter nog een afgesloten dagtotaal in het
    # log heeft (het log houdt ~19 dagen bij) -- verder terug heeft ophalen geen zin.
    earliest = (now - timedelta(days=MAX_CATCHUP_DAYS)).strftime("%Y-%m-%d")

    for key, info in ARTISTS.items():
        # Venster loopt vanaf het gebruikelijke 2-dagen-venster, maar zo nodig
        # verder terug tot de laatst opgeslagen dag, zodat een periode zonder
        # geslaagde run (bv. HTTP 429) zichzelf herstelt zodra het weer werkt.
        stored = analysis["ucg_factor"].get(key, {}).get("points", [])
        last_date = stored[-1]["date"] if stored else None
        start_date = min(fresh_from, last_date) if last_date else fresh_from
        start_date = max(start_date, earliest)
        print(f"[{key}] Global Charts ophalen ({start_date} t/m {end_date})...")
        try:
            gc_by_date = fetch_daily_views(info["entity_id"], start_date, end_date)
        except urllib.error.HTTPError as e:
            print(f"  FOUT: HTTP {e.code} -- {e.read()[:300]}")
            continue
        except Exception as e:
            print(f"  FOUT: {e}")
            continue

        updated, total = merge_artist(analysis, key, info, gc_by_date, fresh_from=fresh_from)
        print(f"  {updated} dagen bijgewerkt binnen het venster, {total} dagen totaal.")

    analysis["note"] = (
        "UCG-factor-historie automatisch bijgehouden door scripts/fetch_global_charts.py "
        "(GitHub Actions, dagelijks): eigen counter (data/<artiest>_data.json) vs. YouTube "
        "Global Charts (interne JSON-API van charts.youtube.com), per dag per artiest. Elke "
        f"run werkt de laatste {WINDOW_DAYS} dagen bij (de eerst beschikbare "
        "Global Charts-waarde -- dezelfde waarde waarop Kalshi resolveert), en laat oudere "
        "dagen ongemoeid zodat een latere Global Charts-herziening niet met terugwerkende "
        "kracht wordt overgenomen. Ontbreken er dagen (bv. na mislukte runs), dan haalt een "
        "run die zelf verder terug tot de laatst opgeslagen dag en markeert die aangevulde "
        "dagen met backfill=true."
    )

    update_disturbed_days(analysis)

    with open(ANALYSIS_FILE, "w") as f:
        json.dump(analysis, f, indent=2, ensure_ascii=False)
        f.write("\n")


if __name__ == "__main__":
    main()
