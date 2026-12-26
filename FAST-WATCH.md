## Lokale Pokémon-Abholung

Der reguläre Fast Watch prüft die in `local_stores` hinterlegten deutschen Artikel in Rotation. Der Radius beträgt 20 km Luftlinie ab der Ortsmitte von Frankfurt-Nied. Filialkoordinaten sind gerundet. Der Bot vergleicht die ungerundete Entfernung. Er sucht keine beliebigen Händler innerhalb des Kreises.

- BreakTheCase und Elbenwald müssen im Abholbereich derselben Produktseite Name, Adresse und Abholstatus nennen. Die GTIN muss zur geprüften deutschen Ausgabe passen.
- Smyths ist ein zusätzlicher Versuch für Nordwestzentrum, Offenbach und Wallau. Es braucht einen bestätigten Artikelpreis und einen positiven Marktbestand mit passender PLZ und Straße. Bei HTTP 403 pausiert die Quelle sechs Stunden. Beim ersten lokalen Test war dieser Zugriff gesperrt.
- Der Shoppreis darf die pro Artikel hinterlegte TCGCHECK-UVP nicht übersteigen. Die Abholbarkeit ist keine Reservierung. Filialpreis und Bestand können abweichen. Keine Benachrichtigung nur aufgrund von Versandverfügbarkeit.
- Pro regulärem Lauf höchstens sechs Artikelabfragen mit einem gemeinsamen Zeitbudget von 30 Sekunden. In `report.json` nennt `local_stores` die tatsächlich geprüften Produkte, unbekannte Antworten, Pausen und Fehler. Die Häufigkeit hängt vom GitHub-Zeitplan ab.
- Eigene Historie pro Standort und Artikel in `state.json` unter `branch_stock`. Nach einer bestätigten Discord-Zustellung meldet der Bot nur einen günstigeren Preis oder die Rückkehr nach einer expliziten Negativmeldung. Unklare Seiten und Abruffehler ändern den Bestandsstatus nicht. Das Limit für Nachrichten gilt auch hier.
- Zum Erweitern die deutsche Variante, GTIN bzw. Smyths-Artikelnummer und Referenzpreis je Artikel prüfen. Nur bestätigte Filialanschriften mit Koordinaten eintragen. Preisreferenzen sind manuell hinterlegt, Stand 26.12.2026. Rossmann, HIT und budni sind keine aktiven Filialquellen.

Tests ohne Discord mit `python -m unittest discover -s tests -p test_branch_stock.py`.

## Abdeckung pro Lauf (25.10.2026)

Der Fünf-Minuten-Start ist **keine vollständige Bestandsprüfung aller Shops**. Im geprüften Cloud-State lagen 4.325 bekannte Varianten. Die bisherige Auswahl enthielt etwa 76 Varianten; nach Erweiterung waren es im selben State 461 Varianten aus 65 Händlern. Das sind geplante Ziele, keine Zusage erfolgreicher HTTP-/Checkout-Prüfungen.

- Cloud-Browserstart: vorinstallierter Chrome auf `ubuntu-24.04`, Playwright-Pythonpaket mit Pip-Cache und begrenzter Installationsdauer. Kein wiederholtes `apt`-/Chromium-Setup vor jedem Scan; ein echter Browser-/DOM-Starttest bleibt Pflicht. Lokaler Standardbrowser bleibt unverändert.
- Auswahlquoten jetzt `[128, 32, 192, 96, 6, 32]`; bis zu acht unabhängige Händler parallel. Fusion World bleibt zuerst. Pro Host bleiben Anfragen seriell; Robots, Retry-After, Händlerpausen und das 140-Sekunden-Live-Budget gelten weiter.
- Öffentliche Warteschlangen-/Drop-Seiten von Pokémon Center DE, Müller, MediaMarkt und Saturn werden in jedem regulären Scan ausgewählt. Bis zu zwölf fällige Quellen mit vier unabhängigen Hosts parallel; maximal 30 Sekunden insgesamt und zehn Sekunden pro Host. Eine blockierte Seite ist kein bestätigter Queue-Status.
- Bericht `fast_watch.coverage`: aktive bekannte Ziele, tatsächlich versuchte Abrufe, bestätigte Live-Daten, Fehler und nicht versuchte Ziele, zusätzlich pro Händler. `all_confirmed=false` benennt unvollständige Abdeckung ausdrücklich. Auswahl und fehlgeschlagene Abrufe zählen nicht als erfolgreiche Validierung.
- Neue Produkt-/Händler-Discovery bleibt rotierend. duo behält die dokumentierten Gratis-Limits. Pokémon Center hat weiterhin keinen verlässlichen Produktzugriff; ScrapingAnt wird nicht im normalen Scan genutzt.
- Discord-Preisfilter, Sprachprüfung, direkte Bestellbarkeit und Deduplizierung bleiben unverändert. Diese Erweiterung erzeugt keine Statusposts oder Testangebote.

