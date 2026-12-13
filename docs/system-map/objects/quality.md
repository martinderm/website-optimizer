---
type: object
cluster: quality
universe: live
status: verified
entity: scripts/tests/
verified_at: 2026-12-13
revision: 29b90147f660eef5f0a80b7cc8592983511ab98b
---

# Qualität

313 Tests, Standardbibliothek `unittest`, kein Runner nötig.

## Why this shape
Der Authoring Guide verbietet pip-Abhängigkeiten; ein Test-Runner wie pytest wäre
eine. `unittest` ist im Standard und läuft überall dort, wo Python läuft.

Die bemerkenswerteste Eigenschaft dieser Karte ist nicht ein Test, sondern deren
Lebenszyklus: `test_parity.py` vergleicht beide Implementierungen und **schaltet
sich selbst ab**, sobald der Vorgänger gelöscht ist. Ein Paritätstest, der eine
gelöschte Datei braucht, wäre nach der Migration ein dauerhaft roter Test — also
kein Wegweiser, sondern Lärm.

## Shape
`scripts/tests/test_page.py` — Extraktion, JSON-LD-`@graph`, und die
Negativprobe: dass die `Page` keinen Fließtext enthält (D13 als Test, nicht als
Kommentar).
`test_on_page.py` — jede Regel feuert und schweigt im richtigen Fall.
`test_parity.py` — führt Original und Port über dasselbe Fixture-Verzeichnis
und vergleicht `(page, severity, message)`-Tripel; überspringbar.
`test_contracts.py` — Envelope, Schema-Validator (`if`/`then`, Union-Typen,
`additionalProperties`), Receipt, atomare Schreibvorgänge, Evidence-Append-only.
`test_config.py` — TOML-Ebenen, Fehlermeldungen, Klassifikationseskalation.
`test_redirects.py` — Parser für alle vier Dateitypen und die Ableitung der
Befunde, ohne Netz.
`test_crawler_files.py` — robots.txt, Sitemap und llms.txt; der Live-Pfad läuft
gegen einen gefälschten `_request` statt gegen das Netz, inklusive 403/1010,
konfigurierter Crawler und `Content-Signal`.
`test_images_schema.py` — Bildregeln und JSON-LD, plus zwei Grenztests: `alt`
gehört `on-page`, und `schema` prüft Struktur statt Vokabular.

Fixture: `scripts/tests/fixtures/site/public/` — drei Seiten, eine mit genau
vier erwarteten Befunden, eine makellose, eine 404.

Parität wurde zusätzlich auf einer echten Site mit 173 Seiten geprüft: 0 Befunde
verloren, 0 erfunden.

**Zwei Bugs fand kein Test, sondern der Lauf gegen die echten Daten.** Der
JSON-LD-Block-Regex verlangte Anführungszeichen um den `type`-Attribut; der
minifizierte Generator-Output liefert keine, also meldete eine vollständig
markierte Site 173 Warnungen statt null. Und die `@id`-Regel meldete denselben
Knoten auf jeder Seite als Fehler, obwohl genau das der richtige `@graph` ist.
Ein Test mit realistischem, minifiziertem Markup deckt den ersten Fall jetzt ab;
der zweite wird durch zwei Fixtures getragen, weil sich „kein Icon" und „fehlendes
Icon" nicht in einem Fixture ausschließen.

**Und drei fand die Prüfung der Behauptungen selbst.** Als jede Image-Regel gegen
die gebaute Ausgabe mit einem zweiten Parser nachgezählt wurde, kam heraus: 140
der 469 kritischen Befunde waren `<img>` ohne `src` — JS-Platzhalter, die nichts
laden. Parallel brach `--config` den lokalen Config-Layer stillschweigend ab, und
der erste echte Live-Crawl dekodierte mit cp1252 statt UTF-8. Keiner dieser drei
Bugs war von einer Paritätsprüfung berührt: sie beweisen, dass ein Port keine
Regeln des Originals verloren hat, und sagen nichts darüber, ob die Regeln richtig
sind. Diese Lehre steht auch in [Skill-Verhalten](skill-behavior.md).

