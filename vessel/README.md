# Vessel Counter

Telt vrachtschepen en tankers in zeestraten en vergelijkt die met de officiële
cijfers van IMF PortWatch, waarop Kalshi afrekent. Er zit bewust geen voorspelling in. Staat volledig los van de YouTube-teller.

- `index.html`: de pagina, op `/jk26/vessel/`
- `straits.py`: de zeestraten, tellijnen en Kalshi-reeksen
- `update.py`: één meting; `model.py`: tellijn; `test_update.py`: tests
- `map.json`: aantallen schepen per kaartvak, laatste 72 uur
- `data.json`: wat de pagina toont; `state.json`: geheugen van de teller. Niet verwijderen,
  want daarin staan de tellingen.
- Workflow: `.github/workflows/vessel_traffic.yml`, elk uur. Valt er een run uit, dan haalt
  de volgende tot 3 uur terug in. Gemiste runs staan in het workflow-log op de pagina.

Slaat GitHub vaak runs over, maak dan in cron-job.org een taak voor `vessel_traffic.yml`,
zoals bij de andere workflows. Beide tegelijk mag; er draait er nooit meer dan één.

Suez, Hormuz en Bab el-Mandeb worden niet live geteld: daar is te weinig AIS-ontvangst.

Optionele secrets: `OPENWATERS_TOKEN` (gratis, hogere limieten) en `VESSEL_USER_AGENT`
(Open Waters vraagt om een app-naam met contactadres). De openbare bestanden bevatten geen
scheepsnamen, scheepsnummers of posities. Het script plaatst geen orders.
