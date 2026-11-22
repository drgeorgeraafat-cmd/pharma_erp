"""Native rollback acceptance for the online stock workflow."""
import hashlib,json,re
from contextlib import ExitStack
from unittest.mock import patch
import frappe
from frappe.utils import cint,flt
class RollbackOnlyGuard:
    def __init__(self, frappe):
        self.frappe = frappe
        self.database = frappe.db
        self.active = False
        self._rollback_depth = 0
        self._restart_token = False
        self.full_rollbacks = 0
        self.permitted_restarts = 0

    @staticmethod
    def blocked(*args, **kwargs):
        raise RuntimeError('Commit/DDL/background/email blocked during native rollback acceptance.')

    def _sql(self, query, *args, **kwargs):
        statement = str(query).strip().rstrip(';').strip()
        # Ordinary Frappe queries do not require multi-statements in this suite.
        if ';' in statement:
            self.blocked()
        if re.fullmatch(r'START\s+TRANSACTION(?:\s+READ\s+ONLY)?', statement, re.I):
            if not (self._rollback_depth and self._restart_token):
                self.blocked()
            self._restart_token = False
            self.permitted_restarts += 1
            return self._original_sql(query, *args, **kwargs)
        if re.match(r'^(ALTER|CREATE|DROP|TRUNCATE|RENAME|COMMIT|BEGIN|START|LOCK|UNLOCK|GRANT|REVOKE|FLUSH|RESET|ANALYZE|OPTIMIZE|REPAIR|INSTALL|UNINSTALL)\b', statement, re.I):
            self.blocked()
        if re.match(r'^SET\b', statement, re.I) and re.search(r'\bAUTOCOMMIT\b', statement, re.I):
            self.blocked()
        result = self._original_sql(query, *args, **kwargs)
        if re.fullmatch(r'ROLLBACK', statement, re.I) and self._rollback_depth:
            # Issued only AFTER the driver successfully discards pending writes.
            self._restart_token = True
            self.full_rollbacks += 1
        return result

    def _rollback(self, *args, **kwargs):
        self._rollback_depth += 1
        self._restart_token = False
        try:
            return self._original_rollback(*args, **kwargs)
        finally:
            self._restart_token = False
            self._rollback_depth -= 1

    def __enter__(self):
        if self.active:
            raise RuntimeError('A rollback guard cannot be entered twice.')
        self._original_sql = self.database.sql
        self._original_rollback = self.database.rollback
        self._stack = ExitStack()
        try:
            for obj, name, value in (
                (self.database, 'sql', self._sql),
                (self.database, 'rollback', self._rollback),
                (self.database, 'commit', self.blocked),
                (self.database, 'sql_ddl', self.blocked),
                (self.frappe, 'enqueue', self.blocked),
                (self.frappe, 'sendmail', self.blocked),
            ):
                self._stack.enter_context(patch.object(obj, name, value))
        except BaseException:
            self._stack.close()
            raise
        self.active = True
        return self

    def __exit__(self, *exc):
        try:
            # Keep all guards installed during the final rollback, even on error.
            self.database.rollback()
        finally:
            self.active = False
            self._restart_token = False
            self._stack.close()
        return False


TABLES=('Online Order','Online Order Item','Sales Order','Sales Order Item','Sales Invoice','Sales Invoice Item','Stock Reservation Entry','Serial and Batch Bundle','Serial and Batch Entry','Stock Ledger Entry','GL Entry','Bin','Internal Retail Price Lot','Pharmacy Location Balance','Pharmacy Location Movement','Pharmacy Item Location Rule','Pharmacy Putaway','Pharmacy Putaway Item','Purchase Receipt','Purchase Receipt Item','Pharmacy Shift Closing','Online Order Customer Notification','Online Order Notification Delivery Attempt','Payment Entry','Payment Entry Reference','Payment Ledger Entry')
def require(ok,message):
    if not ok:raise RuntimeError(message)
def snapshot():
    out={}
    for dt in TABLES:
        records=sorted(json.dumps(r,sort_keys=True,default=str) for r in frappe.db.sql('SELECT * FROM `tab'+dt+'`',as_dict=True))
        out[dt]=dict(count=len(records),sha256=hashlib.sha256('\n'.join(records).encode()).hexdigest())
    return out
