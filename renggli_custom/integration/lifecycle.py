"""Opt-in v1.3 lifecycle. MariaDB transaction serializes each source; never commits here."""
import re
from html import escape

import frappe
from .api import (authorize, schema, check_rapport_controller, canonical_payload,
                  verify, require, rapport_user, project, TASK_FIELD, existing)

TABLE = '`rs_rapport_sync_state`'


def source_id(value):
    require(isinstance(value, str) and re.fullmatch(r'RS-RAP:[1-9][0-9]{0,17}', value), 'Ungültige Rapport-ID.')
    return value


def revision_number(root, key):
    if key == root:
        return 1
    m = re.fullmatch(re.escape(root) + r':R:([2-9]|[1-9][0-9]+)', key or '')
    require(m, 'Ungültige Rapportrevision.')
    return int(m.group(1))


def prepare_state():
    # DDL is explicit setup only, never part of a document transaction.
    frappe.db.sql(f'''CREATE TABLE IF NOT EXISTS {TABLE} (
        source_id VARCHAR(64) NOT NULL PRIMARY KEY,
        generation BIGINT NOT NULL DEFAULT 0,
        desired_hash VARCHAR(64) NOT NULL DEFAULT '',
        desired_action VARCHAR(12) NOT NULL DEFAULT '',
        current_ref VARCHAR(140) NOT NULL DEFAULT ''
    ) ENGINE=InnoDB''')


def ready():
    return bool(frappe.conf.get('rs_rapport_lifecycle_enabled') in (1, True)
                and frappe.db.sql("SHOW TABLES LIKE 'rs_rapport_sync_state'"))


def load_state(root, lock=False):
    if lock:
        frappe.db.sql(f'INSERT INTO {TABLE} (source_id) VALUES (%s) ON DUPLICATE KEY UPDATE source_id=VALUES(source_id)', root)
    rows = frappe.db.sql(f'SELECT * FROM {TABLE} WHERE source_id=%s' + (' FOR UPDATE' if lock else ''), root, as_dict=True)
    return rows[0] if rows else None


def docs(root, lock=False):
    rows = frappe.db.sql('''SELECT name, custom_rs_report_id, docstatus FROM `tabTimesheet`
        WHERE custom_rs_report_id=%s OR custom_rs_report_id LIKE %s''' + (' FOR UPDATE' if lock else ''), (root, root + ':R:%'), as_dict=True)
    rows.sort(key=lambda x: revision_number(root, x.custom_rs_report_id))
    require(sum(int(x.docstatus) < 2 for x in rows) <= 1, 'Mehrere aktive ERP-Revisionen; manuell prüfen.')
    require(not rows or all(int(x.docstatus) == 2 for x in rows[:-1]), 'ERP-Revisionsfolge widersprüchlich.')
    if not rows:
        return None, 0
    d = frappe.get_doc('Timesheet', rows[-1].name, for_update=lock)
    d.check_permission('read')
    require(d.custom_rs_entry_type == 'Arbeitsrapport' and not d.employee and d.user == rapport_user() and d.owner == rapport_user(), 'ERP-Rapportidentität widersprüchlich.')
    require(d.company == frappe.conf.get('rs_rapport_company'), 'ERP-Rapportfirma widersprüchlich.')
    return d, revision_number(root, d.custom_rs_report_id)


def billed(d):
    # Include draft invoices and line-level billing links; never cancel invoices.
    if d.get('sales_invoice') or d.get('salary_slip') or d.get('per_billed') or d.get('total_billed_hours') or d.get('total_billed_amount') or any(r.get('sales_invoice') for r in d.time_logs):
        return True
    if frappe.db.exists('DocType', 'Sales Invoice Timesheet'):
        meta = frappe.get_meta('Sales Invoice Timesheet')
        require(meta.has_field('time_sheet'), 'Rechnungsverknüpfung nicht prüfbar.')
        if frappe.db.sql('''SELECT 1 FROM `tabSales Invoice Timesheet` t
            JOIN `tabSales Invoice` i ON i.name=t.parent
            WHERE t.time_sheet=%s AND i.docstatus<2 LIMIT 1''', d.name):
            return True
    # Standard cancellation checks are still executed by d.cancel().
    return False


