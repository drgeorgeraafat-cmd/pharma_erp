import frappe
from frappe import _
from frappe.desk.query_report import get_report_doc
from frappe.utils import cint, flt, nowdate

from pharma_erp.pharma_erp import stock_operator_access
from pharma_erp.pharma_erp.unified_stock_availability import (
    _canonical_context,
    get_unified_stock_availability,
    get_warehouse_stock_quantities,
)

REPORT_NAME = "Warehouse Sellable Availability"
PAGE_SIZE = 40
STATUS_FIELDS = {
    "all": None,
    "out_of_stock": "physical_qty",
    "no_sellable_stock": "item_sellable_qty",
    "no_available_to_promise": "available_to_promise",
}


def _columns(*, include_item_name=False):
    item_name = (("item_name", "Item Name", "Data"),) if include_item_name else ()
    return [{"fieldname": field, "label": _(label), "fieldtype": kind, "width": 155}
               for field, label, kind in (
                   ("item_code", "Item", "Data"), *item_name, ("warehouse", "Warehouse", "Data"),
                   ("stock_uom", "Stock UOM", "Data"), ("physical_qty", "Physical Stock", "Float"),
                   ("blocked_qty", "Blocked", "Float"), ("open_order_qty", "Open Sales Orders", "Float"),
                   ("item_reserved_qty", "Active Reservations", "Float"),
                   ("overlap_qty", "Already Covered by Orders", "Float"),
                   ("committed_qty", "Committed", "Float"), ("safety_floor", "Safety Floor", "Float"),
                   ("available_to_promise", "Available to Promise", "Float"))]

def execute(filters=None):
    if stock_operator_access.operator_profile():
        return operator_report(filters)
    filters = frappe._dict(filters or {})
    if not filters.branch:
        frappe.throw(_("Choose a branch."))
    frappe.get_doc("Branch", filters.branch).check_permission("read")
    if not filters.item_code:
        return _branch_report(filters)

    frappe.get_doc("Item", filters.item_code).check_permission("read")
    result = get_unified_stock_availability(item_code=filters.item_code, branch=filters.branch,
                                            operational_role="Sales", include_open_orders=True)
    warehouse = result["canonical_context"]["warehouse"]
    frappe.get_doc("Warehouse", warehouse).check_permission("read")
    return _columns(), [dict(result["quantities"], item_code=filters.item_code,
                          warehouse=warehouse, stock_uom=result["item"]["stock_uom"])]


def _catalog_page(context, status, page, *, scoped_operator=False, item_code=None):
    if scoped_operator:
        # This branch receives only the already validated canonical Sales context.
        permitted = "item.disabled = 0 AND item.is_stock_item = 1"
    else:
        readable = frappe.get_list(
            "Item", filters={"disabled": 0, "is_stock_item": 1}, fields=["name"],
            order_by="", limit_page_length=0, run=False,
        )
        # DB-API parameters belong to the outer query.
        permitted = "item.name IN (" + readable.replace("%", "%%") + ")"
    # These prefilters safely keep near-zero rows. Canonical normalization decides the final status.
    stock_prefilter = {
        "out_of_stock": "AND COALESCE(bin.actual_qty, 0) <= 0.000001",
        "no_sellable_stock": "AND (COALESCE(bin.actual_qty, 0) <= 0.000001 OR item.has_batch_no = 1)",
    }.get(status, "")
    return frappe.db.sql(
        f"""
        SELECT item.name, item.item_name, item.stock_uom, item.has_batch_no, item.is_stock_item,
               item.disabled, item.safety_stock, bin.actual_qty, bin.stock_uom AS bin_stock_uom
          FROM `tabItem` item
          LEFT JOIN `tabBin` bin ON bin.item_code = item.name AND bin.warehouse = %(warehouse)s
          LEFT JOIN (
              SELECT DISTINCT defaults.parent
                FROM `tabItem Default` defaults
               WHERE defaults.parenttype = 'Item' AND defaults.parentfield = 'item_defaults'
                 AND defaults.company = %(company)s AND defaults.default_warehouse = %(warehouse)s
          ) AS assignment ON assignment.parent = item.name
         WHERE {permitted}
           AND (%(item_code)s IS NULL OR item.name = %(item_code)s)
           AND (item.end_of_life IS NULL OR item.end_of_life = '0000-00-00'
                OR item.end_of_life > %(as_of_date)s)
           AND (bin.name IS NOT NULL OR assignment.parent IS NOT NULL)
           {stock_prefilter}
         ORDER BY item.name
         LIMIT %(limit)s OFFSET %(offset)s
        """,
        {
            "warehouse": context.warehouse, "company": context.company, "as_of_date": nowdate(),
            "item_code": item_code,
            "limit": PAGE_SIZE + 1,
            "offset": (page - 1) * PAGE_SIZE,
        },
        as_dict=True,
    )


