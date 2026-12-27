# Vessel Traffic: Straat van Malakka

Telt vrachtschepen en tankers en raamt het IMF PortWatch-weektotaal waarop Kalshi
`KXMALACCAWEEKLY` afrekent. Staat volledig los van de YouTube-teller.

- `index.html`: de pagina, op `/jk26/vessel/`
- `update.py`: één meting; `model.py`: tellijn en raming; `test_update.py`: tests
- `data.json`: wat de pagina toont; `state.json`: geheugen van de teller. Niet verwijderen,
  want daarin staat de ijking.
- Workflow: `.github/workflows/vessel_traffic.yml`, elk uur. Valt er een run uit, dan haalt
  de volgende tot 3 uur terug in. Draai hem dus minstens elke 3 uur, liefst elk uur.

Optionele secrets: `OPENWATERS_TOKEN` (gratis, hogere limieten) en `VESSEL_USER_AGENT`
(Open Waters vraagt om een app-naam met contactadres). De openbare bestanden bevatten
geen scheepsnamen, scheepsnummers of posities. Het script plaatst geen orders.