# Fast Watch

Der vorhandene Cloud-Workflow hat `*/5 * * * *` und weiterhin `workflow_dispatch`.
GitHub kann Starts verzögern. Der vorhandene externe Timer ergänzt den Zeitplan.
Die gemeinsame Concurrency-Gruppe verhindert gleichzeitige State-Schreibzugriffe;
ein persistenter Mindestabstand von 240 Sekunden vermeidet doppelte Scans durch beide Trigger.

## Ablauf

1. Persistente `fast_targets` aus vorhandenen Preorder-/Markt-URLs initialisieren.
2. Fusion World zuerst: bis zu 48 Varianten aller erkannten `FB`-Setnummern, einschließlich zukünftiger Sets. Vier FB11-Plätze werden bevorzugt, weitere Ziele rotieren nach letzter Prüfung.
3. Reservierte Plätze: wichtige Preorders 8, Pokémon DE 8, One Piece EN 8, Naruto 6, Masters 4. Ältere, nicht verfügbare Produkte bleiben in der Rotation.
4. Live-Abfragen parallel bei höchstens vier unterschiedlichen Hosts; Varianten eines Hosts nacheinander. Gemeinsames Live-Budget 140 Sekunden, zusätzliche Phasenbudgets verhindern Verdrängung der übrigen TCGs.
5. Qualifizierte Treffer senden und State speichern, bevor langsame Discovery beginnt.
6. Je Lauf bis zu zwölf länger nicht gescannte Händlerkataloge prüfen, frühestens nach 30 Minuten erneut. Bei 58 Händlern wird die gesamte Liste bei regelmäßigen Starts ungefähr alle 25–30 Minuten durchlaufen. Discovery-Budget 80 Sekunden. Neue Produkte kommen in die nächste Live-Prüfung.
7. Alle drei Stunden vier bisher am längsten nicht geprüfte Händlerverzeichniseinträge auf neue Shops prüfen; separate Kandidatenliste `retailer_candidates`. Impressum, Zahlverfahren und Reputation müssen geprüft werden, bevor ein neuer Shop aktiviert wird. Ein Verzeichniseintrag ist keine Vertrauensbestätigung.

**Das ist kein Versprechen, alle Produkte alle fünf Minuten zu prüfen.** Die aktuell bekannten Fusion-World-Ziele passen in das Kontingent; bei mehr als 48, Rate-Limits, langsamen Antworten oder GitHub-Verzögerungen wird verschoben. Die übrigen Watchlists rotieren. Zähler `selected`, `checked`, `deferred` und Ablehnungsgründe stehen im Report.

## Live-Prüfung und Preis

Shopify: frisches Produkt-JSON, exakte verfügbare Variant-ID, aktuelle Währung und passendes aktives Warenkorbformular. WooCommerce: konkrete verfügbare Variation und zugehöriges Formular. Kein Kauf, keine Warenkorbmutation. Nicht unterstützte Checkout-Verfahren werden zurückgehalten; allgemeine HTML-/Marketplace-Scanner bleiben zur Discovery erhalten.

Such-/Katalogpreise sind keine Versandgrundlage. Live-Preis ersetzt alten Preis; Sprach-, Set-, Editions- oder Produkttypkonflikte verhindern den Alert. Waitlist, Notify, Sold-out und nicht verbindliche Backorders qualifizieren nicht.

Im Produktivprofil ist `use_personal_limits` ausgeschaltet. Persönliche Preisziele und die frühere 200-€-Grenze bleiben gespeichert und beeinflussen weder die Suche noch die Preisbewertung. Für Kaufempfehlungen zählen verifizierte Vergleichswerte, Versand und die bisherigen Marktprüfungen.

