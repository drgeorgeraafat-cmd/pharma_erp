"""Quantity-only report adapters for the A3-R1 reporting profile."""

import csv
import io
from datetime import date, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, flt, nowdate
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from . import stock_operator_access as access
from .unified_stock_availability import get_batch_availability_metrics

MAX_ROWS = 400
EXPIRY_PAGE_SIZES = (25, 50, 100)
EXPIRY_EXPORT_LIMIT = 500
WSA_KEYS = ("item_code", "item_name", "warehouse", "stock_uom", "physical_qty", "blocked_qty", "open_order_qty",
            "item_reserved_qty", "overlap_qty", "committed_qty", "safety_floor", "available_to_promise")
EXPIRY_KEYS = ("warehouse", "item_code", "item_name", "stock_uom", "batch_no", "expiry_date",
               "days_remaining", "expiry_status", "batch_disabled", "physical_qty", "sellable_qty", "quantity_basis")
LEDGER_KEYS = ("posting_date", "stock_uom", "batch_no", "in_qty", "out_qty", "qty_after_transaction")
EXPIRY_STATES = ("", "Expired", "Critical", "Urgent", "Near Expiry")


def select_fields(row, keys):
    return {key: row.get(key) for key in keys}


def filters_dict(filters, fields):
    if isinstance(filters, str):
        try:
            filters = frappe.parse_json(filters)
        except (TypeError, ValueError):
            access.deny()
    if filters is None:
        return {}
    if not isinstance(filters, dict) or set(filters) - set(fields):
        access.deny()
    return filters


def _item_in_warehouse(context, item_code, *, report_filter=False):
    item_code = access.text_filter(item_code)
    if not item_code:
        access.deny()
    rows = frappe.db.sql("""
        SELECT i.name AS item_code, i.item_name, i.stock_uom, i.disabled, i.has_batch_no
        FROM tabItem i
        WHERE i.name=%(item)s AND i.is_stock_item=1
          AND (
            EXISTS (SELECT 1 FROM tabBin n WHERE n.item_code=i.name AND n.warehouse=%(warehouse)s)
            OR EXISTS (SELECT 1 FROM `tabItem Default` d WHERE d.parent=i.name AND d.parenttype='Item'
                   AND d.parentfield='item_defaults' AND d.company=%(company)s AND d.default_warehouse=%(warehouse)s)
            OR EXISTS (SELECT 1 FROM `tabStock Ledger Entry` l WHERE l.item_code=i.name
                   AND l.company=%(company)s AND l.warehouse=%(warehouse)s AND l.is_cancelled=0 AND l.docstatus<2)
          )
        LIMIT 1
        """, dict(context, item=item_code), as_dict=True)
    if not rows:
        if report_filter:
            raise access.ReportInputError(_("No matching Item found within the selected authorized warehouse."))
        access.deny()
    return rows[0]


