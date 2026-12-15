"""Read-only proof for zero-valued Sales Invoice stock movements."""

import json
from collections import defaultdict
from decimal import Decimal
from itertools import takewhile

import frappe
from erpnext.stock.utils import get_valuation_method
from erpnext.stock.valuation import FIFOValuation

from .t4_data_adapter import _TOL_MONEY, _TOL_QTY, _decimal
from .t4_profit_return_fee import T4ContractError


def fifo_queue(row):
    """Read the posted queue, discarding ERPNext's empty-queue placeholder."""
    layers = json.loads(row['stock_queue'], parse_float=Decimal)
    if not isinstance(layers, list):
        raise T4ContractError('Missing FIFO layers')
    queue = [(_decimal(qty), _decimal(rate)) for qty, rate in layers]
    if any(qty < 0 or rate < 0 for qty, rate in queue):
        raise T4ContractError('Negative FIFO layer')
    if abs(sum(qty for qty, _ in queue) - _decimal(row['qty_after_transaction'])) > _TOL_QTY:
        raise T4ContractError('FIFO layers disagree with the stock balance')
    return [(qty, rate) for qty, rate in queue if qty]


def matches_zero_fifo(line, movement, previous):
    """Prove an exact zero-value stock quantity movement from two native FIFO states."""
    try:
        quantity = _decimal(movement['actual_qty'])
        invoice_qty = _decimal(line['stock_qty'])
        conversion = _decimal(line['conversion_factor'])
        if (not line['stock_uom'] or line['stock_uom'] != movement['stock_uom'] or conversion <= 0
                or abs(_decimal(line['qty']) * conversion - invoice_qty) > _TOL_QTY
                or not quantity or quantity * invoice_qty >= 0
                or (quantity > 0) != bool(line['is_return'])
                or _decimal(movement['stock_value_difference']) != 0
                or _decimal(movement['stock_value']) != _decimal(previous['stock_value'])
                or _decimal(movement['incoming_rate' if quantity > 0 else 'outgoing_rate']) != 0):
            return False
        identity = ('item_code', 'warehouse')
        if any(line[key] != movement[key] or movement[key] != previous[key] for key in identity):
            return False
        if (line['has_serial_no'] or line['serial_and_batch_bundle'] or movement['serial_and_batch_bundle']
                or (line['batch_no'] or None) != (movement['batch_no'] or None)
                or bool(line['has_batch_no']) != bool(movement['batch_no'])):
            return False
        before, after = fifo_queue(previous), fifo_queue(movement)
        queue = FIFOValuation([[float(qty), float(rate)] for qty, rate in before])
        if quantity > 0:
            queue.add_stock(qty=float(quantity), rate=0)
        else:
            zero_layers = takewhile(lambda layer: layer[1] == 0, before)
            if -quantity > sum(qty for qty, _ in zero_layers):
                return False
            queue.remove_stock(qty=float(-quantity))
        expected = [(qty, rate) for qty, rate in queue.state if qty]
        return len(expected) == len(after) and all(
            abs(_decimal(left_qty) - right_qty) <= _TOL_QTY and float(right_rate) == left_rate
            for (left_qty, left_rate), (right_qty, right_rate) in zip(expected, after)
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def stock_gl_agrees(movements, postings, zero_lines):
    """Check each GL direction independently, even where net cost could cancel."""
    try:
        values = [_decimal(row['stock_value_difference']) for row in movements]
        inventory_debit = sum((value for value in values if value > 0), Decimal(0))
        inventory_credit = -sum((value for value in values if value < 0), Decimal(0))
        observed = defaultdict(Decimal)
        for row in postings:
            debit, credit = _decimal(row['debit']), _decimal(row['credit'])
            if not debit and not credit:
                continue
            if debit < 0 or credit < 0 or (debit and credit) or row['voucher_detail_no'] in zero_lines:
                return False
            observed[row['side'], 'debit'] += debit
            observed[row['side'], 'credit'] += credit
        expected = {('inventory', 'debit'): inventory_debit, ('inventory', 'credit'): inventory_credit,
                    ('expense', 'debit'): inventory_credit, ('expense', 'credit'): inventory_debit}
        return all((abs(observed[key] - amount) <= _TOL_MONEY if amount else not observed[key])
                   for key, amount in expected.items())
    except T4ContractError:
        return False


def previous_stock_state(db, movement, user):
    rows = db.sql('''SELECT name,item_code,warehouse,posting_datetime,creation,stock_value,stock_queue,qty_after_transaction
        FROM `tabStock Ledger Entry` WHERE company=%s AND item_code=%s AND warehouse=%s AND is_cancelled=0
          AND (posting_datetime < %s OR (posting_datetime=%s AND creation < %s))
        ORDER BY posting_datetime DESC,creation DESC LIMIT 2''',
        (movement['company'], movement['item_code'], movement['warehouse'], movement['posting_datetime'],
         movement['posting_datetime'], movement['creation']), as_dict=True)
    if not rows or not frappe.get_doc('Stock Ledger Entry', rows[0]['name']).has_permission('read', user=user):
        return None
    if len(rows) == 2 and all(rows[0][key] == rows[1][key] for key in ('posting_datetime', 'creation')):
        return None
    return rows[0]


def verified_zero_cost_movements(db, items, ledger, user, company, cogs_account):
    """Extend the existing complete, authorized voucher snapshot with zero-cost evidence."""
    zero_moves = [row for row in ledger if row['stock_value_difference'] == 0]
    if not zero_moves:
        return frozenset()

    by_invoice = defaultdict(list)
    for row in ledger:
        by_invoice[row['voucher_no']].append(row)
    lines = {(row['invoice'], row['line_id']): row for row in items}
    vouchers = tuple(sorted({row['voucher_no'] for row in zero_moves}))
    expense_accounts = {row['expense_account'] for row in items
                        if row['invoice'] in vouchers and row['is_stock_item'] and row['expense_account']}
    expenses = tuple(sorted(expense_accounts | {cogs_account}))
    default_inventory = frappe.db.get_value('Company', company, 'default_inventory_account')
    postings = db.sql('''SELECT g.name,g.company,g.posting_date,g.voucher_no,g.voucher_detail_no,g.debit,g.credit,
          CASE WHEN a.account_type='Stock' OR g.account=%s THEN 'inventory' ELSE 'expense' END AS side
        FROM `tabGL Entry` g LEFT JOIN `tabAccount` a ON a.name=g.account
        WHERE g.voucher_type='Sales Invoice' AND g.is_cancelled=0 AND g.voucher_no IN %s
          AND (a.account_type IN ('Stock','Cost of Goods Sold') OR g.account=%s OR g.account IN %s)''',
        (default_inventory, vouchers, default_inventory, expenses), as_dict=True)
    gl_by_invoice = defaultdict(list)
    denied_proof = set()
    dates = {row['invoice']: row['posting_date'] for row in items}
    for row in postings:
        if (row['company'] != company or row['posting_date'] != dates[row['voucher_no']]
                or not frappe.get_doc('GL Entry', row['name']).has_permission('read', user=user)):
            denied_proof.add(row['voucher_no'])
        gl_by_invoice[row['voucher_no']].append(row)

    zero_lines = defaultdict(set)
    for row in zero_moves:
        zero_lines[row['voucher_no']].add(row['voucher_detail_no'])
    for row in ledger:
        if row['stock_value_difference'] != 0:
            zero_lines[row['voucher_no']].discard(row['voucher_detail_no'])
    proved = set()
    for voucher in vouchers:
        movements = by_invoice[voucher]
        if voucher in denied_proof or not stock_gl_agrees(movements, gl_by_invoice[voucher], zero_lines[voucher]):
            continue
        for row in movements:
            if row['stock_value_difference'] != 0 or get_valuation_method(row['item_code']) != 'FIFO':
                continue
            line = lines[voucher, row['voucher_detail_no']]
            if batch_name := line['batch_no']:
                try:
                    batch = frappe.get_doc('Batch', batch_name)
                except frappe.DoesNotExistError:
                    continue
                if not batch.has_permission('read', user=user) or batch.item != row['item_code']:
                    continue
            if (previous := previous_stock_state(db, row, user)) and matches_zero_fifo(line, row, previous):
                proved.add(row['sle_id'])
    return frozenset(proved)
