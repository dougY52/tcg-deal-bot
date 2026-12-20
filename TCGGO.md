# TCGGO im TCG Cloud Watch

Die optionale Quelle ergänzt den bestehenden Cardmarket-Tagesexport und Holoskop.
Der Bot fragt über die [TCGGO-Produktsuche](https://www.tcggo.com/api-docs/v1/)
zum Start das 151-Boosterbundle einzeln ab. Danach werden bis zu 20 Cardmarket-IDs
derselben Spielreihe gebündelt. Kürzlich verfügbare Produkte
kommen vor manuell geprüften Zuordnungen und dem restlichen Katalog.

Für beide Abrufe verwendet der Bot den im [TCGGO Playground](https://www.tcggo.com/api-playground)
angezeigten RapidAPI-Pfad `/{game}/products/search`. Bei einem Produkt übergibt er
`cardmarket_id`, bei mehreren Produkten `cardmarket_ids` mit einer kommagetrennten
Liste. Die frühere Sammelabfrage mit dem zusätzlichen Präfix `/v1/tcgapi` lieferte
HTTP 404. Bei Fehlern gibt es keinen zweiten Versuch über eine andere Adresse.

## Einrichtung

1. Im [RapidAPI-Angebot von TCGGO](https://rapidapi.com/tcggopro/api/cardmarket-api-tcg/pricing)
   das aktuelle Freikontingent und mögliche Mehrkosten prüfen. Der Bot geht
   von 100 enthaltenen Anfragen pro Tag aus. Das Kontingent gilt für das
   Abonnement. Andere Apps können es ebenfalls verbrauchen.
2. Den zugehörigen Schlüssel als [Actions-Secret](https://github.com/dougY52/tcg-deal-bot/settings/secrets/actions/new)
   mit dem Namen `TCGGO_RAPIDAPI_KEY` hinterlegen. Den Schlüssel niemals in das
   Repository, einen Chat oder eine Workflow-Eingabe kopieren.
3. Im nächsten normalen Lauf auf `main` den Schritt „Refresh TCGGO comparisons
   from the free allowance“ prüfen. Ohne Schlüssel meldet er `missing_key`.
   Bei Erfolg stehen die Anzahl der angefragten Produkte, Treffer, Sprachpreise
   und EU-UVP im Protokoll. Falls RapidAPI die Kontingentdaten übermittelt,
   enthält der Eintrag `TCGGO attempt` auch `limit` und `remaining`.
   Zum Abschalten das Secret entfernen oder
   `tcggo` in `config/price-comparison.json` auf `false` setzen.

## Abrufgrenzen

Der Bot reserviert jeden Abruf vor dem Versand in `tcggo-usage.json` auf
`bot-state`. Pro 24 Stunden sind höchstens 48 Abrufe mit mindestens 30 Minuten
Abstand möglich. Pro Lauf gibt es höchstens einen Versuch. Der Bot vermeidet
Mehrfachabrufe einer ID am selben Tag und nutzt maximal 36 Stunden alte Daten.

Ein Konflikt beim Speichern der Reservierung verhindert den Abruf. Bei HTTP-Fehlern,
fehlenden oder unerwarteten Kontingentangaben und höchstens zehn verbleibenden
Anfragen pausiert die Quelle 24 Stunden. Auch unterbrochene Läufe belegen einen
Platz im Kontingent. Vor jedem weiteren Abruf müssen die jüngste Reservierung
und das gespeicherte Ergebnis übereinstimmen. Fehlt eines davon, wartet TCGGO
ebenfalls 24 Stunden ab dem letzten bekannten Versuch. Die Händlersuche läuft
währenddessen weiter. Testläufe, erneute Workflow-Versuche und der manuelle
Katalogtest verwenden keinen Schlüssel. Die Grenzen gelten für diesen Bot.
Zugriffe anderer Anwendungen und Tarifänderungen kann der Bot nicht kontrollieren.
Das [RapidAPI-Dashboard](https://rapidapi.com/developer/billing/subscriptions-and-usage)
zeigt den Verbrauch des gesamten Abonnements.

## Preisangaben

- Für Pokémon auf Deutsch zählen nur `lowest_DE` und `lowest_DE_EU_only`.
  Der EU-Filter bestätigt weder Versandkosten noch den Standort Deutschland.
  Das Feld `lang=en` bezeichnet den Katalog und sagt nichts über die Sprache
  der einzelnen Angebote aus.
- Bei One Piece auf Englisch sind nur ausdrücklich ausgewiesene EN-Werte
  für den Sprachvergleich zugelassen. Wenn sie fehlen, kann eine EU-UVP
  dennoch angezeigt werden. Für Dragon Ball bleiben die bisherigen Quellen aktiv.
- Als EU-UVP zählt ausschließlich `msrp.eu.price` in EUR. Der Bot kennzeichnet
  die Drittquelle und verwendet die bisherige Aufschlagsgrenze als Obergrenze.
  Ein niedriger Vergleichswert kann eine grüne Bewertung verhindern.
- Der Bot nutzt keine TCGGO-Shopstatistiken aus kostenpflichtigen Tarifen.
  TCGGO liefert allein weder ein Kaufsignal noch eine Bestandsbestätigung.

Die lokalen Tests in `tests/test_tcggo.py` verwenden die Struktur eines im
[API Playground](https://www.tcggo.com/api-playground) geprüften 151-Boosterbundles
mit Cardmarket-ID 719695. Testpreise fließen nicht in laufende Meldungen ein.
