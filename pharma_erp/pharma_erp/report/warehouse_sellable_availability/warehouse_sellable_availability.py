import frappe
from frappe import _
from pharma_erp.pharma_erp.unified_stock_availability import get_unified_stock_availability


def execute(filters=None):
    filters = frappe._dict(filters or {})
    if not filters.branch or not filters.item_code:
        frappe.throw(_("Choose a branch and an item."))
    for doctype, name in (("Branch", filters.branch), ("Item", filters.item_code)):
        frappe.get_doc(doctype, name).check_permission("read")
    result = get_unified_stock_availability(item_code=filters.item_code, branch=filters.branch,
                                            operational_role="Sales", include_open_orders=True)
    warehouse = result["canonical_context"]["warehouse"]
    frappe.get_doc("Warehouse", warehouse).check_permission("read")
    columns = [{"fieldname": field, "label": _(label), "fieldtype": kind, "width": 155}
               for field, label, kind in (
                   ("item_code", "Item", "Data"), ("warehouse", "Warehouse", "Data"),
                   ("stock_uom", "Stock UOM", "Data"), ("physical_qty", "Physical Stock", "Float"),
                   ("blocked_qty", "Blocked", "Float"), ("open_order_qty", "Open Sales Orders", "Float"),
                   ("item_reserved_qty", "Active Reservations", "Float"),
                   ("overlap_qty", "Already Covered by Orders", "Float"),
                   ("committed_qty", "Committed", "Float"), ("safety_floor", "Safety Floor", "Float"),
                   ("available_to_promise", "Available to Promise", "Float"))]
    return columns, [dict(result["quantities"], item_code=filters.item_code,
                          warehouse=warehouse, stock_uom=result["item"]["stock_uom"])]


@frappe.whitelist()
def search_items(doctype, txt, searchfield="name", start=0, page_len=20, filters=None, **kwargs):
    """Use the POS matcher, keeping report search within the caller's readable items."""
    from frappe.utils import cint
    from pharma_erp.pharma_erp.page.pharmacy_pos.api import search_items_for_warehouse
    from pharma_erp.pharma_erp.unified_stock_availability import _canonical_context

    filters = frappe.parse_json(filters) if isinstance(filters, str) else filters
    branch = filters.get("branch") if isinstance(filters, dict) else None
    if doctype != "Item" or not isinstance(branch, str) or not isinstance(txt, str) or not txt.strip():
        return []
    if not frappe.get_doc("Report", "Warehouse Sellable Availability").is_permitted():
        frappe.throw(_("Not permitted to use this report."), frappe.PermissionError)
    frappe.get_doc("Branch", branch).check_permission("read")
    warehouse = _canonical_context(branch=branch, operational_role="Sales").warehouse
    frappe.get_doc("Warehouse", warehouse).check_permission("read")
    matches = search_items_for_warehouse(txt, warehouse, limit=100)
    unique = {}
    for row in matches:
        code = row.get("item_code") or row.get("name")
        if code:
            unique.setdefault(code, row)
    if not unique:
        return []
    readable = set(frappe.get_list("Item", filters={"name": ["in", list(unique)]},
                                   pluck="name", limit_page_length=len(unique)))
    results = [(code, row.get("item_name") or code, row.get("item_name_ar") or "",
                row.get("ingredient_summary") or "")
               for code, row in unique.items() if code in readable]
    offset = max(0, cint(start))
    return results[offset:offset + min(100, max(1, cint(page_len)))]
