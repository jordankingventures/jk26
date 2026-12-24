"""
YouTube View Tracker — fetch_views.py
Draait via GitHub Actions (getriggerd door cron-job.org, elk uur).
Haalt views op van alle video's van een artiest over meerdere kanalen heen
(hoofdkanaal + het door YouTube/het label auto-gegenereerde "Topic"-kanaal
voor officiële audio, incl. remixen en alternatieve versies -- staat
volledig los van het hoofdkanaal, eigen video-ID's, eigen viewcounters)
en slaat op in <artiest>_data.json.

Gebruik: python fetch_views.py <artiest>   (bv. "taylor" of "drake")
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone

from data_status import write_status

API_KEY = os.environ["YOUTUBE_API_KEY"]
# Daggrens voor "vandaag"/dagtotalen. Per 31 augustus 2026 (00:00 UTC-8, dus
# 2026-08-31T08:00:00Z) omgezet van "echte" (met zomertijd meebewegende)
# Amerikaanse Pacific Time naar een VASTE UTC-8, het hele jaar door. Een
# analyse van de UCG-factor-spreiding over alle 7 artiesten liet zien dat een
# vaste UTC-8 de factor consistent constanter maakt dan PT/PDT (UTC-7 in de
# zomer) -- vermoedelijk gebruikt YouTube's eigen backend intern ook een
# vaste UTC-8. Data van vóór het omslagmoment is nog met de oude PT-grens
# opgebouwd en blijft ongewijzigd staan (zie ook index.html: zoneFor()/
# TZ_CUTOVER_MS, die op hetzelfde moment overschakelt bij het weergeven).
#
# Per 24 december 2026 begint een dag 2 uur later: om 00:00 UTC-10 (= 02:00 UTC-8 = 10:00 UTC),
# dus een vaste offset van -10. Getoetst op sept-dec: views van vlak na
# middernacht horen in Global Charts vooral nog bij de vorige dag. Alle
# dagtotalen vanaf 24 augustus zijn op deze grens herberekend.
DAY_BOUNDARY_TZ = timezone(timedelta(hours=-10))

# Eén set fetch-logica voor alle artiesten; alleen kanalen en bestandsnamen
# verschillen per artiest, zodat een bugfix maar op één plek hoeft.
ARTISTS = {
    "taylor": {
        "channels": [
            {"id": "UCqECaJ8Gagnn7YCbPEzWH6g", "label": "Hoofdkanaal"},
            {"id": "UCPC0L1d253x-KuMNwa05TpA", "label": "Topic"},
        ],
        "data_file":  "data/taylor_data.json",
        "cache_file": "data/taylor_video_ids.json",
    },
    "drake": {
        "channels": [
            {"id": "UCByOQJjav0CUDwxCk-jVNRQ", "label": "Hoofdkanaal"},
            {"id": "UCU6cE7pdJPc6DU2jSrKEsdQ", "label": "Topic"},
        ],
        "data_file":  "data/drake_data.json",
        "cache_file": "data/drake_video_ids.json",
    },
    "wallen": {
        "channels": [
            {"id": "UCzIyoPv6j1MAZpDHKLGP_eA", "label": "Hoofdkanaal"},
            {"id": "UC5xaQ6_dP7EGDmGLzVGZ1Ow", "label": "Topic"},
        ],
        "data_file":  "data/wallen_data.json",
        "cache_file": "data/wallen_video_ids.json",
    },
    "badbunny": {
        "channels": [
            {"id": "UCmBA_wu8xGg1OfOkfW13Q0Q", "label": "Hoofdkanaal"},
            {"id": "UCiY3z8HAGD6BlSNKVn2kSvQ", "label": "Topic"},
        ],
        "data_file":  "data/badbunny_data.json",
        "cache_file": "data/badbunny_video_ids.json",
    },
    "ariana": {
        "channels": [
            {"id": "UC9CoOnJkIBMdeijd9qYoT_g", "label": "Hoofdkanaal"},
            {"id": "UC0076UMUgEng8HORUw_MYHA", "label": "Topic"},
        ],
        "data_file":  "data/ariana_data.json",
        "cache_file": "data/ariana_video_ids.json",
    },
    "youngboy": {
        "channels": [
            {"id": "UClW4jraMKz6Qj69lJf-tODA", "label": "Hoofdkanaal"},
            {"id": "UCR28YDxjDE3ogQROaNdnRbQ", "label": "Topic"},
        ],
        "data_file":  "data/youngboy_data.json",
        "cache_file": "data/youngboy_video_ids.json",
    },
    "bieber": {
        "channels": [
            {"id": "UCIwFjwMjI0y7PDBVEO9-bkQ", "label": "Hoofdkanaal"},
            {"id": "UCGvj8kfUV5Q6lzECIrGY19g", "label": "Topic"},
        ],
        "data_file":  "data/bieber_data.json",
        "cache_file": "data/bieber_video_ids.json",
    },
    # Fase 2 -- toegevoegd 2026-09-07. Draaien op een lagere frequentie dan
    # Fase 1 (via het interval in cron-job.org, niet in dit bestand), om
    # binnen de gedeelde YouTube-API-daglimiet te blijven -- zie de
    # quota-analyse in het gesprek dat tot deze uitbreiding leidde.
    "fuerzaregida": {
        "channels": [
            {"id": "UCFLI6KAjrKRtydD7KqiYvAw", "label": "Hoofdkanaal"},
            {"id": "UC0kxNxFQCK6d2spPz5Sme7Q", "label": "Topic"},
        ],
        "data_file":  "data/fuerzaregida_data.json",
        "cache_file": "data/fuerzaregida_video_ids.json",
    },
    "future": {
        "channels": [
            {"id": "UCSDvKdIQOwTfcyOimSi9oYA", "label": "Hoofdkanaal"},
            {"id": "UC1_liDR4fRFJgH4HoJeV8cw", "label": "Topic"},
        ],
        "data_file":  "data/future_data.json",
        "cache_file": "data/future_video_ids.json",
    },
    "kanye": {
        "channels": [
            {"id": "UCs6eXM7s8Vl5WcECcRHc2qQ", "label": "Hoofdkanaal"},
            {"id": "UCRY5dYsbIN5TylSbd7gVnZg", "label": "Topic"},
        ],
        "data_file":  "data/kanye_data.json",
        "cache_file": "data/kanye_video_ids.json",
    },
    "katseye": {
        "channels": [
            {"id": "UCA61H4fWOMHikLcUFKyQUog", "label": "Hoofdkanaal"},
            {"id": "UCX9kfYB9t0tnd6DYUC2iuKg", "label": "Topic"},
        ],
        "data_file":  "data/katseye_data.json",
        "cache_file": "data/katseye_video_ids.json",
    },
    "kendrick": {
        "channels": [
            {"id": "UC3lBXcrKFnFAFkfVk5WuKcQ", "label": "Hoofdkanaal"},
            {"id": "UCprAFmT0C6O4X0ToEXpeFTQ", "label": "Topic"},
        ],
        "data_file":  "data/kendrick_data.json",
        "cache_file": "data/kendrick_video_ids.json",
    },
    "olivia": {
        "channels": [
            {"id": "UCy3zgWom-5AGypGX_FVTKpg", "label": "Hoofdkanaal"},
            {"id": "UCE5XNpliPM-SmyFEp61tL_g", "label": "Topic"},
        ],
        "data_file":  "data/olivia_data.json",
        "cache_file": "data/olivia_video_ids.json",
    },
    "postmalone": {
        "channels": [
            {"id": "UCeLHszkByNZtPKcaVXOCOQQ", "label": "Hoofdkanaal"},
            {"id": "UCyD3XWRK9ko-izf2nBSFitw", "label": "Topic"},
        ],
        "data_file":  "data/postmalone_data.json",
        "cache_file": "data/postmalone_video_ids.json",
    },
    "tatemcrae": {
        "channels": [
            {"id": "UCQh6LB206jF3JxpCDD-fp5Q", "label": "Hoofdkanaal"},
            {"id": "UCz86IA7ooUetFnUGa_YlsVw", "label": "Topic"},
        ],
        "data_file":  "data/tatemcrae_data.json",
        "cache_file": "data/tatemcrae_video_ids.json",
    },
    "weeknd": {
        "channels": [
            {"id": "UC0WP5P-ufpRfjbNrmOWwLBQ", "label": "Hoofdkanaal"},
            {"id": "UClYV6hHlupm_S_ObS1W-DYw", "label": "Topic"},
        ],
        "data_file":  "data/weeknd_data.json",
        "cache_file": "data/weeknd_video_ids.json",
    },
}

# Worden in __main__ gezet op basis van het artiest-argument.
CHANNELS   = None
DATA_FILE  = None
CACHE_FILE = None


class PlaylistNotFound(Exception):
    """De uploads-playlist van een kanaal bestaat niet (meer) volgens de API."""


RETRY_WAITS = (2, 6)  # seconden tussen de pogingen: 3 pogingen in totaal


def yt_get(endpoint, params):
    """
    GET naar de YouTube Data API met 3 pogingen bij TIJDELIJKE fouten (time-out,
    verbindingsfout, HTTP 5xx/429). Eén hapering mag niet een hele meting kosten
    (voorheen: één time-out = mislukte run = gat van 4 uur in de data). Echte
    fouten (quota 403, 404 playlistNotFound, 400) worden niet herhaald.
    """
    params["key"] = API_KEY
    url = f"https://www.googleapis.com/youtube/v3/{endpoint}?" + urllib.parse.urlencode(params)
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            with urllib.request.urlopen(url, timeout=20) as resp:
                data = json.loads(resp.read())
            break
        except urllib.error.HTTPError as e:
            # De foutmelding van de API zit in de body; zonder deze regel zie je in
            # de Actions-log alleen "HTTP Error 404" en niet wat er echt aan de hand is.
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                body = ""
            print(f"  YouTube API HTTP {e.code} op {endpoint}: {body[:400]}")
            if e.code == 404 and "playlistNotFound" in body:
                raise PlaylistNotFound(params.get("playlistId", "")) from e
            transient = e.code >= 500 or e.code == 429
            if transient and attempt < len(RETRY_WAITS):
                print(f"  tijdelijke fout, nieuwe poging over {RETRY_WAITS[attempt]}s ({attempt + 2}/{len(RETRY_WAITS) + 1})")
                time.sleep(RETRY_WAITS[attempt])
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            if attempt < len(RETRY_WAITS):
                print(f"  netwerkfout op {endpoint} ({e}); nieuwe poging over {RETRY_WAITS[attempt]}s ({attempt + 2}/{len(RETRY_WAITS) + 1})")
                time.sleep(RETRY_WAITS[attempt])
                continue
            raise
    if "error" in data:
        raise RuntimeError(data["error"]["message"])
    return data


def get_channels_info(channel_ids):
    """Eén API-call voor alle kanalen tegelijk (channels.list accepteert een lijst ID's, kost 1 unit)."""
    data = yt_get("channels", {"id": ",".join(channel_ids), "part": "contentDetails,statistics"})
    info = {}
    for item in data["items"]:
        info[item["id"]] = {
            # Kan ontbreken: sinds 31 okt 2026 verdwijnt bij sommige "Topic"-kanalen
            # de uploads-playlist (de API geeft dan playlistNotFound) -- zie
            # get_video_ids().
            "uploads_playlist_id": item["contentDetails"].get("relatedPlaylists", {}).get("uploads"),
            "official_view_count": int(item["statistics"]["viewCount"]),
        }
    return info


def search_recent_video_ids(channel_id, count=50):
    """Nieuwste uploads van een kanaal via search.list (kost 100 units per call,
    dus alleen als noodoplossing voor kanalen zonder bruikbare uploads-playlist)."""
    data = yt_get("search", {"channelId": channel_id, "part": "id", "type": "video", "order": "date", "maxResults": count})
    return [item["id"]["videoId"] for item in data.get("items", []) if item.get("id", {}).get("videoId")]


# Zoeken kost 100 units per call; voor kanalen zonder uploads-playlist doen we dat
# 1x per dag (de eerste run van de nieuwe dag, zie get_video_ids). Meer dan 1x per
# dag voor alle kanalen is afgekeurd (3x = 2.400 units liet te weinig marge).
#
# UITZONDERING rond een release: de Topic-versie van een nieuwe track verschijnt
# vaak uren vóór de dagelijkse zoekactie (vrijdag ~05:00 UTC, zoekactie 08:01
# UTC), en de eerste uren aan views zouden dan niet meetellen (een nieuwe video
# start op zijn huidige stand). Ontdekt de snelle check van het hoofdkanaal een
# nieuwe video (> 60 sec), dan staat er 6 uur lang een "boost" aan en mag dit
# kanaal om de ~100 minuten (dus max 3x per release) opnieuw zoeken. Kost alleen
# quotum op releasemomenten.
BOOST_HOURS = 6
BOOST_MIN_INTERVAL = timedelta(minutes=100)


def _parse_utc(ts):
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def boost_active(cache):
    until = _parse_utc((cache.get("_boost") or {}).get("until"))
    return bool(until and datetime.now(timezone.utc) < until)


def boost_search_due(entry):
    last = _parse_utc(entry.get("searched_at"))
    return last is None or datetime.now(timezone.utc) - last >= BOOST_MIN_INTERVAL


def start_release_boost(cache):
    until = datetime.now(timezone.utc) + timedelta(hours=BOOST_HOURS)
    cache["_boost"] = {"until": until.strftime("%Y-%m-%dT%H:%M:%SZ")}


def ids_without_uploads_playlist(channel_id, cache):
    """
    Terugvaloptie voor een kanaal waarvan de uploads-playlist niet (meer)
    bestaat -- sinds 31 okt 2026 het geval bij de "Topic"-kanalen van een deel
    van de artiesten ("The playlist does not exist" op youtube.com/playlist
    ?list=UU...). Zonder deze terugval crashte het hele script en kwam er voor
    die artiest geen enkele meting meer binnen.
    Werkwijze: de laatst bekende video-ID's van dit kanaal blijven gevolgd (uit de
    cache van de laatste geslaagde volledige scan), aangevuld met de nieuwste
    uploads via search.list (1x per dag, 100 units) zodat een nieuwe track toch
    ontdekt wordt. Mislukt ook dat, dan gaan we door met de bekende ID's.
    """
    ids = list((cache.get(channel_id) or {}).get("ids", []))
    try:
        found = search_recent_video_ids(channel_id)
        known = set(ids)
        new = [v for v in found if v not in known]
        ids += new
        print(f"  [{channel_id}] Geen uploads-playlist; terugval: {len(known)} bekende ID's + {len(new)} nieuw via zoeken")
    except Exception as e:
        print(f"  [{channel_id}] Geen uploads-playlist; zoeken mislukt ({e}) -- verder met {len(ids)} bekende ID's")
    # Cache van vandaag (ook bij een mislukte poging): voorkomt dat een kapotte
    # zoekactie elke run opnieuw (100 units) wordt geprobeerd.
    today = datetime.now(DAY_BOUNDARY_TZ).strftime("%Y-%m-%d")
    cache[channel_id] = {"date": today, "ids": ids, "uploads_missing": True,
                         "searched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    return ids


DEAD_AFTER_DAYS = 3  # een ID dat 3+ dagen achter elkaar niet meer door videos.list terugkomt, geldt als verwijderd/prive


def is_dead(cache, vid):
    first = (cache.get("_missing") or {}).get(vid)
    if not first:
        return False
    today = datetime.now(DAY_BOUNDARY_TZ).date()
    try:
        return (today - datetime.strptime(first, "%Y-%m-%d").date()).days >= DEAD_AFTER_DAYS
    except ValueError:
        return False


def merge_known_ids(channel_id, listed, cache):
    """
    Houd eerder bekende video-ID's gevolgd ook als de uploads-playlist ze niet
    meer noemt. Sinds 1 okt (en vooral 3-5 nov 2026) laat YouTube steeds meer
    video's uit de uploads-playlist van "Topic"-kanalen verdwijnen (bij Taylor
    -1.156, The Weeknd -532, ...) terwijl die video's gewoon blijven bestaan en
    meetellen in Global Charts. Zonder deze samenvoeging verdween hun dagelijkse
    groei uit de eigen counter. Een ID valt pas weg als videos.list het
    DEAD_AFTER_DAYS dagen achter elkaar niet meer teruggeeft (verwijderd/prive).
    """
    listed_set = set(listed)
    prev = (cache.get(channel_id) or {}).get("ids", [])
    kept = [v for v in prev if v not in listed_set and not is_dead(cache, v)]
    if kept:
        print(f"  [{channel_id}] {len(kept)} eerder bekende video's staan niet meer in de playlist -- blijven gevolgd")
    return listed + kept


def get_video_ids(channel_id, uploads_playlist_id, cache):
    """Video-ID's van de uploads-playlist van één kanaal, per kanaal 1x per dag (DAY_BOUNDARY_TZ) gecachet."""
    today = datetime.now(DAY_BOUNDARY_TZ).strftime("%Y-%m-%d")

    cached = cache.get(channel_id)
    if cached and cached.get("date") == today:
        if cached.get("uploads_missing") and boost_active(cache) and boost_search_due(cached):
            print(f"  [{channel_id}] Release gedetecteerd: extra zoekronde naar nieuwe Topic-uploads")
            return ids_without_uploads_playlist(channel_id, cache)
        print(f"  [{channel_id}] Video IDs uit cache: {len(cached['ids'])}")
        return cached["ids"]

    ids, page_token = [], None
    try:
        if not uploads_playlist_id:
            raise PlaylistNotFound(channel_id)
        while True:
            params = {"playlistId": uploads_playlist_id, "part": "contentDetails", "maxResults": 50}
            if page_token:
                params["pageToken"] = page_token
            data = yt_get("playlistItems", params)
            for item in data.get("items", []):
                ids.append(item["contentDetails"]["videoId"])
            page_token = data.get("nextPageToken")
            if not page_token:
                break
    except PlaylistNotFound:
        return ids_without_uploads_playlist(channel_id, cache)  # zet de cache zelf (incl. zoektijdstip)

    ids = merge_known_ids(channel_id, ids, cache)
    cache[channel_id] = {"date": today, "ids": ids}
    print(f"  [{channel_id}] Video IDs opgehaald: {len(ids)}")
    return ids


def get_recent_video_ids(uploads_playlist_id, count=50):
    """
    Lichte check op de nieuwste uploads van één kanaal (kost altijd maar 1
    API-unit, ongeacht 'count' -- playlistItems.list rekent per call, niet
    per resultaat, dus 50 i.p.v. 10 is net zo goedkoop; 50 is ook het
    maximum dat de API toestaat). Draait elke run, los van de dagelijkse
    cache in get_video_ids(), zodat een net-verschenen video (bv. een
    vrijdagochtend-release) binnen het uur ontdekt wordt in plaats van pas
    bij de eerstvolgende dagelijkse full-scan -- tot 24 uur later, waarbij
    zijn hele groei tot dan toe onterecht als "al bestaand" zou worden
    weggebaseline'd.

    Was eerst 10: bij Taylor Swift's albumrelease (24-25 sep 2026, een
    livestream gevolgd door 32 nummers binnen ~4,5 uur) werd de livestream
    daardoor uit de "10 nieuwste" geduwd voordat een run 'm zag, en pas 30-40
    uur later gevonden bij de volgende dagelijkse full-scan. Met 50 blijft
    zo'n release ruim binnen bereik van de lichte check.
    """
    if not uploads_playlist_id:
        return []
    try:
        data = yt_get("playlistItems", {"playlistId": uploads_playlist_id, "part": "contentDetails", "maxResults": count})
    except PlaylistNotFound:
        return []  # zie ids_without_uploads_playlist(): nieuwe uploads worden dan 1x per dag via zoeken gevonden
    return [item["contentDetails"]["videoId"] for item in data.get("items", [])]


ISO8601_DURATION_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def parse_duration_seconds(iso_duration):
    """Zet een ISO 8601-duur (bv. 'PT1M23S') om naar totaal aantal seconden.
    Gebruikt om Shorts (<=60s) te kunnen onderscheiden van echte video's."""
    m = ISO8601_DURATION_RE.match(iso_duration or "")
    if not m:
        return None
    h, mnt, s = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mnt * 60 + s


def get_video_details(ids):
    videos = []
    for i in range(0, len(ids), 50):
        chunk = ids[i:i+50]
        data = yt_get("videos", {"id": ",".join(chunk), "part": "snippet,statistics,contentDetails"})
        for item in data.get("items", []):
            videos.append({
                "id":                 item["id"],
                "title":              item["snippet"]["title"],
                "thumbnail":          item["snippet"].get("thumbnails", {}).get("default", {}).get("url", ""),
                "published_at":       item["snippet"].get("publishedAt", ""),
                "views":              int(item["statistics"].get("viewCount", 0)),
                "duration_seconds":   parse_duration_seconds(item.get("contentDetails", {}).get("duration")),
                "live_broadcast":     item["snippet"].get("liveBroadcastContent", "none"),
            })
    return videos


def is_short(video):
    """Shorts (<=60s) tellen niet mee in de totalen -- geen los 'is dit een
    Short'-veld beschikbaar via de API, dus de duur is het enige betrouwbare
    onderscheid. Onbekende duur (None) wordt niet als Short behandeld."""
    d = video.get("duration_seconds")
    return d is not None and d <= 60


def is_live(video):
    """Actieve of aankomende livestreams (bv. een doorlopend '24/7 STATION'-
    kanaal) tellen niet mee -- hun viewcount is een oplopend kijkersaantal,
    geen dagelijkse videoviews, en kan in een paar dagen tientallen miljoenen
    halen terwijl YouTube's eigen Global Charts dat niet op dezelfde manier
    meetelt (zie de UCG-factor-analyse: Taylor Swift's "The Encore STATION"
    veroorzaakte zo een kunstmatige piek van ~8M op 26 sep 2026). Zodra een
    stream stopt en een gewone afgesloten video wordt (liveBroadcastContent
    "none"), telt hij weer gewoon mee -- met zijn dan-actuele viewcount als
    nieuwe baseline, net als elke net ontdekte video."""
    return video.get("live_broadcast", "none") != "none"


def estimate_midnight_baseline(videos, last_snapshot, today, now_utc):
    """
    Schat de views per video op exact 00:00 (DAY_BOUNDARY_TZ) van `today`.
    Metingen komen onregelmatig binnen (elke ~1-2 uur, soms mislukt een run), dus de
    eerste meting na middernacht ligt meestal al wat na 00:00 en bevat dan groei die
    anders ten onrechte bij 'gisteren' zou horen. We interpoleren lineair tussen de
    laatste meting vóór middernacht (last_snapshot) en de eerste erna (videos/now_utc)
    naar het exacte 00:00-tijdstip.

    Retourneert ook 'prev_day_end_total': een schatting van het totaal op datzelfde
    middernacht-moment, maar dan opgeteld over uitsluitend de video's die de vorige
    dag al zelf volgde (dus zonder de bestaande viewcount van nieuw ontdekte video's
    mee te tellen als groei -- de dagelijkse video-lijst-verversing ontdekt bijna
    elke dag oudere catalogus-video's, of ziet er juist eentje verdwijnen; dat mag
    het dagtotaal van de afgelopen dag niet vervuilen). Video's die inmiddels uit de
    scan zijn verdwenen tellen mee met hun laatst bekende waarde.
    """
    curr_views = {v["id"]: v["views"] for v in videos}

    if not last_snapshot:
        return {"date": today, "views": curr_views, "interpolated": False, "prev_day_end_total": None}

    try:
        prev_ts_utc = datetime.strptime(last_snapshot["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError):
        return {"date": today, "views": curr_views, "interpolated": False, "prev_day_end_total": None}

    midnight_utc = datetime.strptime(today, "%Y-%m-%d").replace(tzinfo=DAY_BOUNDARY_TZ).astimezone(timezone.utc)
    span_seconds = (now_utc - prev_ts_utc).total_seconds()

    if span_seconds <= 0:
        return {"date": today, "views": curr_views, "interpolated": False, "prev_day_end_total": None}

    frac = (midnight_utc - prev_ts_utc).total_seconds() / span_seconds
    frac = max(0.0, min(1.0, frac))  # clamp: bij een gemiste dag of rare gap niet extrapoleren

    prev_views = last_snapshot.get("views", {})
    estimated = {}
    for vid, v_now in curr_views.items():
        v_prev = prev_views.get(vid)
        estimated[vid] = v_now if v_prev is None else round(v_prev + frac * (v_now - v_prev))

    prev_day_end_total = 0
    for vid, v_prev in prev_views.items():
        prev_day_end_total += estimated[vid] if vid in estimated else v_prev

    return {
        "date":               today,
        "views":              estimated,
        "interpolated":       True,
        "gap_minutes":        round(span_seconds / 60, 1),
        "prev_day_end_total": prev_day_end_total,
    }


def apply_pending_correction(day_key, log_entry):
    """
    Optionele, handmatig vastgelegde bijtelling voor een dagtotaal in
    data/<artiest>_corrections.json ({"YYYY-MM-DD": views}), bv. voor de dagen
    waarop video's tijdelijk niet gevolgd werden (zie merge_known_ids). Wordt
    precies 1x toegepast: op het moment dat dit script het dagtotaal van die dag
    definitief afsluit.
    """
    path = DATA_FILE.replace("_data.json", "_corrections.json")
    if not os.path.exists(path):
        return
    try:
        extra = json.loads(open(path).read()).get(day_key)
    except Exception:
        return
    if not extra or "final_day_total" not in log_entry or "final_day_correction" in log_entry:
        return
    log_entry["final_day_total_raw"] = log_entry["final_day_total"]
    log_entry["final_day_correction"] = int(extra)
    log_entry["final_day_total"] = log_entry["final_day_total"] + int(extra)
    print(f"  Correctie toegepast op {day_key}: {int(extra):+,} views")


def save_snapshot(videos, official_total):
    data = {"log": [], "day_baseline": None, "last_snapshot": None, "videos": []}
    if os.path.exists(DATA_FILE):
        try:
            data = json.loads(open(DATA_FILE).read())
        except:
            pass

    # Shorts (<=60s) en actieve livestreams tellen niet mee in de totalen --
    # geen "echte" kijkpiek, zouden de cijfers vervuilen. Blijven wel gewoon
    # zichtbaar in de videolijst (data["videos"] hieronder gebruikt nog
    # altijd de volledige, ongefilterde `videos`-lijst).
    counted = [v for v in videos if not is_short(v) and not is_live(v)]

    pub_total  = sum(v["views"] for v in counted)
    now_utc    = datetime.now(timezone.utc)
    ts         = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    today      = now_utc.astimezone(DAY_BOUNDARY_TZ).strftime("%Y-%m-%d")  # matcht (naar schatting) charts.youtube.com se daggrens
    curr_views = {v["id"]: v["views"] for v in counted}

    # Dag-baseline: reset elke dag op de daggrens (00:00 UTC-10), geschat via interpolatie.
    if not data["day_baseline"] or data["day_baseline"].get("date") != today:
        old_baseline = data["day_baseline"]
        new_baseline = estimate_midnight_baseline(counted, data.get("last_snapshot"), today, now_utc)

        # De zojuist afgesloten dag krijgt met terugwerkende kracht zijn echte,
        # complete dagtotaal op de laatste logregel: inclusief het stukje groei
        # tot middernacht, maar zonder vervuiling door nieuw ontdekte (of net
        # verdwenen) video's. Zo hangt de juistheid niet af van hoe precies de
        # cron rond middernacht getimed is. We bewaren ook het absolute geschatte
        # eindtotaal (en het aantal video's waarover dat gaat) zelf, zodat de
        # 00:00-regel in de UI dat kan tonen zonder de contaminatie van de
        # volgende dag se (grotere of kleinere) videoset.
        if old_baseline and data["log"] and new_baseline.get("prev_day_end_total") is not None:
            old_base_total = sum(old_baseline["views"].values())
            data["log"][0]["final_day_total"] = new_baseline["prev_day_end_total"] - old_base_total
            data["log"][0]["final_day_pub_total"] = new_baseline["prev_day_end_total"]
            data["log"][0]["final_day_video_count"] = len(old_baseline["views"])
            data["log"][0]["final_day_interpolated"] = new_baseline.get("interpolated", False)
            data["log"][0]["final_day_gap_minutes"] = new_baseline.get("gap_minutes")
            apply_pending_correction(old_baseline["date"], data["log"][0])

        data["day_baseline"] = new_baseline

    # Nieuwe video-ID's (net gepubliceerd, of nieuw toegevoegd aan tracking, bv. een extra
    # kanaal) missen nog een baseline-waarde voor vandaag. Zonder aanvulling zou hun
    # volledige bestaande viewcount ten onrechte als "groei vandaag" meetellen. Start ze
    # op hun huidige stand, zodat ze vanaf nu meetellen maar niet met terugwerkende kracht.
    for vid, v_now in curr_views.items():
        if vid not in data["day_baseline"]["views"]:
            data["day_baseline"]["views"][vid] = v_now

    # Omgekeerd geval, midden op de dag (dus los van de dagwissel hierboven):
    # video's die vandaag al meetelden maar nu even niet meer in de scan
    # voorkomen (tijdelijk API-hikje, of een video die net verdwenen is). Hun
    # oude baseline-waarde blijft anders staan terwijl pub_total ze niet meer
    # meetelt -- dan wordt de aftrekking te groot en duikt views_today
    # vals-negatief. Verwijder ze uit de baseline, symmetrisch aan hierboven.
    for vid in list(data["day_baseline"]["views"].keys()):
        if vid not in curr_views:
            del data["day_baseline"]["views"][vid]

    base_total  = sum(data["day_baseline"]["views"].values())
    views_today = pub_total - base_total

    # Zelfde probleem kan delta_hour raken: een video die er sinds de vorige meting
    # nieuw bij kwam, zou anders in één klap als "groei dit uur" meetellen.
    if data["last_snapshot"]:
        prev_views = data["last_snapshot"]["views"]
        prev_total = sum(prev_views.get(vid, v_now) for vid, v_now in curr_views.items())
    else:
        prev_total = None
    delta_hour = pub_total - prev_total if prev_total is not None else None

    # Log entry toevoegen
    data["log"].insert(0, {
        "ts":             ts,
        "official_total": official_total,
        "pub_total":      pub_total,
        "video_count":    len(counted),
        "views_today":    views_today,
        "delta_hour":     delta_hour,
    })
    data["log"] = data["log"][:450]  # ~19 dagen bij uurlijkse runs (was 200, ~8.3 dagen)

    # Laatste snapshot bewaren
    data["last_snapshot"] = {
        "ts":    ts,
        "views": {v["id"]: v["views"] for v in counted},
    }

    # Video lijst opslaan (gesorteerd op views)
    videos.sort(key=lambda v: v["views"], reverse=True)
    data["videos"] = videos

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    print(f"  Opgeslagen in {DATA_FILE}")
    # Klein statusbestand voor de pagina: tijdstippen van de recente metingen,
    # zodat ontbrekende metingen zichtbaar worden (zie scripts/data_status.py).
    write_status(DATA_FILE, data["log"])


if __name__ == "__main__":
    artist_key = sys.argv[1] if len(sys.argv) > 1 else "taylor"
    if artist_key not in ARTISTS:
        raise SystemExit(f"Onbekende artiest '{artist_key}', kies uit: {', '.join(ARTISTS)}")
    artist     = ARTISTS[artist_key]
    CHANNELS   = artist["channels"]
    DATA_FILE  = artist["data_file"]
    CACHE_FILE = artist["cache_file"]

    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Start ({artist_key})")

    channel_ids   = [c["id"] for c in CHANNELS]
    channels_info = get_channels_info(channel_ids)

    cache = {}
    if os.path.exists(CACHE_FILE):
        try:
            cache = json.loads(open(CACHE_FILE).read())
        except Exception:
            cache = {}

    all_ids = []
    id_to_channel = {}
    for c in CHANNELS:
        # Ontbreekt een kanaal in de channels.list-respons (verwijderd/verborgen),
        # dan volgen we alleen zijn bekende video's uit de cache i.p.v. te crashen.
        info = channels_info.get(c["id"]) or {"uploads_playlist_id": None, "official_view_count": 0}
        ids  = get_video_ids(c["id"], info["uploads_playlist_id"], cache)

        # Elke run (niet alleen bij de dagelijkse full-scan) even de nieuwste
        # uploads checken, zodat een video die net live gaat niet tot 24 uur
        # onopgemerkt blijft -- zie get_recent_video_ids().
        recent_ids = get_recent_video_ids(info["uploads_playlist_id"])
        new_ids    = [vid for vid in recent_ids if vid not in ids]
        if new_ids:
            print(f"  [{c['id']}] Nieuw ontdekt via snelle check: {len(new_ids)}")
            # Is er een echte release bij (geen Short)? Dan de Topic-zoekactie 6 uur
            # lang vaker toestaan, zie BOOST_HOURS. Kost 1 unit extra (videos.list).
            try:
                if any(not is_short(v) for v in get_video_details(new_ids)):
                    print(f"  [{c['id']}] Nieuwe video > 60 sec: release-boost voor Topic-zoekactie aan")
                    start_release_boost(cache)
            except Exception as e:
                print(f"  [{c['id']}] Release-check mislukt ({e}) -- geen boost")
            ids = ids + new_ids
            cache[c["id"]]["ids"] = ids  # ook in de dagcache zetten, anders 'nieuw' bij elke volgende run

        all_ids.extend(ids)
        for vid in ids:
            id_to_channel.setdefault(vid, c["label"])  # eerste kanaal in CHANNELS wint bij overlap

    with open(CACHE_FILE, "w") as f:
        json.dump(cache, f)

    # Dedupliceren voor het geval een video-ID toch in meerdere kanalen voorkomt.
    unique_ids = list(dict.fromkeys(all_ids))

    videos = get_video_details(unique_ids)

    # Bijhouden welke bekende ID's videos.list niet meer teruggeeft (verwijderd of
    # prive); na DEAD_AFTER_DAYS dagen vallen ze uit de cache (zie merge_known_ids).
    returned = {v["id"] for v in videos}
    today_key = datetime.now(DAY_BOUNDARY_TZ).strftime("%Y-%m-%d")
    missing = cache.setdefault("_missing", {})
    for vid in unique_ids:
        if vid not in returned:
            missing.setdefault(vid, today_key)
    for vid in list(missing):
        if vid in returned or vid not in unique_ids and is_dead(cache, vid):
            del missing[vid]
    for c in CHANNELS:
        entry = cache.get(c["id"])
        if entry:
            entry["ids"] = [v for v in entry["ids"] if not is_dead(cache, v)]
    with open(CACHE_FILE, "w") as f:
        json.dump(cache, f)

    for v in videos:
        v["channel"] = id_to_channel.get(v["id"], "Onbekend")
    pub_total      = sum(v["views"] for v in videos)
    official_total = sum(info["official_view_count"] for info in channels_info.values())

    print(f"  Officieel totaal (alle kanalen): {official_total:,}")
    print(f"  Publieke video's               : {pub_total:,}")
    print(f"  Aantal video's                 : {len(videos)}")
    save_snapshot(videos, official_total)
    print("[OK]")
