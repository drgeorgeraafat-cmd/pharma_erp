"""Native script report; Frappe checks Item report and export permissions."""
from frappe import _, has_permission
from frappe.desk.query_report import get_report_doc

from pharma_erp.pharma_erp import shortage_core as core
from pharma_erp.pharma_erp import shortage_movement as movement


def execute(filters=None):
    f=core.filters_for(filters)
    options=movement.movement_options(f.window_days,f.end_date,f.movement_sort)
    # The report already reads Stock UOM from eligible Items. Link only for readers of the UOM master.
    uom_type, uom_target = ("Link", "UOM") if has_permission("UOM", "read") else ("Data", None)
    fields=[
        ("item_code","Item Code","Link","Item"),("item_name","Item Name","Data",None),
        ("stock_uom","Stock UOM",uom_type,uom_target),("window_days","Days in Window","Int",None),
        ("coverage_days","Covered Days","Int",None),("history_status","History","Data",None),
        ("gross_qty","Gross Sales","Float",None),("return_qty","Returns","Float",None),
        ("net_qty","Net Movement","Float",None),("daily_rate","Daily Average","Float",None),
        ("monthly_rate","30-day Equivalent","Float",None),("physical_qty","Physical","Float",None),
        ("item_sellable_qty","Sellable","Float",None),
        ("available_to_promise","ATP","Float",None),("reorder_point","Manual Reorder Point","Float",None),
        ("incoming_qty","Confirmed Incoming","Float",None),("last_sale_date","Last Sale","Date",None),
        ("last_purchase_date","Last Actual Purchase","Date",None),("period_end","Snapshot End","Date",None),
        ("stockout_observed","Recorded Physical Stockout","Check",None),
        ("attribution_exceptions","Attribution Exceptions","Int",None),
        ("provenance","Source","Data",None),
    ]
    columns=[dict(fieldname=k,label=_(label),fieldtype=typ,options=target,width=125)
             for k,label,typ,target in fields]
    if not f.company or not f.branch:
        return columns,[],_("Choose a company and branch.")
    get_report_doc("Average Item Movement")
    scope=core.scope_for(f.company,f.branch,f.warehouse)
    leaf=core.scan_page(scope,f,f.start_at,movement=options)
    rows=leaf["rows"]
    snapshots={r.item_code:r for r in movement.read_snapshots(scope,[r["item_code"] for r in rows],options)}
    for row in rows:
        snapshot=snapshots.get(row["item_code"])
        if not snapshot or snapshot.stale or snapshot.stock_uom != row["stock_uom"]:
            history = _("Insufficient history")
            if snapshot:
                history = (_("Snapshot unavailable for this date") if snapshot.stale else
                           _("Snapshot Stock UOM differs from the current item"))
            row.update(window_days=options.window, history_status=history,
                       period_end=snapshot.period_end if snapshot else None)
            continue
        row.update(snapshot)
        if snapshot.coverage_days and not snapshot.gross_qty and not snapshot.return_qty:
            row["history_status"] += " · No sales posted"
        elif snapshot.return_qty and not snapshot.net_qty:
            row["history_status"] += " · Returns offset sales"
    note=_("Report end {0}. {1} catalog candidates checked.").format(options.end_date,leaf["scanned"])
    if leaf.get("quantity_notice"):
        note+=" "+leaf["quantity_notice"]
    if leaf["next_cursor"] is not None:
        note+=" "+_("More catalog candidates remain. Enter {0} in Continue From.").format(leaf["next_cursor"])
    return columns,rows,note
