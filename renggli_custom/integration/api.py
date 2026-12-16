"""Version 1.2. Dedicated technical user; never write personal time or financial documents."""
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

import frappe
from frappe.utils import get_datetime
from frappe.utils.html_utils import sanitize_html

ROLE = "Renggli Rapport Integration"
TASK_FIELD = "custom_rengglivorgangsid"
SERIES = "TS-RAP-.YYYY.-"
PREFIX = "RS-RAP:"


def require(condition, message):
    if not condition:
        frappe.throw(message)


def rapport_user():
    user = frappe.conf.get("rs_rapport_user")
    require(isinstance(user, str) and bool(user.strip()) and user not in ("Guest", "Administrator"),
            "Technischer Rapport-User (rs_rapport_user) nicht konfiguriert.")
    return user


def authorize():
    require(frappe.session.user not in ("Guest", "Administrator") and ROLE in frappe.get_roles(),
            "Separater Rapport-API-Benutzer erforderlich.")
    require(frappe.conf.get("rs_rapport_integration_enabled") in (1, True), "Rapport-API pausiert.")
    require(frappe.session.user == rapport_user(), "API-Benutzer stimmt nicht mit rs_rapport_user überein.")


def schema():
    expected = {
        "Task": {TASK_FIELD: "Data"},
        "Timesheet": {"custom_rs_report_id": "Data", "custom_rs_entry_type": "Select", "custom_rs_report_url": "Data", "custom_rs_sync_hash": "Data"},
        "Timesheet Detail": {"custom_rs_report_employee": "Link", "custom_rs_report_line_id": "Data", "custom_rs_report_date": "Date"},
    }
    for dt, fields in expected.items():
        meta = frappe.get_meta(dt)
        for name, typ in fields.items():
            field = meta.get_field(name)
            require(field and field.fieldtype == typ, f"Feld fehlt oder Feldtyp falsch: {dt}.{name}")
    require(frappe.get_meta("Task").get_field(TASK_FIELD).unique, "Task-Quell-ID muss eindeutig sein.")
    require(frappe.get_meta("Timesheet").get_field("custom_rs_report_id").unique, "Rapport-ID muss eindeutig sein.")
    require(frappe.get_meta("Timesheet Detail").get_field("custom_rs_report_employee").options == "Employee", "Mitarbeiter-Link ungültig.")
    require(SERIES in (frappe.get_meta("Timesheet").get_field("naming_series").options or "").splitlines(), "Rapport-Nummernkreis fehlt.")
    a = frappe.get_doc("Activity Type", "Arbeitsrapport")
    a.check_permission("read")
    require(not a.get("disabled") and Decimal(str(a.get("costing_rate") or 0)) == 45 and Decimal(str(a.get("billing_rate") or 0)) == 85, "Activity Type Arbeitsrapport: 45 / 85 erforderlich.")


def check_rapport_controller():
    from .validation import RapportTimesheetMixin
    doc = frappe.get_doc({"doctype": "Timesheet"})
    require(isinstance(doc, RapportTimesheetMixin) and
            type(doc).validate_overlap_for is RapportTimesheetMixin.validate_overlap_for,
            "Rapport-Controller-Erweiterung fehlt; Hooks/Backend prüfen.")


@frappe.whitelist(methods=["GET"])
def ping():
    authorize()
    schema()
    check_rapport_controller()
    hooks = frappe.get_hooks("doc_events").get("Timesheet", {})
    for event in ("before_validate", "validate", "before_submit", "before_update_after_submit", "before_cancel", "before_discard", "on_trash"):
        require("renggli_custom.integration.validation.guard" in (hooks.get(event) or []), "Timesheet-Schutzhook fehlt: " + event)
    require(frappe.conf.get("rs_rapport_company"), "ERP-Firma nicht konfiguriert.")
    from .lifecycle import ready
    from .archive import archive_ready
    return {"protocol": 1, "integration_version": "1.3", "user": frappe.session.user, "guard": True, "lifecycle": ready(), "archive": archive_ready()}


def project(name, company=None):
    p = frappe.get_doc("Project", name)
    p.check_permission("read")
    require(p.company and (company is None or p.company == company), "Projekt/Firma stimmt nicht überein.")
    allowed_company = frappe.conf.get("rs_rapport_company")
    require(allowed_company and p.company == allowed_company, "Firma nicht für Rapportintegration freigegeben.")
    require(frappe.db.get_value("Company", p.company, "default_currency") == "CHF", "Nur CHF-Firma unterstützt.")
    return p


def existing(dt, field, value):
    # Unique indexes are authoritative for concurrent requests; no ignore_permissions on writes.
    names = frappe.get_all(dt, filters={field: value}, pluck="name", limit_page_length=2)
    require(len(names) <= 1, "Quell-ID nicht eindeutig.")
    if names:
        d = frappe.get_doc(dt, names[0])
        d.check_permission("read")
        return d
    return None