def status_of(d, revision, state=None):
    if not d:
        return {'state': 'skipped', 'ref': '', 'revision': 0, 'billed': False, 'generation': int(state.generation) if state else 0}
    return {'state': {0:'draft',1:'submitted',2:'cancelled'}[int(d.docstatus)], 'ref': d.name,
            'revision': revision, 'billed': billed(d), 'erp_status': d.status,
            'generation': int(state.generation) if state else 0,
            'hash': d.custom_rs_sync_hash}


def validate_state(state, generation, action, digest):
    require(generation >= int(state.generation), 'Veraltete lokale Generation; nicht übertragen.')
    if generation == int(state.generation):
        require(state.desired_action == action and state.desired_hash == digest, 'Generation mit widersprüchlichem Inhalt.')


def matches_allocation(d, p):
    # Compare immutable business rows, not the note or the source revision ID.
    if any(d.get(k) != p[k] for k in ('parent_project', 'company', 'currency')) or len(d.time_logs) != len(p['time_logs']):
        return False
    from .validation import allocation_signature
    a = allocation_signature(d)
    b = allocation_signature(frappe.get_doc(p))
    return a == b


def save_state(root, generation, action, digest, ref):
    frappe.db.sql(f'UPDATE {TABLE} SET generation=%s, desired_action=%s, desired_hash=%s, current_ref=%s WHERE source_id=%s', (generation, action, digest, ref, root))


@frappe.whitelist(methods=['GET'])
def read_status(kind, source):
    authorize()
    require(ready(), 'Rapport-Lebenszyklus noch nicht aktiviert.')
    if kind == 'task':
        require(isinstance(source, str) and re.fullmatch(r'RS-TASK:[1-9][0-9]*', source), 'Ungültige Vorgangs-ID.')
        t = existing('Task', TASK_FIELD, source)
        if not t:
            return {'state':'skipped','ref':''}
        project(t.project)
        return {'state':'synced','ref':t.name,'erp_status':t.status}
    require(kind == 'report', 'Ungültiger Quelltyp.')
    root = source_id(source)
    d, revision = docs(root)
    return status_of(d, revision, load_state(root))


