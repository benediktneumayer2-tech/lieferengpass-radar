# Website

**Stand:** 01.12.2026 · öffentliche Fassung · Generator: `src/stockout_at/site.py` `generate`, Seitendaten in `src/stockout_at/seiten/` (Katalog aller zugelassenen Arzneispezialitäten laut BASG-Register: `seiten/katalog.py`), Grafiken in `src/stockout_at/charts/`, Vorlagen in `src/stockout_at/web/templates/`

## Status

- Die Referenzinstanz läuft unter https://lieferengpass-radar.at. Jeder Tageslauf erzeugt die Website in den Ordner `site/` (nicht in Git).
- Der Anzeigename ist **Lieferengpass-Radar** (`site.SITE_TITLE`).
- Die Gestaltung folgt dem Agent-Unity-Look im Thema Mist, matt.
- 29.11.2026: Favicon „Radarschirm“ (Ring, Leuchtspur des Strahls, ein Echo; Farben der Website): `web/assets/favicon.svg`, dazu `favicon-32.png` als Ersatz und `apple-touch-icon.png` (180 px), verlinkt in `base.html`.
- **Nur BASG-Daten (seit 01.12.2026):** Die Website zeigt Daten des BASG (Liste der Vertriebseinschränkungen, Arzneispezialitätenregister „Medikamente Info Austria“, `mia_asp`) und nie aus der ASP-Liste abgeleitete Packungsdaten (keine ASP-Kurznamen, Packungsgrößen, „lieferbar“, ASP-Zählungen und keine PZN außerhalb der BASG-Liste; Test `test_no_asp_values_on_the_site`). Wo keine Meldung vorliegt, steht „keine Meldung“; die Website beurteilt keine Verfügbarkeit, Statuswörter des BASG stehen unverändert. Modell, Frühwarnliste und Registerhinweise verwenden die ASP-Liste intern unverändert. Den Registerexport ruft nur die Referenzinstanz ab ([Unterschiede](DATENQUELLEN.md#4-unterschiede-zur-referenzinstanz)); ohne ihn entfallen Katalog und Vergleichsgruppen.
- Impressum und Datenschutzerklärung enthalten in dieser Fassung Platzhalter; die Referenzinstanz trägt die ausgefüllten Texte.
- Navigation: Die linke Leiste zeigt die App (Übersicht, Frühwarnung, Überfällig, Woche, Wirkstoffe A–Z) und darunter den einzelnen Punkt **Projekt**. Die Projektseiten sind nur über Reiter erreichbar.

## Seiten

| Pfad | Vorlage | Inhalt |
|---|---|---|
| `/` | `index.html` | App-Startseite: Suchfeld „Arzneimittel suchen (Name, Wirkstoff, Zulassungsnummer oder PZN)“, Lage am Stichtag, Grafik „Vorhersage gegen Meldung“ (F22), Kurzfassung der Frühwarnung, Veränderungen der letzten 7 Tage |
| `/projekt/` | `projekt.html` | Überblick in drei Schritten (Archivieren, Verknüpfen, Prüfen), Prüfstand |
| `/projekt/idee/` | `idee.html` | Problem, Aufbau, Archiv, Beispielpackung, Datenintegrität, Grenzen |
| `/projekt/modell/` | `modell.html` | Modell, Vergleich, Kalibrierung, Reihung, benannte Schwäche, Vorab-Registrierung |
| `/projekt/befunde/` | `befunde.html` | Ergebnisliste aller geprüften Ideen, auch der negativen und unklaren |
| `/projekt/ueber/` | `ueber.html` | Name, Wien, Repository |
| `/packung/<PZN>/` | `package.html` | amtlicher BASG-Eintrag wörtlich („Quelle: BASG, Stand …“), Zeitleiste als SVG mit Textfassung, eigene Auswertung je Episode (Beginn, Ende, Dauer, Verschiebungen), Link zum Wirkstoff („… und gleichwertige zugelassene Arzneispezialitäten“), Meldungen im Ausland, Abschnitt „Prognose“ mit „Noch keine Prognose“ |
| `/wirkstoff/<slug>/` | `substance.html`, `_befund.html` | für jede Wirkstoffkombination der Arzneispezialitäten im BASG-Register: Meldestatus beim BASG je Arzneispezialität (Abschnitt `befund`, Zeilenanker `#z-<Zulassungsnummer>`); bei Wirkstoffen mit Packungen im BASG-Archiv zusätzlich gemeldete Packungen, Arzneispezialitäten gleicher Zusammensetzung wie die heute gemeldeten Packungen (Region `unreported-equivalents`: je Zusammensetzung ein aufklappbarer Block mit den Zahlen im Kopf, nach derselben Regel `katalog.FOLD` zugeklappt wie der Befund; Bezeichnung, Zulassungsnummer, Inhaber, „Einstellung gemeldet“, BASG-Liste heute), Meldungen im Ausland; Hinweis „keine Austauschempfehlung“. Seiten ohne Packung im BASG-Archiv tragen `noindex` |
| `/wirkstoffe/` | `substances.html` | Wirkstoffe A–Z: Suche und ein Feld je Anfangsbuchstabe (Anker `#l-A` … bleiben) |
| `/wirkstoffe/<buchstabe>/` | `substances_letter.html` | Wirkstoffe eines Buchstabens (`a` … `z`, `0-9`) mit zugelassenen Arzneispezialitäten laut BASG-Register / heute aktiv eingeschränkten Packungen |
| `/ueberfaellig/` | `overdue.html` | aktive Meldungen, deren angekündigter Termin vor dem Stichtag liegt |
| `/woche/` | `week.html` | neue und beendete Meldungen der letzten 7 Tage |
| `/fruehwarnung/` | `fruehwarnung.html` | Frühwarnliste (Stufen A/B/C mit bisheriger Trefferquote; je Wirkstoff die Zahl der zugelassenen Arzneispezialitäten und gleiche Inhaber laut BASG-Register), Hinweise aus den BASG-Registern (anderer Inhaber gemeldet: andere Inhaber mit ihrer Zahl zugelassener Arzneispezialitäten laut Register; die Änderung beim Zulassungsinhaber ist ausgeblendet, `site.SITE_HOLDER_CHANGES`, [Unterschiede](DATENQUELLEN.md#4-unterschiede-zur-referenzinstanz)), Lesehilfe |
| `/methodik/` | `method.html` | Methodik (Befund, Zuordnung zum Register mit Trefferquote), Archivabdeckung je Quelle (mit dem Register), Frühwarnung, Quellen und Lizenzen (BASG-Nutzungsbedingungen; ASP-Liste nur als interne Eingabe genannt), Auslandslisten (`site.FOREIGN_SOURCES`) |
| `/impressum/`, `/datenschutz/` | `impressum.html`, `datenschutz.html` | Rechtstexte |
| `/search-index.json` | – | Suchindex für die clientseitige Suche (`katalog.search_index`): Wirkstoffseiten, alle Arzneispezialitäten des Registers mit den PZN ihrer Packungen auf der BASG-Liste, dazu die Packungen des BASG-Archivs ohne Arzneispezialität im Register |
| `/assets/` | `web/assets/` | `style.css`, `search.js`, `befund.js` |

Packungen ohne PZN (alte Dateien) bekommen den Pfad `packung/z-<hash>/` (`site.package_slug`). Wirkstoff-Pfade sind ASCII-Kürzel des normalisierten Namens (`site.substance_slug`).

## Woher die Inhalte kommen

- Meldestatus, Wirkstoffseiten für alle Kombinationen, gleiche Zusammensetzung, Suchindex: `seiten/katalog.py` aus der neuesten Datei des BASG-Arzneispezialitätenregisters im Archiv (`mia_asp`, gelesen mit `rueckblick._csv`; Humanarzneispezialitäten ohne die Kategorie „Apothekeneigene“ und ohne Arzneispezialitäten, deren Inhaber eine Apotheke ist; am 28.11.2026: 16.262) sowie `episodes`, `snapshot_packages` und `snapshots`.
- Zuordnung BASG-Liste → Register über die Zulassungsnummer (`katalog.match_packages`): gleiche Nummer, sonst überlappende EU-Nummernbereiche (`EU/1/08/472/001-010,022` wird ausgeklappt), nur bei genau einem Treffer. Am 28.11.2026: 474 von 475 Zulassungsnummern der heutigen BASG-Liste (die fehlende ist ein Tierarzneimittel), 4.362 von 4.721 Packungen im Archiv.
- Gleiche Zusammensetzung (`katalog.field_strength`, `name_strength`): Grundstoffe wie überall, Stärke aus „Stärke“ und „Einheit Stärke“ (`10/160` + `mg/mg` → `10 mg/160 mg`), Darreichungsform wörtlich. Ist die Stärke leer, wird sie aus der Bezeichnung gelesen, nur wenn diese genau eine Stärke nennt (569 Arzneispezialitäten); sonst Gruppe „Stärke nicht angegeben“ (3.583 = 22 %, vor allem Homöopathika). 7.873 Gruppen, davon 2.025 ohne Stärke.
- Frühwarnliste: Auswahl und Stufen unverändert aus `fruehwarnung.build`; `katalog.early_warning` ersetzt nur die Anzeige (Zahl der Arzneispezialitäten je ATC-Code, Inhabernamen aus dem Register über Inhaberschlüssel oder Zulassungsnummer; Wirkstoffe ohne eigene Seite bekommen Name und Link der Registerseite mit dem ATC-Code). 3 von 517 Inhabertreffern haben keinen Registernamen und entfallen in der Anzeige.
- Lage, überfällige Termine, Woche: `metrics.collect` ([MODELL_UND_BEWERTUNG.md](MODELL_UND_BEWERTUNG.md#2-engpass-episoden-basg)).
- Zeitleisten: `timeline.timeline_svg` (880 px und 300 px breit) und `timeline.events` als Textfassung. Nicht beobachtete Zeiträume (vor dem ersten Sehen, Ende zwischen zwei Schnappschüssen) sind schraffiert.
- Frühwarnliste und Registerhinweise: `fruehwarnung.build` mit Quoten aus `vorlauf.measure` und `data/derived/json/rueckblick.json` ([MODELL_UND_BEWERTUNG.md](MODELL_UND_BEWERTUNG.md#5-frühwarnliste-und-registerhinweise)).
- Archivabdeckung auf der Methodikseite: `status.collect` ohne Kopie.

## Regeln der Darstellung (umgesetzt)

- **Amtlich und eigen getrennt:** amtliche BASG-Felder wörtlich mit Quelle und Stand; abgeleitete Werte mit dem Kennzeichen „Eigene Auswertung“ (`_macros.html` `own()`).
- **Ausgeblendet:** das BASG-Feld `Zulassungsinhaber_Tel` (`site.HIDDEN_FIELDS`, Test `test_no_phone_numbers`) und alle BfArM-Meldungen (`site.HIDDEN_SOURCES`, Test `test_early_warning_hides_bfarm_and_lists_only_unreported`). Nur auf der Website blendet `site.SITE_HIDDEN_SOURCES` außerdem `fimea` aus, für den Fall archivierter finnischer Dateien, die die öffentliche Fassung nicht abruft; Merkmals- und Vorhersageprotokoll nutzen weiter `site.HIDDEN_SOURCES`.
- **Keine Vorhersage für einzelne Wirkstoffe:** Die Z3-Wahrscheinlichkeiten je Wirkstoff stehen nur in den Protokollen. Die Website zeigt sie nur gebündelt in Klassen und Rangbändern.
- **Nüchterne Sprache:** Die Frühwarnliste heißt ausdrücklich „Hinweis … Keine Prognose, keine Bestellempfehlung“.
- **Wortwahl (Entscheidung des Eigentümers, 01.12.2026):** Nichts darf Verfügbarkeit nahelegen, nur weil etwas nicht auf der BASG-Liste steht. Ohne Eintrag steht „keine Meldung“ (früher „nicht gelistet“), „keine Meldung mehr“ für Packungen, die nicht mehr auf der Liste stehen; Spalte „Status laut BASG-Liste“ mit den BASG-Statuswörtern unverändert und dem Hinweis, dass „verfügbar“ die Angabe der BASG-Liste ist und die Website die Verfügbarkeit nicht prüft. Abschnittstitel „Meldestatus beim BASG“ statt „Befund zur Lieferbarkeit“.
- **Meldestatus beim BASG (seit 28.11.2026 als „Befund zur Lieferbarkeit“; seit 01.12.2026 je Arzneispezialität des BASG-Registers):** nur Fakten: heute auf der BASG-Liste stehende Packungen mit PZN und Status wörtlich, bekannte Meldungen aller Packungen (je Packung gezählt) getrennt nach tägliches Archiv (vollständig) und davor (Mindestwert), Meldestreifen über 24 Monate (gelistet / nicht gelistet / kein vollständiger Archivstand, schraffiert, mit Textfassung), „Einstellung des In-Verkehr-Bringens gemeldet“ (BASG, § 21 Abs. 2 AMG), Zahl der Arzneispezialitäten gleicher Zusammensetzung und davon heute nicht gemeldet. Bezeichnung, Zulassungsnummer und Inhaber erscheinen unverändert; in Tabellen steht vom Inhaber der Teil vor dem ersten Komma (Firmenname), der volle Registereintrag mit Anschrift als `title`. Keine Stufenwörter, keine Note, keine Zusammenfassung über Zeilen, keine Vorhersage. Eine Gruppe gleicher Zusammensetzung steht als Ganzes auf der Wirkstoffseite, deren gemeldete Packungen in ihr am häufigsten sind; nur Kombinationen ohne gemeldete Packung bekommen eine neue Seite. Jede Gruppe ist ein aufklappbarer Block (`<details>`) mit eigener Tabelle; Seiten mit mehr als 30 Arzneispezialitäten in mindestens zwei Gruppen (`katalog.FOLD_ROWS`, am 28.11.2026: 86 Seiten) beginnen zugeklappt. Der Kopf einer Gruppe nennt auch zugeklappt die Zahl der heute gemeldeten Arzneispezialitäten (mindestens eine Packung auf der BASG-Liste mit einem anderen Status als „verfügbar“), sodass gemeldet und nicht gemeldet zusammen die Gruppe ergeben. Links auf `#z-…` und `#g-…` öffnen die Gruppe: Chromium von selbst, sonst `assets/befund.js` (beim Laden, bei `hashchange` und bei erneutem Klick); dort auch „Alle Gruppen aufklappen“ für die Suche im Browser. Ohne JavaScript bleiben die Gruppen per Klick aufklappbar. Neben jedem Befund steht die Lesehilfe (Meldepflicht nur für Rezeptpflichtiges; „Keine Meldung“ heißt nicht, dass ein Arzneimittel lieferbar ist).
- **Keine Apotheken:** Arzneispezialitäten von Apotheken (Kategorie „Apothekeneigene“ und Inhaber mit „Apotheke“ im Namen) fehlen im Katalog (`katalog.EXCLUDED_KIND`, `katalog.PHARMACY`); der Prüf-Scan `pruefe.sh` findet sonst Apothekennamen.
- **Reichweite:** keine neuen Packungsseiten, keine `sitemap.xml`; neue Wirkstoffseiten tragen `<meta name="robots" content="noindex">` bis zur Stufe 2.
- **Veraltete Daten:** Liegt der letzte erfolgreiche BASG-Abruf beim Erzeugen mehr als 36 Stunden zurück, erscheint ein Hinweis. Ein kleines Skript in `base.html` prüft dasselbe beim Lesen im Browser.
- **Fußzeile:** Stand der BASG-Liste (`producedOn`), Stichtag, Erzeugungszeit, letzter erfolgreicher BASG-Abruf, Quellen (BASG-Vertriebseinschränkungen, Arzneispezialitätenregister mit Link auf https://medikamente.basg.gv.at/ und die BASG-Nutzungsbedingungen; die ASP-Liste nicht mehr), Haftungshinweis. und die Lizenzen: „Code: Apache-2.0 · Eigene Texte und Auswertungen: CC BY 4.0 · Daten der Quellen: nach deren Bedingungen“ ([Lizenz](README.md#lizenz)).

## Festgeschriebene Darstellung der Startgrafik

Festgelegt am 23.11.2026, vor Beginn der prospektiven Prüfung. Bis zum Bericht zum Go/No-Go am 30.04.2027 ändert sich daran nichts:

- **Horizont:** 8 Wochen, Modell `z3_v0`.
- **Klassen der Vorhersage:** unter 1 %, 1–2 %, 2–4 %, 4–8 %, 8–16 %, ab 16 %, untere Grenze eingeschlossen.
- **Phasen nach dem Tag der Vorhersage, nie zusammengerechnet:** Rückblick 2026 (simuliert), Einlaufphase 21.10.–31.12.2026 (jeder Protokolltag), Prüfung ab 01.01.2027 (nur die Stichtage des Prüfplans, im Kalibrierungsfeld dieselben Fälle wie `modell.bewerten`).
- **95-%-Bereich:** über Wirkstoffe geclustert, auf der Logit-Skala, ohne Zufallszahlen (`live.py`).
- **Zusammenlegen:** Ein Punkt braucht mindestens 30 Wirkstoffe. Kleinere Randklassen werden mit der Nachbarklasse zur Mitte hin zusammengelegt, nie weggelassen.
- **Kein Urteil vor dem 30.04.2027**, kein Vergleich mit der Stufenregel auf der Startseite. Die Grafik bleibt auch stehen, wenn sie schlecht aussieht.

24.11.2026: Beschriftung klarer gemacht (Diagonale als „Ideal: so oft wie vorhergesagt“, die beiden Hälften des Kalibrierungsfelds benannt, Rückblick im Schlüssel als Linie mit Band, Hinweis zum Stand über dem Feld), Inhalt unverändert.

## Datenschutz und Technik

- Statisches HTML, keine Cookies, kein Tracking, keine Analysewerkzeuge, keine Anfragen an Dritte; Schriften, Skripte und Grafiken kommen von der eigenen Seite (Datenschutzseite; Test `test_links_resolve_and_no_external_assets`).
- Die Suche (`search.js`) lädt `search-index.json` beim ersten Gebrauch (Fokus, Eingabe oder `?q=`) und sucht im Browser über Bezeichnung, Wirkstoff, ATC-Code, Inhaber, Zulassungsnummer (Eingabe mit `-` oder `/`, oder eine Zahl ab vier Stellen) und die PZN der Packungen auf der BASG-Liste; die Trefferzeile zeigt die heute gelisteten Packungen mit Status und PZN (Link zur Packungsseite) und führt zur Zeile `#z-…` auf der Wirkstoffseite. Packungen des Archivs ohne Arzneispezialität im Register führen zur Packungsseite. Ohne JavaScript führt das Formular zur A–Z-Liste. Am 28.11.2026: 16.262 Arzneispezialitäten, 359 weitere Packungen, 3.261 Wirkstoffseiten (2.384 neu mit `noindex`), 1,78 MB (gzip 0,39 MB). Aufbau 7,3 s statt 6,0 s, Website 203 MB statt 187 MB.
- Alle Links sind relativ; die Website funktioniert unter jedem Pfad.
- Aufbau in ein Temporärverzeichnis neben `site/`, danach Austausch; ein gescheiterter Lauf hinterlässt keine halbe Website.

## Lokal ansehen

`stockout preview --port 8000` (nur `127.0.0.1`), siehe [BETRIEB.md](BETRIEB.md#preview). Alternativ `site/index.html` direkt im Browser öffnen; die Suche braucht dann je nach Browser einen Webserver, weil sie `search-index.json` per `fetch` lädt (nicht geprüft).

## Tests

`tests/test_site.py` erzeugt die Website aus der echten Datenbank `data/derived/stockout.sqlite` mit Stichtag 17.10.2026 in ein Temporärverzeichnis und prüft: feste Regionen je Seite, Projektseiten nur über Reiter, auflösbare Links ohne externe Ressourcen, keine Telefonnummern, überfällige Zeilen und Suchindex, jede Arzneispezialität des Registers im Suchindex mit einer Zielzeile, die ihre Zulassungsnummer zeigt, jede PZN des BASG-Archivs findbar, keine ASP-Werte (PZN nur von der BASG-Liste, keine ASP-Kurznamen, kein „lieferbar (ASP)“), bisherige Wirkstoffseiten unter ihren alten Pfaden, Befund ohne Stufenwörter und mit Lesehilfe, BfArM ausgeblendet, Registerhinweise. `tests/test_charts.py` und `tests/test_seite_u*.py` prüfen die Grafiken und Seitendaten. Fehlt die Datenbank oder enthält sie keine Auslands- oder ASP-Daten (etwa nach dem BASG-Schnellstart), werden die betroffenen Tests übersprungen.

## Noch offen (geplant)

Anzeige einer Prognose je Wirkstoff nach bestandener Prüfung, wöchentlicher E-Mail-Überblick, offene Datenexporte. BfArM-Einträge erst nach schriftlicher Zustimmung und ohne Kontaktspalten.

