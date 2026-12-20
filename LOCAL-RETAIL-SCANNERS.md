# Händlerprüfung bei duo

Der bestehende GitHub-Workflow `TCG Cloud Watch` liest den Katalog über den
Cloudflare-Worker `tcg-mms-reader`. Der Bot liest den Katalog alle sechs Stunden
und prüft frühestens alle 90 Minuten ein einzelnes Produkt aus der Warteliste.
Ein Katalogtreffer allein löst keine Nachricht aus.

## Wann ein Angebot zählt

Die Produktseite muss genau ein dem Warenkorb-Button zugeordnetes Händlerangebot
enthalten. Der Bot liest dazu die gespeicherten Qwik-Daten der Seite. Produkt-ID,
Titel, Preis und URL müssen zu den strukturierten Produktdaten passen. Für einen
Alarm braucht es außerdem positiven Bestand, einen aktiven Button, eine eindeutige
Versandoption nach Deutschland und einen bestätigten Verkäufer. Der Bot legt
keine Ware in den Warenkorb.

Die Sprache folgt den Produktdaten oder einem geprüften Produktbeleg. Preislimits,
Sprachfilter und der Schutz vor doppelten Meldungen gelten auch für duo.
Ein Abruffehler zählt nicht als Ausverkauf.

## Betrieb

- `python -m tcg_bot --check-config` prüft die Konfiguration.
- `python -m unittest discover -s tests -v` prüft unter anderem die Händlerzuordnung und das Abrufintervall.
- `node cloudflare/mms-reader/test.mjs` prüft die zugelassenen Seiten und den Transport.
- `python -m scripts.check_local_retail` prüft im GitHub-Diagnosejob ein konkretes duo-Angebot ohne Discord-Versand.