Bei aktivem `price_change_alerts` meldet der Bot einen niedrigeren Artikelpreis ab einem Cent für dieselbe geprüfte Variante und denselben Händler innerhalb von 30 Tagen. Er vergleicht neue Händler auch mit dem niedrigsten der zuletzt bestätigten Shoppreise je Variante aus den vergangenen 24 Stunden. Lagerware und Vorbestellungen bleiben getrennt. Der Bot kennzeichnet Angebote unter einem Vergleichswert oder der UVP gesondert. Gesamtpreise werden nur bei belegtem Versand verglichen. Eine neutrale Preisinfo kann auch bei zu geringem Wiederverkaufserlös erscheinen.

TCGCHECK liefert derzeit öffentlich nachgeprüfte Daten aus `config/tcgcheck-reviewed.json`. Der direkte Abruf ist nach HTTP 403 deaktiviert. Händlerpreise gelten sechs Stunden und UVP-Angaben 90 Tage. Nur erneut überprüfte Tabellen erhalten ein neues Datum. Der Laufbericht zeigt die verbleibende Abdeckung. Bei datierten Händler- und Herstellerbelegen in den anderen Preislisten erscheinen ab sieben Tagen vor Ablauf die betroffenen Kennungen.

Pokémon nur DE, Dragon Ball/One Piece EN, Naruto DE/EN. Relevante versiegelte Bundles und Tins sind im Fast Watch wieder zugelassen; keine selbst zusammengestellten Stapel, Displaybreaks, Grading-Einzelkarten oder Repack-Angebote. Wachsendes Chaos / Optimale Ordnung: Für reguläre Deal-Empfehlungen gilt weiterhin ein Abschlag von mindestens 20 %. Preisinfos werden getrennt geprüft.

Nicht bestätigter Versand wird als unbekannt ausgewiesen, niemals als kostenlos erfunden. Ein Gesamtpreis erscheint nur bei bekanntem Versand. Automatischer Vergleich von vollständigen Lieferpreisen ist damit noch nicht für jeden Shop möglich.

## State und Discord

Bestehender Branch `bot-state`, bestehendes Secret und bestehende `preorder_products` weiterverwendet. Statusverlauf wird auf 100 Änderungen begrenzt. Erst bestätigte Nichtbestellbarkeit und anschließendes In-stock/Preorder erhöhen die Verfügbarkeitsepisode; Netzwerkfehler zählen nicht als Ausverkauft. Gleiche oder höhere Preise im selben Verfügbarkeitszeitraum lösen keinen erneuten Preisalarm aus. Ein Rückgang unter den zuletzt gemeldeten Preis genügt. Bereits im alten Deal-Watch gesendete Angebote werden bei der Migration berücksichtigt. Unterschiedliche Händler bleiben getrennt. Fehlgeschlagener Discord-Versand wird nicht als zugestellt markiert.

Keine Fundmeldung bedeutet keine Discord-Nachricht. Logs und Reports enthalten Betriebshinweise, nie der Deal-Channel.

## Offene Grenzen

Cardmarket wurde direkt geprüft und antwortet HTTP 403. Ein schonender periodischer Zugriffsversuch bleibt enthalten; es gibt **keine aktive Cardmarket-Seller-/Bestandsvalidierung** und keine Alerts aus dessen Suchmaschinen-Snippets. Keine Schutzumgehung. Auch neue Händler werden nicht ungeprüft automatisch freigeschaltet.

Unbestätigte Sprachen, Herstellerlizenzen neuer Naruto-Produkte, UVPs, Varianten und Versandkosten bleiben offen statt geschätzt. Nicht alle HTML-Shops haben einen unterstützten Live-Checkout-Parser. Die bestehenden Parser werden nicht entfernt.

## Tests

`python -m unittest discover -s tests -v`

Zusätzlich zu den vorhandenen Tests: echter beobachteter OOS→In-stock-Zyklus, Notify→Preorder, gleicher Treffer erneut, Preisrückgang, falscher Indexpreis vs. Live-Preis, Live-Ausverkauft, Sprach-/Setkonflikt, fehlender Preisanker, Pokémon-Ausnahme, fehlgeschlagener Discord-Versand, doppelte Trigger, zukünftige FB-Nummern und reservierte Plätze für andere Franchises. Versandtests benutzen einen Fake-Sender und erzeugen keine Testnachrichten im Discord.
