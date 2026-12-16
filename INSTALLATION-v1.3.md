# Renggli Rapportintegration v1.3 – kontrollierte LIVE-Freigabe

Ausgangspunkt: `renggli_custom-main(1).zip`, Integration v1.2; PHP v6.9.26. Beide neuen Pakete gehören zusammen. Keine neue DEV-Installation, kein Image-Build erforderlich. Die neue Lifecycle-API und das Archiv sind ERP-seitig standardmässig aus, solange die Konfigurationsflags nicht gesetzt wurden. **Nicht unbeaufsichtigt produktiv aktivieren, bevor die unten genannten Laufzeittests bestanden sind.**

## 1. Backup und Vorbereitung

1. Im Mitarbeitertool Admin → Schnittstellen → Rapport-LIVE-Übertragung pausieren; bestehender Hostpoint-Cronjob bleibt eingerichtet. Mitarbeitende während der Installation keine Rapporte ändern lassen. Hostpoint-Backup von Programmdateien, SQLite-Datenbank und privaten Dateien erstellen. Keine Datenbank zurücksetzen. ERP-Backup inklusive Dateien (`bench --site Frappe backup --with-files`) sowie Site-Konfiguration und bisheriges Image sichern. Backup auf persistentem NAS-Speicher kontrollieren. Geheimnisse nicht weitergeben.
2. Auf GitHub die Inhalte dieses ZIPs in das bestehende Repository übernehmen, ohne zusätzliche Verzeichnisebene. Geänderte/neue Laufzeitdateien: `renggli_custom/hooks.py`, `renggli_custom/integration/api.py`, `validation.py`, `setup.py`, `lifecycle.py`, `archive.py`. QR-Datei, Paketinitialisierung und pyproject bleiben unverändert. `.gitignore` ergänzt; bereits getrackte `__pycache__`/`.pyc`-Dateien in Git entfernen. Dokumentation und Tests ebenfalls übernehmen.
3. Dieselbe ZIP-Datei auf die Synology ins Verzeichnis `/volume2/docker/erpnext/` kopieren. Unten exakt dieses ZIP verwenden; nicht das GitHub-Archiv eines anderen Stands. Dateinamen nicht ändern.

## 2. Temporärer LIVE-Hotfix

Auf der Synology im LIVE-Stack-Verzeichnis (nicht Hostpoint):

```sh
cd /volume2/docker/erpnext

dc() {
  docker compose --env-file somakin/.env \
    -f frappe_docker/compose.yaml \
    -f frappe_docker/overrides/compose.mariadb.yaml \
    -f frappe_docker/overrides/compose.redis.yaml \
    -f somakin/compose.somakin.yaml "$@"
}
dc ps
```

Vor Änderungen Backup bestätigen und neue Funktionen deaktivieren:

```sh
dc exec -T backend bench --site Frappe backup --with-files
dc exec -T backend bench --site Frappe set-config rs_rapport_lifecycle_enabled 0 --parse
dc exec -T backend bench --site Frappe set-config rs_rapport_archive_enabled 0 --parse
dc exec -T backend bench --site Frappe clear-cache
```

Folgenden Block nur nach erfolgreichem Backup ausführen. Er prüft Syntax und Dateiprüfsummen, sichert die bisherigen Dateien im persistenten NAS-Ordner und ersetzt die sechs vollständigen Programmdateien in allen vorhandenen Python-Diensten. Falls ein Dienst fehlschlägt: nicht freigeben, Fehler beheben oder alle Dienste aus den Sicherungen wiederherstellen. Während der kurzen Installation keine normalen ERP-Schreibvorgänge ausführen.

