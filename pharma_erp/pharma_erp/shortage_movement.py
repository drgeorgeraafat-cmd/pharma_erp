"""Shared movement snapshots for the operational page and Average Item Movement."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import flt, getdate, now_datetime

from pharma_erp.pharma_erp import shortage_core as core
from pharma_erp.pharma_erp.slow_moving_dead_stock_service import movement_metrics

WINDOWS = (30, 90, 180)
SORTS = ("item_code", "net_desc", "net_asc", "gross_desc", "return_desc")


def last_completed_day():
    return datetime.now(ZoneInfo("Africa/Cairo")).date() - timedelta(days=1)


def source_provenance():
    return "Synthetic" if frappe.local.site == "cure.local" and frappe.conf.developer_mode else "Production"


def coverage_start(scope, synthetic_start=None):
    if source_provenance() == "Synthetic":
        return getdate(synthetic_start) if synthetic_start else None
    if synthetic_start:
        frappe.throw(_("Synthetic history is available only on the development site."), frappe.PermissionError)
    starts = frappe.conf.get("shortage_movement_production_start") or {}
    cutoff = starts.get(scope.branch) if isinstance(starts, dict) else None
    return getdate(cutoff) if cutoff else None


def item_coverage_start(scope, code, cutoff):
    if not cutoff or source_provenance() != "Production":
        return cutoff
    starts = frappe.conf.get("shortage_movement_item_start") or {}
    branch = starts.get(scope.branch, {}) if isinstance(starts, dict) else {}
    warehouse = branch.get(scope.warehouse, {}) if isinstance(branch, dict) else {}
    item_start = warehouse.get(code) if isinstance(warehouse, dict) else None
    return max(cutoff, getdate(item_start)) if item_start else cutoff


def window_facts(days, end, coverage, sales, stockout_date=None):
    start = end - timedelta(days=days - 1)
    effective = max(coverage, start) if coverage and coverage <= end else None
    covered = (end - effective).days + 1 if effective else 0
    gross = returned = 0.0
    exceptions = 0
    for row in sales:
        if effective and effective <= getdate(row.posting_date) <= end:
            if row.exception:
                exceptions += 1
            elif row.is_return:
                returned += row.qty
            else:
                gross += row.qty
    net = movement_metrics(gross, returned, 0)["net_movement_qty"]
    daily = net / covered if covered else None
    return dict(period_start=start, period_end=end, coverage_start=effective,
                coverage_days=covered, gross_qty=flt(gross,6), return_qty=flt(returned,6), net_qty=net,
                daily_rate=flt(daily,6) if covered else None,
                monthly_rate=flt(daily*30,6) if covered else None,
                history_status="Insufficient history" if not covered else "Provisional" if covered<days else "Observed",
                stockout_observed=bool(effective and stockout_date and effective<=getdate(stockout_date)<=end),
                attribution_exceptions=exceptions)


def _sales(scope, codes, start, end):
    readable = core.readable_names("Sales Invoice", {"company":scope.company, "docstatus":1})
    if not readable:
        frappe.throw(_("Sales Invoice read permission is required to calculate movement."), frappe.PermissionError)
    return frappe.db.sql(
        f"""SELECT si.name AS voucher, si.posting_date, si.is_return, si.return_against,
                    si.custom_pharmacy_branch AS branch, line.item_code, line.warehouse,
                    ABS(line.stock_qty) AS qty, orig.name AS original,
                    orig.custom_pharmacy_branch AS original_branch, source.warehouse AS original_warehouse
               FROM `tabSales Invoice` si
               JOIN `tabSales Invoice Item` line ON line.parent=si.name
               LEFT JOIN `tabSales Invoice Item` source ON source.name=line.sales_invoice_item
                   AND source.parent=si.return_against AND source.item_code=line.item_code
               LEFT JOIN `tabSales Invoice` orig ON orig.name=source.parent
                   AND orig.name IN ({readable}) AND COALESCE(orig.is_return,0)=0
                   AND orig.posting_date <= si.posting_date
              WHERE si.name IN ({readable}) AND line.item_code IN %(codes)s
                AND si.posting_date BETWEEN %(start)s AND %(end)s
                AND (line.warehouse=%(warehouse)s OR source.warehouse=%(warehouse)s
                  OR (COALESCE(si.is_return,0)=1 AND si.custom_pharmacy_branch=%(branch)s))
              ORDER BY si.posting_date DESC, si.posting_time DESC, si.name DESC, line.idx""",
        dict(scope, codes=tuple(codes), start=start, end=end), as_dict=True,
    )


def classify_sale(scope, row):
    """Allocate a sales line only with evidence for the target warehouse and branch."""
    if row.is_return and row.return_against:
        if row.original:
            if row.original_warehouse != scope.warehouse:
                return "other"
            branch = row.original_branch
        else:
            return "exception" if scope.warehouse in (row.warehouse, row.original_warehouse) or row.branch==scope.branch else "other"
    else:
        if row.warehouse != scope.warehouse:
            if row.is_return and not row.warehouse and row.branch == scope.branch:
                return "exception"
            return "other"
        branch = row.branch
    if (branch and branch != scope.branch) or row.qty is None:
        return "exception"
    return "included"


def _inward_and_stockouts(scope, codes, start, end):
    frappe.has_permission("Stock Ledger Entry", "read", throw=True)
    receipts = core.readable_names("Purchase Receipt", {"company":scope.company, "docstatus":1,
                                                       "is_return":0}) or "SELECT NULL"
    invoices = core.readable_names("Purchase Invoice", {"company":scope.company, "docstatus":1,
                                                       "is_return":0,"update_stock":1}) or "SELECT NULL"
    params = dict(scope, codes=tuple(codes), start=start, end=end)
    # SLE is authoritative for actual inward stock, including direct stock-updating invoices.
    inward = frappe.db.sql(
        f"""SELECT item_code, voucher_type, voucher_no, posting_date FROM (
              SELECT item_code, voucher_type, voucher_no, posting_date,
                     ROW_NUMBER() OVER (PARTITION BY item_code ORDER BY posting_datetime DESC, creation DESC, name DESC) AS seq
                FROM `tabStock Ledger Entry`
               WHERE company=%(company)s AND warehouse=%(warehouse)s AND item_code IN %(codes)s
                 AND is_cancelled=0 AND actual_qty>0 AND posting_date BETWEEN %(start)s AND %(end)s
                 AND ((voucher_type='Purchase Receipt' AND voucher_no IN ({receipts}))
                   OR (voucher_type='Purchase Invoice' AND voucher_no IN ({invoices})))
             ) receipts WHERE seq=1""", params, as_dict=True)
    stockouts = frappe.db.sql(
        """SELECT item_code, MAX(posting_date) AS stockout_date FROM `tabStock Ledger Entry`
            WHERE company=%(company)s AND warehouse=%(warehouse)s AND item_code IN %(codes)s
              AND is_cancelled=0 AND qty_after_transaction<=0 AND posting_date BETWEEN %(start)s AND %(end)s
            GROUP BY item_code""", params, as_dict=True)
    return ({r.item_code:r for r in inward}, {r.item_code:r.stockout_date for r in stockouts})


def _movement_data(scope, items, cutoff, end):
    codes = [item.name for item in items]
    coverage = {code:item_coverage_start(scope,code,cutoff) for code in codes}
    sales_by_code = defaultdict(list)
    last_sale = {}
    inward, stockouts = {}, {}
    if cutoff and cutoff<=end:
        for row in _sales(scope, codes, cutoff, end):
            if getdate(row.posting_date)<coverage[row.item_code]:
                continue
            disposition = classify_sale(scope, row)
            if disposition == "other":
                continue
            row.exception = disposition == "exception"
            row.qty = flt(row.qty, 6)
            sales_by_code[row.item_code].append(row)
            if not row.exception and not row.is_return and row.qty>0:
                last_sale.setdefault(row.item_code, row)
        inward, stockouts = _inward_and_stockouts(scope, codes, cutoff, end)
    for item in items:
        code = item.name
        sale = last_sale.get(code) or frappe._dict()
        purchase = inward.get(code) or frappe._dict()
        if purchase.posting_date and getdate(purchase.posting_date)<coverage[code]:
            purchase = frappe._dict()
        for window in WINDOWS:
            facts = window_facts(window, end, coverage[code], sales_by_code[code], stockouts.get(code))
            yield dict(facts, company=scope.company, branch=scope.branch, warehouse=scope.warehouse,
                       item_code=code, stock_uom=item.stock_uom, window_days=window,
                       provenance=source_provenance(), refreshed_at=now_datetime(),
                       last_sale_date=sale.posting_date, last_sale=sale.voucher,
                       last_purchase_date=purchase.posting_date, last_purchase=purchase.voucher_no,
                       last_purchase_type=purchase.voucher_type)


def refresh(scope, items, *, end_date=None, synthetic_start=None):
    end = getdate(end_date) if end_date else last_completed_day()
    if end > last_completed_day():
        frappe.throw(_("End date must be a completed Africa/Cairo calendar day."))
    if not items:
        return 0
    cutoff = coverage_start(scope, synthetic_start)
    if not cutoff:
        frappe.throw(_("Movement history start is unconfigured."))
    if cutoff > end:
        frappe.throw(_("Coverage start must be on or before the end date."))
    # All Core writes lock Items in the same order, including initial inserts.
    frappe.db.sql("SELECT name FROM tabItem WHERE name IN %s ORDER BY name FOR UPDATE",
                  (tuple(item.name for item in items),))
    facts = list(_movement_data(scope, items, cutoff, end))
    for row in facts:
        key = core.scope_key(scope,row["item_code"],row["window_days"],row["provenance"])
        existing = frappe.db.get_value(core.SNAPSHOT, {"snapshot_key":key}, ["name","period_end"],
                                       as_dict=True, for_update=True)
        if existing and getdate(existing.period_end)>end:
            frappe.throw(_("A newer movement snapshot already exists."))
        doc = frappe.get_doc(core.SNAPSHOT, existing.name, for_update=True) if existing else frappe.new_doc(core.SNAPSHOT)
        doc.update(dict(row,snapshot_key=key))
        doc.save(ignore_permissions=True)
    return len(facts)


def movement_options(window=None, end_date=None, sort=None):
    try:
        window = int(window or 30)
    except (TypeError, ValueError, OverflowError):
        frappe.throw(_("Choose a 30, 90 or 180 day window."))
    sort = sort or "item_code"
    end = getdate(end_date) if end_date else last_completed_day()
    if window not in WINDOWS or sort not in SORTS or end>last_completed_day():
        frappe.throw(_("Choose a valid movement window, sort and completed end date."))
    return frappe._dict(window=window, end_date=end, sort=sort, provenance=source_provenance())


def read_snapshots(scope, codes, options=None):
    if not codes:
        return []
    filters = core.scope_filters(scope,codes)
    filters["provenance"] = source_provenance()
    if options:
        filters["window_days"] = options.window
    fields = ["item_code","window_days","stock_uom","period_start","period_end","coverage_start",
              "coverage_days","gross_qty","return_qty","net_qty","daily_rate","monthly_rate","history_status",
              "stockout_observed","attribution_exceptions","last_sale_date","last_sale","last_purchase_date",
              "last_purchase","last_purchase_type","refreshed_at","provenance"]
    rows = frappe.get_all(core.SNAPSHOT, filters=filters, fields=fields, order_by="window_days")
    source_fields = {"Sales Invoice":"last_sale", "Purchase Receipt":"last_purchase",
                     "Purchase Invoice":"last_purchase"}
    for doctype,field in source_fields.items():
        relevant = [r for r in rows if r.get(field) and (
            field=="last_sale" or r.last_purchase_type==doctype)]
        names = {row[field] for row in relevant}
        allowed = set(frappe.get_list(doctype, filters={"name":["in",sorted(names)]}, pluck="name",
                     limit_page_length=0)) if names and frappe.has_permission(doctype,"read") else set()
        for row in relevant:
            if row[field] not in allowed:
                row[field]=None
    for row in rows:
        if not row.coverage_days:
            row.daily_rate = row.monthly_rate = None
        row.stale = row.history_status=="Refresh failed" or bool(
            getdate(row.period_end)!=(options.end_date if options else last_completed_day()))
    return rows