def _batch_evidence(context, item=None, batch=None, group=None, *, start_date=None, end_date=None,
                    disabled_only=False, positive=False, limit=MAX_ROWS + 1, offset=0, count_matches=False):
    """Build warehouse-bounded source identities from disjoint bundle and legacy moves."""
    count_column = ", COUNT(*) OVER () AS total_matches" if count_matches else ""
    return frappe.db.sql(f"""
        WITH movements AS (
            SELECT l.item_code,e.batch_no,e.qty AS quantity
            FROM `tabStock Ledger Entry` l
            JOIN `tabSerial and Batch Entry` e ON e.parent=l.serial_and_batch_bundle AND e.warehouse=l.warehouse
            WHERE l.company=%(company)s AND l.warehouse=%(warehouse)s AND l.is_cancelled=0 AND l.docstatus<2
                AND e.batch_no IS NOT NULL AND e.batch_no!=''
              AND (%(item)s IS NULL OR l.item_code=%(item)s)
              AND (%(batch)s IS NULL OR e.batch_no=%(batch)s)
            UNION ALL
            SELECT l.item_code,l.batch_no,l.actual_qty AS quantity FROM `tabStock Ledger Entry` l
            WHERE l.company=%(company)s AND l.warehouse=%(warehouse)s AND l.is_cancelled=0 AND l.docstatus<2
                AND l.batch_no IS NOT NULL AND l.batch_no!=''
                AND (l.serial_and_batch_bundle IS NULL OR l.serial_and_batch_bundle='')
              AND (%(item)s IS NULL OR l.item_code=%(item)s)
              AND (%(batch)s IS NULL OR l.batch_no=%(batch)s)
        )
        SELECT b.name AS batch_no, m.item_code, i.item_name, i.stock_uom, i.disabled AS item_disabled,
               b.disabled AS batch_disabled, b.expiry_date, SUM(m.quantity) AS physical_qty{count_column}
        FROM movements m JOIN tabBatch b ON b.name=m.batch_no AND b.item=m.item_code
        JOIN tabItem i ON i.name=m.item_code AND i.has_batch_no=1 AND i.is_stock_item=1
        WHERE (NOT %(disabled_only)s OR b.disabled=1)
          AND (%(start_date)s IS NULL OR b.expiry_date >= %(start_date)s)
          AND (%(end_date)s IS NULL OR b.expiry_date <= %(end_date)s)
          AND (%(group)s IS NULL OR EXISTS (
              SELECT 1 FROM `tabItem Group` child JOIN `tabItem Group` ancestor ON ancestor.name=%(group)s
              WHERE child.name=i.item_group AND child.lft>=ancestor.lft AND child.rgt<=ancestor.rgt))
        GROUP BY b.name,m.item_code,i.item_name,i.stock_uom,i.disabled,b.disabled,b.expiry_date
        HAVING NOT %(positive)s OR SUM(m.quantity)>0.000001
        ORDER BY b.expiry_date,m.item_code,b.name LIMIT %(limit)s OFFSET %(offset)s
        """, dict(context, item=item, batch=batch, start_date=start_date, end_date=end_date, group=group,
                  disabled_only=int(disabled_only), positive=int(positive), limit=limit, offset=offset), as_dict=True)


def wsa_search(txt, branch, start=0, page_len=20):
    from .page.pharmacy_pos.api import _search_pattern

    ctx = access.scope(branch=branch, sales=True)
    raw, pattern, compact = _search_pattern(access.text_filter(txt, maximum=80))
    if not raw:
        return []
    chars = [c for c in compact if c.isalnum()]
    rows = frappe.db.sql("""
        SELECT i.name, i.item_name, i.custom_item_name_ar
        FROM tabItem i
        LEFT JOIN `tabItem Barcode` b ON b.parent=i.name AND b.parenttype='Item' AND b.parentfield='barcodes'
        WHERE i.disabled=0 AND i.is_stock_item=1
          AND (i.end_of_life IS NULL OR i.end_of_life='0000-00-00' OR i.end_of_life>%(today)s)
          AND (
            EXISTS (SELECT 1 FROM tabBin n WHERE n.item_code=i.name AND n.warehouse=%(warehouse)s)
            OR EXISTS (SELECT 1 FROM `tabItem Default` d WHERE d.parent=i.name AND d.parenttype='Item'
                   AND d.parentfield='item_defaults' AND d.company=%(company)s AND d.default_warehouse=%(warehouse)s)
          )
          AND (i.name LIKE %(like)s OR i.item_name LIKE %(like)s OR i.custom_item_name_ar LIKE %(like)s
               OR b.barcode LIKE %(like)s
               OR REPLACE(REPLACE(LOWER(i.item_name),' ',''),'-','') LIKE %(compact)s
               OR (%(fuzzy)s AND (i.item_name LIKE %(subseq)s OR i.custom_item_name_ar LIKE %(subseq)s)))
        GROUP BY i.name,i.item_name,i.custom_item_name_ar
        ORDER BY MIN(CASE WHEN b.barcode=%(raw)s THEN 0 ELSE 1 END),
          CASE WHEN i.name=%(raw)s THEN 0 ELSE 1 END,
          CASE WHEN i.item_name=%(raw)s OR i.custom_item_name_ar=%(raw)s THEN 0 ELSE 1 END,
          CASE WHEN i.name LIKE %(starts)s OR i.item_name LIKE %(starts)s THEN 0 ELSE 1 END,
          MAX(CASE WHEN i.name LIKE %(like)s OR i.item_name LIKE %(like)s
             OR i.custom_item_name_ar LIKE %(like)s OR b.barcode LIKE %(like)s THEN 1 ELSE 0 END) DESC,
          i.item_name,i.name LIMIT %(limit)s OFFSET %(start)s
        """, dict(ctx, raw=raw, like=pattern, compact="%" + compact + "%",
                  fuzzy=int(len(chars) >= 3 and any(c.isalpha() for c in chars)), subseq="%" + "%".join(chars) + "%",
                  starts=raw + "%", today=nowdate(), limit=access.bounded_int(page_len, 20, 1, 40),
                  start=access.bounded_int(start, 0, 0, 10000)))
    return rows