```sh
(
set -eu
ZIP=renggli_custom-integration-v1.3.zip
test -f "$ZIP"
BACKUP="$PWD/rapport-v1.2-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP"
services=""
for svc in backend queue-short queue-long scheduler; do
  if ! dc config --services | grep -qx "$svc"; then continue; fi
  cid=$(dc ps -q "$svc")
  test -n "$cid"
  mkdir -p "$BACKUP/$svc"
  docker cp "$cid:/home/frappe/frappe-bench/apps/renggli_custom/renggli_custom" "$BACKUP/$svc/"
  docker cp "$ZIP" "$cid:/tmp/rapport-v1.3.zip"
  dc exec -T "$svc" python3 - <<'PY'
from pathlib import Path
from zipfile import ZipFile
from hashlib import sha256
root=Path('/home/frappe/frappe-bench/apps/renggli_custom')
files=['renggli_custom/hooks.py']+['renggli_custom/integration/'+x+'.py' for x in ['api','validation','setup','lifecycle','archive']]
with ZipFile('/tmp/rapport-v1.3.zip') as z:
    assert z.testzip() is None
    expected=dict((line.split('  ',1)[1],line.split('  ',1)[0]) for line in z.read('SHA256SUMS.txt').decode().splitlines() if line)
    for name in files:
        data=z.read(name); compile(data,name,'exec'); assert sha256(data).hexdigest()==expected[name],name
    for name in files:
        p=root/name; p.write_bytes(z.read(name)); assert sha256(p.read_bytes()).hexdigest()==expected[name]; print('OK',name)
PY
  services="$services $svc"
done
dc exec -T backend bench --site Frappe clear-cache
dc restart $services
printf 'NAS-Sicherung: %s\n' "$BACKUP"
)
```

Falls dein Stack zusätzliche Python-Worker hat, diese ebenfalls mit denselben sechs Dateien aktualisieren. Keine Container neu erstellen (`down`/`up`, `--force-recreate` vermeiden); die temporären Codeänderungen gehen sonst verloren. GitHub enthält den dauerhaften Stand. Das nächste reguläre Image muss diesen Stand enthalten.

## 3. Schema und Kontrolle

```sh
dc exec -T backend bench --site Frappe execute renggli_custom.integration.setup.prepare_lifecycle
dc exec -T backend bench --site Frappe clear-cache
dc exec backend bench --site Frappe console
```

In der Konsole:

```python
from renggli_custom.integration import lifecycle, archive
print(type(frappe.get_doc({'doctype':'Timesheet'})).__mro__)
print(frappe.db.sql("SHOW TABLES LIKE 'rs_rapport_sync_state'"))
print(frappe.db.sql("SHOW TABLES LIKE 'rs_rapport_archive_item'"))
for k in ['rs_rapport_user','rs_rapport_company','rs_rapport_integration_enabled','rs_rapport_allow_submit','rs_rapport_lifecycle_enabled','rs_rapport_archive_enabled']:
    print(k,frappe.conf.get(k))
```

Mixin und EmployeeTimesheet müssen vorhanden sein; beide neuen Tabellen vorhanden; die letzten zwei Flags bleiben zunächst 0. Bestehende Custom Fields und Unique-Indizes bleiben unverändert, keine ERP-Kernmigration erforderlich. Die erste ERP-Revision behält `RS-RAP:63`, folgende nutzen `RS-RAP:63:R:2` usw. Der State-Datensatz sperrt je Quelle konkurrierende Korrekturen in der MariaDB-Transaktion. Keine manuellen SQL-Updates an Timesheets.

Berechtigungen der Rolle `Renggli Rapport Integration`:
- Timesheet Ebene 0: Select/Read/Write/Create/Submit, **Cancel (Abbrechen)** für die geschützte Korrektur-API. Delete/Amend nicht erforderlich (die API erstellt die Berichtigung mit `amended_from`), Share/Export nicht erforderlich. Ebene 1 Read/Write unverändert. Keine Rechnungs- oder Lohnberechtigungen.
- File Read/Create, nur soweit für das Archiv tatsächlich erforderlich. Standard-Frappe-Berechtigung für private Attachments prüfen. Keine File-Delete-Berechtigung für die Integration. Technischer User nur für Schnittstelle; keine zusätzlichen umfassenden Rollen. Falls derselbe User für normale ERP-Arbeit genutzt wird, die bestehende Einschränkung durch die Integrationsrolle beachten. User nicht unbedacht wechseln: v1.2-Rapporte tragen dessen Owner/User.
- Project/Task/Employee/Activity Type/Company/Currency wie zuvor.

## 4. Tool-Update und Webhooks

Im Hostpoint Explorer das PHP-Update v6.9.27 in `~/www/renggli-solution.ch/intern/` entpacken; nur Programmdateien überschreiben. Keine neue Installation, keine Änderung am Cronjob. Admin → System → Update-Integrität prüfen; alle gelisteten Dateien müssen stimmen. In diesem Schritt bleibt LIVE pausiert.

