"""Rekenkern: tellijn-geometrie en de weekraming. Geen netwerk, geen database."""
import math
import statistics as st
from datetime import date, timedelta

# Meetpunt dat IMF PortWatch zelf voor "Malacca Strait" (chokepoint5) opgeeft.
PW_POINT = [1.516954817, 102.6651061]
# Daar is geen AIS-ontvangst. Onze lijn ligt 38 zeemijl noordwestelijker, midden in het
# stuk (circa 65 tot 12 zeemijl voor het PortWatch-punt) waar schepen wel hoorbaar zijn.
GATE_LAT, GATE_LON = 1.907, 102.166
AXIS_DEG = 128.0  # vaarrichting richting Singapore
MAX_OFFSET_NM = 40.0
MAX_GAP_S = 12 * 3600
MAX_KNOTS = 40.0


def project(lat, lon):
    """(afstand langs de vaarroute, afstand dwars erop) t.o.v. de tellijn, in zeemijl.

    Positief = Singapore-kant, negatief = Klang-kant.
    """
    x = (lon - GATE_LON) * 60 * math.cos(math.radians(GATE_LAT))
    y = (lat - GATE_LAT) * 60
    a = math.radians(AXIS_DEG)
    return x * math.sin(a) + y * math.cos(a), x * math.cos(a) - y * math.sin(a)


def gate_line(half_nm=22):
    """Eindpunten van de tellijn als [lat, lon], voor op de kaart."""
    a = math.radians(AXIS_DEG)
    out = []
    for h in (-half_nm, half_nm):
        x, y = h * math.cos(a), -h * math.sin(a)
        out.append([GATE_LAT + y / 60,
                    GATE_LON + x / 60 / math.cos(math.radians(GATE_LAT))])
    return out


def find_crossing(p, q):
    """Passage tussen twee posities (t, lat, lon), of None. Geeft (tijd, 'E'|'W')."""
    dt = q[0] - p[0]
    if dt <= 0 or dt > MAX_GAP_S:
        return None
    s0, o0 = project(p[1], p[2])
    s1, o1 = project(q[1], q[2])
    if (s0 < 0) == (s1 < 0):
        return None
    if math.hypot(s1 - s0, o1 - o0) / (dt / 3600) > MAX_KNOTS:
        return None  # GPS-sprong of dubbel gebruikt MMSI
    f = -s0 / (s1 - s0)
    if abs(o0 + f * (o1 - o0)) > MAX_OFFSET_NM:
        return None
    return p[0] + f * dt, "E" if s1 > s0 else "W"


def monday(d):
    return d - timedelta(days=d.weekday())


def history_params(pw):
    """Niveau en spreiding uit de PortWatch-historie. pw: {date: totaal}."""
    last = max(pw)
    base = st.mean(v for d, v in pw.items() if d > last - timedelta(days=56))
    weeks = {}
    for d, v in pw.items():
        if d > last - timedelta(days=371):
            weeks.setdefault(monday(d), []).append(v)
    weeks = {k: v for k, v in weeks.items() if len(v) == 7}
    sd_day = math.sqrt(st.mean(st.variance(v) for v in weeks.values()))
    # Hoe ver zat 'gemiddelde van de laatste 56 bekende dagen' er per week naast?
    errs = []
    for m, v in weeks.items():
        known = [pw[m - timedelta(days=i)] for i in range(8, 64)
                 if m - timedelta(days=i) in pw]
        if len(known) == 56:
            errs.append(sum(v) - 7 * st.mean(known))
    rmse = math.sqrt(st.mean(e * e for e in errs)) if errs else 80.0
    sd_level = math.sqrt(max(4.0, (rmse ** 2 - 7 * sd_day ** 2) / 49))
    return {"base": base, "sd_day": sd_day, "sd_level": sd_level,
            "week_rmse": rmse, "weeks_tested": len(errs)}


