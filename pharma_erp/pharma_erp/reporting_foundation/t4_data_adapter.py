"""EC-R1 T4 Step 2B: *internal*, company-wide, read-only ledger adapter.

This module is NOT a report, whitelisted endpoint, or permission grant. The
caller must extract already scoped *submitted* company/date data with a read-only
transaction; do not expose this function to Desk or users until the reporting
permission, branch and warehouse controls are independently implemented.

A stock cost is marked Verified only when: (1) direct SLEs identify the precise
Sales Invoice Item; (2) signed stock movement agrees with invoice stock_qty;
(3) all stock lines in that invoice are attributable; and (4) the sum of their
SLE stock-value movements reconciles with the known invoice COGS account in GL.

This is deliberately stricter than trusting Sales Invoice Item.incoming_rate.
It is not a replacement for ERPNext Gross Profit; later acceptance must compare
results, including bundles, Delivery Notes and valuation adjustments.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Mapping, Sequence

from .t4_profit_return_fee import (
    AMBIGUOUS,
    MISSING_COST,
    VERIFIED,
    IncomePosting,
    SaleLine,
    T4ContractError,
    classify,
)

_TOL_QTY = Decimal("0.000001")
_TOL_MONEY = Decimal("0.02")


def _decimal(value: object, *, required: bool = True) -> Decimal | None:
    if value is None:
        if not required:
            return None
        raise T4ContractError("Missing numeric field in audited adapter")
    if isinstance(value, bool):
        raise T4ContractError("Invalid numeric field in audited adapter")
    try:
        result = Decimal(str(value))
    except (ValueError, InvalidOperation) as exc:
        raise T4ContractError("Invalid numeric field in audited adapter") from exc
    if not result.is_finite():
        raise T4ContractError("Non-finite numeric field in audited adapter")
    return result


def _required(row: Mapping, key: str) -> object:
    if key not in row or row[key] is None:
        raise T4ContractError(f"Required extracted field missing: {key}")
    return row[key]


def _nonempty(row: Mapping, key: str) -> str:
    value = str(_required(row, key)).strip()
    if not value:
        raise T4ContractError(f"Empty extracted field: {key}")
    return value


def _bool01(value: object) -> bool:
    if str(value) not in ("0", "1", "False", "True"):
        raise T4ContractError("Expected boolean SQL flag 0/1")
    return str(value) in ("1", "True")


@dataclass(frozen=True)
class AdaptedSnapshot:
    sale_lines: tuple[SaleLine, ...]
    fee_income_postings: tuple[IncomePosting, ...]
    diagnostics: dict[str, object]


def adapt_snapshot(
    invoice_lines: Sequence[Mapping],
    stock_ledger_rows: Sequence[Mapping],
    cogs_gl_rows: Sequence[Mapping],
    fee_gl_rows: Sequence[Mapping],
    *,
    company: str,
    from_date: str,
    to_date: str,
    fee_account: str,
    cogs_account: str,
    verified_zero_sle_ids: frozenset[str] = frozenset(),
) -> AdaptedSnapshot:
    """Transform scoped read-only DB rows into kernel records; never access DB.

    Input SQL must filter SI to docstatus=1 and the requested Company/date,
    SLE to non-cancelled direct SI vouchers, and GL to active Company/date.
    This method independently rejects company/date mismatches via `classify`.
    No arbitrary branch or warehouse filtering is supported in Step 2B.
    """
    if not all((company, from_date, to_date, fee_account, cogs_account)):
        raise T4ContractError("Explicit company, date range and accounts required")

    invoices: dict[str, list[Mapping]] = defaultdict(list)
    known_rows: dict[tuple[str, str], Mapping] = {}
    for raw in invoice_lines:
        if _nonempty(raw, "company") != company:
            raise T4ContractError("Invoice company outside audit scope")
        if int(_required(raw, "docstatus")) != 1:
            raise T4ContractError("Only submitted invoices allowed")
        invoice = _nonempty(raw, "invoice")
        line = _nonempty(raw, "line_id")
        key = (invoice, line)
        if key in known_rows:
            raise T4ContractError("Duplicate invoice item in SQL extraction")
        known_rows[key] = raw
        invoices[invoice].append(raw)

    ledger_by_line: dict[tuple[str, str], list[Mapping]] = defaultdict(list)
    unmatched_sle_vouchers: set[str] = set()
    seen_sle: set[str] = set()
    for event in stock_ledger_rows:
        sle_id = _nonempty(event, "sle_id")
        if sle_id in seen_sle:
            raise T4ContractError("Duplicate SLE event in extraction")
        seen_sle.add(sle_id)
        if _nonempty(event, "voucher_type") != "Sales Invoice" or _bool01(
            _required(event, "is_cancelled")
        ):
            raise T4ContractError("Unexpected stock voucher or cancelled SLE")
        voucher = _nonempty(event, "voucher_no")
        detail = str(event.get("voucher_detail_no") or "").strip()
        if (voucher, detail) not in known_rows:
            unmatched_sle_vouchers.add(voucher)
            continue
        ledger_by_line[(voucher, detail)].append(event)

    cogs_by_invoice: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    seen_cogs: set[str] = set()
    for entry in cogs_gl_rows:
        gl_id = _nonempty(entry, "gl_id")
        if gl_id in seen_cogs:
            raise T4ContractError("Duplicate COGS GL entry in extraction")
        seen_cogs.add(gl_id)
        if _nonempty(entry, "voucher_type") != "Sales Invoice" or _nonempty(entry, "account") != cogs_account:
            raise T4ContractError("Unexpected cost account/voucher in GL extraction")
        if _nonempty(entry, "company") != company or _bool01(_required(entry, "is_cancelled")):
            raise T4ContractError("Out-of-scope or cancelled cost GL")
        voucher = _nonempty(entry, "voucher_no")
        if voucher not in invoices:
            raise T4ContractError("Cost GL voucher not present in extracted invoices")
        cogs_by_invoice[voucher] += _decimal(_required(entry, "debit")) - _decimal(_required(entry, "credit"))

    # Candidates are recognized only if every stock component in their invoice
    # is traceable and the invoice's entire known COGS GL amount reconciles.
    status_by_line: dict[tuple[str, str], tuple[str, Decimal | None, str | None]] = {}
    invoice_cost_results: Counter = Counter()
    for invoice, rows in invoices.items():
        stock_rows = [r for r in rows if _bool01(_required(r, "is_stock_item"))]
        if not stock_rows and (invoice in cogs_by_invoice or invoice in unmatched_sle_vouchers):
            raise T4ContractError(
                "Invoice has inventory/COGS posting without attributable stocked sales lines; "
                "packed bundles or historical posting paths require independent review"
            )
        candidates: dict[tuple[str, str], tuple[Decimal, str]] = {}
        failures: dict[tuple[str, str], str] = {}
        expected_invoice_cost = Decimal("0")
        has_nonzero_movement = False
        for row in stock_rows:
            line = _nonempty(row, "line_id")
            key = (invoice, line)
            matches = ledger_by_line.get(key, [])
            if not matches:
                failures[key] = MISSING_COST
                continue
            if not _bool01(_required(row, "update_stock")):
                failures[key] = AMBIGUOUS
                continue
            if str(row.get("warehouse") or "").strip() == "":
                failures[key] = AMBIGUOUS
                continue
            try:
                expected_qty = _decimal(_required(row, "stock_qty"))
                actual_qty = Decimal("0")
                value_change = Decimal("0")
                ids: list[str] = []
                for sle in matches:
                    if (
                        _nonempty(sle, "item_code") != _nonempty(row, "item_code")
                        or _nonempty(sle, "warehouse") != str(row["warehouse"])
                    ):
                        raise T4ContractError("SLE item/warehouse mismatch")
                    quantity = _decimal(_required(sle, "actual_qty"))
                    movement = _decimal(_required(sle, "stock_value_difference"))
                    sle_id = _nonempty(sle, "sle_id")
                    if movement == 0 and (sle_id not in verified_zero_sle_ids or quantity * expected_qty >= 0):
                        raise T4ContractError("Zero cost requires verified positive or negative stock movement")
                    actual_qty += quantity
                    value_change += movement
                    has_nonzero_movement |= movement != 0
                    ids.append(sle_id)
                if expected_qty == 0 or abs(actual_qty + expected_qty) > _TOL_QTY:
                    failures[key] = AMBIGUOUS
                    continue
                signed_cost = -value_change
                if signed_cost == 0 and any(sle_id not in verified_zero_sle_ids for sle_id in ids):
                    failures[key] = AMBIGUOUS
                    continue
                expected_invoice_cost += signed_cost
                candidates[key] = (signed_cost, "Direct SLE:" + ",".join(sorted(ids)))
            except T4ContractError:
                failures[key] = AMBIGUOUS

        orphan = invoice in unmatched_sle_vouchers
        matched_all = not failures and len(candidates) == len(stock_rows)
        cogs_present = invoice in cogs_by_invoice
        cogs_reconciled = (
            matched_all and not orphan and
            (abs(cogs_by_invoice[invoice] - expected_invoice_cost) <= _TOL_MONEY
             if has_nonzero_movement and cogs_present else
             not has_nonzero_movement and cogs_by_invoice.get(invoice, 0) == 0)
        )
        for row in stock_rows:
            key = (invoice, _nonempty(row, "line_id"))
            if key in failures:
                status_by_line[key] = (failures[key], None, None)
            elif cogs_reconciled:
                amount, sle_evidence = candidates[key]
                status_by_line[key] = (
                    VERIFIED,
                    amount,
                    (f"{sle_evidence}; Invoice COGS GL:{cogs_account}" if has_nonzero_movement
                     else f"{sle_evidence}; Verified zero FIFO valuation and stock GL"),
                )
            else:
                # Missing/partial invoice COGS or orphaned SLE => never Verified.
                status_by_line[key] = (AMBIGUOUS, None, None)
        if stock_rows:
            invoice_cost_results["Verified invoices" if cogs_reconciled else "Unverified invoices"] += 1

    output_rows: list[SaleLine] = []
    for raw in invoice_lines:
        invoice, line = _nonempty(raw, "invoice"), _nonempty(raw, "line_id")
        is_stock = _bool01(_required(raw, "is_stock_item"))
        status, signed_cost, evidence = status_by_line.get(
            (invoice, line), (MISSING_COST, None, None)
        )
        output_rows.append(SaleLine(
            invoice=invoice,
            line_id=line,
            company=company,
            posting_date=str(_required(raw, "posting_date")),
            branch=str(raw.get("branch") or "").strip() or None,
            item_code=_nonempty(raw, "item_code"),
            is_return=_bool01(_required(raw, "is_return")),
            is_stock_item=is_stock,
            base_net_amount=_decimal(_required(raw, "base_net_amount")),
            cost_status=status if is_stock else MISSING_COST,
            signed_verified_cost=signed_cost,
            cost_evidence=evidence,
            income_account=str(raw.get("income_account") or "").strip() or None,
            docstatus=1,
        ))

    postings: list[IncomePosting] = []
    seen_income_gl: set[str] = set()
    for entry in fee_gl_rows:
        gl_id = _nonempty(entry, "gl_id")
        if gl_id in seen_income_gl:
            raise T4ContractError("Duplicate fee-account GL entry")
        seen_income_gl.add(gl_id)
        if _nonempty(entry, "company") != company or _nonempty(entry, "account") != fee_account:
            raise T4ContractError("Fee-account GL outside Company/account")
        if _bool01(_required(entry, "is_cancelled")):
            raise T4ContractError("Cancelled fee-account GL")
        postings.append(IncomePosting(
            voucher_type=_nonempty(entry, "voucher_type"),
            voucher_no=_nonempty(entry, "voucher_no"),
            company=company,
            posting_date=str(_required(entry, "posting_date")),
            account=fee_account,
            net_credit=_decimal(_required(entry, "credit")) - _decimal(_required(entry, "debit")),
        ))

    # Kernel validates scope, collisions, fee match and the missing-cost gate.
    results = classify(
        output_rows, postings,
        company=company, from_date=from_date, to_date=to_date,
        fee_account=fee_account,
    )
    product_states = Counter(r.cost_status for r in output_rows if r.is_stock_item)
    return AdaptedSnapshot(
        sale_lines=tuple(output_rows),
        fee_income_postings=tuple(postings),
        diagnostics={
            "product_cost_states": dict(product_states),
            "invoice_cost_results": dict(invoice_cost_results),
            "orphan_stock_vouchers": sorted(unmatched_sle_vouchers),
            "kernel_summary": results,
            "scope": "COMPANY-WIDE INTERNAL AUDIT ONLY; NO REPORT PERMISSION GRANT",
        },
    )