Zwei zusätzliche ERPNext-Webhooks anlegen. URL exakt wie bestehender Kunden-/Projekt-Webhook (in der Regel `https://renggli-solution.ch/intern/api/erpnext-webhook`, bestehende funktionierende URL übernehmen). POST, JSON, Enabled, Enable Security, dasselbe bereits konfigurierte Secret. Keine Rotation. Bestehende Customer-/Project-Webhooks unverändert lassen.

| Name | DocType | Event | Bedingung |
|---|---|---|---|
| Renggli Rapport Status | Timesheet | on_change | `doc.custom_rs_entry_type == "Arbeitsrapport" and doc.custom_rs_report_id` |
| Renggli Vorgang Status | Task | on_change | `doc.custom_rengglivorgangsid` |

Webhook JSON Timesheet:

```json
{"doctype":"Timesheet","name":"{{ doc.name }}","custom_rs_report_id":"{{ doc.custom_rs_report_id }}"}
```

Webhook JSON Task:

```json
{"doctype":"Task","name":"{{ doc.name }}","custom_rengglivorgangsid":"{{ doc.custom_rengglivorgangsid }}"}
```

Der signierte Webhook signalisiert nur eine Statusabfrage. Kein Rückschreiben von Stunden, keine erneute Einreichung. Der bestehende Cronjob verarbeitet Signale und periodische Statuskontrollen, in kleinen Batches (bis 5 Schreibaufträge, 5 Statusabfragen und 1 Archivauftrag pro Aufruf). Bei grösserem Rückstau dauert die Abarbeitung mehrere Intervalle. Abgleich erfolgt im Regelfall beim nächsten Cronlauf, nicht synchron in der ERP-Oberfläche. Webhook Request Log kontrollieren; bei Ereignissen ohne on_change greift der periodische Abgleich.

## 5. Kontrollierte Freigabe des Lebenszyklus

Nur wenn beide Codepakete installiert sind:

```sh
dc exec -T backend bench --site Frappe set-config rs_rapport_lifecycle_enabled 1 --parse
dc exec -T backend bench --site Frappe set-config rs_rapport_allow_submit 1 --parse
dc exec -T backend bench --site Frappe clear-cache
```

Im Tool LIVE-Übertragung wie bisher aktivieren; zunächst Archiv-Checkbox **aus**. Verrechenbarkeit unverändert lassen. Es wird kein historischer Massenimport ausgelöst. Vor der Aktivierung prüfen, welche lokalen Aufträge bereits pending/retry sind, da diese nach Freigabe verarbeitet werden. Bei grösserem Rückstau oder unklaren Aufträgen nicht aktivieren, bis die Aufträge geprüft sind. PHP v6.9.27 verlangt den Lifecycle-Handshake; nach Aktivierung verweigert es einen stillen Rückfall auf v1.2.

Für den ersten Lauf einen neuen, ausdrücklich als internen Test bestimmten, nicht verrechneten und ungebundenen Rapport in einem offenen Projekt verwenden. Nicht #24 oder #63 ohne fachliche Prüfung ändern.

1. Neuer Rapport → gebucht, Standard Employee leer, User/Owner unverändert, korrekte Projektwerte. Wiederholen → identische ERP-Referenz.
2. Stunden mit Änderungsnotiz korrigieren → altes Timesheet storniert, neues gebucht, nur neue Stunden/Kosten zählen. Bei Abbruch der Korrektur muss die alte Buchung wirksam bleiben. Diese Transaktion ist im echten ERP zu bestätigen (Mock allein genügt nicht).
3. Text ohne Stundenänderung → keine Neubuchung. Storno → gebuchte Version storniert; Wiederherstellung → neue Version. Entwurfskorrektur bei Bedarf ebenfalls testen.
4. Verknüpfte/rechnungsgebundene Rapporte sind Prüffälle, Rechnungen werden nicht storniert. Keine produktive Rechnung nur für einen Negativtest manipulieren.
5. ERP-seitig Vorgangsstatus oder Timesheet-Buchungsstatus ändern (nur Testobjekt); Webhook Log und Rückmeldung im Tool nach Cronlauf prüfen. Keine zusätzliche Revision durch Rücksignal.
6. Personal-Timesheet, Projektkosten, HRMS und QR-Funktion regressionsprüfen. ERP-Personalzeiten werden nicht automatisch geändert.
7. Einen transienten Übertragungsfehler kontrolliert testen; kein dauerhaftes Ausschalten der LIVE-ERP-Instanz notwendig. Prüfen, dass erneute Übertragung nicht dupliziert.

