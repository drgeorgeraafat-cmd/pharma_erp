"""Desk entry points. The scope is checked before any record data or action."""
import frappe
from frappe import _
from frappe.utils import flt, getdate, nowdate

from pharma_erp.pharma_erp import shortage_core as core
from pharma_erp.pharma_erp import shortage_movement as movement
from pharma_erp.pharma_erp import shortage_procurement as procurement


def _scope(filters, roles=core.BROWSE_ROLES):
    filters=core.filters_for(filters)
    return core.scope_for(filters.company,filters.branch,filters.warehouse,roles=roles)


@frappe.whitelist(methods=["GET"])
def get_options(company=None,branch=None):
    return dict(core.options(company,branch),synthetic=movement.source_provenance()=="Synthetic")


@frappe.whitelist(methods=["GET"])
def get_catalog(filters,cursor=0):
    f=core.filters_for(filters)
    result=core.scan_page(_scope(f),f,cursor)
    return result


@frappe.whitelist(methods=["GET"])
def get_item_details(filters,item_code):
    scope=_scope(filters)
    item=core.require_item(scope,item_code)
    rows=core.stock_rows(scope,[item])
    cases=frappe.get_all(core.CASE,filters=core.scope_filters(scope,[item_code]),order_by="creation desc",
        fields=["name","status","source","opening_reason","manual_qty","has_manual_qty","stock_uom","request_line","modified",
                "review_decision","alternative_item","reviewed_by","reviewed_at","review_note",
                "closed_by","closed_at","close_reason","owner","creation"],limit_page_length=30)
    active=next((case for case in cases if case.status in {"Open", "Reviewed"}), None)
    displayed_case=active or (cases[0] if cases else None)
    incoming=core.incoming_lines(scope,[item_code],details=True)
    for row in incoming or []:
        row.overdue=bool(row.schedule_date and getdate(row.schedule_date)<getdate(nowdate()))
    ordered_item=active.alternative_item if active and active.review_decision=="Approve alternative" else item_code
    ordered=item if ordered_item==item_code else None
    if ordered_item and not ordered:
        ordered=next(iter(core.catalog(scope,item_code=ordered_item,limit=1)),None)
    history=[]
    pending=None
    if frappe.has_permission("Material Request","read"):
        linked=procurement.purchase_history(scope,sorted({item_code, ordered.name} if ordered else {item_code}))
        readable=[row for row in linked if procurement._can_read_request(row.material_request) or
                  row.status=="Deleted" and frappe.session.user in {row.purchased_by,"Administrator"}]
        history=[row for row in readable if item_code in {row.requested_item, row.ordered_item}]
        if ordered:
            pending_lines=[row for row in linked if row.ordered_item==ordered.name]
            if all(row in readable for row in pending_lines):
                pending=flt(sum(row.pending_qty for row in pending_lines),6)
    point=frappe.db.get_value(core.POINT,{"scope_key":core.scope_key(scope,item_code)},
        ["name","changed_at","changed_by","change_reason","configured"],as_dict=True)
    versions=[]
    if point:
        versions=frappe.get_all("Version",filters={"ref_doctype":core.POINT,"docname":point.name},
            fields=["owner","creation","data"],order_by="creation desc",limit_page_length=25)
        for version in versions:
            version.changes=[change for change in (frappe.parse_json(version.pop("data")) or {}).get("changed",[])
                             if change[0] in {"reorder_point","configured","change_reason"}]
    return dict(stock=rows[0],cases=cases,requests=core.demand_lines(scope,[item_code],details=True),
                incoming=incoming,procurement=history,purchase_trace=procurement.purchase_trace(scope,history),
                pending_procurement=dict(quantity=pending,item_code=ordered_item,stock_uom=ordered.stock_uom if ordered else None),
                manual_quantity_history=procurement.manual_quantity_history(displayed_case.name) if displayed_case else [],
                manual_point=point,point_history=versions,
                movement=movement.read_snapshots(scope,[item_code]))


@frappe.whitelist(methods=["POST"])
def open_shortage(filters,item_code,source,reason,manual_qty=None,request_line=None,include_manual_qty=None):
    return procurement.open_case(_scope(filters,procurement.INVENTORY),
                                 item_code,source,reason,manual_qty,request_line,include_manual_qty)


@frappe.whitelist(methods=["POST"])
def correct_manual_quantity(filters,shortage,include_manual_qty,reason,expected_modified,manual_qty=None):
    return procurement.correct_manual_quantity(_scope(filters,procurement.INVENTORY), shortage,
                                               include_manual_qty,manual_qty,reason,expected_modified)


