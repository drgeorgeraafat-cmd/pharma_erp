"""Explicit, transaction-scoped mutations for the Shortage Management page."""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import flt, get_datetime, getdate, nowdate, now_datetime

from pharma_erp.pharma_erp import shortage_core as core

INVENTORY = {"Stock User", "Stock Manager", "System Manager"}
REVIEW = {"Stock Manager"}
PURCHASING = {"Purchase User", "Purchase Manager"}
APPROVED = {"Use requested item", "Approve alternative"}
MANUAL_QUANTITY_CORRECTION = "manual_quantity_correction"
DECIMAL_INPUT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def reason_text(value):
    value = str(value or "").strip()
    if not value or len(value) > 1000:
        frappe.throw(_("Enter a reason of 1 to 1000 characters."))
    return value


def lock_items(codes):
    # A pre-existing item row serializes opens, reviews and drafts in a predictable order.
    for code in sorted(set(codes)):
        frappe.db.sql("SELECT name FROM tabItem WHERE name=%s FOR UPDATE", code)


def case_scope(doc, scope):
    if (doc.company,doc.branch,doc.warehouse) != (scope.company,scope.branch,scope.warehouse):
        frappe.throw(_("The shortage record belongs to another scope."), frappe.PermissionError)
    core.require_item(scope,doc.item_code)
    return doc


def lock_case(scope, name):
    return case_scope(frappe.get_doc(core.CASE,name,for_update=True),scope)


def manual_quantity(record_quantity, value):
    if record_quantity not in (0, 1, "0", "1"):
        frappe.throw(_("Choose whether to record a manual quantity."))
    recorded = record_quantity in (1, "1")
    entered = "" if value is None else str(value).strip()
    if not entered:
        return core.quantity(None, optional=not recorded)
    if not DECIMAL_INPUT.fullmatch(entered):
        frappe.throw(_("Enter a valid non-negative stock quantity."))
    qty = core.quantity(entered)
    if not recorded and Decimal(entered) != 0:
        frappe.throw(_("Enable Record a manual quantity or clear the entered quantity."))
    return qty if recorded else None


def open_case(scope, item_code, source, reason, manual_qty=None, request_line=None, include_manual_qty=None):
    item = core.require_item(scope,item_code)
    if source not in {"Candidate","Manual"}:
        frappe.throw(_("Choose a valid shortage source."))
    reason = reason_text(reason)
    # Existing RPC callers send only the optional quantity. Desk also sends the checkbox state.
    if include_manual_qty is None:
        include_manual_qty = manual_qty not in (None, "")
    qty = manual_quantity(include_manual_qty, manual_qty)
    if request_line:
        requests=core.demand_lines(scope,[item_code],details=True) or []
        if request_line not in {r.request_line for r in requests}:
            frappe.throw(_("The request line is unavailable in this scope."), frappe.PermissionError)
    key=core.scope_key(scope,item_code)
    lock_items([item_code])
    current=frappe.db.get_value(core.CASE,{"active_key":key},"name",for_update=True)
    if current:
        return {"shortage":current,"created":False}
    if source=="Candidate" and not core.stock_rows(scope,[item])[0]["shortage_candidate"]:
        frappe.throw(_("This item is no longer a shortage candidate. Use manual entry if needed."))
    doc=frappe.get_doc(dict(doctype=core.CASE,company=scope.company,branch=scope.branch,
        warehouse=scope.warehouse,item_code=item_code,active_key=key,status="Open",stock_uom=item.stock_uom,
        source=source,opening_reason=reason,has_manual_qty=qty is not None,manual_qty=qty or 0,
        request_line=request_line))
    doc.insert(ignore_permissions=True)
    return {"shortage":doc.name,"created":True}


def correct_manual_quantity(scope, name, include_manual_qty, manual_qty, reason, expected_modified):
    reason = reason_text(reason)
    qty = manual_quantity(include_manual_qty, manual_qty)
    doc = lock_case(scope, name)
    if not doc.active_key or doc.status not in {"Open", "Reviewed"}:
        frappe.throw(_("Only an active shortage can be corrected."))
    item = core.require_item(scope, doc.item_code)
    if doc.stock_uom != item.stock_uom:
        frappe.throw(_("The recorded Stock UOM differs from the current item. Review the units before correcting this shortage."))

    old = dict(recorded=bool(doc.has_manual_qty), quantity=flt(doc.manual_qty, 6))
    new = dict(recorded=qty is not None, quantity=qty or 0)
    if old == new:
        return {"shortage": doc.name, "changed": False}
    if not expected_modified or get_datetime(expected_modified) != get_datetime(doc.modified):
        frappe.throw(_("This shortage changed. Reopen it and review the latest values before correcting it."),
                     frappe.TimestampMismatchError)

    doc.flags.updater_reference = {
        "label": "Manual quantity correction",
        MANUAL_QUANTITY_CORRECTION: dict(old=old, new=new, reason=reason, stock_uom=doc.stock_uom),
    }
    doc.update(dict(has_manual_qty=int(new["recorded"]), manual_qty=new["quantity"]))
    doc.save(ignore_permissions=True, ignore_version=False)
    return {"shortage": doc.name, "changed": True}


