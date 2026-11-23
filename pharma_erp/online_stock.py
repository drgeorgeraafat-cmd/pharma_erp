"""Opt-in online stock commitments. Native ERPNext owns SRE/SLE/GL/Bin writes."""
from __future__ import annotations
import json
from collections import defaultdict
from contextlib import contextmanager
import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate
from pharma_erp.online_stock_policy import VERSION, qty, stock_quantity, allocate, cap_shared_locations, remaining_parts, assert_groups, assert_return, owner_ceiling
FLAG='enable_online_stock_fulfilment'
POLICY='custom_online_stock_policy'
OWNER='custom_online_stock_sales_order'
STATE='custom_online_stock_state'
LOCATIONS='custom_online_stock_locations'
PLAN='custom_online_stock_plan'
ORDER_ROW='custom_online_order_row'
SOURCE='custom_online_stock_source'
SO_MARKER='custom_online_stock_owner'
EPS=.000001

def clean(value):return str(value or '').strip()
def dump(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),default=str)
def load(value):
    try:result=json.loads(value or '[]')
    except (ValueError,TypeError):frappe.throw(_('Invalid online stock source evidence.'))
    required={'stock_qty','order_row','item_code','warehouse','batch_no','retail_price_lot','location','conversion_factor','uom','gross_rate'}
    if not isinstance(result,(dict,list)):frappe.throw(_('Invalid online stock source evidence.'))
    for part in result if isinstance(result,list) else [result]:
        if not isinstance(part,dict) or not required<=set(part):frappe.throw(_('Incomplete online stock evidence.'))
        try:
            if qty(part['stock_qty'])<=0 or stock_quantity(1,part['conversion_factor'])<=0:raise ValueError()
        except ValueError:frappe.throw(_('Invalid online stock quantity.'))
    return result

def feature_enabled():return bool(frappe.get_meta('Pharmacy POS Settings').has_field(FLAG) and cint(frappe.db.get_single_value('Pharmacy POS Settings',FLAG)))
def _order_stock_field(order_name,field):
    if not order_name or not frappe.get_meta('Online Order').has_field(field) or not frappe.db.has_column('Online Order',field):return None
    return frappe.db.get_value('Online Order',order_name,field)

def managed(doc):
    if doc.get('doctype')=='Sales Invoice':
        # Invoice header fields are virtual; its existing Online Order link is
        # the durable policy source. Client-supplied virtual values are not authority.
        return bool(not cint(doc.get('is_return')) and clean(_order_stock_field(clean(doc.get('custom_online_order')),POLICY))==VERSION)
    return clean(doc.get(POLICY))==VERSION

def invoice_owner(doc):
    if doc.get('doctype')!='Sales Invoice':return doc.get(OWNER)
    order_name=clean(doc.get('custom_online_order'))
    if cint(doc.get('is_return')) and doc.get('return_against'):
        order_name=clean(frappe.db.get_value('Sales Invoice',doc.return_against,'custom_online_order'))
    owner=clean(_order_stock_field(order_name,OWNER))
    supplied=clean(doc.get(OWNER))
    if supplied and supplied!=owner:frappe.throw(_('Online invoice owner differs from its durable Online Order link.'))
    return owner or None


def lock_scope(item,warehouse):frappe.db.sql('SELECT name FROM `tabBin` WHERE item_code=%s AND warehouse=%s FOR UPDATE',(item,warehouse))
@contextmanager
def excluding_owner(owner):
    prior=frappe.flags.get('online_stock_owner');frappe.flags.online_stock_owner=owner
    try:yield
    finally:frappe.flags.online_stock_owner=prior

def held_parts(item,warehouse,*,for_update=False):
    if not frappe.get_meta('Sales Order Item').has_field(PLAN) or not frappe.get_meta('Sales Order').has_field(SO_MARKER):return []
    if not frappe.db.has_column('Sales Order Item',PLAN) or not frappe.db.has_column('Sales Order',SO_MARKER):return []
    rows=frappe.db.sql('SELECT i.parent,i.custom_online_stock_plan,s.reserved_qty,s.delivered_qty FROM `tabStock Reservation Entry` s '
        'INNER JOIN `tabSales Order Item` i ON i.parent=s.voucher_no AND i.name=s.voucher_detail_no '
        'INNER JOIN `tabSales Order` o ON o.name=i.parent WHERE s.voucher_type="Sales Order" AND s.docstatus=1 AND o.docstatus=1 '
        'AND o.custom_online_stock_owner=1 AND s.item_code=%s AND s.warehouse=%s AND s.reserved_qty>s.delivered_qty ORDER BY s.name'+(' FOR UPDATE' if for_update else ''),(item,warehouse),as_dict=True)
    result=[]
    for row in rows:
        if clean(row.parent)==clean(frappe.flags.get('online_stock_owner')):continue
        parts=remaining_parts(load(row.get(PLAN)),row.delivered_qty)
        if qty(sum(qty(p['stock_qty']) for p in parts))!=qty(row.reserved_qty)-qty(row.delivered_qty):frappe.throw(_('Reservation source evidence differs from native SRE.'))
        result.extend(parts)
    return result