@frappe.whitelist(methods=["POST"])
def sync_task(operation_id, project_id, subject, existing_task=None):
    authorize()
    schema()
    require(isinstance(operation_id, str) and re.fullmatch(r"RS-TASK:[1-9][0-9]*", operation_id), "Vorgangs-ID ungültig.")
    require(isinstance(subject, str) and subject.strip() and len(subject) <= 140, "Vorgangsname ungültig.")
    p = project(project_id)
    d = existing("Task", TASK_FIELD, operation_id)
    if d:
        require(d.project == p.name, "Vorgang gehört zu anderem Projekt.")
        require(not existing_task or existing_task == d.name, "Vorgangsreferenz widersprüchlich.")
        if d.subject != subject:
            d.subject = subject
            frappe.flags.rs_rapport_api = True
            try:
                d.save()
            finally:
                frappe.flags.rs_rapport_api = False
    else:
        require(not existing_task, "Vorhandenen Task zuerst mit Quell-ID verknüpfen.")
        require(p.status not in ("Completed", "Cancelled"), "Projekt abgeschlossen.")
        require(not frappe.db.exists("Task", {"project": p.name, "subject": subject}), "Gleichnamiger Task vorhanden; manuell verknüpfen.")
        d = frappe.get_doc({"doctype": "Task", "project": p.name, "subject": subject, TASK_FIELD: operation_id})
        frappe.flags.rs_rapport_api = True
        try:
            d.insert()
        finally:
            frappe.flags.rs_rapport_api = False
    return {"state": "synced", "ref": d.name, "task_status": d.status}


def number(v):
    try:
        n = Decimal(str(v))
        require(n.is_finite(), "Ungültige Zahl.")
        return n
    except (InvalidOperation, ValueError):
        frappe.throw("Ungültige Zahl.")


def canonical_payload(raw):
    require(isinstance(raw, dict), "Payload ungültig.")
    source = raw.get("custom_rs_report_id")
    require(isinstance(source, str) and re.fullmatch(r"RS-RAP:[1-9][0-9]*", source), "Rapportreferenz ungültig.")
    digest = raw.get("custom_rs_sync_hash")
    require(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest), "Prüfsumme ungültig.")
    require(not raw.get("employee") and not raw.get("user") and raw.get("custom_rs_entry_type") == "Arbeitsrapport", "Kein Personal-Timesheet erlaubt.")
    p = project(raw.get("parent_project"), raw.get("company"))
    rows = raw.get("time_logs")
    require(isinstance(rows, list) and 0 < len(rows) <= 500, "Anzahl Rapportpositionen ungültig.")
    logs, seen, dates = [], set(), set()
    for row in rows:
        require(isinstance(row, dict), "Rapportposition ungültig.")
        key = row.get("custom_rs_report_line_id")
        require(isinstance(key, str) and re.fullmatch(re.escape(source) + r":[1-9][0-9]*:[0-9]+", key) and key not in seen, "Positions-ID ungültig oder doppelt.")
        seen.add(key)
        emp = frappe.get_doc("Employee", row.get("custom_rs_report_employee"))
        emp.check_permission("read")
        require(emp.company == p.company, "Rapport-Mitarbeiter gehört zu anderer Firma.")
        require(row.get("project") == p.name and row.get("activity_type") == "Arbeitsrapport", "Position gehört zu anderem Projekt oder Aktivität.")
        task = row.get("task") or None
        if task:
            t = frappe.get_doc("Task", task)
            t.check_permission("read")
            require(t.project == p.name and t.get(TASK_FIELD) == "RS-TASK:" + key.rsplit(":", 1)[1], "Vorgang/Quell-ID stimmt nicht.")
        else:
            require(key.endswith(":0"), "Vorgangsreferenz fehlt.")
        date = str(row.get("custom_rs_report_date") or "")
        require(re.fullmatch(r"\d{4}-\d{2}-\d{2}", date), "Rapportdatum ungültig.")
        start, end = get_datetime(row.get("from_time")), get_datetime(row.get("to_time"))
        require(start == datetime.fromisoformat(date), "Rapportintervall muss am Rapportdatum beginnen.")
        seconds = (end - start).total_seconds()
        require(60 <= seconds <= 86400 and seconds % 60 == 0, "Rapportdauer ungültig.")
        hours = Decimal(int(seconds)) / 3600
        require(abs(number(row.get("hours")) - hours) < Decimal("0.0001"), "Stunden stimmen nicht mit Dauer überein.")
        billable = row.get("is_billable")
        require(billable in (0, 1), "Verrechenbarkeit ungültig.")
        require(number(row.get("costing_rate")) == 45 and number(row.get("billing_rate")) == (85 if billable else 0), "Kostensätze ungültig.")
        dates.add(date)
        logs.append({"activity_type": "Arbeitsrapport", "project": p.name, "task": task,
                     "from_time": start, "to_time": end, "hours": float(hours),
                     "custom_rs_report_employee": emp.name, "custom_rs_report_line_id": key,
                     "custom_rs_report_date": date, "description": "Kalkulatorische Rapportdauer – keine Präsenzzeit.",
                     "is_billable": int(billable), "costing_rate": 45, "billing_rate": 85 if billable else 0})
    require(len(dates) == 1, "Ein Rapport muss genau ein Datum haben.")
    note = raw.get("note") or ""
    require(isinstance(note, str) and len(note) <= 100000, "Rapporttext zu lang.")
    return {"doctype": "Timesheet", "naming_series": SERIES, "company": p.company, "currency": "CHF", "exchange_rate": 1,
            "employee": "", "user": rapport_user(), "parent_project": p.name, "custom_rs_entry_type": "Arbeitsrapport",
            "custom_rs_report_id": source, "custom_rs_sync_hash": digest,
            "custom_rs_report_url": "https://renggli-solution.ch/intern/reports/edit?id=" + source.split(":")[1],
            "note": sanitize_html(note), "time_logs": logs}