def manual_quantity_history(shortage):
    versions = frappe.get_all("Version", filters={"ref_doctype": core.CASE, "docname": shortage,
        "data": ["like", f'%"{MANUAL_QUANTITY_CORRECTION}":%']}, fields=["owner", "creation", "data"],
        order_by="creation desc, name desc", limit_page_length=25)
    history = []
    for version in versions:
        reference = (frappe.parse_json(version.data) or {}).get("updater_reference") or {}
        if correction := reference.get(MANUAL_QUANTITY_CORRECTION):
            history.append(dict(correction, user=version.owner, timestamp=version.creation))
    return history


def set_reorder_point(scope,item_code,value,reason):
    item=core.require_item(scope,item_code)
    qty=core.quantity(value,optional=True)
    reason=reason_text(reason)
    key=core.scope_key(scope,item_code)
    lock_items([item_code])
    existing=frappe.db.get_value(core.POINT,{"scope_key":key},"name",for_update=True)
    doc=frappe.get_doc(core.POINT,existing,for_update=True) if existing else frappe.new_doc(core.POINT)
    doc.update(dict(company=scope.company,branch=scope.branch,warehouse=scope.warehouse,
        item_code=item_code,scope_key=key,stock_uom=item.stock_uom,configured=int(qty is not None),
        reorder_point=qty or 0,changed_at=now_datetime(),changed_by=frappe.session.user,change_reason=reason))
    doc.save(ignore_permissions=True)
    return {"reorder_point":qty}


def review_case(scope,name,decision,reason,alternative=None):
    if decision not in APPROVED | {"Reject alternative"}:
        frappe.throw(_("Choose a valid pharmacist decision."))
    reason=reason_text(reason)
    doc=lock_case(scope,name)
    if doc.status=="Closed":
        frappe.throw(_("This shortage is closed."))
    if decision in {"Approve alternative","Reject alternative"}:
        if not alternative or alternative==doc.item_code:
            frappe.throw(_("Choose a different eligible alternative item."))
        core.require_item(scope,alternative)
    else:
        alternative=None
    doc.update(dict(status="Reviewed",review_decision=decision,alternative_item=alternative,
        reviewed_by=frappe.session.user,reviewed_at=now_datetime(),review_note=reason))
    doc.save(ignore_permissions=True)
    return {"shortage":doc.name,"status":doc.status}


def close_case(scope,name,reason):
    reason=reason_text(reason)
    doc=lock_case(scope,name)
    if doc.status!="Closed":
        doc.update(dict(status="Closed",active_key=None,closed_by=frappe.session.user,
                        closed_at=now_datetime(),close_reason=reason))
        doc.save(ignore_permissions=True)
    return {"shortage":doc.name,"status":doc.status}


def _linked_requests(scope, item_codes, *, lock=False):
    lock_sql="FOR UPDATE" if lock else ""
    return frappe.db.sql(
        f"""SELECT l.shortage,l.material_request,l.request_line,l.ordered_item,s.item_code AS requested_item,
                   l.stock_qty AS original_qty,
                   l.stock_uom,l.requested_date,l.request_token,l.reason,l.purchased_by,l.reviewed_by,
                   mr.docstatus,mr.status,mi.stock_qty,mi.ordered_qty
              FROM `tabPharmacy Shortage Procurement` l
              JOIN `tabPharmacy Shortage` s ON s.name=l.shortage
              LEFT JOIN `tabMaterial Request` mr ON mr.name=l.material_request
              LEFT JOIN `tabMaterial Request Item` mi ON mi.name=l.request_line AND mi.parent=mr.name
                    AND mi.item_code=l.ordered_item AND mi.warehouse=s.warehouse
             WHERE s.company=%(company)s AND s.branch=%(branch)s AND s.warehouse=%(warehouse)s
               AND (l.ordered_item IN %(codes)s OR s.item_code IN %(codes)s)
             ORDER BY l.creation,l.name {lock_sql}""",
        dict(scope,codes=tuple(item_codes)),as_dict=True)


