"""Rekenkern: tellijn-geometrie en de weekraming. Geen netwerk, geen database."""
import math
import random
import statistics as st
from datetime import timedelta

MAX_GAP_S = 12 * 3600
MAX_KNOTS = 40.0


def project(lat, lon, gate):
    """(afstand langs de vaarroute, afstand dwars erop) t.o.v. de tellijn, in zeemijl."""
    x = (lon - gate[1]) * 60 * math.cos(math.radians(gate[0]))
    y = (lat - gate[0]) * 60
    a = math.radians(gate[2])
    return x * math.sin(a) + y * math.cos(a), x * math.cos(a) - y * math.sin(a)


def find_crossing(p, q, gate):
    """Passage tussen twee posities (t, lat, lon), of None. Geeft (tijd, 'E'|'W')."""
    dt = q[0] - p[0]
    if dt <= 0 or dt > MAX_GAP_S:
        return None
    s0, o0 = project(p[1], p[2], gate)
    s1, o1 = project(q[1], q[2], gate)
    if (s0 < 0) == (s1 < 0):
        return None
    if math.hypot(s1 - s0, o1 - o0) / (dt / 3600) > MAX_KNOTS:
        return None  # GPS-sprong of dubbel gebruikt MMSI
    f = -s0 / (s1 - s0)
    if abs(o0 + f * (o1 - o0)) > gate[3]:
        return None
    return p[0] + f * dt, "E" if s1 > s0 else "W"


def monday(d):
    return d - timedelta(days=d.weekday())


def history_params(pw, weeks=13):
    """Niveau en spreiding uit de PortWatch-historie. pw: {date: totaal}, aaneengesloten.

    Probeert enkele middelingsperiodes en kiest die de laatste weken het best voorspelde.
    """
    last = max(pw)
    best = None
    ends = [last - timedelta(days=6 + 7 * i) for i in range(weeks)]
    totals = {m: [pw[m + timedelta(days=j)] for j in range(7)] for m in ends}
    for window in (14, 28, 56):
        errs = [sum(totals[m]) - 7 * st.mean(pw[m - timedelta(days=j)]
                                             for j in range(8, 8 + window)) for m in ends]
        rmse = math.sqrt(st.mean(e * e for e in errs))
        if best is None or rmse < best[0]:
            best = (rmse, window)
    rmse, window = best
    sd_day = max(0.5, math.sqrt(st.mean(st.variance(v) for v in totals.values())))
    return {"base": st.mean(pw[last - timedelta(days=j)] for j in range(window)),
            "sd_day": sd_day, "week_rmse": rmse, "window": window,
            "sd_level": math.sqrt(max(0.05, (rmse ** 2 - 7 * sd_day ** 2) / 49))}


def simulate_peak(days, hist, n=20000):
    """Kansen op de hoogste dag, met tellingen als Poisson-gamma. days: [int|None].

    Geeft (hoogste dagwaarde per simulatie, aandeel per dag als hoogste; gelijk = gedeeld).
    """
    rng = random.Random(7)
    base, extra = hist["base"], max(1e-6, hist["sd_day"] ** 2 - hist["base"])
    peaks, share = [], [0.0] * len(days)
    for _ in range(n):
        mu = max(0.05, rng.gauss(base, hist["sd_level"]))
        v = [d if d is not None else _poisson(rng, rng.gammavariate(mu * mu / extra, extra / mu))
             for d in days]
        top = max(v)
        peaks.append(top)
        ties = v.count(top)
        for i, x in enumerate(v):
            if x == top:
                share[i] += 1 / ties
    return peaks, [s / n for s in share]


def _poisson(rng, lam):
    limit, k, p = math.exp(-min(lam, 700)), 0, rng.random()
    while p > limit:
        k += 1
        p *= rng.random()
    return k


# Zonder ijking weten we niet hoeveel PortWatch-schepen één AIS-telling waard is.
RATIO_PRIOR, RATIO_PRIOR_SD = 1.0, 0.5
NOISE_PRIOR_N = 5


def calibrate(pairs, noise_prior=15.0):
    """IJkfactor uit dagen waarop we zowel een volledige AIS-telling als PortWatch hebben.

    pairs: [(ais, portwatch)]. Geeft factor, onzekerheid en ruis per dag.
    """
    if not pairs:
        return {"ratio": RATIO_PRIOR, "ratio_sd": RATIO_PRIOR_SD,
                "noise": noise_prior, "days": 0}
    sxx = sum(a * a for a, _ in pairs)
    raw = sum(a * b for a, b in pairs) / sxx if sxx else RATIO_PRIOR
    ss = sum((b - raw * a) ** 2 for a, b in pairs)
    n = len(pairs)
    noise = math.sqrt((ss + NOISE_PRIOR_N * noise_prior ** 2) / (n + NOISE_PRIOR_N))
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
        lo, hi = 0.0, 20000.0
        for _ in range(40):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if 1 - above(mid) < p else (lo, mid)
        return (lo + hi) / 2

    return {"final": False,
            "mean": sum(w * m for w, m, _ in comps) / tot,
            "low": quantile(0.05), "high": quantile(0.95),
            # uitkomst is een geheel getal en 'boven' is strikt groter dan
            "probs": {k: above(k + 0.5) for k in strikes}}