def held_qty(item,warehouse,*,location=None,batch_no=None,retail_price_lot=None,for_update=False):
    total=0
    for part in held_parts(item,warehouse,for_update=for_update):
        if any(wanted is not None and clean(part.get(key))!=clean(wanted) for key,wanted in [('location',location),('batch_no',batch_no),('retail_price_lot',retail_price_lot)]):continue
        total+=flt(part['stock_qty'])
    return flt(total,6)

def item_flags(code):
    item=frappe.db.get_value('Item',code,['name','is_stock_item','disabled','has_batch_no','has_serial_no','stock_uom'],as_dict=True)
    if not item or cint(item.disabled):frappe.throw(_('An active Item is required.'))
    if cint(item.has_serial_no):frappe.throw(_('Online serial allocation requires a separate reviewed serial flow.'))
    return item

def context_for(order):
    from pharma_erp.pharma_erp.branch_operational_integration import require_online_order_context,online_role
    return {**require_online_order_context(order),'role':online_role(order.fulfilment_method)}

def availability(order,item,*,source_type='stock',source_name=''):
    from pharma_erp.pharma_erp.unified_stock_availability import get_unified_stock_availability
    ctx=context_for(order)
    return get_unified_stock_availability(item_code=item,branch=ctx['branch'],operational_role=ctx['role'],warehouse=ctx['warehouse'],source_type=source_type,source_name=source_name,enforce_permissions=False,include_open_orders=True)

def assert_review_qty(order,item_code,amount,uom):
    if not managed(order):return
    item=item_flags(item_code)
    if not cint(item.is_stock_item):return
    from pharma_erp.pharma_erp.doctype.online_order.online_order import _conversion_factor
    if stock_quantity(amount,_conversion_factor(item_code,uom))>qty(availability(order,item_code)['quantities']['available_to_promise']):frappe.throw(_('Approved online quantity exceeds saleable stock after commitments.'))

def validate_order(doc,method=None):
    old=doc.get_doc_before_save()
    if doc.is_new():
        doc.set(POLICY,VERSION if feature_enabled() else '')
        doc.set(OWNER,None);doc.set(LOCATIONS,0);doc.set(STATE,'Pending' if managed(doc) else 'Legacy')
    elif old:
        if any(clean(doc.get(k))!=clean(old.get(k)) for k in (POLICY,OWNER,LOCATIONS)):frappe.throw(_('Online stock policy and owner are immutable.'))
    if managed(doc) and doc.status in {'Ready for Pickup','Ready for Delivery','Out for Delivery','Delivered','Completed'}:
        inv=frappe.get_doc('Sales Invoice',doc.sales_invoice) if doc.sales_invoice else None
        if not inv or inv.docstatus!=1 or not cint(inv.update_stock) or not managed(inv):frappe.throw(_('Stock-controlled fulfilment requires its submitted stock invoice.'))

def before_order_save(doc,method=None):
    if not managed(doc):return
    if doc.status=='Confirmed' and not doc.get(OWNER):reserve_order(doc)
    elif doc.status=='Cancelled':release_order(doc)

def reservation_role(owner):
    order=frappe.get_doc('Online Order',owner.get('custom_online_order'))
    if not managed(order) or order.company!=owner.company or order.branch!=owner.get('custom_pharmacy_branch'):frappe.throw(_('Foreign online reservation owner.'))
    creating=clean(frappe.flags.get('online_stock_confirming'))==order.name
    if order.get(OWNER)!=owner.name and not (creating and not order.get(OWNER)):frappe.throw(_('Unbound online reservation owner.'))
    return context_for(order)['role']