def stage(name, callback):
    print('NATIVE_FIXTURE_STAGE:', name, flush=True)
    return callback()

def make_order(old,*,item_code='000001',amount=1,uom='Box',price=None):
    from pharma_erp import controlled_online_order_review as review
    from pharma_erp import controlled_online_order_confirmation as flow
    order=frappe.new_doc('Online Order')
    price=flt(price or frappe.db.get_value('Item',item_code,'custom_customer_price'))
    require(price>0,'Reviewed Item needs a positive price.')
    order.update(dict(status='Placed',source_channel='Internal Entry',company=old.company,branch=old.branch,warehouse=old.warehouse,order_type='Retail',fulfilment_method='Pharmacy Pickup',customer_name=old.customer_name,mobile_no=old.mobile_no,currency=old.currency,price_list=old.price_list))
    order.append('items',dict(item_code=item_code,requested_qty=amount,uom=uom,listed_rate=price,warehouse=old.warehouse))
    stage('create_order',lambda:order.insert(ignore_permissions=True))
    stage('start_review',lambda:review.start_review(order.name))
    stage('resolve_customer',lambda:review.apply_customer_resolution(order.name,customer=old.customer,resolution_method='Manual Confirmation',notes='Temporary rollback acceptance'))
    order.reload()
    if cint(order.prescription_required):
        attachment=old.get('prescription_attachment')
        if not attachment:
            sources=frappe.get_all('Online Order',filters={'status':'Completed','prescription_attachment':['is','set']},fields=['prescription_attachment'],order_by='creation desc',limit_page_length=1)
            attachment=sources[0].prescription_attachment if sources else None
        require(attachment and frappe.db.exists('File',{'file_url':attachment}),'An existing reviewed test prescription attachment is required for this fixture.')
        order.prescription_attachment=attachment
        stage('attach_existing_prescription',lambda:order.save(ignore_permissions=True))
    stage('review_prescription',lambda:review.apply_prescription_review(order.name,decision='Approved',notes='Temporary rollback acceptance'))
    order.reload()
    rows=[dict(child_name=row.name,availability_status='Available',approved_qty=amount,warehouse=old.warehouse) for row in order.items]
    stage('review_stock',lambda:review.apply_stock_review(order.name,rows=rows,notes='Temporary rollback acceptance'))
    final=stage('verify_final_readiness',lambda:review.verify_final_confirmation_readiness(order.name))
    require(final.get('final_confirmation_readiness_status')=='Ready','Final review readiness is not Ready.')
    payment=stage('select_payment',lambda:flow.apply_payment_selection(order.name,payment_method='Cash at Pharmacy'))
    require(payment.get('payment_selection_status')=='Ready','Controlled payment selection is not Ready.')
    ready=stage('verify_confirmation_readiness',lambda:flow.verify_order_confirmation_readiness(order.name))
    require(ready.get('order_confirmation_readiness_status')=='Ready','Order confirmation readiness is not Ready.')
    stage('confirm_order',lambda:flow.confirm_online_order(order.name))
    order.reload()
    return order

def issue(order):
    from pharma_erp import controlled_online_order_confirmation as flow
    require(flow.verify_conversion_readiness(order.name)['conversion_readiness_status']=='Ready','Conversion readiness failed.')
    flow.create_controlled_sales_invoice_draft(order.name);order.reload()
    require(order.sales_invoice,'Draft not linked.')
    require(flow.create_controlled_sales_invoice_draft(order.name).get('idempotent_replay'),'Draft retry did not reuse invoice.')
    flow.verify_post_conversion_integrity(order.name)
    require(flow.verify_sales_invoice_submit_readiness(order.name)['submit_readiness_status']=='Ready','Submit readiness failed.')
    flow.submit_controlled_sales_invoice(order.name);flow.submit_controlled_sales_invoice(order.name);order.reload()
    return frappe.get_doc('Sales Invoice',order.sales_invoice)
