"""Shared T4 read-only report calculation for the registered Desk outputs."""

from collections import defaultdict
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

import frappe
from frappe.database import get_db

from ..branch_warehouse_foundation import get_branch_profile, resolve_branch_for_warehouse
from ..page.pharmacy_pos.api import search_readable_item_master
from .t4_access_policy import T4AccessDenied, T4Request
from .t4_data_adapter import adapt_snapshot
from .t4_extraction_completeness import T4ExpectedSourceIds, verify_t4_extraction_completeness
from .t4_profit_return_fee import VERIFIED
from .t4_report_scope_gate import authorize_raw_report_scope
from .t4_runtime_access import authorize_live_request
from .t4_zero_cost_fifo import verified_zero_cost_movements


COMPANY = 'Cure'
BRANCH = 'Main Branch'
COGS = 'Cost of Goods Sold - C'
FEE = 'Other Income - C'
TITLE = 'تقرير الأرباح'
METRICS = (
    ('sales', 'مبيعات المنتجات', 'money'),
    ('returns', 'مرتجعات المنتجات', 'money'),
    ('net_sales', 'صافي مبيعات المنتجات', 'money'),
    ('cogs', 'تكلفة البضاعة المباعة', 'money'),
    ('gross_profit', 'أرباح المنتجات', 'money'),
    ('margin', 'هامش الربح الإجمالي', 'percent'),
    ('fee_income', 'رسوم المرتجعات', 'money'),
    ('combined', 'إجمالي الأثر المالي', 'money'),
)
DETAIL_COLUMNS = (
    ('item_code', 'كود الصنف', 'text'), ('item_name', 'اسم الصنف', 'text'),
    ('item_group', 'مجموعة الأصناف', 'text'), ('warehouse', 'المخزن', 'text'),
    *METRICS[:6],
    ('stock_uom', 'وحدة المخزون', 'text'), ('sold_qty', 'الكمية المباعة', 'quantity'),
    ('returned_qty', 'الكمية المرتجعة', 'quantity'), ('net_qty', 'صافي الكمية', 'quantity'),
)
GROUP_KEYS = ('item_code', 'item_name', 'item_group', 'warehouse')
PRODUCT_FILTERS = ('warehouse', 'item', 'item_group', 'search')
TABLES = ('tabSales Invoice', 'tabSales Invoice Item', 'tabStock Ledger Entry', 'tabGL Entry', 'tabItem', 'tabAccount')
CENT = Decimal('.01')


def clean_filters(raw):
    allowed = {'company', 'branch', 'from_date', 'to_date', *PRODUCT_FILTERS}
    if (not isinstance(raw, dict) or raw.keys() - allowed
            or any(not isinstance(value, str) or len(value) > 140 for value in raw.values())):
        raise ValueError('Invalid report filters')
    result = {key: value.strip() for key, value in raw.items()}
    result.setdefault('company', COMPANY)
    result.setdefault('branch', BRANCH)
    if (result['company'], result['branch']) != (COMPANY, BRANCH):
        raise T4AccessDenied('Only Cure / Main Branch is enabled')
    try:
        start, end = (date.fromisoformat(result[key]) for key in ('from_date', 'to_date'))
    except (KeyError, ValueError) as error:
        raise ValueError('Select a valid start and end date') from error
    if start > end or (end - start).days > 366:
        raise ValueError('Select an ordered date range of at most 367 calendar days')
    result.update(from_date=start.isoformat(), to_date=end.isoformat())
    return {key: result[key] for key in ('company', 'branch', 'from_date', 'to_date', *PRODUCT_FILTERS)
            if result.get(key)}