def _sources(order,row,item,locations):
    from pharma_erp.pharma_erp.doctype.online_order.online_order import _conversion_factor
    warehouse=context_for(order)['warehouse'];factor=_conversion_factor(item.name,row.uom)
    gross=flt(row.approved_rate or row.listed_rate);price=gross/factor;sources=[]
    if cint(item.has_batch_no):
        from pharma_erp.pharma_erp.unified_stock_availability import _batch_rows,_active_sre_rows
        batches=_batch_rows(item.name,warehouse,sre_rows=_active_sre_rows(item.name,warehouse),as_of_date=getdate(nowdate()))
        for batch in sorted(batches,key=lambda b:(str(b.expiry_date or '9999-12-31'),b.batch_no)):
            if not batch.sellable:continue
            avail=availability(order,item.name,source_type='batch',source_name=batch.batch_no)
            if avail['blockers']:continue
            printed=flt(frappe.db.get_value('Batch',batch.batch_no,'custom_customer_price')) if frappe.get_meta('Batch').has_field('custom_customer_price') else 0
            if printed>0 and abs(printed-price)>.01:continue
            sources.append(dict(batch_no=batch.batch_no,retail_price_lot='',available_qty=avail['quantities']['available_to_promise']))
    else:
        from pharma_erp.retail_price_lots import item_has_open_retail_lots,get_available_retail_lots
        tracked=item_has_open_retail_lots(item.name,warehouse)
        for lot in get_available_retail_lots(item.name,warehouse,for_update=True) if tracked else []:
            if lot.expiry_date and getdate(lot.expiry_date)<getdate(nowdate()):continue
            if abs(flt(lot.retail_price)-price)>.01:continue
            sources.append(dict(batch_no='',retail_price_lot=lot.name,available_qty=lot.available_qty))
        if not tracked:sources.append(dict(batch_no='',retail_price_lot='',available_qty=availability(order,item.name)['quantities']['available_to_promise']))
    location=''
    if locations:
        from pharma_erp.pharma_erp.pos_location_control import _active_item_rule,_validate_rule_locations
        rule=_active_item_rule(item.name,warehouse)
        if rule:location=_validate_rule_locations(rule,warehouse)[0].name
    for source in sources:source.update(item_code=item.name,warehouse=warehouse,location=location,order_row=row.name,conversion_factor=factor,uom=row.uom,gross_rate=gross)
    return sources

def reserve_order(order):
    from pharma_erp.pharma_erp.doctype.online_order.online_order import _active_conversion_rows,_conversion_factor
    from pharma_erp.pharma_erp.pos_location_control import location_control_enabled
    from pharma_erp.pharma_erp.standard_reservation_service import _require_reservation_configuration
    from pharma_erp.pharma_erp.location_service import get_allocated_qty
    from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import get_available_qty_to_reserve
    order.check_permission('write')
    for dt in ('Sales Order','Stock Reservation Entry'):
        if not frappe.has_permission(dt,'create') or not frappe.has_permission(dt,'submit'):frappe.throw(_('Sales Order and SRE create/submit permissions are required.'),frappe.PermissionError)
    frappe.db.sql('SELECT name FROM `tabOnline Order` WHERE name=%s FOR UPDATE',(order.name,))
    if frappe.db.get_value('Online Order',order.name,OWNER):frappe.throw(_('A concurrent confirmation reserved this order. Reload it.'))
    ctx=context_for(order);_require_reservation_configuration(**ctx)
    rows=_active_conversion_rows(order)
    items={r.name:item_flags(r.alternative_item if cint(r.alternative_accepted) else r.item_code) for r in rows}
    for code in sorted({i.name for i in items.values() if cint(i.is_stock_item)}):lock_scope(code,ctx['warehouse'])
    locations=bool(location_control_enabled());spent=defaultdict(float);plans={}
    for row in rows:
        item=items[row.name]
        if not cint(item.is_stock_item):continue
        required=flt(row.approved_qty*_conversion_factor(item.name,row.uom),6)
        if required+spent[(item.name,'item')]>flt(availability(order,item.name)['quantities']['available_to_promise'])+EPS:frappe.throw(_('Full approved quantity is no longer available.'))
        sources=_sources(order,row,item,locations);limits={}
        for source in sources:
            key=(item.name,source['batch_no'],source['retail_price_lot'],'source')
            source['available_qty']=max(0,flt(source['available_qty'])-spent[key])
            if source['location']:
                loc=(item.name,source['batch_no'],source['location'])
                free=flt(get_allocated_qty(item.name,ctx['warehouse'],source['batch_no'] or None,source['location']))
                free-=held_qty(item.name,ctx['warehouse'],location=source['location'],batch_no=source['batch_no'],for_update=True)
                limits[loc]=max(0,free-spent[(*loc,'location')])
        try:parts=allocate(required,cap_shared_locations(sources,limits))
        except ValueError:frappe.throw(_('Insufficient eligible batch, printed-price stock or Selling Location quantity. Review or replenish first.'))
        plans[row.name]=parts;spent[(item.name,'item')]+=required
        for p in parts:
            spent[(item.name,p['batch_no'],p['retail_price_lot'],'source')]+=flt(p['stock_qty'])
            spent[(item.name,p['batch_no'],p['location'],'location')]+=flt(p['stock_qty'])
    if not plans:order.set(STATE,'No Stock Items');return
    owner=frappe.new_doc('Sales Order')
    owner.update(dict(customer=order.customer,company=order.company,transaction_date=nowdate(),delivery_date=nowdate(),order_type='Sales',currency=order.currency,selling_price_list=order.price_list,set_warehouse=ctx['warehouse'],custom_pharmacy_branch=ctx['branch'],custom_online_order=order.name,custom_online_stock_owner=1,reserve_stock=0,ignore_pricing_rule=1))
    pairs=[]
    for row in rows:
        if row.name not in plans:continue
        item=items[row.name]
        added=owner.append('items',dict(item_code=item.name,qty=row.approved_qty,uom=row.uom,conversion_factor=_conversion_factor(item.name,row.uom),warehouse=ctx['warehouse'],delivery_date=nowdate(),price_list_rate=row.approved_rate,rate=row.approved_rate,discount_percentage=row.discount_percentage,reserve_stock=1,custom_online_order_row=row.name,custom_online_stock_plan=dump(plans[row.name])))
        pairs.append((row,added))
    owner.run_method('set_missing_values')
    for row,added in pairs:added.price_list_rate=flt(row.approved_rate);added.rate=flt(row.approved_rate);added.discount_percentage=flt(row.discount_percentage)
    owner.calculate_taxes_and_totals()
    prior=frappe.flags.get('online_stock_confirming');frappe.flags.online_stock_confirming=order.name
    try:
        owner.insert(ignore_permissions=True);order.set(OWNER,owner.name);owner.submit()
        for row in owner.items:
            item=item_flags(row.item_code);parts=load(row.get(PLAN));requested=sum(flt(p['stock_qty']) for p in parts)
            if qty(row.stock_qty)!=qty(requested):frappe.throw(_('Native Sales Order stock quantity changed.'))
            sre=frappe.new_doc('Stock Reservation Entry')
            sre.update(dict(item_code=row.item_code,warehouse=row.warehouse,company=owner.company,voucher_type='Sales Order',voucher_no=owner.name,voucher_detail_no=row.name,voucher_qty=row.stock_qty,available_qty=get_available_qty_to_reserve(row.item_code,row.warehouse),reserved_qty=requested,stock_uom=item.stock_uom,has_batch_no=item.has_batch_no,has_serial_no=0,reservation_based_on='Serial and Batch' if cint(item.has_batch_no) else 'Qty'))
            if cint(item.has_batch_no):
                for p in parts:sre.append('sb_entries',dict(batch_no=p['batch_no'],qty=flt(p['stock_qty']),warehouse=row.warehouse))
            sre.insert(ignore_permissions=True);sre.submit()
            if qty(sre.reserved_qty)!=qty(requested):frappe.throw(_('Partial reservations cannot confirm this online order.'))
    finally:frappe.flags.online_stock_confirming=prior
    order.set(LOCATIONS,cint(locations));order.set(STATE,'Reserved')
    order.add_comment('Info',_('Standard stock reservation order: {0}').format(owner.name))

