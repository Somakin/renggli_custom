"""Payroll boundary for managed rapport documents, independent of transport."""
import frappe
from .api import ROLE, require
from decimal import Decimal
from frappe.utils import get_datetime, getdate


def integration_user():
    return frappe.session.user != 'Administrator' and ROLE in frappe.get_roles()


def guard(doc, method=None):
    before = doc.get_doc_before_save()
    was_rapport = bool(before and (before.get('custom_rs_entry_type') == 'Arbeitsrapport' or str(before.get('custom_rs_report_id') or '').startswith('RS-RAP:')))
    is_rapport = doc.get('custom_rs_entry_type') == 'Arbeitsrapport' or str(doc.get('custom_rs_report_id') or '').startswith('RS-RAP:')
    if integration_user() and not frappe.flags.get('rs_rapport_api'):
        require(False, 'Rapport-API-Benutzer darf Timesheets nur über die Integrations-API ändern.')
    if not (was_rapport or is_rapport):
        return
    require(doc.get('custom_rs_entry_type') == 'Arbeitsrapport', 'Rapport darf nicht als Personalzeit umklassifiziert werden.')
    require(not doc.get('employee') and not doc.get('user'), 'Rapport: Standard Employee/User müssen leer bleiben.')
    for row in doc.time_logs:
        require(row.activity_type == 'Arbeitsrapport' and row.project and row.get('custom_rs_report_employee'), 'Rapportposition ohne Projekt, Aktivität oder Mitarbeiter.')
    if method == 'on_trash' and doc.get('custom_rs_report_id'):
        require(False, 'Importierten Rapport nicht löschen: Importreferenz muss erhalten bleiben.')
    if was_rapport and before.get('custom_rs_report_id'):
        # Preserve identity and allocations; allow standard billing/status updates.
        for field in ('custom_rs_report_id', 'custom_rs_sync_hash', 'custom_rs_entry_type', 'company', 'parent_project', 'currency'):
            require(doc.get(field) == before.get(field), 'Importierte Rapportreferenz darf nicht verändert werden.')
        fields = ('activity_type', 'project', 'task', 'hours', 'from_time', 'to_time', 'custom_rs_report_employee', 'custom_rs_report_line_id', 'custom_rs_report_date', 'is_billable', 'costing_rate', 'billing_rate')
        def signature(d):
            def normalize(row, field):
                value = row.get(field)
                if field in ('hours', 'is_billable', 'costing_rate', 'billing_rate'):
                    return str(Decimal(str(value or 0)).normalize())
                if field in ('from_time', 'to_time'):
                    return str(get_datetime(value)) if value else ''
                if field == 'custom_rs_report_date':
                    return str(getdate(value)) if value else ''
                return str(value or '')
            return sorted(tuple(normalize(r, f) for f in fields) for r in d.time_logs)
        require(signature(doc) == signature(before), 'Importierte Rapportstunden nicht manuell verändern; Korrektur separat abgleichen.')
    if method == 'before_submit' and doc.get('custom_rs_report_id'):
        require(frappe.conf.get('rs_rapport_allow_submit') in (1, True), 'Einreichung importierter Rapporte ERP-seitig gesperrt.')
        for row in doc.time_logs:
            if row.task:
                require(frappe.db.get_value('Task', row.task, 'status') not in ('Completed', 'Cancelled'), 'Abgeschlossener Vorgang; manuell prüfen.')


def task_guard(doc, method=None):
    if integration_user() and not frappe.flags.get('rs_rapport_api'):
        require(False, 'Rapport-API-Benutzer darf Tasks nur über die Integrations-API ändern.')
