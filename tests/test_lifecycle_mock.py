"""Test the actual orchestration with in-memory fake documents. NOT a Frappe runtime test."""
import copy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
class D(dict):
    def __getattr__(self,key):
        try:return self[key]
        except KeyError:raise AttributeError(key) from None
    __setattr__ = dict.__setitem__
class FakeValidation(Exception): pass
f=ModuleType('frappe'); f.flags=D(); f.conf=D(rs_rapport_allow_submit=1,rs_rapport_lifecycle_enabled=1,rs_rapport_user='technical'); f.whitelist=lambda **kw: lambda func:func; f.throw=lambda msg: (_ for _ in ()).throw(FakeValidation(msg)); f.parse_json=__import__('json').loads
f.get_meta=lambda dt:SimpleNamespace(has_field=lambda key:True)
f.db=SimpleNamespace(get_value=lambda *a:'Open')
sys.modules['frappe']=f
u=ModuleType('frappe.utils');u.get_datetime=lambda v:v;u.getdate=lambda v:v;sys.modules[u.__name__]=u
h=ModuleType('frappe.utils.html_utils');h.sanitize_html=lambda x:x;sys.modules[h.__name__]=h
from renggli_custom.integration import lifecycle as l, archive as a, validation as v
l.authorize=lambda:None;l.schema=lambda:None;l.check_rapport_controller=lambda:None;l.ready=lambda:True;l.project=lambda *a:SimpleNamespace(status='Open');l.canonical_payload=lambda p:copy.deepcopy(p)
class Doc(D):
    def __init__(self,p):
        super().__init__(copy.deepcopy(p));self.docstatus=0;self.name='TS-'+str(len(documents)+1);self.time_logs=[D(r) for r in self.time_logs];self.status='Draft';self.owner='technical';self.employee='';self.user='technical';self.billed=False
    def insert(self):
        if fail_insert: raise FakeValidation('insert failed')
        documents.append(self)
    def submit(self):self.docstatus=1;self.status='Submitted'
    def cancel(self):self.docstatus=2;self.status='Cancelled'
    def discard(self):self.cancel()
    def add_comment(self,*args):pass
    def reload(self):pass
    def save(self):pass
    def set(self,k,v):self[k]=v
    def append(self,k,v):self[k].append(D(v))
root='RS-RAP:63'; documents=[]; fail_insert=False; state=D(generation=0,desired_hash='',desired_action='',current_ref='')
f.get_doc=lambda p:Doc(p)
l.load_state=lambda *args,**kw:state
l.docs=lambda *args,**kw:(documents[-1],len(documents)) if documents else (None,0)
l.billed=lambda d:d.billed
l.matches_allocation=lambda d,p:d.parent_project==p['parent_project'] and d.time_logs==p['time_logs']
def verify(d,p):
    assert d.custom_rs_report_id==p['custom_rs_report_id'] and d.custom_rs_sync_hash==p['custom_rs_sync_hash']
    assert d.parent_project==p['parent_project'] and d.time_logs==p['time_logs']
l.verify=verify
def save_state(root,generation,action,digest,ref):state.update(generation=generation,desired_hash=digest,desired_action=action,current_ref=ref)
l.save_state=save_state

def payload(hours,digest,project='P'):
    return {'custom_rs_report_id':root,'custom_rs_sync_hash':digest*64,'parent_project':project,'time_logs':[{'hours':hours,'task':'','is_billable':1}]}
def sync(g,act='active',hours=6,digest='a',submit=1,reason='',project='P'):
    # Simulate request transaction rollback on exception. Actual MariaDB atomicity is not tested here.
    old=copy.deepcopy(documents),copy.deepcopy(state)
    try:return l.sync_report(root,g,act,payload(hours,digest,project),submit,reason)
    except BaseException:
        documents[:]=old[0];state.clear();state.update(old[1]);raise

def review(fn):
    try:fn()
    except FakeValidation:return
    raise AssertionError('expected rejection')
assert sync(1,submit=0)['state']=='draft';assert len(documents)==1
assert sync(2,hours=7,digest='b',submit=0,reason='adjust')['ref']=='TS-1';assert len(documents)==1
assert sync(3,hours=7,digest='b')['state']=='submitted';assert len(documents)==1
assert sync(3,hours=7,digest='b')['ref']=='TS-1'
assert sync(4,hours=7,digest='c')['ref']=='TS-1' # note-only changed
review(lambda:sync(3,hours=7,digest='b')) # stale generation
review(lambda:sync(5,hours=8,digest='d')) # missing reason
assert sync(5,hours=8,digest='d',reason='correct')['revision']==2
assert [d.docstatus for d in documents]==[2,1]
assert documents[-1].custom_rs_report_id==root+':R:2' and documents[-1].amended_from=='TS-1'
assert sync(5,hours=8,digest='d',reason='correct')['ref']=='TS-2' # lost response
fail_insert=True;review(lambda:sync(6,hours=9,digest='e',reason='failure'));fail_insert=False
assert [d.docstatus for d in documents]==[2,1] and state.generation==5
# Billed or linked invoice = no correction / cancellation.
documents[-1].billed=True
review(lambda:sync(6,hours=9,digest='e',reason='correct'))
review(lambda:sync(6,'cancel',reason='cancel'))
documents[-1].billed=False
assert sync(6,'cancel',reason='cancel')['state']=='cancelled';assert sync(6,'cancel',reason='cancel')['ref']=='TS-2'
assert sync(7,hours=8,digest='d',reason='restore')['revision']==3
assert [d.docstatus for d in documents]==[2,2,1]
# Revision 10+ permitted; payroll identity still guarded.
assert v.managed_rapport(D(custom_rs_entry_type='Arbeitsrapport',custom_rs_report_id=root+':R:10'))
assert not v.managed_rapport(D(custom_rs_entry_type='Personal',custom_rs_report_id=root))
assert l.revision_number(root,root+':R:10')==10
assert '&lt;img' in a.render_snapshot({'title':'<img>','sections':[{'heading':'<script>','rows':[['x','<iframe src="https://evil.invalid">']]}]})
assert '<iframe' not in a.render_snapshot({'title':'x','sections':[{'heading':'x','rows':[['x','<iframe>']]}]})
print('OK: draft update, submit, idempotency, nonfinancial change, stale generation, correction, mock rollback, billed guard, cancel, restore, revision and HTML escape')