def _open_orders(scope, lines, *, lock=False):
    if not lines:
        return {}
    lock_sql="FOR UPDATE" if lock else ""
    rows=frappe.db.sql(
        f"""SELECT pi.material_request_item,pi.qty,pi.received_qty,pi.conversion_factor
              FROM `tabPurchase Order Item` pi JOIN `tabPurchase Order` po ON po.name=pi.parent
             WHERE pi.material_request_item IN %(lines)s AND pi.warehouse=%(warehouse)s
               AND po.company=%(company)s AND po.docstatus=1
               AND po.status IN ('To Receive','To Receive and Bill','On Hold')
             ORDER BY pi.name {lock_sql}""",dict(scope,lines=tuple(lines)),as_dict=True)
    outstanding=defaultdict(float)
    for row in rows:
        outstanding[row.material_request_item]+=max(flt(row.qty)-flt(row.received_qty),0)*(flt(row.conversion_factor) or 1)
    return outstanding


def remaining_purchase_qty(link, open_orders):
    if link.stock_qty is None:
        return flt(open_orders,6)
    if link.docstatus==0 and link.status not in {"Rejected","Stopped","Cancelled"}:
        return flt(link.stock_qty,6)
    unplaced = (max(flt(link.stock_qty)-flt(link.ordered_qty),0)
                if link.docstatus==1 and link.status not in {"Stopped","Cancelled","Received","Rejected","Closed"} else 0)
    return flt(unplaced+open_orders,6)


def purchase_history(scope,item_codes,*,lock=False):
    links=_linked_requests(scope,item_codes,lock=lock)
    orders=_open_orders(scope,[row.request_line for row in links],lock=lock)
    for row in links:
        row.pending_qty=remaining_purchase_qty(row,orders.get(row.request_line,0))
        if row.docstatus is None:
            row.status="Deleted"
        elif row.stock_qty is None:
            row.status="Line removed or changed"
    return links


def first_purchase_quantity(case, item, history):
    if (case.review_decision != "Use requested item" or item.name != case.item_code or
            case.stock_uom != item.stock_uom or not case.has_manual_qty or flt(case.manual_qty, 6) <= 0):
        return None
    if any(row.shortage == case.name or item.name in {row.requested_item, row.ordered_item} for row in history):
        return None
    return flt(case.manual_qty, 6)


def purchase_trace(scope, links):
    if not links:
        return []
    permitted = core.readable_names("Purchase Order", {"company":scope.company})
    if not permitted:
        return []
    params=dict(scope, lines=tuple(row.request_line for row in links))
    orders=frappe.db.sql(
        f"""SELECT i.name AS order_line, i.parent AS order_name, i.material_request_item AS request_line,
                   i.stock_uom, i.uom, i.qty, i.received_qty, i.conversion_factor, i.schedule_date, p.status
              FROM `tabPurchase Order Item` i JOIN `tabPurchase Order` p ON p.name=i.parent
             WHERE p.name IN ({permitted}) AND i.material_request_item IN %(lines)s
               AND i.warehouse=%(warehouse)s ORDER BY p.transaction_date DESC,i.name LIMIT 100""",
        params,as_dict=True)
    if not orders:
        return []
    receipts=core.readable_names("Purchase Receipt", {"company":scope.company,"docstatus":1}) or "SELECT NULL"
    invoices=core.readable_names("Purchase Invoice", {"company":scope.company,"docstatus":1,
                                                   "update_stock":1}) or "SELECT NULL"
    params["lines"]=tuple(row.order_line for row in orders)
    inward=frappe.db.sql(
        f"""SELECT i.purchase_order_item AS order_line, i.parent AS document,
                   'Purchase Receipt' AS doctype, i.stock_qty
              FROM `tabPurchase Receipt Item` i WHERE i.parent IN ({receipts})
               AND i.warehouse=%(warehouse)s AND i.purchase_order_item IN %(lines)s
             UNION ALL
            SELECT i.po_detail, i.parent, 'Purchase Invoice', i.stock_qty
              FROM `tabPurchase Invoice Item` i WHERE i.parent IN ({invoices})
               AND i.warehouse=%(warehouse)s AND i.po_detail IN %(lines)s
               AND COALESCE(i.purchase_receipt,'')=''""",
        params,as_dict=True)
    by_line=defaultdict(list)
    for row in inward:
        by_line[row.order_line].append(row)
    for row in orders:
        row.receipts=by_line[row.order_line]
        row.ordered_stock_qty=flt(flt(row.qty)*(flt(row.conversion_factor) or 1),6)
        row.received_stock_qty=flt(flt(row.received_qty)*(flt(row.conversion_factor) or 1),6)
    return orders


def _can_read_request(name):
    return frappe.db.exists("Material Request", name) and frappe.has_permission(
        "Material Request","read",doc=name
    )