def owner_for(order,*,active=True):
    if not order.get(OWNER):return None
    owner=frappe.get_doc('Sales Order',order.get(OWNER))
    if not cint(owner.get(SO_MARKER)) or owner.get('custom_online_order')!=order.name or (active and owner.docstatus!=1):frappe.throw(_('Invalid reservation owner.'))
    return owner

def validate_online_sre(doc,method=None):
    if doc.voucher_type!='Sales Order' or not frappe.get_meta('Sales Order').has_field(SO_MARKER):return
    if not cint(frappe.db.get_value('Sales Order',doc.voucher_no,SO_MARKER)):return
    owner=frappe.get_doc('Sales Order',doc.voucher_no);reservation_role(owner)
    row=next((r for r in owner.items if r.name==doc.voucher_detail_no),None)
    if not row or row.item_code!=doc.item_code or row.warehouse!=doc.warehouse:frappe.throw(_('Foreign reservation row.'))
    parts=load(row.get(PLAN))
    if qty(doc.reserved_qty)!=qty(sum(qty(p['stock_qty']) for p in parts)):frappe.throw(_('Partial or changed online reservation.'))
    if cint(doc.has_batch_no):
        wanted=defaultdict(float)
        for p in parts:wanted[p['batch_no']]+=flt(p['stock_qty'])
        if method=='before_submit':
            doc.set('sb_entries',[])
            for batch,amount in sorted(wanted.items()):doc.append('sb_entries',dict(batch_no=batch,qty=amount,warehouse=doc.warehouse))
            doc.reservation_based_on='Serial and Batch';doc.validate_reservation_based_on_serial_and_batch()
        actual=defaultdict(float)
        for r in doc.sb_entries:actual[r.batch_no]+=flt(r.qty)
        if {k:qty(v) for k,v in actual.items()}!={k:qty(v) for k,v in wanted.items()}:frappe.throw(_('Online reserved batches changed.'))

