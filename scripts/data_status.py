"""
YouTube View Tracker -- data_status.py
Schrijft per artiest een klein bestand data/<artiest>_status.json met de
tijdstippen (unix-minuten) van de metingen uit de laatste 10 dagen, zodat de
pagina (index.html) kan laten zien als er metingen ontbreken -- zonder per
artiest het grote data-bestand te hoeven laden. Bevat ook "roll": per blok van
2 uur de werkelijke toename van de API-teller en wat een rollende verwachting
voorspelde (zie rolling_blocks), waarmee de pagina waarschuwt als YouTube
views lijkt op te sparen of in te halen. Wordt door fetch_views.py na
elke geslaagde run bijgewerkt; blijft een artiest uitvallen, dan blijft het
bestand staan en ziet de pagina aan de oude laatste meting dat er iets mis is.

CLI (eenmalig/handmatig voor alle artiesten):  python3 scripts/data_status.py
"""

import glob
import json
import os
import statistics
from datetime import datetime, timedelta, timezone

KEEP_DAYS = 10


def status_path(data_file):
    return data_file.replace("_data.json", "_status.json")


# --- Rollende verwachting per 2 uur ------------------------------------------
# Verwacht(blok) = verwacht dagtotaal x het aandeel van dat blok in de dag:
#  - dagtotaal: per kloktijdblok de mediaan van de 7 dagen ervoor x een
#    weekdagfactor (hoe die weekdag zich de afgelopen 4 weken verhield tot de 7
#    dagen ervoor), opgeteld over de dag;
#  - verdeling over de dag: die van DEZELFDE weekdag in de afgelopen 4 weken
#    (vrijdag volgt dus het vrijdagpatroon).
# Getoetst (dec 2026, 11.100 blokken): mediaan 5,7% fout per 4 uur, 3% per dag.
# Alleen de kale mediaan van eerdere vrijdagen (zonder niveau van nu) was
# duidelijk slechter (4,4% per dag). Goed genoeg om afwijkingen te signaleren,
# niet om eigen x UCG te vervangen.
SLOT = timedelta(hours=2)
# Een dag loopt van 00:00 tot 00:00 UTC-10 = 10:00 tot 10:00 UTC (zie fetch_views.py).
DAY_START_UTC = 10
PT_OFFSET = timedelta(hours=DAY_START_UTC)
FIRST_SLOT = DAY_START_UTC + 2  # eindtijd (UTC) van het eerste blok van een dag