def _parse_draft_lines(lines, required_date):
    parsed = frappe.parse_json(lines)
    if not isinstance(parsed,list) or not 1<=len(parsed)<=20:
        frappe.throw(_("Select one to twenty reviewed shortage records."))
    due=getdate(required_date) if required_date else None
    if not due or due<getdate(nowdate()):
        frappe.throw(_("Choose a required date on or after today."))
    seen=set()
    ordered_items=set()
    for data in parsed:
        if not isinstance(data,dict):
            frappe.throw(_("Invalid purchase line."))
        name=data.get("shortage")
        code=data.get("item_code")
        if not isinstance(name,str) or not isinstance(code,str) or not name or not code or name in seen:
            frappe.throw(_("Select each reviewed shortage once."))
        if code in ordered_items:
            frappe.throw(_("Include the same approved purchase item only once per draft."))
        seen.add(name)
        ordered_items.add(code)
        qty=core.quantity(data.get("quantity"))
        if qty<=0:
            frappe.throw(_("Each requested quantity must be positive."))
        yield frappe._dict(shortage=name,item_code=code,qty=qty,
            expected=core.quantity(data.get("expected_pending")),supplement_reason=data.get("reason"),
            expected_proposal=core.quantity(data.get("proposed_quantity"), optional=True))


def create_purchase_draft(scope,lines,required_date,request_token):
    frappe.has_permission("Material Request","create",throw=True)
    raw_token=str(request_token or "").strip()
    if not raw_token or len(raw_token)>100:
        frappe.throw(_("A valid purchase action token is required."))
    selected=list(_parse_draft_lines(lines,required_date))
    # Read identities first, then lock immutable item keys in one order before locking cases.
    requested_cases={line.shortage:case_scope(frappe.get_doc(core.CASE,line.shortage),scope) for line in selected}
    codes=sorted({line.item_code for line in selected} | {row.item_code for row in requested_cases.values()})
    token=core.scope_key(scope,sorted(line.shortage for line in selected),raw_token)
    lock_items(codes)
    cases={name:lock_case(scope,name) for name in sorted(requested_cases)}
    history=purchase_history(scope,codes,lock=True)
    prior={row.material_request for row in history if row.request_token==token}
    if prior:
        if len(prior)!=1:
            frappe.throw(_("This action token has inconsistent purchase history."))
        previous=prior.pop()
        prior_lines={(row.shortage,row.ordered_item,flt(row.original_qty,6),getdate(row.requested_date))
                    for row in history if row.request_token==token}
        expected_lines={(line.shortage,line.item_code,line.qty,getdate(required_date)) for line in selected}
        if prior_lines!=expected_lines:
            frappe.throw(_("This purchase action was already used with different quantities or items."))
        if not _can_read_request(previous):
            frappe.throw(_("The original draft is inaccessible or deleted. Refresh before a new request."))
        return {"material_request":previous,"created":False}

    pending=defaultdict(float)
    for row in history:
        pending[row.ordered_item]+=row.pending_qty
    mr=frappe.new_doc("Material Request")
    mr.update(dict(company=scope.company,material_request_type="Purchase",
                   transaction_date=nowdate(),schedule_date=required_date))
    if mr.meta.has_field("branch"):
        mr.branch=scope.branch
    elif mr.meta.has_field("custom_pharmacy_branch"):
        mr.custom_pharmacy_branch=scope.branch
    for line in selected:
        case=cases[line.shortage]
        if case.status!="Reviewed" or case.review_decision not in APPROVED or not case.reviewed_by:
            frappe.throw(_("Every line requires an affirmative pharmacist review."))
        if case.reviewed_by==frappe.session.user:
            frappe.throw(_("A different authorized user must create the draft after pharmacist review."))
        approved=case.alternative_item if case.review_decision=="Approve alternative" else case.item_code
        if approved!=line.item_code:
            frappe.throw(_("The ordered item must match the pharmacist review."))
        item=core.require_item(scope,approved)
        current=flt(pending[approved],6)
        if current!=line.expected:
            frappe.throw(_("Pending procurement changed. Refresh the lines and confirm the remaining quantity."))
        if line.expected_proposal is not None and line.expected_proposal != first_purchase_quantity(case,item,history):
            frappe.throw(_("The first purchase quantity proposal changed. Reopen the preview and check the quantities."))
        if current>0:
            line.supplement_reason=reason_text(line.supplement_reason)
        mr.append("items",dict(item_code=approved,item_name=item.item_name,qty=line.qty,uom=item.stock_uom,
            stock_uom=item.stock_uom,conversion_factor=1,warehouse=scope.warehouse,schedule_date=required_date))
    # Native creation and all history inserts are in the request transaction. No submission is performed.
    mr.insert()
    for line,row in zip(selected,mr.items):
        frappe.get_doc(dict(doctype=core.PROCUREMENT,shortage=line.shortage,material_request=mr.name,
            request_line=row.name,request_token=token,ordered_item=row.item_code,stock_uom=row.stock_uom,
            stock_qty=row.stock_qty,requested_date=required_date,reason=line.supplement_reason,
            purchased_by=frappe.session.user,reviewed_by=cases[line.shortage].reviewed_by)).insert(ignore_permissions=True)
    return {"material_request":mr.name,"created":True}