def release_order(order):
    owner=owner_for(order)
    if not owner:return
    if order.sales_invoice and cint(frappe.db.get_value('Sales Invoice',order.sales_invoice,'docstatus'))==1:frappe.throw(_('Cancel or return the stock invoice through its controlled workflow first.'))
    prior=frappe.flags.get('online_stock_releasing');frappe.flags.online_stock_releasing=order.name
    try:
        for r in frappe.get_all('Stock Reservation Entry',filters=dict(voucher_type='Sales Order',voucher_no=owner.name,docstatus=1),fields=['name','delivered_qty']):
            if flt(r.delivered_qty)>EPS:frappe.throw(_('Consumed reservations cannot be released.'))
            doc=frappe.get_doc('Stock Reservation Entry',r.name);doc.flags.pharmacy_terminal_state='Released';doc.flags.pharmacy_terminal_reason='Online Order cancelled before stock issue';doc.cancel()
        owner.cancel()
    finally:frappe.flags.online_stock_releasing=prior
    order.set(STATE,'Released')

def guard_owner_lifecycle(doc,method=None):
    if cint(doc.get(SO_MARKER)) and (method!='before_cancel' or clean(frappe.flags.get('online_stock_releasing'))!=clean(doc.get('custom_online_order'))):frappe.throw(_('Manage this reservation through its Online Order.'))
def guard_sre_cancel(doc,method=None):
    if doc.voucher_type!='Sales Order' or not frappe.get_meta('Sales Order').has_field(SO_MARKER):return
    owner=frappe.db.get_value('Sales Order',doc.voucher_no,[SO_MARKER,'custom_online_order'],as_dict=True)
    if owner and cint(owner.get(SO_MARKER)) and clean(frappe.flags.get('online_stock_releasing'))!=clean(owner.custom_online_order):frappe.throw(_('Release online reservations through their Online Order.'))
def guard_stock_path(doc,method=None):
    if not frappe.get_meta('Sales Order').has_field(SO_MARKER):return
    for row in doc.items or []:
        owner=clean(row.get('against_sales_order') if doc.doctype=='Delivery Note' else row.get('sales_order'))
        if owner and cint(frappe.db.get_value('Sales Order',owner,SO_MARKER)):
            if doc.doctype=='Delivery Note' or (not managed_return(doc) and (not managed(doc) or clean(invoice_owner(doc))!=owner)):frappe.throw(_('Only the controlled online invoice may issue this reservation.'))

def attach_invoice(order,invoice,mapped_rows):
    if not managed(order):return mapped_rows
    owner=owner_for(order);expected={r.get(ORDER_ROW):r for r in owner.items} if owner else {}
    invoice.set(POLICY,VERSION);invoice.set(OWNER,owner.name if owner else None);invoice.update_stock=1
    rows=[];result=[]
    for order_row,original,gross in mapped_rows:
        if not order_row or order_row.name not in expected:
            if order_row and cint(item_flags(original.item_code).is_stock_item):frappe.throw(_('Unreserved online stock row.'))
            if order_row:original.set(ORDER_ROW,order_row.name)
            rows.append(original);result.append((order_row,original,gross));continue
        owning=expected[order_row.name]
        for part in load(owning.get(PLAN)):
            values=original.as_dict()
            for field in ('doctype','name','idx','parent','parenttype','parentfield','docstatus','creation','modified'):values.pop(field,None)
            values.update(qty=flt(part['stock_qty'])/flt(part['conversion_factor']),sales_order=owner.name,so_detail=owning.name,custom_online_order_row=order_row.name,custom_online_stock_source=dump(part),batch_no=part['batch_no'] or None,use_serial_batch_fields=cint(bool(part['batch_no'])),serial_and_batch_bundle=None,custom_retail_price_lot=part['retail_price_lot'] or None)
            added=frappe.get_doc(dict(doctype='Sales Invoice Item',**values));rows.append(added);result.append((order_row,added,gross))
    invoice.set('items',[])
    for row in rows:invoice.append('items',row)
    return result