@frappe.whitelist(methods=['POST'])
def sync_report(source, generation, action='active', payload=None, submit=0, reason=''):
    authorize(); schema(); check_rapport_controller()
    require(ready(), 'Rapport-Lebenszyklus noch nicht aktiviert.')
    root = source_id(source)
    require(re.fullmatch(r'[1-9][0-9]{0,14}', str(generation)), 'Ungültige Generation.')
    generation = int(generation)
    require(action in ('active','cancel'), 'Ungültige Rapportaktion.')
    require(str(submit) in ('0','1'), 'Ungültiger Einreichungsmodus.')
    submit = str(submit) == '1'
    reason = str(reason or '').strip()
    require(len(reason) <= 1000, 'Änderungsgrund zu lang.')
    p = None
    if action == 'active':
        p = canonical_payload(frappe.parse_json(payload) if isinstance(payload, str) else payload)
        require(p['custom_rs_report_id'] == root, 'Rapport-ID widersprüchlich.')
    if p and frappe.get_meta('Timesheet').has_field('title'):
        p['title'] = 'Arbeitsrapport ' + root.split(':')[1]
    digest = p['custom_rs_sync_hash'] if p else ''
    state = load_state(root, lock=True)
    validate_state(state, generation, action, digest)
    d, rev = docs(root, lock=True)
    if state.current_ref:
        require(d and state.current_ref == d.name, 'ERP-Revision wurde extern verändert; manuell prüfen.')
    if d and d.docstatus == 2 and state.desired_action != 'cancel' and action == 'cancel':
        # Explicit local cancellation acknowledges an existing ERP cancellation.
        require(reason, 'Stornierungsgrund fehlt.')
    if d and d.docstatus < 2 and p:
        require({int(r.is_billable or 0) for r in d.time_logs} == {int(r['is_billable']) for r in p['time_logs']}, 'Verrechenbarkeit geändert; manuell prüfen.')
    frappe.flags.rs_rapport_api = True
    try:
        if action == 'cancel':
            if d and int(d.docstatus) < 2:
                require(reason, 'Stornierungsgrund fehlt.')
                require(not billed(d), 'Rapport bereits verrechnet oder mit Rechnung verknüpft; manuell prüfen.')
                if d.docstatus == 0:
                    d.discard()
                else:
                    d.cancel()
                d.add_comment('Info', 'Renggli: Stornierung – ' + escape(reason))
                d.reload()
                require(d.docstatus == 2, 'Storno nicht bestätigt.')
            save_state(root, generation, action, digest, d.name if d else '')
            return status_of(d, rev, load_state(root))
        # No replacement for manually cancelled ERP documents unless the tool previously cancelled them.
        if d and d.docstatus == 2:
            require(state.desired_action == 'cancel', 'Rapport im ERP storniert; manuell prüfen.')
        if d and d.docstatus < 2 and d.custom_rs_sync_hash == digest:
            q = dict(p, custom_rs_report_id=d.custom_rs_report_id)
            verify(d, q)
        elif d and d.docstatus < 2 and matches_allocation(d, p):
            # A note-only change must not cancel a booked Timesheet. Source text remains in the tool.
            q = dict(p, custom_rs_report_id=d.custom_rs_report_id, custom_rs_sync_hash=d.custom_rs_sync_hash)
            verify(d, q)
        elif d and d.docstatus == 0:
            require(reason, 'Änderungsgrund für Rapportkorrektur fehlt.')
            require(not billed(d), 'Rapport bereits verrechnet; manuell prüfen.')
            require(project(p['parent_project']).status not in ('Completed','Cancelled'), 'Projekt abgeschlossen.')
            p['custom_rs_report_id'] = d.custom_rs_report_id
            frappe.flags.rs_rapport_draft_update = d.name
            try:
                for k,v in p.items():
                    if k not in ('doctype','naming_series','time_logs'):
                        d.set(k,v)
                d.set('time_logs',[])
                for row in p['time_logs']:
                    d.append('time_logs',row)
                d.save()
                verify(d,p)
                d.add_comment('Info', 'Renggli: Entwurf korrigiert – ' + escape(reason))
            finally:
                frappe.flags.rs_rapport_draft_update = None
        else:
            require(project(p['parent_project']).status not in ('Completed','Cancelled'), 'Projekt abgeschlossen.')
            previous = d
            if previous:
                require(reason, 'Änderungsgrund für Rapportrevision fehlt.')
                require(not billed(previous), 'Rapport bereits verrechnet oder mit Rechnung verknüpft; manuell prüfen.')
                if previous.docstatus == 1:
                    require(submit, 'Gebuchten Rapport nicht durch Entwurf ersetzen.')
                    require(frappe.conf.get('rs_rapport_allow_submit') in (1,True), 'Einreichen ERP-seitig gesperrt.')
                    previous.cancel()
                    previous.add_comment('Info', 'Renggli: Berichtigung – ' + escape(reason))
                rev += 1
                p['custom_rs_report_id'] = root + ':R:' + str(rev)
                p['amended_from'] = previous.name
            else:
                rev = 1
            d = frappe.get_doc(p)
            d.insert()
            verify(d,p)
            if previous:
                d.add_comment('Info', 'Renggli: Neue Revision – ' + escape(reason))
        if submit and d.docstatus == 0:
            require(frappe.conf.get('rs_rapport_allow_submit') in (1,True), 'Einreichen ERP-seitig gesperrt.')
            for row in d.time_logs:
                if row.task:
                    require(frappe.db.get_value('Task', row.task, 'status') not in ('Completed','Cancelled'), 'Abgeschlossener Vorgang; manuell prüfen.')
            d.submit()
        # Recheck the persisted document after standard save/submit hooks, including billing rates.
        expected_id, expected_hash = d.custom_rs_report_id, d.custom_rs_sync_hash
        d.reload()
        verify(d, dict(p, custom_rs_report_id=expected_id, custom_rs_sync_hash=expected_hash))
        # All document writes and metadata update are in the same Frappe request transaction.
        save_state(root,generation,action,digest,d.name)
        return status_of(d,rev,load_state(root))
    finally:
        frappe.flags.rs_rapport_api = False