`test_crawl.py` (21 Fälle) fährt ohne Netz und ohne Browser: `BrowserSession`
nimmt einen `runner`-Callable, ein Crawl lässt sich also aus einer Liste von
Strings steuern. Geprüft werden die Entscheidungen, nicht der Browser.

- [scripts/tests/test_parity.py](../../../scripts/tests/test_parity.py)
- [scripts/tests/test_crawl.py](../../../scripts/tests/test_crawl.py)
- [scripts/tests/fixtures/site/public/index.html](../../../scripts/tests/fixtures/site/public/index.html)

`test_version_follows_rules.py` schliesst die Luecke, die D43 offen liess: die
Version muss sich bewegen, wenn sich `rules_run` bewegt. Der Fingerabdruck liegt
in `version-fingerprint.json` und enthaelt die Regelmenge je Capability -
inklusive `compare`, dessen Regelmenge `KINDS` ist und kein `CHECKS`. Ohne diesen
Eintrag waere genau der Fall von D44 (`unattributed` kam dazu) unbemerkt
geblieben.

Geprueft wurde das Ausbleiben, nicht das Vorhandensein: eine erfundene Regel in
`images.CHECKS` ohne Versionssprung laesst den Test fehlschlagen und nennt beide
Regelmengen.

Grund fuer diese Datei ist die D49-Pruefung der CI-Entscheidung. Unter "kein CI"
hat so eine Pruefung genau einen Ort: die Testsuite, weil die Suite das Einzige
ist, was laeuft.
## Connected to
Gehört zu [On-Page](on-page.md), [Page](page.md), [Site-Config](site-config.md), [Receipt](receipt.md), [Envelope](envelope.md) — praktisch zu jeder Karte.

## If you change this
- **Hits:** jede Vertragsänderung; [On-Page](on-page.md) (Regeltests), [Site-Config](site-config.md) (Merge-Verhalten), [Receipt](receipt.md), [Envelope](envelope.md), [Audit-Report](audit-report.md) (Fixtures brechen bei Schemaänderung).
- **Does not hit:** [Referenzsatz](reference-set.md) und [Skill-Verhalten](skill-behavior.md) — die Regeln und Arbeitsregeln werden nicht durch Tests abgesichert, sondern durch Quellenangabe und Disziplin.

## Surfaces
`python -m unittest discover -s tests -p "test_*.py"` aus `scripts/`.
Lokal ausgeführt; kein CI-Anschluss eingerichtet — das ist eine offene Lücke.

`test_system_map.py` bewacht die Karte selbst. Drei Drift-Arten, jede davon in
dieser Woche einmal real passiert:

- **Eine zitierte Regel-ID muss existieren.** Eine ausgeschriebene ID ist ein
  Zitat; ein Zitat auf etwas Umbenanntes ist Drift mit einer falschen Antwort
  darin. Der Test hat sofort eine gefunden: `audit-report.md` zeigte auf
  `scripts/schemas/audit-report.schema.json`, das seit D23 in `report-base` plus
  je ein Schema pro Capability zerlegt wurde.
- **Jede Karte muss vom Index erreichbar sein.** Eine Karte, die niemand verlinkt,
  ist eine Karte, die niemand liest.
- **Die Zwillinge müssen bytegleich sein.** Eine auseinandergelaufene Kopie ist
  schlimmer als keine: zwei Dateien, die wie dasselbe Dokument aussehen und sich
  widersprechen.

**Was der Test ausdrücklich nicht verlangt:** dass die Karte jede Regel auflistet.
Die Karte ist eine Karte, keine Spezifikation. Eine Karte, die den Regelsatz
aufzählt, dupliziert `CHECKS` — und das Duplikat ist das, was veraltet.
`on-page.md` nennt seine Regeln in Kurzprosa (`lang`, `h1`, `og:title`), das ist
eine Beschreibung; sie in achtzehn volle IDs zu zwingen machte sie zur zweiten
Wahrheitsquelle.

## See
[scripts/README.md](../../../scripts/README.md). [Änderungsrouting](../effects/CONTEXT.md).