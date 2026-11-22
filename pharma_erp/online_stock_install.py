"""Native Custom Field definitions, additive columns only, feature OFF."""
import json,re
import frappe
from frappe.utils import cint
from pharma_erp.online_stock_policy import VERSION

def field(name,label,kind='Data',**kw):return dict(fieldname=name,label=label,fieldtype=kind,read_only=1,no_copy=1,**kw)
FIELDS={
 'Pharmacy POS Settings':[
  dict(fieldname='online_stock_section',label='Online Stock Fulfilment',fieldtype='Section Break'),
  dict(fieldname='enable_online_stock_fulfilment',label='Enable Stock Fulfilment for New Online Orders',fieldtype='Check',default='0',description='New online orders reserve stock on confirmation and issue it through their Sales Invoice. Existing managed orders retain their policy when switched off.')],
 'Online Order':[
  dict(fieldname='custom_online_stock_section',label='Stock Fulfilment',fieldtype='Section Break'),
  field('custom_online_stock_state','Stock Fulfilment Status','Select',options='Legacy\nPending\nReserved\nIssued\nReleased\nNo Stock Items',allow_on_submit=1),
  field('custom_online_stock_sales_order','Stock Reservation Order','Link',options='Sales Order',allow_on_submit=1),
  field('custom_online_stock_policy','Online Stock Policy',hidden=1,allow_on_submit=1),
  field('custom_online_stock_locations','Online Location Control Snapshot','Check',hidden=1,allow_on_submit=1)],
 'Sales Order':[field('custom_online_stock_owner','Online Stock Reservation Owner','Check',hidden=1)],
 'Sales Order Item':[field('custom_online_order_row','Online Order Row',hidden=1),field('custom_online_stock_plan','Online Stock Allocation','Long Text',hidden=1)],
 'Sales Invoice':[field('custom_online_stock_policy','Online Stock Policy',hidden=1,is_virtual=1,options=''),field('custom_online_stock_sales_order','Stock Reservation Order',hidden=1,is_virtual=1,options='')],
 'Sales Invoice Item':[field('custom_online_order_row','Online Order Row',hidden=1),field('custom_online_stock_source','Online Stock Source','Long Text',hidden=1),dict(fieldname='custom_online_return_location',label='Return Storage Location',fieldtype='Link',options='Pharmacy Storage Location',no_copy=1,depends_on='eval:parent.is_return')],
}
def counts():return {dt:frappe.db.count(dt) for dt in ('Online Order','Sales Order','Sales Invoice','Stock Reservation Entry','Stock Ledger Entry','GL Entry','Bin','Pharmacy Location Balance','Pharmacy Location Movement')}

HEADER_FIELDS=('custom_online_stock_policy','custom_online_stock_sales_order')
META_PROPS=('label','fieldtype','options','default','read_only','hidden','no_copy','allow_on_submit','depends_on','is_virtual')
NUMBER_PROPS={'read_only','hidden','no_copy','allow_on_submit','is_virtual'}
def _norm(key,value):return cint(value) if key in NUMBER_PROPS else str(value or '')
def _matches(row,df):
    keys=set(df)&set(META_PROPS)|{'is_virtual'}
    return all(_norm(key,row.get(key))==_norm(key,df.get(key)) for key in keys)
def _old_header(df):
    old=dict(df);old['is_virtual']=0
    if df['fieldname']=='custom_online_stock_sales_order':old.update(fieldtype='Link',options='Sales Order')
    return old