def validate_invoice(order,doc,*,final=False):
    if not managed(order) or not managed(doc) or not cint(doc.update_stock) or cint(doc.is_pos) or cint(doc.is_return):frappe.throw(_('Inconsistent online stock invoice policy.'))
    ctx=context_for(order)
    expected=dict(customer=order.customer,company=order.company,currency=order.currency,custom_pharmacy_branch=ctx['branch'],set_warehouse=ctx['warehouse'],selling_price_list=order.price_list,custom_order_type='Home Delivery' if order.fulfilment_method=='Home Delivery' else 'Walk In',custom_online_stock_sales_order=order.get(OWNER))
    if order.fulfilment_method=='Home Delivery':expected.update(customer_address=order.customer_address,shipping_address_name=order.customer_address,custom_delivery_zone=order.delivery_zone)
    if any(clean(invoice_owner(doc) if k==OWNER else doc.get(k))!=clean(v) for k,v in expected.items()):frappe.throw(_('Online invoice ownership or delivery context changed.'))
    if order.fulfilment_method=='Home Delivery' and abs(flt(doc.get('custom_delivery_fee'))-flt(order.delivery_fee))>.01:frappe.throw(_('Online delivery fee changed.'))
    from pharma_erp.pharma_erp.doctype.online_order.online_order import _active_conversion_rows,_conversion_factor,_delivery_fee_item
    approved={r.name:r for r in _active_conversion_rows(order)};owner=owner_for(order)
    owner_rows={r.get(ORDER_ROW):r for r in owner.items} if owner else {}
    wanted={k:stock_quantity(r.approved_qty,_conversion_factor(r.alternative_item if cint(r.alternative_accepted) else r.item_code,r.uom)) for k,r in approved.items() if k in owner_rows}
    wanted_parts={r.name:sorted(dump(p) for p in load(r.get(PLAN))) for r in owner.items} if owner else {}
    actual=[];seen=defaultdict(list);groups=defaultdict(list);fees=[]
    for row in doc.items:
        reviewed=approved.get(clean(row.get(ORDER_ROW)))
        if not reviewed:fees.append(row);continue
        groups[reviewed.name].append(row);code=reviewed.alternative_item if cint(reviewed.alternative_accepted) else reviewed.item_code
        if row.item_code!=code or clean(row.uom)!=clean(reviewed.uom):frappe.throw(_('Invoice item or UOM changed.'))
        if abs(flt(row.price_list_rate)-flt(reviewed.approved_rate))>.01 or abs(flt(row.discount_percentage)-flt(reviewed.discount_percentage))>EPS or abs(flt(row.rate)-flt(reviewed.net_rate))>.01:frappe.throw(_('Reviewed online price or discount changed.'))
        if reviewed.name in owner_rows:
            owning=owner_rows[reviewed.name]
            if row.sales_order!=owner.name or row.so_detail!=owning.name or row.warehouse!=ctx['warehouse']:frappe.throw(_('Foreign reservation row.'))
            part=load(row.get(SOURCE));seen[owning.name].append(dump(part))
            if clean(row.batch_no)!=clean(part['batch_no']) or clean(row.get('custom_retail_price_lot'))!=clean(part['retail_price_lot']):frappe.throw(_('Reserved stock source changed.'))
            amount=flt(row.stock_qty or flt(row.qty)*flt(row.conversion_factor))
            if qty(amount)!=qty(part['stock_qty']) or abs(flt(row.conversion_factor)-flt(part['conversion_factor']))>1e-9:frappe.throw(_('Reserved quantity or conversion changed.'))
            actual.append(dict(order_row=reviewed.name,stock_qty=amount))
            if final:
                lock_scope(code,row.warehouse)
                if part['batch_no']:
                    b=frappe.db.get_value('Batch',part['batch_no'],['item','disabled','expiry_date'],as_dict=True)
                    if not b or b.item!=code or cint(b.disabled) or (b.expiry_date and getdate(b.expiry_date)<getdate(doc.posting_date)):frappe.throw(_('Reserved batch is no longer saleable.'))
    if {k:sorted(v) for k,v in seen.items()}!=wanted_parts:frappe.throw(_('Invoice source evidence differs from reservation.'))
    try:assert_groups(wanted,actual)
    except ValueError as exc:frappe.throw(_(str(exc)))
    if any(qty(sum(flt(x.qty) for x in groups[k]))!=qty(r.approved_qty) for k,r in approved.items()):frappe.throw(_('Invoice quantity differs from reviewed quantity.'))
    if flt(order.delivery_fee)>0:
        if len(fees)!=1 or fees[0].item_code!=_delivery_fee_item() or qty(fees[0].qty)!=qty(1) or abs(flt(fees[0].rate)-flt(order.delivery_fee))>.01:frappe.throw(_('Unexpected delivery fee row.'))
    elif fees:frappe.throw(_('Unexpected online invoice rows.'))
    if abs(flt(doc.grand_total)-flt(order.grand_total))>.01 or abs(flt(doc.discount_amount)-flt(order.discount_amount))>.01 or abs(flt(doc.net_total)-flt(order.products_subtotal)-flt(order.delivery_fee))>.01:frappe.throw(_('Invoice totals differ from approved order.'))
    if final and owner:
        entries=frappe.get_all('Stock Reservation Entry',filters=dict(voucher_type='Sales Order',voucher_no=owner.name,docstatus=1),fields=['voucher_detail_no','reserved_qty','delivered_qty'])
        remaining={e.voucher_detail_no:qty(e.reserved_qty)-qty(e.delivered_qty) for e in entries};required=defaultdict(float)
        for row in owner.items:
            if remaining.get(row.name)!=qty(row.stock_qty):frappe.throw(_('Reservation is no longer complete.'))
            required[row.item_code]+=flt(row.stock_qty)
        for code,amount in required.items():
            current=availability(order,code);q=current['quantities']
            ceiling=owner_ceiling(saleable=q['item_sellable_qty'],total_reserved=q['committed_qty'],own_reserved=amount,safety=q['safety_floor'],transfer=q['approved_unissued_transfer_qty'])
            if current['blockers'] or qty(amount)>ceiling:frappe.throw(_('Safety stock or other stock commitments changed before issue.'))

