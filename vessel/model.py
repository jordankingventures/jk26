"""Rekenkern van de tellijn. Geen netwerk, geen voorspelling."""
import math
from datetime import timedelta

MAX_GAP_S = 12 * 3600
MAX_KNOTS = 40.0


def project(lat, lon, gate):
    """(afstand langs de vaarroute, afstand dwars erop) t.o.v. de tellijn, in zeemijl."""
    x = (lon - gate[1]) * 60 * math.cos(math.radians(gate[0]))
    y = (lat - gate[0]) * 60
    a = math.radians(gate[2])
    return x * math.sin(a) + y * math.cos(a), x * math.cos(a) - y * math.sin(a)


def find_crossing(p, q, gate, max_gap=MAX_GAP_S):
    """Passage tussen twee posities (t, lat, lon), of None. Geeft (tijd, 'E'|'W')."""
    dt = q[0] - p[0]
    if dt <= 0 or dt > max_gap:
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


def gate_ends(gate):
    """Uiteinden van de tellijn als [[breedte, lengte], [breedte, lengte]]."""
    a = math.radians(gate[2])
    k = 60 * math.cos(math.radians(gate[0]))
    return [[round(gate[0] - z * gate[3] * math.sin(a) / 60, 4),
             round(gate[1] + z * gate[3] * math.cos(a) / k, 4)] for z in (-1, 1)]


def monday(d):
    return d - timedelta(days=d.weekday())