def verify(d, payload):
    require(not d.employee, "Rapport: Standard Employee muss leer bleiben.")
    require(d.user == rapport_user() and d.owner == rapport_user(), "Rapport: technischer User/Owner stimmt nicht.")
    for name in ("parent_project", "company", "currency", "custom_rs_entry_type", "custom_rs_report_id", "custom_rs_sync_hash"):
        require(d.get(name) == payload[name], f"Rapportabweichung: {name}")
    rows = {r.custom_rs_report_line_id: r for r in d.time_logs}
    require(len(rows) == len(d.time_logs) == len(payload["time_logs"]), "Anzahl Rapportpositionen weicht ab.")
    for row in payload["time_logs"]:
        r = rows.get(row["custom_rs_report_line_id"])
        require(r is not None, "Rapportposition fehlt.")
        for field in ("activity_type", "project", "task", "custom_rs_report_employee", "custom_rs_report_date", "is_billable", "costing_rate", "billing_rate"):
            require(str(r.get(field) or "") == str(row[field] or "") or (field in ("is_billable", "costing_rate", "billing_rate") and number(r.get(field) or 0) == number(row[field])), f"Rapportabweichung: {field}")
        require(get_datetime(r.from_time) == get_datetime(row["from_time"]) and get_datetime(r.to_time) == get_datetime(row["to_time"]), "Zeitintervallabweichung.")
        require(abs(number(r.hours) - number(row["hours"])) <= Decimal("0.005"), "Stundenabweichung.")
        require(abs(number(r.costing_amount) - number(row["hours"]) * 45) <= Decimal("0.05"), "Kostenabweichung.")
        require(abs(number(r.billing_amount) - number(row["hours"]) * row["billing_rate"]) <= Decimal("0.05"), "Verrechnungsabweichung.")


@frappe.whitelist(methods=["POST"])
def sync_report(payload, submit=0):
    authorize()
    require(not frappe.conf.get("rs_rapport_lifecycle_enabled"), "Bitte Mitarbeitertool mit Lifecycle-API verwenden.")
    schema()
    check_rapport_controller()
    if isinstance(payload, str):
        payload = frappe.parse_json(payload)
    p = canonical_payload(payload)
    require(submit in (0, 1, "0", "1"), "Einreichungsmodus ungültig.")
    submit = str(submit) == "1"
    if submit:
        require(frappe.conf.get("rs_rapport_allow_submit") in (1, True), "Automatisches Einreichen ERP-seitig gesperrt.")
    d = existing("Timesheet", "custom_rs_report_id", p["custom_rs_report_id"])
    frappe.flags.rs_rapport_api = True
    try:
        if d:
            require(d.docstatus != 2, "Stornierter Rapport; manueller Abgleich erforderlich.")
            require(d.custom_rs_sync_hash == p["custom_rs_sync_hash"], "Rapport verändert; manueller Abgleich erforderlich.")
            verify(d, p)
        else:
            require(project(p["parent_project"]).status not in ("Completed", "Cancelled"), "Projekt abgeschlossen.")
            d = frappe.get_doc(p)
            d.insert()
            verify(d, p)
        if submit and d.docstatus == 0:
            for row in d.time_logs:
                if row.task:
                    require(frappe.db.get_value("Task", row.task, "status") not in ("Completed", "Cancelled"), "Abgeschlossener Vorgang; manuell prüfen.")
            d.submit()
            verify(d, p)
        return {"state": "submitted" if d.docstatus == 1 else "draft", "ref": d.name}
    finally:
        frappe.flags.rs_rapport_api = False