def _cumulative(log):
    """Aaneengesloten reeksen (tijd, opgetelde delta_hour); een gat > 4 u breekt de reeks."""
    entries = []
    for e in log:
        try:
            t = datetime.strptime(e["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        entries.append((t, e.get("delta_hour")))
    segments, cur, total, prev = [], [], 0, None
    for t, delta in sorted(entries, key=lambda x: x[0]):
        if prev is None or t - prev > timedelta(hours=4) or delta is None:
            if len(cur) > 1:
                segments.append(cur)
            cur, total = [(t, 0)], 0
        else:
            total += delta
            cur.append((t, total))
        prev = t
    if len(cur) > 1:
        segments.append(cur)
    return segments


def _value_at(segments, slot):
    """(reeksnummer, tellerstand) op een heel even uur: de meting vlak erbij
    (cron draait op :01), anders lineair tussen de twee omliggende metingen."""
    for n, seg in enumerate(segments):
        if seg[0][0] - timedelta(minutes=15) > slot or seg[-1][0] + timedelta(minutes=5) < slot:
            continue
        near = min(seg, key=lambda p: abs(p[0] - slot))
        if -timedelta(minutes=5) <= near[0] - slot <= timedelta(minutes=15):
            return n, near[1]
        for (t0, v0), (t1, v1) in zip(seg, seg[1:]):
            if t0 <= slot <= t1:
                return n, v0 + (v1 - v0) * ((slot - t0) / (t1 - t0))
    return None


def _pt_day(slot):
    """Dag (00:00-00:00 UTC-10) waar een blok (aangeduid met zijn eindtijd) in valt."""
    return (slot - PT_OFFSET - timedelta(minutes=1)).date()


def special_days(data_file):
    """Feestdagen ("special_days" in analysis_data.json) als set van dates: afwijkend
    kijkpatroon, dus niet bruikbaar als voorbeeld voor een gewone dag."""
    try:
        with open(os.path.join(os.path.dirname(data_file), "analysis_data.json")) as f:
            return {datetime.strptime(d, "%Y-%m-%d").date() for d in json.load(f).get("special_days", {})}
    except (OSError, ValueError):
        return set()


def rolling_blocks(log, now=None, days=14, special=frozenset()):
    """[[eindtijd blok (unix-minuten), werkelijk, verwacht, laag, hoog, laag7, hoog7], ...] (None
    waar onbekend) voor de laatste `days` dagen (00:00-00:00 UTC-10), inclusief de nog komende
    blokken van vandaag (alleen een verwachting). laag/hoog = de normale spreiding
    Feestdagen (`special`) tellen nergens als voorbeeld mee: in plaats daarvan wordt
    verder teruggekeken tot de vorige gewone dag(en). laag/hoog = de normale spreiding
    van DEZELFDE weekdag: het laagste en hoogste aandeel van dit blok in de dag
    over de afgelopen 4 weken, x het verwachte dagtotaal. laag7/hoog7 = de 2e en
    6e van de 7 dagen ervoor (alle weekdagen), meegeschaald met de verwachting."""
    now = now or datetime.now(timezone.utc)
    segments = _cumulative(log)
    if not segments:
        return []
    start = segments[0][0][0]
    slot = start.replace(hour=start.hour - start.hour % 2, minute=0, second=0, microsecond=0)
    blocks = {}
    while slot <= now + timedelta(minutes=5):
        a, b = _value_at(segments, slot - SLOT), _value_at(segments, slot)
        if a and b and a[0] == b[0]:
            blocks[slot] = b[1] - a[1]
        slot += SLOT

    per_day = {}
    for t, v in blocks.items():
        per_day.setdefault(_pt_day(t), []).append(v)
    day_total = {d: sum(v) for d, v in per_day.items() if len(v) == 12}

    def previous_days(day, n=7, reach=21):
        """De laatste `n` gewone dagen voor `day` (feestdagen overgeslagen)."""
        found = (day - timedelta(days=i) for i in range(1, reach + 1))
        return [d for d in found if d not in special][:n]

    def same_weekdays(day):
        """Dezelfde weekdag in de weken ervoor, zonder feestdagen (kandidaten, nieuwste eerst)."""
        found = (day - timedelta(days=7 * w) for w in range(1, 9))
        return [d for d in found if d not in special]

    def weekday_factor(day):
        ratios = []
        for d in same_weekdays(day)[:4]:
            base = [day_total[x] for x in previous_days(d) if x in day_total]
            if d in day_total and len(base) >= 5:
                ratios.append(day_total[d] / statistics.median(base))
        return statistics.median(ratios) if len(ratios) >= 2 else 1.0

    def expected(t):
        day = _pt_day(t)
        # voor de hele dag dezelfde 7 voorgaande dagen (ook voor blokken die nog komen)
        hist = [blocks.get(t - timedelta(days=(day - d).days)) for d in previous_days(day)]
        hist = sorted(x for x in hist if x is not None)
        if len(hist) < 5:
            return None
        f = weekday_factor(day)
        return statistics.median(hist) * f, hist[1] * f, hist[-2] * f

    def weekday_shape(day):
        """(aandelen, laagste aandelen, hoogste aandelen) per blok van dezelfde weekdag in
        de 4 weken ervoor; de aandelen zijn genormeerd (samen 1). None bij te weinig weken."""
        shares, lows, highs = [], [], []
        for j in range(12):
            vals = []
            for d in same_weekdays(day):
                t = datetime(d.year, d.month, d.day, FIRST_SLOT, tzinfo=timezone.utc) + SLOT * j
                if t in blocks and day_total.get(d):
                    vals.append(blocks[t] / day_total[d])
                if len(vals) == 4:
                    break
            if len(vals) < 3:
                return None
            shares.append(statistics.median(vals))
            lows.append(min(vals))
            highs.append(max(vals))
        total = sum(shares)
        if total <= 0:
            return None
        return [x / total for x in shares], lows, highs

    def expected_by_weekday(t):
        """(verwacht, laag, hoog): dagtotaal uit expected(), verdeeld volgens dezelfde weekdag."""
        base = expected(t)
        if base is None:
            return None
        day = _pt_day(t)
        first = datetime(day.year, day.month, day.day, FIRST_SLOT, tzinfo=timezone.utc)
        parts = [expected(first + SLOT * j) for j in range(12)]
        shape = weekday_shape(day)
        if shape is None or any(p is None for p in parts) or base[0] <= 0:
            return base[0], base[1], base[2], base[1], base[2]
        j = int((t - first) / SLOT)
        total = sum(p[0] for p in parts)
        value = total * shape[0][j]
        scale = value / base[0]
        return value, total * shape[1][j], total * shape[2][j], base[1] * scale, base[2] * scale

    today = (now - PT_OFFSET).date()
    first_day = today - timedelta(days=days - 1)
    t = datetime(first_day.year, first_day.month, first_day.day, FIRST_SLOT, tzinfo=timezone.utc)
    end = datetime(today.year, today.month, today.day, DAY_START_UTC, tzinfo=timezone.utc) + timedelta(days=1)
    out = []
    while t <= end:
        actual, exp = blocks.get(t), expected_by_weekday(t)
        out.append([int(t.timestamp() // 60)] +
                   [None if v is None else int(round(v)) for v in (actual, *(exp or (None,) * 5))])
        t += SLOT
    return out


def write_status(data_file, log):
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=KEEP_DAYS)
    minutes = []
    for e in log:
        try:
            t = datetime.strptime(e["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        if t >= cutoff:
            minutes.append(int(t.timestamp() // 60))
    minutes.sort()
    with open(status_path(data_file), "w") as f:
        try:
            roll = rolling_blocks(log, now, special=special_days(data_file))
        except Exception as exc:  # de meting zelf mag hier nooit op stuklopen
            print(f"rollende verwachting overgeslagen: {exc}")
            roll = []
        json.dump({"updated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "ts": minutes, "roll": roll}, f, separators=(",", ":"))
        f.write("\n")
    return len(minutes)


if __name__ == "__main__":
    for path in sorted(glob.glob("data/*_data.json")):
        if os.path.basename(path).startswith("analysis"):
            continue
        with open(path) as f:
            log = json.load(f).get("log", [])
        print(f"{path}: {write_status(path, log)} metingen")