def collect_and_complete_pickup(order,invoice):
    from pharma_erp.pharma_erp.doctype.online_order.online_order import create_pickup_payment_draft,complete_pharmacy_pickup
    collection=stage('create_pickup_collection',lambda:create_pickup_payment_draft(order.name,mode_of_payment='Cash'))
    payment=frappe.get_doc('Payment Entry',collection['payment_entry'])
    stage('submit_pickup_collection',lambda:payment.submit())
    invoice.reload()
    require(abs(flt(invoice.outstanding_amount))<=.01,'Pickup invoice collection is incomplete.')
    return stage('complete_pickup',lambda:complete_pharmacy_pickup(order.name))

def _run_cases(*, guard):
    require(guard.active and guard.database is frappe.db,'An active rollback-only runtime guard is required.')
    from pharma_erp import online_stock as svc
    from pharma_erp.pharma_erp import pos_location_control as loc
    from pharma_erp.pharma_erp import payment_card_management as shifts
    from pharma_erp.pharma_erp.location_service import post_movement,get_allocated_qty
    from pharma_erp.pharma_erp.doctype.online_order.online_order import complete_pharmacy_pickup,create_pickup_payment_draft,transition_status
    from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
    frappe.only_for('System Manager')
    for flag in (svc.FLAG,'enable_location_stock_control'):require(not cint(frappe.db.get_single_value('Pharmacy POS Settings',flag)),'Run with stored switches OFF.')
    require(frappe.get_meta('Online Order').has_field(svc.OWNER),'Install candidate schema before native acceptance.')
    records=frappe.get_all('Online Order',filters=dict(status='Completed'),pluck='name',order_by='creation desc',limit_page_length=1)
    require(records,'Completed test order needed as valid customer context.');old=frappe.get_doc('Online Order',records[0]);before=snapshot();results=[];sql=frappe.db.sql
    def one(name,body,*,enabled=True,locations=False):
        print('NATIVE_CASE_START:',name,flush=True)
        frappe.db.rollback()
        with patch.object(svc,'feature_enabled',return_value=enabled),patch.object(loc,'location_control_enabled',return_value=locations):
            try:
                if not shifts._current_open_shift(old.company):
                    shift=frappe.new_doc('Pharmacy Shift Closing');shift.company=old.company;shift.cashier=frappe.session.user;shift.status='Open';shift.custom_pharmacy_branch=old.branch;shift.insert(ignore_permissions=True)
                detail=body();results.append(dict(case=name,result='PASS',details=detail))
            finally:frappe.db.rollback()
        require(snapshot()==before,'Rollback did not restore monitored business table hashes.')
        print('NATIVE_CASE_PASS:',name,flush=True)
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(frappe,'publish_realtime',lambda *a,**k:None))
            def off():
                order=make_order(old);require(not svc.managed(order) and not order.get(svc.OWNER),'OFF created a managed commitment.');return {'reservation_created':False}
            one('feature_off',off,enabled=False)
            def sale():
                order=make_order(old);require(order.get(svc.STATE)=='Reserved','Confirmation did not reserve.')
                with patch.object(svc,'feature_enabled',return_value=False):inv=issue(order)
                require(cint(inv.update_stock)==1,'Invoice did not update stock.');svc.verify_ledger(inv)
                collect_and_complete_pickup(order,inv)
                require(frappe.db.get_value('Online Order',order.name,'status')=='Completed','Pickup did not complete.');return {'issue_and_retry':True,'switch_off_did_not_abandon_commitment':True}
            one('reserve_issue_pickup_retry',sale)
            def cancel():
                order=make_order(old);inv=issue(order);inv.cancel();order.reload();require(order.get(svc.STATE)=='Reserved','Cancellation did not restore reservation state.')
                stage('cancel_order_with_reason',lambda:transition_status(order.name,'Cancelled',reason='Temporary rollback acceptance'));order.reload();require(order.get(svc.STATE)=='Released','Order did not release.');return {'invoice_reversed_and_order_released':True}
            one('cancel_then_release',cancel)
            def returned():
                order=make_order(old,amount=2);inv=issue(order);ret=make_sales_return(inv.name)
                rows=[r for r in ret.items if cint(frappe.db.get_value('Item',r.item_code,'is_stock_item'))];require(rows,'Return stock row missing.')
                ret.set('items',[rows[0]]);rows[0].qty=-abs(flt(rows[0].qty))/2;ret.insert(ignore_permissions=True);ret.submit();svc.verify_ledger(ret);ret.cancel()
                entries=frappe.get_all('Stock Reservation Entry',filters=dict(voucher_no=order.get(svc.OWNER),docstatus=1),fields=['reserved_qty','delivered_qty'])
                require(entries and all(abs(flt(r.reserved_qty)-flt(r.delivered_qty))<.000001 for r in entries),'Return reopened reservation.');return {'partial_return_and_cancel':True,'reservation_reopened':False}
            one('partial_return_cancel',returned)
            def places():
                order=make_order(old);part=svc.load(svc.owner_for(order).items[0].get(svc.PLAN))[0];require(part['location'],'Mapped Selling Location needed.')
                q=get_allocated_qty(part['item_code'],part['warehouse'],part['batch_no'] or None,part['location']);refused=False
                try:post_movement(movement_type='Adjustment',warehouse=part['warehouse'],item_code=part['item_code'],qty=q,batch_no=part['batch_no'] or None,from_location=part['location'],reference_doctype='Online Order',reference_name=order.name,reference_row=order.items[0].name,dedupe_key='OOS-TEST-BLOCK|'+order.name)
                except frappe.ValidationError:refused=True
                require(refused,'Reserved location was drained.');inv=issue(order)
                require(abs(q-get_allocated_qty(part['item_code'],part['warehouse'],part['batch_no'] or None,part['location'])-1)<.000001,'Wrong location issue quantity.')
                inv.cancel();require(abs(q-get_allocated_qty(part['item_code'],part['warehouse'],part['batch_no'] or None,part['location']))<.000001,'Location reversal differs.');return {'held_location_protected':True,'issue_and_reversal':True}
            one('selling_location_protection',places,locations=True)
            def batches():
                valid=frappe.get_all('Batch',filters=dict(item='10005',disabled=0,expiry_date=['>',frappe.utils.nowdate()]),pluck='name',order_by='expiry_date asc,name asc',limit_page_length=1)
                supplier=frappe.get_all('Supplier',filters=dict(disabled=0),pluck='name',limit_page_length=1);require(valid and supplier,'Reviewed Batch/Supplier fixtures missing.')
                receipt=frappe.new_doc('Purchase Receipt');receipt.company=old.company;receipt.supplier=supplier[0];receipt.set_warehouse=old.warehouse
                receipt.append('items',dict(item_code='10005',warehouse=old.warehouse,qty=4,received_qty=4,uom='Unit',conversion_factor=.25,rate=1,batch_no=valid[0],use_serial_batch_fields=1));receipt.insert(ignore_permissions=True);receipt.submit()
                price=flt(frappe.db.get_value('Batch',valid[0],'custom_customer_price')) if frappe.get_meta('Batch').has_field('custom_customer_price') else 0
                price=price or flt(frappe.db.get_value('Item','10005','custom_customer_price'))
                inv=issue(make_order(old,item_code='10005',amount=4,uom='Unit',price=price*.25))
                require(abs(sum(flt(r.stock_qty) for r in inv.items)-1)<.000001 and all(r.serial_and_batch_bundle for r in inv.items),'Batch/UOM issue differs.');return {'source_units':4,'stock_boxes':1,'native_bundle':True}
            one('batch_unit_conversion',batches)
    finally:frappe.db.rollback()
    require(snapshot()==before,'Final rollback differs.')
    print(json.dumps(dict(status='NATIVE_ROLLBACK_ACCEPTANCE_PASS',cases=results,business_state_hashes_restored=True,stored_flags_unchanged_off=True,persisted_test_documents=0,commit_ddl_background_email='BLOCKED',manual_ui_and_two_session_concurrency='NOT_RUN'),sort_keys=True))


def run():
    """Run all six cases in the current Frappe test context."""
    frappe.only_for("System Manager")
    with RollbackOnlyGuard(frappe) as guard:
        with patch.object(frappe.local, "lang", "en", create=True):
            _run_cases(guard=guard)