# Zonder ijking weten we niet hoeveel PortWatch-schepen één AIS-telling waard is.
RATIO_PRIOR, RATIO_PRIOR_SD = 1.0, 0.15
NOISE_PRIOR, NOISE_PRIOR_N = 15.0, 5


def calibrate(pairs):
    """IJkfactor uit dagen waarop we zowel een volledige AIS-telling als PortWatch hebben.

    pairs: [(ais, portwatch)]. Geeft factor, onzekerheid en ruis per dag.
    """
    if not pairs:
        return {"ratio": RATIO_PRIOR, "ratio_sd": RATIO_PRIOR_SD,
                "noise": NOISE_PRIOR, "days": 0}
    sxx = sum(a * a for a, _ in pairs)
    raw = sum(a * b for a, b in pairs) / sxx if sxx else RATIO_PRIOR
    ss = sum((b - raw * a) ** 2 for a, b in pairs)
    n = len(pairs)
    noise = math.sqrt((ss + NOISE_PRIOR_N * NOISE_PRIOR ** 2) / (n + NOISE_PRIOR_N))
    prec = 1 / RATIO_PRIOR_SD ** 2 + sxx / noise ** 2
    ratio = (RATIO_PRIOR / RATIO_PRIOR_SD ** 2 + raw * sxx / noise ** 2) / prec
    return {"ratio": ratio, "ratio_sd": math.sqrt(1 / prec), "noise": noise, "days": n}


def _phi(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def forecast(days, hist, cal, strikes=()):
    """Raming van het PortWatch-weektotaal.

    days: 7x {"pw": int|None, "ais": int, "cover": 0..1}. `cover` is het deel van de
    dag waarvoor de AIS-telling volledig is; de rest wordt met historie ingevuld.
    Resultaat is een mengsel van normale verdelingen over niveau en ijkfactor.
    """
    known = sum(d["pw"] for d in days if d["pw"] is not None)
    if all(d["pw"] is not None for d in days):
        return {"final": True, "mean": known, "low": known, "high": known,
                "probs": {k: float(known > k) for k in strikes}}
    v_day, v_noise = hist["sd_day"] ** 2, cal["noise"] ** 2
    grid = [i / 5 for i in range(-20, 21)]
    comps = []
    for zr in grid:
        r = max(0.05, cal["ratio"] + zr * cal["ratio_sd"])
        for zm in grid:
            mu = hist["base"] + zm * hist["sd_level"]
            logw = -(zr * zr + zm * zm) / 2
            m, v = float(known), 0.0
            for d in days:
                if d["pw"] is not None:
                    logw -= (d["pw"] - mu) ** 2 / (2 * v_day)
                    continue
                c = min(1.0, max(0.0, d["cover"]))
                if c > 0.02:
                    pv, nv, obs = c * v_day, c * v_noise, r * d["ais"]
                    logw -= (obs - c * mu) ** 2 / (2 * (pv + nv))
                    logw -= math.log(pv + nv) / 2
                    v += pv * nv / (pv + nv)
                    m += (c * mu * nv + obs * pv) / (pv + nv)
                else:
                    c = 0.0
                m += (1 - c) * mu
                v += (1 - c) * v_day
            comps.append((logw, m, math.sqrt(v)))
    top = max(c[0] for c in comps)
    comps = [(math.exp(w - top), m, s) for w, m, s in comps if w - top > -30]
    tot = sum(c[0] for c in comps)

    def above(x):
        return sum(w * (1 - _phi((x - m) / s)) for w, m, s in comps) / tot

    def quantile(p):
        lo, hi = 0.0, 5000.0
        for _ in range(40):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if 1 - above(mid) < p else (lo, mid)
        return (lo + hi) / 2

    return {"final": False,
            "mean": sum(w * m for w, m, _ in comps) / tot,
            "low": quantile(0.05), "high": quantile(0.95),
            # uitkomst is een geheel getal en 'boven' is strikt groter dan
            "probs": {k: above(k + 0.5) for k in strikes}}