def install():
    """Recover the reviewed R2 partial schema without any physical DDL.

    The two absent Sales Invoice columns are replaced by virtual metadata.
    Durable policy/owner remain on Online Order and native invoice-item SO links.
    """
    frappe.only_for('System Manager')
    if (frappe.conf.get('db_type') or 'mariadb')!='mariadb':frappe.throw('Reviewed recovery requires MariaDB.')
    for flag in ('enable_online_stock_fulfilment','enable_location_stock_control'):
        if cint(frappe.db.get_single_value('Pharmacy POS Settings',flag)):frappe.throw('Recover with online and POS location switches OFF.')
    before=counts();pending=[]
    for dt,definitions in FIELDS.items():
        physical=set(frappe.db.get_table_columns(dt)) if dt!='Pharmacy POS Settings' else set()
        for df in definitions:
            name=df['fieldname']
            rows=frappe.get_all('Custom Field',filters={'dt':dt,'fieldname':name},fields=['name','dt','fieldname',*META_PROPS])
            if len(rows)!=1:frappe.throw('Recovery requires the exact reviewed Custom Field metadata.')
            row=rows[0]
            if dt=='Sales Invoice' and name in HEADER_FIELDS:
                if name in physical:frappe.throw('A target Sales Invoice column exists; inspect before recovery.')
                if not _matches(row,df):
                    if not _matches(row,_old_header(df)):frappe.throw('An invoice header field differs from the reviewed old/new definitions.')
                    pending.append((row.name,df))
            elif not _matches(row,df):frappe.throw('An unrelated reviewed field definition differs.')
            elif df['fieldtype'] not in {'Section Break','Column Break','Tab Break','HTML','Button'} and dt!='Pharmacy POS Settings' and name not in physical:
                frappe.throw('A required existing stock field column is missing.')
    if frappe.db.count('Property Setter',{'doc_type':'Sales Invoice','field_name':['in',HEADER_FIELDS]}):
        frappe.throw('A Property Setter targets the new invoice header fields; inspect before recovery.')
    original_updatedb=frappe.db.updatedb;original_ddl=frappe.db.sql_ddl;original_sql=frappe.db.sql
    previous_create_flag=frappe.flags.get('in_create_custom_fields')
    original_enqueue=frappe.enqueue;original_sendmail=frappe.sendmail
    def blocked(*args,**kwargs):frappe.throw('DDL/background/email is blocked during metadata-only recovery.')
    def guarded_sql(query,*args,**kwargs):
        if re.match(r'^\s*(ALTER|CREATE|DROP|TRUNCATE|RENAME)\b',str(query),re.I):blocked()
        return original_sql(query,*args,**kwargs)
    changes=[]
    try:
        frappe.flags.in_create_custom_fields=True
        frappe.db.updatedb=blocked;frappe.db.sql_ddl=blocked;frappe.db.sql=guarded_sql
        frappe.enqueue=blocked;frappe.sendmail=blocked
        for name,definition in pending:
            doc=frappe.get_doc('Custom Field',name)
            doc.is_virtual=1;doc.fieldtype='Data';doc.options=None
            doc.save(ignore_permissions=True,ignore_version=True)
            changes.append(definition['fieldname'])
    finally:
        frappe.db.updatedb=original_updatedb;frappe.db.sql_ddl=original_ddl;frappe.db.sql=original_sql
        frappe.flags.in_create_custom_fields=previous_create_flag
        frappe.enqueue=original_enqueue;frappe.sendmail=original_sendmail
    frappe.cache.hdel('table_columns','tabSales Invoice');frappe.clear_cache(doctype='Sales Invoice')
    if counts()!=before:frappe.throw('Business counts changed during recovery; review required.')
    meta=frappe.get_meta('Sales Invoice',cached=False)
    for name in HEADER_FIELDS:
        df=meta.get_field(name)
        if not df or not cint(df.is_virtual) or df.fieldtype!='Data' or df.options:frappe.throw('Virtual header recovery did not complete.')
        if frappe.db.has_column('Sales Invoice',name):frappe.throw('Unexpected physical invoice column after metadata recovery.')
    print(json.dumps(dict(status='RECOVERED_FEATURE_OFF',policy=VERSION,metadata_fields_changed=changes,physical_ddl_count=0,business_counts=before,new_pages=0,new_doctypes=0,native_acceptance='NOT_RUN'),sort_keys=True))