def expiry_bootstrap(branch=None):
    from .near_expiry_service import _purchase_warning_horizon

    ctx = access.scope(branch=branch)
    months, horizon = _purchase_warning_horizon()
    warehouses = []
    for warehouse in access.WAREHOUSES:
        profile = access.scope(warehouse=warehouse)
        warehouses.append({"warehouse": warehouse, "operational_class": profile.operational_class,
                           "is_sellable": profile.is_sellable})
    return {"operator_quantity_only": True, "company": ctx.company, "branches": [ctx.branch],
            "selected_branch": ctx.branch, "warehouses": warehouses, "default_horizon_days": horizon,
            "default_horizon_months": months, "default_critical_days": 30, "default_urgent_days": 60}


def expiry_rows(branch=None, warehouse=None, item_group=None, item_code=None, batch_no=None,
                horizon_days=None, critical_days=None, urgent_days=None, status=None, *,
                page=None, page_size=None, oversight=None, all_filtered=False):
    from .near_expiry_service import _classify_expiry_days, _normalize_thresholds

    ctx = access.scope(branch=branch, warehouse=warehouse)
    item = access.text_filter(item_code) or None
    batch = access.text_filter(batch_no) or None
    group = access.text_filter(item_group) or None
    state = access.text_filter(status)
    mode = access.text_filter(oversight, "expiry")
    if state not in EXPIRY_STATES or mode not in ("expiry", "disabled_positive"):
        access.deny()
    if mode == "disabled_positive" and state:
        raise access.ReportInputError(_("Clear Expiry Status to use Disabled Batches oversight."))
    page = access.bounded_int(page, 1, 1, 999999)
    page_size = access.bounded_int(page_size, 50, min(EXPIRY_PAGE_SIZES), max(EXPIRY_PAGE_SIZES))
    if page_size not in EXPIRY_PAGE_SIZES:
        raise access.ReportInputError(_("Choose a page size of 25, 50 or 100."))
    if batch:
        if not _batch_evidence(ctx, item=item, batch=batch, limit=1):
            raise access.ReportInputError(_("No matching Batch found within the selected authorized warehouse."))
    elif item:
        _item_in_warehouse(ctx, item, report_filter=True)
    # Match Item Groups inside the warehouse query without testing global existence.

    horizon, critical, urgent = _normalize_thresholds(
        horizon_days=access.bounded_int(horizon_days, None, 1, 1095),
        critical_days=access.bounded_int(critical_days, None, 0, 1095),
        urgent_days=access.bounded_int(urgent_days, None, 0, 1095),
    )
    today = nowdate()
    disabled_only = mode == "disabled_positive"
    start_date, end_date = (None, None) if disabled_only else _expiry_date_bounds(
        state, today, horizon, critical, urgent,
    )
    offset = 0 if all_filtered else (page - 1) * page_size
    candidates = _batch_evidence(
        ctx, item=item, batch=batch, group=group, start_date=start_date, end_date=end_date,
        disabled_only=disabled_only, positive=True, count_matches=not all_filtered,
        limit=EXPIRY_EXPORT_LIMIT + 1 if all_filtered else page_size, offset=offset,
    )
    if all_filtered and len(candidates) > EXPIRY_EXPORT_LIMIT:
        raise access.ReportInputError(
            _("All filtered results can include up to {0} batches. Narrow the filters or export the current page.")
            .format(EXPIRY_EXPORT_LIMIT)
        )
    if offset and not candidates:
        raise access.ReportInputError(_("This page no longer has results. Refresh to return to the first page."))

    total_matches = (
        (int(candidates[0].total_matches) if candidates else 0) if not all_filtered else len(candidates)
    )
    sale_keys = []
    for row in candidates:
        days = date_diff(row.expiry_date, today) if row.expiry_date else None
        label = _classify_expiry_days(days, horizon, critical, urgent)
        row.update(days_remaining=days, expiry_status="Beyond Horizon" if label == "Safe" else label)
        if ctx.is_sellable and not row.batch_disabled and not row.item_disabled and label != "Expired":
            sale_keys.append((row.item_code, row.batch_no))
    quantities = get_batch_availability_metrics(
        batch_keys=sale_keys, branch=ctx.branch, warehouse=ctx.warehouse,
        operational_role=ctx.operation, as_of_date=today,
    )
    result = []
    for row in candidates:
        source = quantities.get((row.item_code, row.batch_no))
        if source is None:
            eligible, basis = 0, "Not eligible for sale"
        elif source["available_to_promise"] is not None:
            eligible, basis = flt(source["available_to_promise"], 6), "Batch ATP"
        else:
            eligible, basis = flt(source["source_sellable_qty"], 6), "Batch sellable before commitments"
        row.update(warehouse=ctx.warehouse, physical_qty=flt(row.physical_qty, 6),
                   sellable_qty=eligible, quantity_basis=basis)
        result.append(select_fields(row, EXPIRY_KEYS))
    return {
        "operator_quantity_only": True, "company": ctx.company, "branch": ctx.branch,
        "warehouse": ctx.warehouse, "as_of_date": today, "mode": "scoped_quantity_only",
        "filters": {"horizon_days": horizon, "critical_days": critical, "urgent_days": urgent, "oversight": mode},
        "pagination": {"page": page, "page_size": page_size, "total_matches": total_matches,
                       "has_previous": offset > 0, "has_next": offset + len(result) < total_matches},
        "rows": result,
    }


