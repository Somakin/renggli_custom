### QR Generator

QR Code für Rechnungen

### Installation

You can install this app using the [bench](https://github.com/frappe/bench) CLI:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch main
bench install-app renggli_custom
```

### Contributing

This app uses `pre-commit` for code formatting and linting. Please [install pre-commit](https://pre-commit.com/#installation) and enable it for this repository:

```bash
cd apps/renggli_custom
pre-commit install
```

Pre-commit is configured to use the following tools for checking and formatting your code:

- ruff
- eslint
- prettier
- pyupgrade

# Renggli Integration v1 — Ergänzung zu renggli_custom, Branch main

**Erster LIVE-Pilot, standardmässig gesperrt.** Keine Kerncode-Änderung. Keine Änderungen an QR-Code, Druckformaten, Payroll, bestehenden Webhooks oder historischen Daten. Nicht das bisherige Repository löschen. Das ZIP ist ein Ergänzungspaket (kein komplettes Repository). Es wurde anhand der öffentlich sichtbaren hooks.py auf main erstellt; ein Git-Clone und echte Frappe-Tests waren in der Erstellungsumgebung nicht möglich.

## 1. GitHub / Image

1. Neuen Ordner `renggli_custom/integration/` samt Python-Dateien im vorhandenen Repo ergänzen.
2. Inhalt von `HOOKS-ANHANG.py.txt` ans Ende der vorhandenen `renggli_custom/hooks.py` anhängen (nur einmal). Den bestehenden Sales Invoice / QR-Hook belassen. Keine anderen Dateien ersetzen. Das mitgelieferte SQL ist eine Report-Vorlage, keine Datenmigration.
3. Git-Commit erstellen, neues Docker-Image mit unveränderten übrigen App-Versionen bauen. Vor LIVE-Update Backup mit Dateien und vorhandener site_config; vorheriges Image behalten. Nach dem Imagewechsel die übliche Migration und Cache-Leerung durchführen.
4. Im Backend-Container (richtigen Container und Site-Namen einsetzen):

```sh
bench --site <SITE> execute renggli_custom.integration.setup.prepare
bench --site <SITE> clear-cache
```

Der Befehl legt das korrekte Date-Feld `custom_rs_report_date` (wenn fehlend) und die Rolle `Renggli Rapport Integration` an. Das versehentlich als Rapportdatum erstellte Data-Feld `custom_rs_operation_id` in Timesheet Detail bleibt unverändert, kann später nach Kontrolle ausgeblendet werden. Das vorhandene eindeutige Task-Feld `custom_rengglivorgangsid` wird direkt genutzt. Keine Feldnamen umbenennen. Kein Server Script aus v6.9.23 installieren; falls bereits installiert, dessen Integrationsregeln vor Test deaktivieren (nicht sonstige Scripts).

## 2. Separater API-Benutzer

Rolle `Renggli Rapport Integration` ausschliesslich einem dedizierten System User zuweisen. Keine Rollen Administrator, System Manager, HR Manager oder Accounts-Rollen vergeben. Der Benutzer benötigt in Role Permission Manager folgende Berechtigungen (keine Cancel/Delete): Project Read; Task Read/Create/Write; Timesheet Read/Create/Write (Submit erst bei Freigabe); Activity Type Read; Employee Read (nach Möglichkeit mittels User Permissions einschränken); Company und Currency Read/Select. Für Timesheet zusätzlich erforderliche Permlevel-1-Kostenfelder Read/Write einrichten. Verknüpfte Projektdokumente und Mitarbeiter müssen lesbar sein. Auf die eigene Firma beschränken; keine Lohnabrechnungs- oder Buchhaltungsrechte. API Key und Secret im User erzeugen und im Tool eintragen. Kein Secret ins Repo. Rolle nur für Integration, nicht für normale Benutzer. Das ERP prüft die Rolle und die freigegebene Firma zusätzlich.

## 3. Site-Konfiguration (Backend-Container)

Die Firma exakt nach dem **Company-Dokumentnamen** einsetzen. Die Schreibschnittstelle ist standardmässig deaktiviert. Zunächst Entwürfe:

```sh
bench --site <SITE> set-config rs_rapport_company '<EXAKTER COMPANY-NAME>'
bench --site <SITE> set-config rs_rapport_allow_submit 0 --parse
bench --site <SITE> set-config rs_rapport_integration_enabled 1 --parse
bench --site <SITE> clear-cache
```

Das Aktivieren der ERP-API allein löst keine Übertragung aus. Im Mitarbeitertool v6.9.24 ist die neue Schnittstelle zunächst pausiert. Erst Zugang / Warteschlange einrichten, im Anschluss aktivieren; bereits bestehende Rapporte werden nicht automatisch gesammelt. Ab Einrichtung werden neue Änderungen vorgemerkt. Für einen ersten Test nur einen bewusst ausgewählten Rapport vormerken, während niemand sonst neue Rapporte erstellt. Keine produktiven Massendaten importieren. Standardmässig nur Entwurf; die Checkbox Verrechenbarkeit bestimmt 85 CHF/h bzw. nicht verrechenbar. Interner Ansatz immer 45 CHF/h. CHF 85 ist kein automatisch fakturierter Umsatz. Die Aktivitätsart `Arbeitsrapport` muss in ERPNext vorhanden und aktiv sein (45/85); Nummernkreis TS-RAP-.YYYY.-, eindeutige Quell-ID-Felder, und alle Custom Fields werden durch die API geprüft.

Nach erfolgreichem Test (Projektkosten, tatsächliche Mitarbeiter, kein Standard-Employee, kein User, doppelte Anfrage liefert identisches Timesheet, Testlohnabrechnung ohne Rapportstunden, QR-Rechnung funktioniert):

```sh
bench --site <SITE> set-config rs_rapport_allow_submit 1 --parse
bench --site <SITE> clear-cache
```

Submit-Berechtigung für API-Benutzer erteilen; Tool pausieren, mit Submit-Option neu aktivieren. Vorherige Entwürfe erneut vormerken, dabei unveränderte Verrechenbarkeit beibehalten. In ERPNext werden Projektkosten erst bei Einreichung berücksichtigt. Bei Problemen zuerst im Tool pausieren und ERP-seitig `rs_rapport_integration_enabled` auf 0 setzen. Zum Schutz bereits importierter Daten bleiben die Hooks auch bei pausierter API aktiv.

## 4. Projektarbeitsleistung

Optional zunächst als Query Report (Name Projektarbeitsleistung, Ref DocType Timesheet, Report Type Query Report, Is Standard No, **ausschliesslich System Manager**; Query Report kann Daten unabhängig von einzelnen Dokumentberechtigungen auslesen). `projektarbeitsleistung.sql.txt` einfügen. Pflichtfilter `project` (Link → Project), `from_date` (Date), `to_date` (Date). Add Total Row aktivieren. Der Report gruppiert gültige eingereichte Positionen pro Vorgang/Mitarbeiter inklusive Ohne Vorgang. Keine Personal-Timesheets. Ein eigener integrierter rollenbeschränkter Script Report und Projektlink sind eine spätere Ausbaustufe.

## 5. Grenzen dieser Version

- API-Aufrufe `ping` (GET), `sync_task` und `sync_report` (POST) via Frappe. Report-Erstellen und Einreichen innerhalb desselben Requests; Tasks werden im Tool vorher synchronisiert. Datenbank-Unique-Indizes sichern parallele Importe. Bei Korrektur, Storno, vorhandenen gleichnamigen Tasks oder inaktiven Vorgängen: Prüffall, kein zweites Timesheet. Keine automatischen Amendments. Keine automatische historische Massensynchronisation. Keine PDF/Fotos/Unterschriftenübertragung. Link und Rapporttext vorhanden.
- ERPNext-Standard nutzt synthetische Von-/Bis-Zeiten; echte Stunden werden aus Rapport-Minuten berechnet. Die Daten sind ausdrücklich keine Präsenzzeiten. Kein Eingriff in globale Überschneidungsprüfung.
- Echte Integrationstests gegen installierte ERPNext/HRMS-Version, Feldberechtigungen, parallele HTTP-Aufrufe, Fehler- und Submit-Pfade, Abrechnung und QR-Regressionsprüfung bleiben vor Aktivierung ausstehend. Das Paket wurde nicht direkt auf GitHub veröffentlicht oder auf LIVE installiert.


### License

mit