def _branch_report(filters):
    get_report_doc(REPORT_NAME)
    frappe.has_permission("Item", "read", throw=True)
    context = _canonical_context(branch=filters.branch, operational_role="Sales")
    frappe.get_doc("Company", context.company).check_permission("read")
    frappe.get_doc("Warehouse", context.warehouse).check_permission("read")

    status = filters.stock_status or "all"
    if not isinstance(status, str) or status not in STATUS_FIELDS:
        frappe.throw(_("Choose a valid stock status."))
    page = max(1, cint(filters.catalog_page))
    candidates = _catalog_page(context, status, page)
    items = candidates[:PAGE_SIZE]
    quantities = get_warehouse_stock_quantities(items, context.warehouse)
    status_field = STATUS_FIELDS[status]
    rows = [
        dict(quantities[item.name], item_code=item.name, warehouse=context.warehouse,
             stock_uom=item.stock_uom or item.bin_stock_uom or "")
        for item in items
        if status_field is None or quantities[item.name][status_field] <= 0
    ]
    message = _("Catalog page {0}. {1} items checked, {2} match the stock status.").format(
        page, len(items), len(rows)
    )
    if len(candidates) > PAGE_SIZE:
        message += " " + _("More candidates are available on the next catalog page.")
    negative_bins = sum(flt(item.actual_qty) < 0 for item in items)
    if negative_bins:
        message += " " + _("{0} negative Bin balances on this page are reported as zero.").format(
            negative_bins
        )
    return _columns(), rows, message


@stock_operator_access.quantity_boundary
def operator_report(filters):
    from pharma_erp.pharma_erp.stock_operator_reports import WSA_KEYS, filters_dict, select_fields

    access = stock_operator_access
    filters = filters_dict(filters, ("company", "branch", "warehouse", "item_code", "stock_status", "catalog_page"))
    context = access.scope(filters.get("company"), filters.get("branch"), filters.get("warehouse"), sales=True)
    item_code = access.text_filter(filters.get("item_code")) or None
    status = access.text_filter(filters.get("stock_status"), "all")
    page = access.bounded_int(filters.get("catalog_page"), 1, 1, 250)
    if status not in STATUS_FIELDS:
        access.deny()

    if item_code:
        if not _catalog_page(context, "all", 1, scoped_operator=True, item_code=item_code):
            access.deny()
        availability = get_unified_stock_availability(
            item_code=item_code, branch=context.branch, operational_role="Sales", warehouse=context.warehouse,
            include_open_orders=True, enforce_permissions=False,
        )
        row = dict(availability["quantities"], item_code=item_code,
                   item_name=availability["item"]["item_name"],
                   warehouse=context.warehouse, stock_uom=availability["item"]["stock_uom"])
        return _columns(include_item_name=True), [select_fields(row, WSA_KEYS)], ""

    candidates = _catalog_page(context, status, page, scoped_operator=True)
    items = candidates[:PAGE_SIZE]
    quantities = get_warehouse_stock_quantities(items, context.warehouse)
    field = STATUS_FIELDS[status]
    rows = [
        select_fields(dict(quantities[item.name], item_code=item.name, warehouse=context.warehouse,
                           item_name=item.item_name,
                           stock_uom=item.stock_uom or item.bin_stock_uom), WSA_KEYS)
        for item in items if field is None or quantities[item.name][field] <= 0
    ]
    message = _("Catalog page {0}. {1} items checked, {2} match the stock status.").format(page, len(items), len(rows))
    if len(candidates) > PAGE_SIZE:
        message += " " + _("More candidates are available on the next catalog page.")
    return _columns(include_item_name=True), rows, message


@frappe.whitelist()
def search_items(doctype, txt, searchfield="name", start=0, page_len=20, filters=None, **kwargs):
    """Use the POS matcher, keeping report search within the caller's readable items."""
    if stock_operator_access.operator_profile():
        from pharma_erp.pharma_erp.stock_operator_reports import filters_dict, wsa_search
        if doctype != "Item":
            stock_operator_access.deny()
        return stock_operator_access.quantity_boundary(wsa_search)(
            txt, filters_dict(filters, ("branch",)).get("branch"), start, page_len)

    from pharma_erp.pharma_erp.page.pharmacy_pos.api import search_items_for_warehouse

    filters = frappe.parse_json(filters) if isinstance(filters, str) else filters
    branch = filters.get("branch") if isinstance(filters, dict) else None
    if doctype != "Item" or not isinstance(branch, str) or not isinstance(txt, str) or not txt.strip():
        return []
    if not frappe.get_doc("Report", REPORT_NAME).is_permitted():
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