def _expiry_date_bounds(status, today, horizon, critical, urgent):
    """Apply the shared expiry classifications to date ranges before pagination."""
    if status == "Expired":
        return None, add_days(today, -1)
    if status == "Critical":
        return today, add_days(today, critical)
    if status == "Urgent":
        return add_days(today, critical + 1), add_days(today, urgent)
    if status == "Near Expiry":
        return add_days(today, urgent + 1), add_days(today, horizon)
    return None, add_days(today, horizon)


def _date(value, default):
    value = access.text_filter(value, default.isoformat(), maximum=10)
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        access.deny()
    if parsed.isoformat() != value:
        access.deny()
    return parsed


def _ledger(ctx, item, batch, from_date, to_date):
    from erpnext.stock.report.stock_ledger import stock_ledger

    today = date.fromisoformat(nowdate())
    end = _date(to_date, today)
    start = _date(from_date, end - timedelta(days=89))
    if start > end or end > today or (end - start).days > 365:
        access.deny()
    # Pin the authorized warehouse before the native report calculates even the opening row.
    _, rows = stock_ledger.execute(frappe._dict(
        company=ctx.company, warehouse=[ctx.warehouse], item_code=[item["item_code"]],
        batch_no=batch, from_date=start.isoformat(), to_date=end.isoformat(),
        segregate_serial_batch_bundle=1 if batch else 0,
    ))
    if len(rows) > MAX_ROWS:
        frappe.throw(_("Narrow the ledger date range."))
    projected = []
    for row in rows:
        if row.get("posting_date") and row.get("warehouse") != ctx.warehouse:
            access.deny()
        projected.append(select_fields(dict(row, stock_uom=item["stock_uom"]), LEDGER_KEYS))
    return {"company": ctx.company, "branch": ctx.branch, "warehouse": ctx.warehouse,
            "item_code": item["item_code"], "from_date": start.isoformat(), "to_date": end.isoformat(),
            "rows": projected}