## 6. Archiv freigeben

Nach erfolgreichem Lebenszyklus-Test (derselbe Release, keine neue Installation):

```sh
dc exec -T backend bench --site Frappe set-config rs_rapport_archive_enabled 1 --parse
dc exec -T backend bench --site Frappe clear-cache
```

Tool pausieren, wieder aktivieren, Archiv-Checkbox zusätzlich anwählen. Einen Test-Rapport erneut vormerken (bei alten v1.2-Referenzen notwendig, um eine v1.3-Generation zu quittieren). Cron archiviert separat einen serverseitig gerenderten PDF-Snapshot mit Rapportdaten, Material, Personen, Vorgängen, sichtbaren Zusatzfeldern und Dateiliste. Fotos/PDFs/Unterschrift werden einzeln als private Originaldateien mit SHA-256-Nachweis gespeichert, nicht in das PDF eingebettet. Es ist **nicht** das pixelidentische PDF der bisherigen Browser-Druckvorlage. Keine automatische Löschung lokaler Dateien. Bis erfolgreiche Archivquittung separat sichtbar; fehlende/zu grosse Dateien führen zu Prüffall. Limit Adapter 20 MiB/Datei, ERP-/Proxy-/Hostpoint-Limits können niedriger sein. Wenn ERPNext JPEG-Dateien verändert (EXIF-Bereinigung), schlägt die Originalprüfung absichtlich fehl. Keine globalen Einstellungen unbedacht ändern.

Anhänge und PDF öffnen und mit Originalen vergleichen, danach eine reine Text-/Fotoänderung testen: keine Stornierung, neue Archivversion; alte Dateien bleiben. Den Test mit einem Foto und einer Unterschrift durchführen. Mehrere alte, noch nicht archivierte Zwischenstände können bei sehr schnellen Korrekturen nicht aus dem aktuellen Snapshot rekonstruiert werden; lokale Auditdaten bleiben erhalten. Historische Rapporte nur gezielt vormerken, kein automatischer Massenimport. Abgeschlossene Projekte, inaktive Vorgänge, externe Stornos, fehlende Zuordnungen und verrechnete Rapporte bleiben kontrollierte Prüffälle.

## 7. Projektauswertung

Vorhandene Vorlage `renggli_custom/projektarbeitsleistung.sql` als Query Report im ERP einrichten: Name Projektarbeitsleistung, Referenz-Doctype Timesheet, Report Type Query Report, Is Standard No, ausschliesslich System Manager. Pflichtfilter project (Link Project), from_date (Date), to_date (Date); Add Total Row. Nur eingereichte Rapporte, inklusive Revisionen; keine Personalzeiten. Zugriff auf Query Report restriktiv halten (SQL respektiert nicht automatisch alle Dokumentberechtigungen).

## 8. Rückfall und Grenzen

Bei Fehlern Tool pausieren; ERP-seitig zunächst `rs_rapport_integration_enabled=0`, `rs_rapport_archive_enabled=0`, `rs_rapport_lifecycle_enabled=0` setzen und Cache leeren. **Nicht einfach auf v1.2 zurückschalten, sobald neue Revisionen existieren:** v1.2 kennt nur ursprüngliche IDs und könnte falsche Buchungen/Prüffälle erzeugen. State-Tabellen und Originale erhalten, Fehler beheben und konsistent wieder aktivieren. Rückspielen von Datenbank-Backups nur koordiniert für beide Systeme und nach Prüfung seitheriger produktiver Änderungen. Bei reinem Code-Rollback vor der ersten neuen Revision können die NAS-Backups bzw. das ursprüngliche Image verwendet werden; danach eine fachliche Rückabwicklung planen. Keine manuelle Löschung alter Timesheets oder State-Daten.

Lokale Tests sind beigefügt. Sie testen PHP-Syntax, Payloads, SQLite-Warteschlangen-/Status-SQL, vereinfachte Python-Lifecycle-Orchestrierung und HTML-Escaping. Kein echtes Frappe-/MariaDB-/Hostpoint-End-to-End, keine realen File- oder PDF-Renderer-Tests und keine vollständige UI- oder Payroll-Regressionsprüfung in dieser Umgebung. Daher Installationskandidat, keine uneingeschränkte Produktionsfreigabe.