def generic_before_submit(doc,method=None):
    guard_stock_path(doc,method)
    if cint(doc.is_return):validate_return(doc,final=True);return
    if not cint(doc.update_stock):return
    with excluding_owner(invoice_owner(doc) if managed(doc) else ''):
        lots=defaultdict(float)
        for row in doc.items:
            if not cint(frappe.db.get_value('Item',row.item_code,'is_stock_item')):continue
            lock_scope(row.item_code,row.warehouse)
            if row.get('custom_retail_price_lot'):lots[(row.item_code,row.warehouse,row.custom_retail_price_lot)]+=abs(flt(row.stock_qty))
        for (code,wh,lot),amount in lots.items():
            available=flt(frappe.db.get_value('Internal Retail Price Lot',lot,'available_qty'))
            if available-held_qty(code,wh,retail_price_lot=lot,for_update=True)+EPS<amount:frappe.throw(_('This price lot is reserved by another online order.'))

def managed_return(doc):
    if not cint(doc.get('is_return')) or not doc.get('return_against'):return False
    original=frappe.db.get_value('Sales Invoice',doc.return_against,['custom_online_order','update_stock','is_return'],as_dict=True)
    return bool(original and cint(original.update_stock) and not cint(original.is_return) and clean(_order_stock_field(clean(original.custom_online_order),POLICY))==VERSION)

def _return_source(doc,row):
    if not row.get('sales_invoice_item'):frappe.throw(_('Return must identify its original invoice row.'))
    source=frappe.get_doc('Sales Invoice Item',row.sales_invoice_item)
    if source.parent!=doc.return_against or source.item_code!=row.item_code:frappe.throw(_('Foreign return source row.'))
    return source

def validate_return(doc,*,final=False,cancelling=False):
    if not managed_return(doc):return
    source_invoice=frappe.get_doc('Sales Invoice',doc.return_against)
    if not cint(doc.update_stock) or source_invoice.docstatus!=1 or source_invoice.company!=doc.company or source_invoice.customer!=doc.customer:frappe.throw(_('Return requires its matching submitted original stock invoice.'))
    if final:frappe.db.sql('SELECT name FROM `tabSales Invoice` WHERE name=%s FOR UPDATE',(source_invoice.name,))
    consumed=defaultdict(float)
    for row in doc.items:
        if not cint(frappe.db.get_value('Item',row.item_code,'is_stock_item')):continue
        source=_return_source(doc,row);part=load(source.get(SOURCE))
        if clean(row.uom)!=clean(source.uom) or abs(flt(row.conversion_factor)-flt(source.conversion_factor))>1e-9 or flt(row.qty)>=0 or row.warehouse!=source.warehouse or clean(row.batch_no)!=clean(part['batch_no']):frappe.throw(_('Return quantity direction, UOM, warehouse or batch differs from original issue.'))
        consumed[source.name]+=abs(flt(row.stock_qty or flt(row.qty)*flt(row.conversion_factor)))
        if final:lock_scope(row.item_code,row.warehouse)
        if part['location']:
            from pharma_erp.pharma_erp.location_service import validate_location
            location=clean(row.get('custom_online_return_location')) or part['location'];validate_location(location,row.warehouse)
            expiry=frappe.db.get_value('Batch',part['batch_no'],'expiry_date') if part['batch_no'] else None
            purpose=frappe.db.get_value('Pharmacy Storage Location',location,'purpose')
            if not cancelling and expiry and getdate(expiry)<getdate(nowdate()) and purpose in {'Selling','Reserve'}:frappe.throw(_('Expired return requires a non-selling return location.'))
    for name,amount in consumed.items():
        already=frappe.db.sql('SELECT COALESCE(SUM(ABS(i.stock_qty)),0) AS amount FROM `tabSales Invoice Item` i INNER JOIN `tabSales Invoice` p ON p.name=i.parent WHERE p.docstatus=1 AND p.is_return=1 AND p.return_against=%s AND p.name!=%s AND i.sales_invoice_item=%s',(doc.return_against,doc.name or '',name),as_dict=True)[0].amount
        try:assert_return(frappe.db.get_value('Sales Invoice Item',name,'stock_qty'),already,amount)
        except ValueError as exc:frappe.throw(_(str(exc)))

