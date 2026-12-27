"""De zeestraten: tellijn, zoekgebied en bijbehorende Kalshi-reeksen.

gate = (breedte, lengte, vaarrichting in graden, max. afstand dwars op de route in zeemijl).
De lijn ligt waar AIS-ontvangst aan beide kanten is; dat hoeft niet het PortWatch-punt te
zijn. `east`/`west` zijn de namen van de richting mee met / tegen de vaarrichting in.
`cell` is de vakgrootte in graden waarin
de kaart schepen samenvat. Zonder gate is er te weinig ontvangst om te tellen (gemeten op 27 december 2026).
"""

STRAITS = [
    {"id": "malacca", "name": "Malakka", "pw": "chokepoint5", "series": "KXMALACCAWEEKLY",
     "gate": (1.907, 102.166, 128, 40), "box": (1.2, 101.4, 2.75, 102.8),
     "cell": 0.1, "zoom": 8,
     "east": "Singapore", "west": "Klang"},
    {"id": "panama", "name": "Panamakanaal", "pw": "chokepoint2", "series": "KXPANAMAWEEKLY",
     "gate": (9.12, -79.767, 135, 10), "box": (8.0, -80.6, 10.2, -78.8),
     "cell": 0.05, "zoom": 9,
     "east": "Stille Oceaan", "west": "Atlantische Oceaan"},
    {"id": "bosporus", "name": "Bosporus", "pw": "chokepoint3", "series": "KXBOSPORUSWEEKLY",
     "gate": (41.06, 29.05, 25, 5), "box": (40.4, 27.8, 41.9, 30.0),
     "cell": 0.05, "zoom": 10,
     "east": "Zwarte Zee", "west": "Zee van Marmara"},
    {"id": "cape", "name": "Kaap de Goede Hoop", "pw": "chokepoint7",
     "series": "KXGOODHOPEWEEKLY",
     "gate": (-35.0, 19.4, 90, 130), "box": (-37.5, 16.5, -33.5, 22.5),
     "cell": 0.25, "zoom": 6,
     "east": "Indische Oceaan", "west": "Atlantische Oceaan"},
    {"id": "taiwan", "name": "Straat van Taiwan", "pw": "chokepoint11",
     "series": "KXTAIWANSTRAITWEEKLY",
     "gate": (25.0, 120.0, 35, 90), "box": (22.8, 117.5, 27.2, 121.9),
     "cell": 0.2, "zoom": 7,
     "east": "noord", "west": "zuid"},
    {"id": "suez", "name": "Suezkanaal", "pw": "chokepoint1", "series": "KXSUEZWEEKLY",
     "why": "in het kanaal is bijna geen AIS-ontvangst"},
    {"id": "hormuz", "name": "Hormuz", "pw": "chokepoint6", "series": "KXHORMUZWEEKLY",
     "peak": "KXHORMUZPEAK", "max": "KXHORMUZMAX",
     "why": "in de zeestraat is geen AIS-ontvangst en schepen zetten hun zender vaak uit"},
    {"id": "babelmandeb", "name": "Bab el-Mandeb", "pw": "chokepoint4",
     "series": "KXBABELMANDEBWEEKLY", "why": "er is geen AIS-ontvangst"},
]
