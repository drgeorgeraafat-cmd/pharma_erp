"""Scoped, read-only catalog and decision data for Shortage Management."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
from decimal import Decimal, InvalidOperation
from operator import eq, ge, gt, le, lt

import frappe
from frappe import _
from frappe.utils import flt, nowdate

from pharma_erp.pharma_erp.customer_product_request_contract import ACTIVE_PARENT_STATUSES
from pharma_erp.pharma_erp.unified_stock_availability import (
    _canonical_context,
    get_warehouse_stock_quantities,
)

CASE = "Pharmacy Shortage"
POINT = "Pharmacy Manual Reorder Point"
SNAPSHOT = "Pharmacy Movement Snapshot"
PROCUREMENT = "Pharmacy Shortage Procurement"
BROWSE_ROLES = {"Stock User", "Stock Manager", "Purchase User", "Purchase Manager", "System Manager"}
OPERATOR_ROLES = {"Stock User", "Stock Manager", "System Manager"}
REVIEW_ROLES = {"Stock Manager", "System Manager"}
BUYER_ROLES = {"Purchase User", "Purchase Manager", "System Manager"}
FILTERS = {
    "physical": {"zero", "positive"},
    "sellable": {"zero", "positive", "blocked"},
    "atp": {"zero", "positive"},
    "reorder": {"unconfigured", "configured", "low", "above"},
    "unmet": {"yes", "no"},
    "incoming": {"yes", "no"},
    "record": {"active", "open", "reviewed", "closed", "none"},
}
STOCK_QUANTITY_FIELDS = {
    "physical": "physical_qty",
    "sellable": "item_sellable_qty",
    "atp": "available_to_promise",
}
QUANTITY_COMPARISONS = {"lt": lt, "lte": le, "gt": gt, "gte": ge, "eq": eq}
SCAN_BATCH = 40
SCAN_LIMIT = 240
PAGE_SIZE = 25


def require_roles(roles):
    if frappe.session.user != "Administrator" and not set(frappe.get_roles()).intersection(roles):
        frappe.throw(_("You do not have permission for this shortage operation."), frappe.PermissionError)


def scope_for(company, branch, warehouse=None, *, roles=BROWSE_ROLES):
    require_roles(roles)
    if not company or not branch:
        frappe.throw(_("Choose a company and branch."))
    for doctype, name in (("Company", company), ("Branch", branch)):
        frappe.get_doc(doctype, name).check_permission("read")
    scope = _canonical_context(branch=branch, operational_role="Sales", submitted_warehouse=warehouse or "")
    if scope.company != company:
        frappe.throw(_("The branch does not belong to the selected company."), frappe.PermissionError)
    frappe.get_doc("Warehouse", scope.warehouse).check_permission("read")
    frappe.has_permission("Item", "read", throw=True)
    return scope


def filters_for(filters):
    filters = frappe._dict(frappe.parse_json(filters) or {})
    for field, valid in FILTERS.items():
        if filters.get(field) and filters[field] not in valid:
            frappe.throw(_("Invalid filter: {0}").format(field))
    search = (filters.search or "").strip()
    if len(search) > 140:
        frappe.throw(_("Item search must be at most 140 characters."))
    filters.search = search
    return filters


def scope_key(scope, item_code, *suffix):
    values = [scope.company, scope.branch, scope.warehouse, item_code, *suffix]
    return hashlib.sha256(json.dumps(values, separators=(",", ":"), default=str).encode()).hexdigest()


def quantity(value, *, optional=False):
    if value is None or value == "":
        if optional:
            return None
        frappe.throw(_("Enter a quantity."))
    try:
        qty = Decimal(str(value))
        if qty.is_finite() and 0 <= qty <= Decimal("999999999999"):
            return round(float(qty), 6)
    except (InvalidOperation, ValueError, OverflowError):
        pass
    frappe.throw(_("Enter a valid non-negative stock quantity."))


def _box_boundary(value, label):
    entered = "" if value is None else str(value).strip()
    if not entered:
        frappe.throw(_("Enter {0} for the selected quantity condition.").format(label))
    try:
        boundary = Decimal(entered)
        if boundary.is_finite() and "_" not in entered:
            return boundary
    except InvalidOperation:
        pass
    frappe.throw(_("{0} must be a finite number in Box.").format(label))


def _stock_quantity_filter(filters):
    condition = filters.get("quantity_condition")
    if condition in (None, "", "all"):
        return None
    if not isinstance(condition, str) or (condition != "between" and condition not in QUANTITY_COMPARISONS):
        frappe.throw(_("Choose a valid quantity condition."))
    stock_type = filters.get("stock_type") or "physical"
    if not isinstance(stock_type, str) or stock_type not in STOCK_QUANTITY_FIELDS:
        frappe.throw(_("Choose a valid stock type."))

    field = STOCK_QUANTITY_FIELDS[stock_type]
    if condition == "between":
        lower = _box_boundary(filters.get("quantity_from"), _("From (Box)"))
        upper = _box_boundary(filters.get("quantity_to"), _("To (Box)"))
        if lower > upper:
            frappe.throw(_("From (Box) must be less than or equal to To (Box)."))
        return field, condition, lower, upper
    return field, condition, _box_boundary(filters.get("stock_quantity"), _("Quantity (Box)")), None


def _matches_stock_quantity(row, stock_filter):
    field, condition, lower, upper = stock_filter
    actual = Decimal(str(row[field]))
    if condition == "between":
        return lower <= actual <= upper
    return QUANTITY_COMPARISONS[condition](actual, lower)


def options(company=None, branch=None):
    require_roles(BROWSE_ROLES)
    companies = frappe.get_list("Company", pluck="name", order_by="name", limit_page_length=0)
    if not company:
        return {"companies": companies}
    frappe.get_doc("Company", company).check_permission("read")
    profiles = frappe.get_all("Pharmacy Branch Profile", filters={"company": company, "disabled": 0},
                              pluck="branch", limit_page_length=0)
    branches = frappe.get_list("Branch", filters={"name": ["in", profiles]}, pluck="name",
                               order_by="name", limit_page_length=0) if profiles else []
    return {"companies": companies, "branches": branches,
            "warehouse": scope_for(company, branch).warehouse if branch else None}


def item_group_bounds(name):
    if not name:
        return None
    group = frappe.get_doc("Item Group", name)
    group.check_permission("read")
    return group.lft, group.rgt


def readable_names(doctype, filters=None):
    if not frappe.has_permission(doctype, "read"):
        return None
    sql = frappe.get_list(doctype, filters=filters, fields=["name"], order_by="",
                          limit_page_length=0, run=False)
    return sql.replace("%", "%%") if sql else None


def catalog(scope, *, item_code=None, after=None, limit=SCAN_BATCH, bounds=None, movement=None):
    permitted = readable_names("Item", {"disabled": 0, "is_stock_item": 1})
    if not permitted:
        return []
    conditions = [
        f"i.name IN ({permitted})",
        "(i.end_of_life IS NULL OR i.end_of_life = '0000-00-00' OR i.end_of_life > %(today)s)",
        """(b.name IS NOT NULL OR EXISTS (
            SELECT 1 FROM `tabItem Default` d
             WHERE d.parent = i.name AND d.parenttype = 'Item' AND d.parentfield = 'item_defaults'
               AND d.company = %(company)s AND d.default_warehouse = %(warehouse)s))""",
    ]
    params = dict(scope, today=nowdate(), limit=limit)
    if item_code:
        conditions.append("i.name = %(item_code)s")
        params["item_code"] = item_code
    if bounds:
        conditions.append("""i.item_group IN (SELECT name FROM `tabItem Group`
                             WHERE lft >= %(lft)s AND rgt <= %(rgt)s)""")
        params.update(lft=bounds[0], rgt=bounds[1])
    order_by = "i.name ASC"
    snapshot_join = ""
    metric_field = "NULL"
    direction = "ASC"
    if movement and movement.sort in {"net_desc", "net_asc", "gross_desc", "return_desc"}:
        column, direction = {
            "net_desc": ("net_qty", "DESC"), "net_asc": ("net_qty", "ASC"),
            "gross_desc": ("gross_qty", "DESC"), "return_desc": ("return_qty", "DESC"),
        }[movement.sort]
        snapshot_join = """LEFT JOIN `tabPharmacy Movement Snapshot` m ON m.item_code=i.name
                 AND m.company=%(company)s AND m.branch=%(branch)s AND m.warehouse=%(warehouse)s
                 AND m.window_days=%(window)s AND m.period_end=%(end_date)s AND m.provenance=%(provenance)s"""
        params.update(window=movement.window, end_date=movement.end_date, provenance=movement.provenance)
        metric_field = f"m.{column}"
        order_by = f"{metric_field} IS NULL, {metric_field} {direction}, i.name ASC"
    if after:
        params.update(after_item=after[0], after_metric=after[1])
        if metric_field == "NULL":
            conditions.append("i.name > %(after_item)s")
        elif after[1] is None:
            conditions.append(f"({metric_field} IS NULL AND i.name > %(after_item)s)")
        else:
            beyond = ">" if direction == "ASC" else "<"
            conditions.append(f"""({metric_field} IS NULL OR {metric_field} {beyond} %(after_metric)s
                OR ({metric_field} = %(after_metric)s AND i.name > %(after_item)s))""")
    return frappe.db.sql(
        f"""SELECT i.name, i.item_name, i.item_group, i.stock_uom, i.is_stock_item, i.disabled,
                    i.has_batch_no, i.safety_stock, COALESCE(b.actual_qty, 0) AS actual_qty,
                    {metric_field} AS cursor_metric
              FROM tabItem i
              LEFT JOIN tabBin b ON b.item_code=i.name AND b.warehouse=%(warehouse)s
              {snapshot_join}
             WHERE {' AND '.join(conditions)}
             ORDER BY {order_by} LIMIT %(limit)s""",
        params, as_dict=True,
    )


def require_item(scope, item_code):
    if not item_code:
        frappe.throw(_("Choose an item."))
    frappe.get_doc("Item", item_code).check_permission("read")
    rows = catalog(scope, item_code=item_code, limit=1)
    if not rows:
        frappe.throw(_("This item is outside the eligible warehouse catalog."), frappe.PermissionError)
    return rows[0]


def matching_items(items, search):
    if not search or not items:
        return items
    from pharma_erp.pharma_erp.page.pharmacy_pos.api import _search_item_master

    names = tuple(row.name for row in items)
    matched = {row.name for row in _search_item_master(search, readable_items=names, limit=None)}
    return [row for row in items if row.name in matched]


def scope_filters(scope, codes):
    return {"company": scope.company, "branch": scope.branch, "warehouse": scope.warehouse,
            "item_code": ["in", codes]}


def manual_points(scope, codes):
    return {row.item_code: row.reorder_point if row.configured else None for row in frappe.get_all(
        POINT, filters=scope_filters(scope, codes), fields=["item_code", "configured", "reorder_point"]
    )}


def case_rows(scope, codes):
    rows = frappe.get_all(CASE, filters=scope_filters(scope, codes),
        fields=["name", "item_code", "status", "active_key"], order_by="modified desc, name desc")
    latest = {}
    for row in rows:
        if row.active_key or row.item_code not in latest:
            latest[row.item_code] = row
    return latest


def demand_lines(scope, codes, *, details=False):
    sql = readable_names("Customer Product Request", {"company":scope.company, "branch":scope.branch})
    if not sql:
        return None
    fields = ("r.parent AS document, r.name AS request_line, p.status, "
              "GREATEST(r.requested_qty-r.converted_qty,0) AS qty") if details else (
              "SUM(GREATEST(r.requested_qty-r.converted_qty,0)) AS qty")
    group = "" if details else "GROUP BY r.item_code"
    return frappe.db.sql(
        f"""SELECT r.item_code, {fields}
              FROM `tabCustomer Product Request Item` r
              JOIN `tabCustomer Product Request` p ON p.name=r.parent
             WHERE p.name IN ({sql}) AND p.status IN %(statuses)s
               AND r.warehouse=%(warehouse)s AND r.item_code IN %(codes)s
               AND r.match_status NOT IN ('Converted','Declined','Closed')
               AND r.requested_qty>r.converted_qty
             {group}""",
        dict(scope, codes=tuple(codes), statuses=ACTIVE_PARENT_STATUSES), as_dict=True)


def incoming_lines(scope, codes, *, details=False):
    sql = readable_names("Purchase Order", {"company":scope.company, "docstatus":1,
                          "status":["in", ["To Receive", "To Receive and Bill"]]})
    if not sql:
        return None
    amount = "GREATEST(pi.qty - COALESCE(pi.received_qty,0),0)*COALESCE(NULLIF(pi.conversion_factor,0),1)"
    fields = f"pi.parent AS document, pi.name AS order_line, pi.schedule_date, {amount} AS qty" if details else (
        f"SUM({amount}) AS qty")
    group = "" if details else "GROUP BY pi.item_code"
    return frappe.db.sql(
        f"""SELECT pi.item_code, {fields} FROM `tabPurchase Order Item` pi
             WHERE pi.parent IN ({sql}) AND pi.warehouse=%(warehouse)s
               AND pi.item_code IN %(codes)s AND COALESCE(pi.delivered_by_supplier,0)=0
               AND pi.qty>COALESCE(pi.received_qty,0) {group}""",
        dict(scope, codes=tuple(codes)), as_dict=True)


def stock_rows(scope, items):
    if not items:
        return []
    codes = [item.name for item in items]
    stock = get_warehouse_stock_quantities(items, scope.warehouse)
    points, cases = manual_points(scope, codes), case_rows(scope, codes)
    requests, inbound = demand_lines(scope, codes), incoming_lines(scope, codes)
    demand = {r.item_code: flt(r.qty, 6) for r in requests or []}
    incoming = {r.item_code: flt(r.qty, 6) for r in inbound or []}
    rows = []
    for item in items:
        point = points.get(item.name)
        case = cases.get(item.name) or {}
        row = dict(stock[item.name], item_code=item.name, item_name=item.item_name, item_group=item.item_group,
                   stock_uom=item.stock_uom, company=scope.company, branch=scope.branch, warehouse=scope.warehouse,
                   reorder_point=point, shortage_record=case.get("name"), record_status=case.get("status"),
                   unmet_qty=demand.get(item.name, 0) if requests is not None else None,
                   incoming_qty=incoming.get(item.name, 0) if inbound is not None else None)
        row["low_stock"] = point is not None and row["item_after_reservation_qty"] <= point
        row["shortage_candidate"] = row["available_to_promise"] <= 0 or row["low_stock"] or (row["unmet_qty"] or 0) > 0
        rows.append(row)
    return rows


def matches(row, filters):
    for key, field in STOCK_QUANTITY_FIELDS.items():
        value = filters.get(key)
        if value == "blocked" and row["blocked_qty"] <= 0:
            return False
        if value in {"zero", "positive"} and (row[field] > 0) != (value == "positive"):
            return False
    for key, field in (("unmet", "unmet_qty"), ("incoming", "incoming_qty")):
        value = filters.get(key)
        if value and (row[field] is None or (row[field] > 0) != (value == "yes")):
            return False
    record = filters.get("record")
    actual = (row["record_status"] or "none").lower()
    if record and (actual not in {"open", "reviewed"} if record == "active" else record != actual):
        return False
    threshold = filters.get("reorder")
    configured = row["reorder_point"] is not None
    return {
        "configured": configured, "unconfigured": not configured,
        "low": row["low_stock"], "above": configured and not row["low_stock"],
    }.get(threshold, True)


def _cursor_signature(scope, filters, movement, stock_filter=None):
    lookup = {key: filters.get(key) for key in (*FILTERS, "item_group", "search")}
    if stock_filter:
        lookup["stock_quantity"] = stock_filter
    return scope_key(scope, "shortage-catalog", lookup, dict(movement or {}))[:16]


def _encode_cursor(signature, item):
    data = json.dumps([signature, item.name, item.cursor_metric], default=str).encode()
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _decode_cursor(signature, cursor):
    if cursor in (0, None, "", "0"):
        return None
    try:
        if not isinstance(cursor, str) or len(cursor) > 1000:
            raise ValueError
        marker, item, metric = json.loads(base64.urlsafe_b64decode(cursor + "="*(-len(cursor)%4)))
        if marker != signature or not isinstance(item,str) or not item or len(item)>140:
            raise ValueError
        metric = Decimal(str(metric)) if metric is not None else None
        if metric is not None and not metric.is_finite():
            raise ValueError
        return item,metric
    except (ValueError, TypeError, InvalidOperation, binascii.Error):
        frappe.throw(_("Catalog filters changed or the continuation is invalid. Return to the first matches."))


def scan_page(scope, filters, cursor=0, *, movement=None, enrich=True):
    """Filter each candidate batch before paging matches; expose a scan continuation if sparse."""
    stock_filter = _stock_quantity_filter(filters) if enrich else None
    bounds = item_group_bounds(filters.get("item_group"))
    signature = _cursor_signature(scope, filters, movement, stock_filter)
    after = _decode_cursor(signature, cursor)
    rows, scanned = [], 0
    result = {"rows": rows}
    if stock_filter:
        result["quantity_notice"] = _("Box quantity filters exclude items whose Stock UOM is not Box.")
    while scanned < SCAN_LIMIT and len(rows) < PAGE_SIZE:
        items = catalog(scope, after=after, limit=SCAN_BATCH + 1, bounds=bounds, movement=movement)
        batch = items[:SCAN_BATCH]
        selected = matching_items(batch, filters.search)
        if stock_filter:
            selected = [item for item in selected if item.stock_uom == "Box"]
        by_code = ({row["item_code"]: row for row in stock_rows(scope, selected)} if enrich else
                   {row.name: row for row in selected})
        for index, item in enumerate(batch, start=1):
            row = by_code.get(item.name)
            if row and (not enrich or matches(row, filters)) and (
                not stock_filter or _matches_stock_quantity(row, stock_filter)
            ):
                rows.append(row)
            if len(rows) == PAGE_SIZE:
                return dict(result, next_cursor=_encode_cursor(signature,item) if index < len(items) else None,
                            scanned=scanned+index)
        scanned += len(batch)
        if len(items) <= SCAN_BATCH:
            return dict(result, next_cursor=None, scanned=scanned)
        after = (batch[-1].name,batch[-1].cursor_metric)
    return dict(result, next_cursor=_encode_cursor(signature,batch[-1]), scanned=scanned)