@frappe.whitelist(methods=["GET", "POST"])
@access.quantity_boundary
def get_detail(view, warehouse, item_code, batch_no=None, company=None, branch=None, from_date=None, to_date=None):
    ctx = access.scope(company=company, branch=branch, warehouse=warehouse)
    item = _item_in_warehouse(ctx, item_code)
    batch = access.text_filter(batch_no)
    view = access.text_filter(view)
    if view not in ("item", "batch", "ledger") or (view == "batch" and not batch):
        access.deny()
    matches = _batch_evidence(ctx, item=item["item_code"], batch=batch) if batch else []
    if batch and len(matches) != 1:
        access.deny()
    if view == "ledger":
        return _ledger(ctx, item, batch, from_date, to_date)
    item_data = select_fields(item, ("item_code", "item_name", "stock_uom", "disabled"))
    batch_data = select_fields(matches[0], ("batch_no", "expiry_date", "physical_qty", "batch_disabled")) if matches else None
    return {"warehouse": ctx.warehouse, "item": item_data, "batch": batch_data}


def _spreadsheet_value(value):
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
        if value.lstrip(" \t\r\n\v\f\ufeff").startswith(("=", "+", "-", "@")):
            return "'" + value
    return value


def _download(rows, keys, format_name):
    values = [list(keys), *[[_spreadsheet_value(row.get(key)) for key in keys] for row in rows]]
    if format_name == "csv":
        stream = io.StringIO()
        csv.writer(stream).writerows(values)
        content = stream.getvalue().encode("utf-8-sig")
    elif format_name == "xlsx":
        from frappe.utils.xlsxutils import make_xlsx
        # Protect even text that the XLSX helper normalizes as HTML.
        from frappe.utils.xlsxutils import handle_html
        content = make_xlsx(
            [[_spreadsheet_value(handle_html(v)) if isinstance(v, str) else v for v in row] for row in values],
            "Data Export",
        ).getvalue()
    else:
        access.deny()
    frappe.local.response.update(type="download", filename=f"stock-quantities.{format_name}", filecontent=content)


@frappe.whitelist(methods=["GET", "POST"])
@access.quantity_boundary
def export(view, format, filters=None, export_scope=None):
    access.scope()
    if view == "wsa":
        if export_scope not in (None, "", "page"):
            access.deny()
        from .report.warehouse_sellable_availability.warehouse_sellable_availability import operator_report
        _, rows, _ = operator_report(filters)
        _download(rows, WSA_KEYS, format)
    elif view == "expiry":
        if export_scope not in (None, "", "page", "all"):
            access.deny()
        parsed = filters_dict(filters, ("branch", "warehouse", "item_group", "item_code", "batch_no",
                                        "horizon_days", "critical_days", "urgent_days", "status",
                                        "oversight", "page", "page_size"))
        _download(expiry_rows(**parsed, all_filtered=export_scope == "all")["rows"], EXPIRY_KEYS, format)
    else:
        access.deny()
