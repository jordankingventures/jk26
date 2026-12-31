# Vessel Counter

Telt vrachtschepen en tankers in zeestraten en vergelijkt die met de officiële
cijfers van IMF PortWatch, waarop Kalshi afrekent. Er zit bewust geen voorspelling in. Staat volledig los van de YouTube-teller.

- `index.html`: de pagina, op `/jk26/vessel/`
- `straits.py`: de zeestraten, tellijnen en Kalshi-reeksen
- `update.py`: één meting; `model.py`: tellijn; `test_update.py`: tests
- `map.json`: aantallen schepen per kaartvak, laatste 72 uur
- `data.json`: wat de pagina toont; `state.json`: geheugen van de teller. Niet verwijderen,
  want daarin staan de tellingen.
- `history/`: groeit alleen aan, om later te vergelijken met PortWatch. `passages-*`: per doorvaart
  type, lengte (m), diepgang (m), snelheid (knopen) en wel of geen IMO-nummer. `measurements-*`: ontvangst
  per meting. `portwatch.csv`: officiële aantallen per soort; een revisie is een extra regel.
- Workflow: `.github/workflows/vessel_traffic.yml`, elk uur. Valt er een run uit, dan haalt
  de volgende tot 3 uur terug in.

De workflow heeft geen eigen schema: cron-job.org start hem, zoals bij de andere workflows.

Suez, Hormuz en Bab el-Mandeb (`weak` in `straits.py`) hebben te weinig AIS-ontvangst. Daar telt een
schip als het eerst voor en later achter de lijn te zien is; de range volgt er alleen uit PortWatch.
Is PortWatch te druk, dan gebruikt de teller de download van dezelfde dataset of de laatst bekende cijfers.

Optionele secrets: `OPENWATERS_TOKEN` (gratis, hogere limieten) en `VESSEL_USER_AGENT`
(Open Waters vraagt om een app-naam met contactadres). De openbare bestanden bevatten geen
scheepsnamen, scheepsnummers of posities. Het script plaatst geen orders.