def _post_locations(doc,*,reverse=False,return_doc=False):
    from pharma_erp.pharma_erp.location_service import post_movement
    with excluding_owner(invoice_owner(doc)):
        for row in doc.items:
            if return_doc and not cint(frappe.db.get_value('Item',row.item_code,'is_stock_item')):continue
            source=_return_source(doc,row) if return_doc else row
            if not source or not source.get(SOURCE):continue
            part=load(source.get(SOURCE))
            if not part['location']:continue
            loc=(clean(row.get('custom_online_return_location')) or part['location']) if return_doc else part['location']
            inbound=return_doc!=reverse
            prefix='OOS-RETURN-CANCEL' if return_doc and reverse else 'OOS-RETURN' if return_doc else 'OOS-CANCEL' if reverse else 'OOS-SALE'
            post_movement(movement_type='Adjustment',warehouse=row.warehouse,item_code=row.item_code,qty=abs(flt(row.stock_qty)),batch_no=part['batch_no'] or None,from_location=None if inbound else loc,to_location=loc if inbound else None,reference_doctype='Sales Invoice',reference_name=doc.name,reference_row=row.name,dedupe_key=prefix+'|'+doc.name+'|'+row.name,remarks='Online stock fulfilment '+VERSION)

def _sync_reservations(order):
    from pharma_erp.pharma_erp.standard_reservation_service import sync_standard_reservation_contract
    if order.get(OWNER):
        for name in frappe.get_all('Stock Reservation Entry',filters=dict(voucher_type='Sales Order',voucher_no=order.get(OWNER),docstatus=1),pluck='name'):sync_standard_reservation_contract(frappe.get_doc('Stock Reservation Entry',name))
def verify_ledger(doc):
    rows=frappe.db.sql('SELECT voucher_detail_no,SUM(actual_qty) AS amount FROM `tabStock Ledger Entry` WHERE voucher_type="Sales Invoice" AND voucher_no=%s AND is_cancelled=0 GROUP BY voucher_detail_no',(doc.name,),as_dict=True)
    actual={r.voucher_detail_no:qty(r.amount) for r in rows}
    for row in doc.items:
        if cint(frappe.db.get_value('Item',row.item_code,'is_stock_item')) and actual.get(row.name)!=qty(abs(flt(row.stock_qty)))*(1 if cint(doc.is_return) else -1):frappe.throw(_('Official stock ledger differs from online stock invoice.'))
def on_invoice_submit(doc,method=None):
    returning=managed_return(doc)
    if not managed(doc) and not returning:return
    verify_ledger(doc);_post_locations(doc,return_doc=returning)
    if not returning:
        order=frappe.get_doc('Online Order',doc.get('custom_online_order'));_sync_reservations(order)
        if order.get(OWNER):
            entries=frappe.get_all('Stock Reservation Entry',filters=dict(voucher_type='Sales Order',voucher_no=order.get(OWNER),docstatus=1),fields=['reserved_qty','delivered_qty'])
            if not entries or any(qty(r.reserved_qty)!=qty(r.delivered_qty) for r in entries):frappe.throw(_('Native invoice did not consume its reservation.'))
        frappe.db.set_value('Online Order',order.name,STATE,'Issued',update_modified=False)
def before_invoice_cancel(doc,method=None):
    if managed_return(doc):validate_return(doc,cancelling=True);_post_locations(doc,reverse=True,return_doc=True)
    elif managed(doc):_post_locations(doc,reverse=True)
def on_invoice_cancel(doc,method=None):
    if managed(doc) and not cint(doc.is_return):
        order=frappe.get_doc('Online Order',doc.get('custom_online_order'));_sync_reservations(order);frappe.db.set_value('Online Order',order.name,STATE,'Reserved',update_modified=False)

def public_available(item_code,company):
    if not feature_enabled():return None
    item=frappe.db.get_value('Item',item_code,['is_stock_item','disabled','has_serial_no'],as_dict=True)
    if not item or cint(item.disabled) or cint(item.has_serial_no):return False
    if not cint(item.is_stock_item):return True
    from pharma_erp.pharma_erp.branch_operational_integration import resolve_online_context
    ctx=resolve_online_context(company=company,fulfilment_method='Home Delivery')
    order=frappe._dict(company=company,branch=ctx['branch'],warehouse=ctx['warehouse'],fulfilment_method='Home Delivery')
    return availability(order,item_code)['quantities']['available_to_promise']>EPS

def validate_checkout_stock(cart,context,fulfilment_method):
    if not feature_enabled():return
    order=frappe._dict(company=context['company'],branch=context['branch'],warehouse=context['warehouse'],fulfilment_method=fulfilment_method,custom_online_stock_policy=VERSION)
    for row in cart['items']:assert_review_qty(order,row['item_code'],row['qty'],row['uom'])
