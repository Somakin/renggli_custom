"""Explicit idempotent setup; does not enable the API or change existing fields."""
import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from .api import ROLE


def prepare():
    if not frappe.get_meta('Timesheet Detail').has_field('custom_rs_report_date'):
        create_custom_fields({'Timesheet Detail': [{
            'fieldname': 'custom_rs_report_date', 'label': 'Rapportdatum (Datum)',
            'fieldtype': 'Date', 'insert_after': 'custom_rs_report_line_id', 'reqd': 0,
        }]})
    if not frappe.db.exists('Role', ROLE):
        frappe.get_doc({'doctype': 'Role', 'role_name': ROLE, 'desk_access': 1}).insert()
    return 'Datumsfeld und Rolle vorhanden. Keine API aktiviert; Berechtigungen separat konfigurieren.'


def prepare_lifecycle():
    from .lifecycle import prepare_state
    prepare_state()
    from .archive import prepare_archive
    prepare_archive()
    return 'Lifecycle-Tabelle vorhanden; API bleibt bis zur expliziten Freigabe deaktiviert.'