@contextmanager
def read_snapshot():
    """Keep the authenticated request DB separate from the report snapshot."""
    if frappe.conf.db_type != 'mariadb':
        raise T4AccessDenied('The report snapshot requires MariaDB')
    original = frappe.local.db
    db = get_db(socket=frappe.conf.db_socket, host=frappe.conf.db_host, port=frappe.conf.db_port,
                user=frappe.conf.db_user or frappe.conf.db_name, password=frappe.conf.db_password,
                cur_db_name=frappe.conf.db_name)
    try:
        frappe.local.db = db
        db.sql('SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        db.sql('SET SESSION TRANSACTION READ ONLY')
        db.sql('START TRANSACTION READ ONLY, WITH CONSISTENT SNAPSHOT')
        if db.sql('SELECT @@session.tx_read_only, @@session.tx_isolation, @@in_transaction') != (
                (1, 'REPEATABLE-READ', 1),):
            raise T4AccessDenied('Could not establish a consistent read-only report snapshot')
        engines = db.sql('''SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES
                            WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN %s''', (TABLES,))
        if dict(engines) != dict.fromkeys(TABLES, 'InnoDB'):
            raise T4AccessDenied('Report source tables do not support the required snapshot')
        yield db
    finally:
        try:
            if db._conn:
                db.sql('ROLLBACK')
        finally:
            try:
                db.close()
            finally:
                frappe.local.db = original


def allowed_warehouse(name, user):
    doc = frappe.get_doc('Warehouse', name)
    return (doc.has_permission('read', user=user) and not doc.is_group
            and resolve_branch_for_warehouse(name, company=COMPANY) == BRANCH)


def authorize_selection(filters, mode):
    selection, _ = authorize_live_request(T4Request(COMPANY, BRANCH), allow_administrator=True)
    outputs = {out: bool(frappe.has_permission('Sales Invoice', ptype=out, user=selection.user))
               for out in ('print', 'export')}
    if mode != 'screen' and not outputs[mode]:
        raise T4AccessDenied('This financial output requires separate permission')
    get_branch_profile(BRANCH, company=COMPANY)
    if frappe.db.get_value('Company', COMPANY, 'default_currency') != 'EGP':
        raise T4AccessDenied('Only the approved EGP accounting scope is enabled')
    for name, root in ((COGS, 'Expense'), (FEE, 'Income')):
        account = frappe.get_doc('Account', name)
        if (not account.has_permission('read', user=selection.user)
                or (account.company, account.root_type, account.is_group) != (COMPANY, root, 0)):
            raise T4AccessDenied('Invalid financial account configuration')
    if warehouse := filters.get('warehouse'):
        if not allowed_warehouse(warehouse, selection.user):
            raise T4AccessDenied('Choose a warehouse assigned to the selected branch')
    for key, doctype in (('item', 'Item'), ('item_group', 'Item Group')):
        if name := filters.get(key):
            if not frappe.get_doc(doctype, name).has_permission('read', user=selection.user):
                raise T4AccessDenied('Product filter is not permitted')
    return outputs


def relevant_invoices(db, filters, where, scope):
    """Select whole vouchers by matching a stocked line before checking the voucher."""
    predicates = ['p.parent=si.name', 'item.is_stock_item=1']
    values = []
    for key, column in (('warehouse', 'p.warehouse'), ('item', 'p.item_code'), ('item_group', 'item.item_group')):
        if value := filters.get(key):
            predicates.append(f'BINARY {column}=BINARY %s')
            values.append(value)
    product_from = 'FROM `tabSales Invoice Item` p JOIN `tabItem` item ON item.name=p.item_code'
    if search := filters.get('search'):
        # Free text uses the same permission-aware Item catalog as autocomplete.
        clause = ' AND '.join(predicates)
        names = db.sql(f'''SELECT DISTINCT p.item_code {product_from}
            JOIN `tabSales Invoice` si ON si.name=p.parent WHERE {where} AND {clause}''', (*scope, *values))
        matches = search_readable_item_master(search, names={name for name, in names}, limit=None)
        if not matches:
            return None
        predicates.append('p.item_code IN %s')
        values.append(tuple(row.name for row in matches))
    clause = ' AND '.join(predicates)
    return f'{where} AND EXISTS (SELECT 1 {product_from} WHERE {clause})', (*scope, *values)


def source_rows(db, filters):
    """Extract all rows and accounting evidence of each relevant invoice."""
    scope = (COMPANY, BRANCH, filters['from_date'], filters['to_date'])
    where = '''si.company=%s AND si.custom_pharmacy_branch=%s AND si.docstatus=1
               AND COALESCE(si.is_opening,'No') <> 'Yes'
               AND si.posting_date BETWEEN %s AND %s'''
    if any(filters.get(key) for key in PRODUCT_FILTERS):
        selected = relevant_invoices(db, filters, where, scope)
        if selected is None:
            return None
        where, scope = selected
    headers = db.sql(f'SELECT si.name FROM `tabSales Invoice` si WHERE {where} ORDER BY si.name LIMIT 501', scope)
    if not headers:
        return None
    item_from = 'FROM `tabSales Invoice Item` i JOIN `tabSales Invoice` si ON si.name=i.parent'
    sle_from = f'''FROM `tabStock Ledger Entry` s JOIN `tabSales Invoice` si ON si.name=s.voucher_no
                   WHERE s.voucher_type='Sales Invoice' AND s.is_cancelled=0 AND {where}'''
    gl_from = f'''FROM `tabGL Entry` g JOIN `tabSales Invoice` si ON si.name=g.voucher_no
                   WHERE g.voucher_type='Sales Invoice' AND g.is_cancelled=0 AND {where} AND g.account=%s'''
    item_ids = db.sql(f'SELECT i.parent,i.name {item_from} WHERE {where} ORDER BY i.parent,i.name LIMIT 501', scope)
    sle_ids = db.sql(f'SELECT s.name {sle_from} ORDER BY s.name LIMIT 2001', scope)
    cogs_ids, fee_ids = (db.sql(f'SELECT g.name {gl_from} ORDER BY g.name LIMIT 2001', (*scope, account))
                         for account in (COGS, FEE))
    if len(headers) > 500 or len(item_ids) > 500 or sum(map(len, (sle_ids, cogs_ids, fee_ids))) > 2000:
        raise ValueError('Too many transactions. Narrow the date range.')
    expected = T4ExpectedSourceIds(tuple(name for name, in headers), tuple(item_ids),
                                   tuple(name for name, in sle_ids), tuple(name for name, in cogs_ids),
                                   tuple(name for name, in fee_ids))
    items = tuple(db.sql(f'''SELECT i.parent AS invoice,i.name AS line_id,i.item_code,
        item.item_name,item.item_group,item.is_stock_item,si.company,si.custom_pharmacy_branch AS branch,
        si.posting_date,si.docstatus,si.is_return,si.update_stock,si.base_net_total,
        i.base_net_amount,i.stock_qty,i.stock_uom,i.warehouse,i.income_account,i.expense_account,
        i.qty,i.conversion_factor,i.batch_no,i.serial_and_batch_bundle,item.has_batch_no,item.has_serial_no {item_from}
        JOIN `tabItem` item ON item.name=i.item_code WHERE {where} ORDER BY i.parent,i.name''', scope, as_dict=True))
    sle = tuple(db.sql(f'''SELECT s.name AS sle_id,s.voucher_type,s.voucher_no,s.voucher_detail_no,s.company,
        s.is_cancelled,s.item_code,s.warehouse,s.actual_qty,s.stock_uom,s.stock_value_difference,s.posting_date,
        s.posting_datetime,s.creation,s.qty_after_transaction,s.stock_value,s.stock_queue,s.incoming_rate,
        s.outgoing_rate,s.batch_no,s.serial_and_batch_bundle
        {sle_from} ORDER BY s.name''', scope, as_dict=True))
    cogs, fees = (tuple(db.sql(f'''SELECT g.name AS gl_id,g.voucher_type,g.voucher_no,g.company,g.posting_date,
        g.account,g.is_cancelled,g.debit,g.credit {gl_from} ORDER BY g.name''', (*scope, account), as_dict=True))
                   for account in (COGS, FEE))
    verify_t4_extraction_completeness(expected=expected, invoice_rows=items, sle_rows=sle,
                                      cogs_gl_rows=cogs, fee_gl_rows=fees)
    return items, sle, cogs, fees


def verified_amounts(db, items, sle, cogs, fees, filters):
    certificate = authorize_raw_report_scope(company=COMPANY, branch=BRANCH, from_date=filters['from_date'],
        to_date=filters['to_date'], invoice_rows=items, sle_rows=sle, cogs_gl_rows=cogs, fee_gl_rows=fees,
        cogs_account=COGS, fee_account=FEE, allow_administrator=True)
    totals = defaultdict(Decimal)
    headers = {}
    dates = {}
    for row in items:
        totals[row['invoice']] += Decimal(str(row['base_net_amount']))
        headers[row['invoice']] = Decimal(str(row['base_net_total']))
        dates[row['invoice']] = row['posting_date']
    if (any(abs(total - headers[inv]) > CENT for inv, total in totals.items())
            or any(row['company'] != COMPANY or row['posting_date'] != dates[row['voucher_no']]
                   for row in (*sle, *cogs, *fees))):
        raise T4AccessDenied('Invoice and ledger source totals or dates disagree')
    warehouses = {row['warehouse'] for row in items if row['is_stock_item'] and row['warehouse']}
    if any(not frappe.get_doc('Warehouse', name).has_permission('read', user=certificate.user)
           for name in warehouses):
        raise T4AccessDenied('A contributing warehouse is outside permitted scope')
    zero_cost = verified_zero_cost_movements(db, items, sle, certificate.user, COMPANY, COGS)
    return adapt_snapshot(items, sle, cogs, fees, company=COMPANY, from_date=filters['from_date'],
                          to_date=filters['to_date'], fee_account=FEE, cogs_account=COGS,
                          verified_zero_sle_ids=zero_cost)


def money(value):
    return str(value.quantize(CENT, rounding=ROUND_HALF_UP)) if value is not None else None


def measures(lines):
    sales = sum((row.base_net_amount for row in lines if not row.is_return), Decimal(0))
    returns = sum((row.base_net_amount for row in lines if row.is_return), Decimal(0))
    net = sales + returns
    complete = all(row.cost_status == VERIFIED and row.signed_verified_cost is not None
                   and (row.signed_verified_cost == 0 or (row.signed_verified_cost < 0) == row.is_return)
                   for row in lines)
    cost = sum((row.signed_verified_cost for row in lines), Decimal(0)) if complete else None
    gp = net - cost if cost is not None else None
    return dict(sales=sales, returns=returns, net_sales=net, cogs=cost, gross_profit=gp,
                margin=gp * 100 / abs(net) if gp is not None and net else None)


def filter_options(field, text, company, branch):
    """Scope selector choices independently of the financial posting dates."""
    if (company, branch) != (COMPANY, BRANCH):
        raise T4AccessDenied('Only Cure / Main Branch is enabled')
    if field not in ('item', 'warehouse', 'item_group') or not isinstance(text, str) or len(text) > 140:
        raise ValueError('Invalid selector')
    text = text.strip()
    with read_snapshot():
        authorize_selection({}, 'screen')
        if field == 'item':
            return [dict(value=row.name, name=row.item_name or row.name, name_ar=row.item_name_ar or '')
                    for row in search_readable_item_master(text)] if text else []
        if field == 'warehouse':
            names = frappe.get_all('Pharmacy Warehouse Profile',
                filters={'company': company, 'branch': branch, 'disabled': 0}, pluck='warehouse')
        else:
            if not frappe.has_permission('Item Group', ptype='read'):
                return []
            names = frappe.get_list('Item Group', pluck='name', limit_page_length=0)
        options = []
        for name in sorted(set(names), key=str.casefold):
            if text.casefold() not in name.casefold():
                continue
            try:
                allowed = (allowed_warehouse(name, frappe.session.user) if field == 'warehouse'
                           else frappe.get_doc('Item Group', name).has_permission('read'))
            except (frappe.DoesNotExistError, frappe.ValidationError):
                continue
            if allowed:
                options.append(dict(value=name, name=name))
                if len(options) == 15:
                    break
        return options


def selected_product(meta, filters, search_matches):
    if any(filters.get(key) and filters[key] != meta[key] for key in ('warehouse', 'item_group')):
        return False
    if filters.get('item') and filters['item'] != meta['item_code']:
        return False
    return search_matches is None or meta['item_code'] in search_matches


def quantities(lines, meta_index, ledger_uoms):
    """Sum accepted invoice stock quantities only in a single proven stock UOM."""
    missing = dict(stock_uom='', sold_qty=None, returned_qty=None, net_qty=None)
    uoms = set()
    sold = returned = Decimal(0)
    for line in lines:
        key = (line.invoice, line.line_id)
        row = meta_index[key]
        uom, value = row.get('stock_uom'), row.get('stock_qty')
        if line.cost_status != VERIFIED or not uom or value is None or ledger_uoms.get(key) != {uom}:
            return missing
        qty = Decimal(str(value))
        if not qty.is_finite() or not qty or (qty < 0) != line.is_return:
            return missing
        uoms.add(uom)
        if line.is_return:
            returned -= qty
        else:
            sold += qty
    if len(uoms) != 1:
        return missing
    return dict(stock_uom=uoms.pop(), sold_qty=format(sold, 'f'), returned_qty=format(returned, 'f'),
                net_qty=format(sold-returned, 'f'))


def projection(filters, snapshot=None, items=(), search_matches=None, sle=()):
    keys = [key for key, _, _ in METRICS]
    result = dict(title=TITLE, filters=filters, currency='EGP', status='empty', notes=[], metrics=METRICS,
                  columns=DETAIL_COLUMNS, summary=dict.fromkeys(keys), details=[])
    scoped_products = any(filters.get(key) for key in PRODUCT_FILTERS)
    if scoped_products:
        result['notes'].append('رسوم المرتجعات والإجمالي غير متاحين عند تصفية المنتجات أو المخازن.')
    if snapshot is None:
        return result
    meta_index = {(row['invoice'], row['line_id']): row for row in items}
    ledger_uoms = defaultdict(set)
    for entry in sle:
        ledger_uoms[entry['voucher_no'], entry['voucher_detail_no']].add(entry['stock_uom'])
    groups = defaultdict(list)
    for line in snapshot.sale_lines:
        if not line.is_stock_item:
            continue
        meta = meta_index[line.invoice, line.line_id]
        if selected_product(meta, filters, search_matches):
            groups[tuple(meta[key] or '' for key in GROUP_KEYS)].append(line)
    selected = [row for group in groups.values() for row in group]
    if scoped_products and not selected:
        return result
    summary = measures(selected) if selected else dict.fromkeys(keys[:6])
    kernel = snapshot.diagnostics['kernel_summary']
    fee = kernel['return_fee_income'] if kernel['fee_reconciled'] and not scoped_products else None
    if fee is None and not scoped_products:
        result['notes'].append('تعذر مطابقة رسوم المرتجعات مع الأستاذ العام.')
    gp = summary['gross_profit']
    if gp is None and selected:
        result['notes'].append('توجد تكلفة غير مؤكدة؛ لم يتم عرض تكلفة البضاعة أو إجمالي الربح المتأثر.')
    combined = gp + fee if gp is not None and fee is not None else None
    result['summary'] = {key: money(value) for key, value in dict(summary, fee_income=fee, combined=combined).items()}
    result['status'] = 'complete' if gp is not None and (fee is not None or scoped_products) else 'incomplete'
    for identity, lines in sorted(groups.items()):
        result['details'].append({**dict(zip(GROUP_KEYS, identity)), **quantities(lines, meta_index, ledger_uoms),
                                  **{key: money(value) for key, value in measures(lines).items()}})
    if any(row['net_qty'] is None for row in result['details']):
        result['notes'].append('تُحجب الكمية عندما يتعذر تأكيد حركة المخزون ووحدة القياس.')
    return result


def calculate(raw, mode):
    if mode not in ('screen', 'print', 'export'):
        raise T4AccessDenied('Unsupported T4 output')
    filters = clean_filters(raw)
    with read_snapshot() as db:
        outputs = authorize_selection(filters, mode)
        sources = source_rows(db, filters)
        if sources is None:
            report = projection(filters)
        else:
            verified = verified_amounts(db, *sources, filters)
            items = sources[0]
            if mode != 'screen':
                invoices = {row['invoice'] for row in items}
                if any(not frappe.get_doc('Sales Invoice', invoice).has_permission(mode) for invoice in invoices):
                    raise T4AccessDenied('Output not allowed for a contributing invoice')
            matches = None
            if search := filters.get('search'):
                codes = {row['item_code'] for row in items if row['is_stock_item']}
                matches = {row.name for row in search_readable_item_master(search, names=codes, limit=None)}
            report = projection(filters, verified, items, matches, sources[1])
        report['outputs'] = outputs
        return report
