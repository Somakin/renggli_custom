"""Private, immutable report snapshots. Separate from financial transaction; no external HTML/URLs."""
import base64
import hashlib
import json
import re
from html import escape

import frappe
from .api import authorize, require
from .lifecycle import TABLE, ready, source_id, load_state, docs

ARCHIVE = '`rs_rapport_archive_item`'
MAX_BYTES = 20 * 1024 * 1024


def prepare_archive():
    frappe.db.sql(f'''CREATE TABLE IF NOT EXISTS {ARCHIVE} (
        source_id VARCHAR(64) NOT NULL,
        timesheet VARCHAR(140) NOT NULL,
        manifest CHAR(64) NOT NULL,
        item_key VARCHAR(32) NOT NULL,
        content_hash CHAR(64) NOT NULL,
        file_ref VARCHAR(140) NOT NULL,
        PRIMARY KEY (source_id,timesheet,manifest,item_key)
    ) ENGINE=InnoDB''')


def archive_ready():
    return bool(ready() and frappe.conf.get('rs_rapport_archive_enabled') in (1, True)
                and frappe.db.sql("SHOW TABLES LIKE 'rs_rapport_archive_item'"))


def valid_digest(s):
    return isinstance(s, str) and bool(re.fullmatch(r'[0-9a-f]{64}', s))


def render_snapshot(snapshot):
    """Only escaped scalar cells. No source-supplied markup, URLs or resource fetching."""
    require(isinstance(snapshot, dict), 'Archivsnapshot ungültig.')
    sections = snapshot.get('sections')
    require(isinstance(sections, list) and len(sections) <= 30, 'Archivabschnitte ungültig.')
    title = str(snapshot.get('title') or '')
    require(0 < len(title) <= 160, 'Archivtitel ungültig.')
    parts = ['<!doctype html><html><head><meta charset="utf-8"><style>body{font-family:Arial,sans-serif;color:#222;font-size:11pt;}h1{font-size:22pt;color:#841f1b;}h2{font-size:13pt;margin-top:20px;}table{border-collapse:collapse;width:100%;}td{border-bottom:1px solid #ddd;padding:5px;vertical-align:top;}td:first-child{width:36%;font-weight:bold;}tr{page-break-inside:avoid;}p{white-space:pre-wrap;word-wrap:break-word;}</style></head><body><p>Renggli Solution GmbH · Archivsnapshot</p><h1>'+escape(title)+'</h1>']
    count = 0
    for section in sections:
        require(isinstance(section, dict) and isinstance(section.get('rows'), list), 'Archivabschnitt ungültig.')
        parts.append('<h2>'+escape(str(section.get('heading') or '')[:160])+'</h2><table>')
        for row in section['rows']:
            count += 1
            require(count <= 2000 and isinstance(row, list) and len(row) == 2 and all(isinstance(x,str) and len(x)<=20000 for x in row),'Archivzeile ungültig.')
            parts.append('<tr><td>'+escape(row[0]).replace('\n','<br>')+'</td><td>'+escape(row[1]).replace('\n','<br>')+'</td></tr>')
        parts.append('</table>')
    parts.append('<p>Fotos, Originaldateien und Unterschrift werden separat privat am Timesheet archiviert. Dieser Snapshot ist nicht die Browser-Druckansicht.</p></body></html>')
    return ''.join(parts)


def lock_target(source, generation, ref):
    authorize()
    require(archive_ready(), 'Rapportarchiv noch nicht aktiviert.')
    root = source_id(source)
    require(re.fullmatch(r'[1-9][0-9]{0,14}', str(generation)), 'Ungültige Generation.')
    state = load_state(root, lock=True)
    require(int(state.generation) == int(generation) and state.current_ref == ref and ref, 'Archivziel nicht mehr aktuell; erneut abgleichen.')
    d, _ = docs(root, lock=True)
    require(d and d.name == ref, 'Archivziel widersprüchlich.')
    return root, d


def file_check(file_ref, ref, digest):
    f = frappe.get_doc('File',file_ref)
    f.check_permission('read')
    require(f.is_private and f.attached_to_doctype == 'Timesheet' and f.attached_to_name == ref, 'Archivdatei nicht privat am erwarteten Timesheet.')
    content = f.get_content(encodings=[])
    if isinstance(content, str):
        content = content.encode()
    require(hashlib.sha256(content).hexdigest()==digest, 'Archivdatei beschädigt oder verändert.')
    return f.name


@frappe.whitelist(methods=['POST'])
def archive_part(source, generation, ref, manifest, item_key, content_hash, filename='', data=None, snapshot_json=None):
    root, d = lock_target(source,generation,ref)
    require(valid_digest(manifest) and valid_digest(content_hash), 'Archivprüfsumme ungültig.')
    require(isinstance(item_key,str) and re.fullmatch(r'pdf|file-[1-9][0-9]{0,17}',item_key), 'Archivschlüssel ungültig.')
    found = frappe.db.sql(f'SELECT content_hash,file_ref FROM {ARCHIVE} WHERE source_id=%s AND timesheet=%s AND manifest=%s AND item_key=%s',(root,ref,manifest,item_key),as_dict=True)
    if found:
        if item_key != 'pdf':
            require(found[0].content_hash == content_hash,'Widersprüchliche Archivdatei.')
        return {'ref':file_check(found[0].file_ref,ref,found[0].content_hash),'key':item_key}
    if item_key == 'pdf':
        require(isinstance(snapshot_json,str) and len(snapshot_json.encode()) <= 1000000 and hashlib.sha256(snapshot_json.encode()).hexdigest()==content_hash==manifest, 'Archivsnapshot-Prüfsumme ungültig.')
        snapshot=json.loads(snapshot_json)
        require(snapshot.get('source')==root and snapshot.get('erp_ref')==ref, 'Archivsnapshot gehört zu anderem Rapport.')
        from frappe.utils.pdf import get_pdf
        binary=get_pdf(render_snapshot(snapshot), options={"disable-javascript": None, "disable-local-file-access": None})
        require(binary.startswith(b'%PDF-'), 'PDF-Erzeugung fehlgeschlagen.')
        filename='Arbeitsrapport.pdf'
    else:
        require(isinstance(data,str) and len(data)<=((MAX_BYTES+2)//3)*4, 'Archivdatei zu gross (max. 20 MiB).')
        binary=base64.b64decode(data,validate=True)
        require(len(binary)<=MAX_BYTES and hashlib.sha256(binary).hexdigest()==content_hash,'Archivdatei-Prüfsumme ungültig.')
        require(isinstance(filename,str) and re.fullmatch(r'[^/\\\x00-\x1f<>]{1,120}\.(?:jpg|jpeg|png|webp|heic|heif|pdf)',filename,re.I),'Archivdateiname ungültig.')
    digest=hashlib.sha256(binary).hexdigest()
    safe_name=root.replace(':','-')+'-'+manifest[:16]+'-'+item_key+'-'+filename
    # Frappe handles its configured upload limit and file permissions. Never use ignore_permissions.
    f=frappe.get_doc({'doctype':'File','file_name':safe_name,'is_private':1,'attached_to_doctype':'Timesheet','attached_to_name':d.name,'content':binary})
    f.insert()
    file_check(f.name,ref,digest)
    frappe.db.sql(f'INSERT INTO {ARCHIVE} (source_id,timesheet,manifest,item_key,content_hash,file_ref) VALUES (%s,%s,%s,%s,%s,%s)',(root,ref,manifest,item_key,digest,f.name))
    return {'ref':f.name,'key':item_key}
