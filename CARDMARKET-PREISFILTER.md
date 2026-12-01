# Kostenlose Cardmarket-Preisprüfung (01.12.2026)

## Aktive, kostenlose Quelle
Die bereits eingebundenen offiziellen Tagesdateien enthalten pro exakter
Cardmarket-Produkt-ID LOW, TREND, AVG1, AVG7 und AVG30.
Quelle: https://news.cardmarket.com/en/Magic/were-making-the-price-guide-and-product-catalogue-available-for-download
Diese Dateien werden einmal täglich veröffentlicht und haben keine vollständigen
Sprach-, Verkäufer-, Zustands-, Versand- oder Checkout-Daten. Keine neue API,
kein Schlüssel, kein Zusatzdienst und keine Erweiterung des Zeitplans nötig.

- Produkt-ID, Edition, Boosteranzahl und Sprache der Händlerware müssen passen.
  Global/Asia Region Legal werden nicht gleichgesetzt.
- LOW ist ein unfiltrierter Tageswert. Liegt der Artikelpreis über LOW, ist
  dies ein Warnsignal, kein Nachweis eines günstigeren gleichsprachigen
  bestellbaren Produkts. Extremwerte und fehlende LOW-Daten werden ausdrücklich
  als ungeklärt markiert und erlauben keine grüne Bewertung.
- Der Filter verhindert Preisalarme bei Angeboten über Trend, aktuell günstigerem
  identischem Händlerangebot oder unzureichendem modelliertem Netto-Puffer.
  Normale Preisalarme werden auch bei einem niedrigeren plausiblen LOW
  unterdrückt; echte Restocks/Preorders können dann als neutrale
  Verfügbarkeitshinweise erscheinen.
- Der eigene bekannte Versand wird eingerechnet. Ohne bestätigten Versand
  keine grüne Preisbewertung. Ist nur der Konkurrenten-Artikelpreis bekannt,
  wird der Endpreis nicht als bestätigt bezeichnet.
- Für Pokémon, One Piece und Naruto (nur sofern exakte passende Preisdaten
  vorhanden sind): Modellbasis = Minimum von Trend und vorhandenen AVG1/7/30.
  Angenommene Cardmarket-Verkaufsgebühr 5 % (https://www.cardmarket.com/de/Magic/Policies/Fees),
  konservative eigene Versand-/Verpackungsreserve 6 EUR, Ziel-Puffer
  mindestens 5 EUR und 10 % des gesamten Einkaufspreises. Dies ist ein
  Modell vor Steuern/weiteren Kosten, keine Gewinnprognose. Keine grüne
  Investment-Einstufung ohne zumindest AVG7 oder AVG30 und bekannten
  Einkaufversand. Positive Kandidaten bleiben WATCH, keine gesicherten BUYs.
- Dragon Ball: keine Resale-Marge verlangt. Preisabstand zum Trend als
  zusätzlicher Orientierungsfilter mindestens 3 EUR und 3 %.
- Die tägliche Discord-Preisliste enthält nur positiv geprüfte Preiskandidaten.
  Intern bleiben aktuelle neutrale/abgelehnte Preisbeobachtungen verfügbar.
  Unterdrückte Alarme werden nicht als zugestellt gespeichert.

## Geprüfte kostenlose Erweiterungen (noch nicht angebunden)
CardStand V2 dokumentiert sprachspezifische LOW-Daten für versiegelte
Pokémon- und One-Piece-Produkte (u.a. EU-Verkäufer). Exakte Verknüpfung über
Cardmarket-Produkt-ID. Kostenlos: 100 Einheiten pro Monat, API-Key erforderlich.
https://cardstand.app/de/developers?api=v2
Für eine eng begrenzte Kandidatenprüfung wäre dies ein sinnvoller Pilot;
für einen vollständigen 5-Minuten-Scanner reicht die Gratisquote nicht.
Dragon Ball ist für diese Sprachdaten nicht dokumentiert, Versand zu einer
konkreten deutschen Adresse ebenfalls nicht. Nicht als Live-Checkout ausgeben.

CardmarketAPI.com wirbt mit einem kostenlosen Tarif von 10 Anfragen/Tag
und language-gefilterten Listings einschließlich Sealed:
https://www.cardmarketapi.com/
Die Dokumentation nennt daneben eine dreitägige kostenlose Testphase:
https://www.cardmarketapi.com/docs
Dauerhaft kostenloser produktiver Zugriff, konkrete Versandkosten und
die Rechte zur Datenweiterverwendung daher nicht als geklärt behandeln.
Keine Integration bis eindeutige Nutzungsbedingungen und reales,
autorisiertes Testresultat vorliegen.

Keine neuen Accounts, API-Keys, Secrets, Webhooks oder bezahlten Dienste
eingerichtet. Keine Umgehung von Cardmarket-Zugriffsbeschränkungen.