@frappe.whitelist(methods=["POST"])
def edit_reorder_point(filters,item_code,value,reason):
    return procurement.set_reorder_point(_scope(filters,procurement.REVIEW|{"System Manager"}),
                                         item_code,value,reason)


@frappe.whitelist(methods=["POST"])
def review_shortage(filters,shortage,decision,reason,alternative=None):
    return procurement.review_case(_scope(filters,procurement.REVIEW),shortage,decision,reason,alternative)


@frappe.whitelist(methods=["POST"])
def close_shortage(filters,shortage,reason):
    return procurement.close_case(_scope(filters,procurement.INVENTORY),shortage,reason)


@frappe.whitelist(methods=["GET"])
def purchase_preview(filters,shortages):
    scope=_scope(filters,procurement.PURCHASING)
    frappe.has_permission("Material Request","create",throw=True)
    names=frappe.parse_json(shortages)
    if not isinstance(names,list) or not 1<=len(names)<=20 or len(names)!=len(set(names)):
        frappe.throw(_("Select one to twenty distinct reviewed shortages."))
    cases=[]
    items={}
    for name in names:
        doc=procurement.case_scope(frappe.get_doc(core.CASE,name),scope)
        if doc.status!="Reviewed" or doc.review_decision not in procurement.APPROVED:
            frappe.throw(_("Every selected shortage needs an affirmative pharmacist review."))
        approved=doc.alternative_item if doc.review_decision=="Approve alternative" else doc.item_code
        if approved not in items:
            items[approved]=core.require_item(scope,approved)
        cases.append((doc, items[approved]))
    history=procurement.purchase_history(scope,sorted(set(items) | {case.item_code for case, _item in cases}))
    stock=core.get_warehouse_stock_quantities(list(items.values()),scope.warehouse)
    lines=[]
    for case,item in cases:
        quantities=stock[item.name]
        lines.append(dict(shortage=case.name,item_code=item.name,item_name=item.item_name,stock_uom=item.stock_uom,
            requested_item=case.item_code,recorded_manual_qty=case.manual_qty if case.has_manual_qty else None,
            recorded_stock_uom=case.stock_uom, physical_qty=quantities["physical_qty"],
            sellable_qty=quantities["item_sellable_qty"], atp=quantities["available_to_promise"],
            expected_pending=flt(sum(row.pending_qty for row in history if row.ordered_item==item.name),6),
            proposed_quantity=procurement.first_purchase_quantity(case,item,history)))
    return lines


@frappe.whitelist(methods=["POST"])
def prepare_purchase_draft(filters,lines,required_date,request_token):
    return procurement.create_purchase_draft(_scope(filters,procurement.PURCHASING),
                                              lines,required_date,request_token)


@frappe.whitelist(methods=["POST"])
def refresh_movement(filters,item_codes,end_date=None,synthetic_start=None):
    scope=_scope(filters,procurement.REVIEW|{"System Manager"})
    codes=frappe.parse_json(item_codes)
    if (not isinstance(codes,list) or not 1<=len(codes)<=40 or
            not all(isinstance(code,str) and code for code in codes) or len(codes)!=len(set(codes))):
        frappe.throw(_("Select at most forty distinct items in this scope."))
    items=[core.require_item(scope,code) for code in codes]
    savepoint="shortage_core_movement_refresh"
    frappe.db.savepoint(savepoint)
    try:
        return {"snapshots":movement.refresh(scope,items,end_date=end_date,synthetic_start=synthetic_start)}
    except (frappe.ValidationError,frappe.PermissionError):
        raise
    except Exception:
        frappe.db.rollback(save_point=savepoint)
        frappe.logger("shortage_core").exception("Movement refresh failed")
        failed=core.scope_filters(scope,codes)
        failed["provenance"]=movement.source_provenance()
        frappe.db.set_value(core.SNAPSHOT,failed,"history_status","Refresh failed",update_modified=False)
        return {"snapshots":0,"failed":True}


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def search_alternative(doctype,txt,searchfield,start,page_len,filters):
    if doctype!="Item":
        return []
    settings=core.filters_for(filters)
    if not txt or len(txt)>140:
        return []
    settings.search=txt
    scope=_scope(settings)
    exact=core.catalog(scope,item_code=txt,limit=1)
    if exact:
        return [(exact[0].name,exact[0].item_name)] if not start else []
    page_len=max(1,min(int(page_len or 20),25))
    matches=[]
    cursor=0
    for _ in range(6):
        result=core.scan_page(scope,settings,cursor,enrich=False)
        matches.extend(result["rows"])
        cursor=result["next_cursor"]
        if cursor is None or len(matches)>=start+page_len:
            break
    return [(row.name,row.item_name) for row in matches[start:start+page_len]]
