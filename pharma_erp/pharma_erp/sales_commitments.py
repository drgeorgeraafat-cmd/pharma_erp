"""Deduplicate open demand and active reservations within one item and warehouse."""
from collections import defaultdict
from decimal import Decimal

ORDER_ROWS = """
    SELECT demand_rows.*, demand_rows.stock_basis * ((demand_rows.order_qty - demand_rows.delivered_qty -
           CASE WHEN %s = 1 THEN demand_rows.returned_qty ELSE 0 END) / NULLIF(demand_rows.order_qty, 0)) AS contribution
    FROM (
        SELECT s.name AS sales_order, s.status AS order_status, i.name AS order_row,
               i.name AS source_row, 'Direct' AS source_kind, i.stock_qty AS stock_basis,
               i.qty AS order_qty, i.delivered_qty AS delivered_qty, i.returned_qty AS returned_qty
        FROM `tabSales Order Item` i JOIN `tabSales Order` s ON s.name=i.parent
        WHERE i.item_code=%s AND i.warehouse=%s AND COALESCE(i.delivered_by_supplier,0)=0
          AND s.docstatus=1 AND s.status NOT IN ('On Hold','Closed')
        UNION ALL
        SELECT s.name, s.status, i.name, p.name, 'Packed', p.qty,
               i.qty, i.delivered_qty, i.returned_qty
        FROM `tabPacked Item` p JOIN `tabSales Order` s ON s.name=p.parent
        JOIN `tabSales Order Item` i ON i.name=p.parent_detail_docname
        WHERE p.parenttype='Sales Order' AND p.item_code<>p.parent_item
          AND p.item_code=%s AND p.warehouse=%s AND i.delivered_by_supplier=0
          AND s.docstatus=1 AND s.status NOT IN ('On Hold','Closed')
    ) AS demand_rows
    WHERE demand_rows.order_qty >= demand_rows.delivered_qty
    ORDER BY sales_order,source_row
"""


def positive(value):
    return max(Decimal(0), Decimal(str(value or 0)))


def reconcile(orders, reservations, owner_line=None):
    demand = defaultdict(Decimal)
    holds = defaultdict(Decimal)
    total_held = Decimal(0)
    for row in orders:
        demand[row["sales_order"], row["source_row"]] += positive(row["contribution"])
    for row in reservations:
        held = positive(Decimal(str(row["reserved_qty"] or 0)) - Decimal(str(row["delivered_qty"] or 0)))
        total_held += held
        if row["voucher_type"] == "Sales Order":
            holds[row["voucher_no"], row["voucher_detail_no"]] += held
    ordered = sum(demand.values(), Decimal(0))
    overlap = sum((min(qty, holds[key]) for key, qty in demand.items()), Decimal(0))
    committed = ordered + total_held - overlap
    # When converting a line's demand into a reservation, only its uncovered
    # portion is reusable. Existing holds remain charged to the warehouse.
    reusable = positive(demand[owner_line] - holds[owner_line]) if owner_line else Decimal(0)
    return dict(open_order_qty=float(ordered), overlap_qty=float(overlap),
                committed_qty=float(committed), charged_qty=float(committed - reusable))


def warehouse_commitments(item_code, warehouse, active_reservations, owner_line=None):
    import frappe
    from frappe.utils import cint
    deduct_returns = cint(frappe.get_cached_value("Selling Settings", "Selling Settings",
                                                  "dont_reserve_sales_order_qty_on_sales_return"))
    scope = (item_code, warehouse)
    orders = frappe.db.sql(ORDER_ROWS, (deduct_returns, *scope, *scope), as_dict=True)
    return reconcile(orders, active_reservations, owner_line)
