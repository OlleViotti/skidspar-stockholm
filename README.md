# Konstsnöspår i Stockholm

Karta över konstsnöspår i Stockholmsområdet med status som uppdateras två gånger om dagen.

- `index.html`: kartsidan (Leaflet + OpenStreetMap)
- `spar.json`: spåren, koordinater och källor att börja söka i
- `status.json`: senaste status, skrivs av skriptet
- `update_status.py`: frågar Claude med webbsökning om varje spår
- `.github/workflows/update.yml`: kör skriptet 06:17 och 15:17 (vintertid)

Lägga till ett spår: lägg en rad i `spar.json` och kör workflowet för hand.

Testa lokalt: `python3 -m http.server` och öppna http://localhost:8000.
