"""EC-R1 T4, step 1: source-only profitability classification kernel.

NOT a registered Frappe report, permission entry point or SQL data extractor.
Only pass records prefiltered for one authorized Company and posting period.
Cost amounts MUST be obtained and verified by a separate audited adapter;
never substitute ``incoming_rate`` or a missing SLE with zero.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable


VERIFIED = "Verified"
MISSING_COST = "Missing Cost Evidence"
AMBIGUOUS = "Mixed/Ambiguous"
UNATTRIBUTABLE = "Unattributable"
COST_STATES = frozenset((VERIFIED, MISSING_COST, AMBIGUOUS, UNATTRIBUTABLE))
_CENT = Decimal("0.01")


class T4ContractError(ValueError):
    """Reject unaudited scope or inputs rather than return misleading figures."""


def _amount(value: object) -> Decimal:
    if value is None or isinstance(value, bool):
        raise T4ContractError("Financial amount is missing or invalid")
    try:
        out = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise T4ContractError("Financial amount is not numeric") from exc
    if not out.is_finite():
        raise T4ContractError("Financial amount must be finite")
    return out


def _round(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _date(value: object) -> date:
    if isinstance(value, date) and not isinstance(value, str):
        return value
    try:
        return date.fromisoformat(str(value))
    except (ValueError, TypeError) as exc:
        raise T4ContractError("Posting date must be YYYY-MM-DD") from exc


@dataclass(frozen=True)
class SaleLine:
    invoice: str
    line_id: str
    company: str
    posting_date: str
    branch: str | None
    item_code: str
    is_return: bool
    is_stock_item: bool
    base_net_amount: Decimal
    cost_status: str = MISSING_COST
    signed_verified_cost: Decimal | None = None
    cost_evidence: str | None = None
    income_account: str | None = None
    docstatus: int = 1


@dataclass(frozen=True)
class IncomePosting:
    voucher_type: str
    voucher_no: str
    company: str
    posting_date: str
    account: str
    net_credit: Decimal
    is_cancelled: bool = False


def classify(
    sale_lines: Iterable[SaleLine],
    fee_account_postings: Iterable[IncomePosting],
    *,
    company: str,
    from_date: str,
    to_date: str,
    fee_account: str,
) -> dict[str, object]:
    """Calculate audited components for a SINGLE COMPANY, company-wide period.

    Branch/warehouse authorization and GL linkage are deliberately NOT performed
    here. A future report adapter must verify those scopes before calling this
    kernel; this function must not be exposed as a user-accessible endpoint.
    """
    if not company or not fee_account:
        raise T4ContractError("Company and fee income account are required")
    start, end = _date(from_date), _date(to_date)
    if start > end or (end - start).days > 366:
        raise T4ContractError("Invalid or excessive reporting period")

    fee_by_invoice: dict[str, Decimal] = {}
    gl_by_invoice: dict[str, Decimal] = {}
    other_income_adjustments: list[dict[str, object]] = []
    flagged: list[dict[str, object]] = []

    product_revenue = Decimal("0")
    verified_revenue = Decimal("0")
    verified_cost = Decimal("0")
    fee_income = Decimal("0")
    service_revenue = Decimal("0")
    missing_revenue = Decimal("0")
    missing_count = 0
    product_count = 0
    unusual_fee_count = 0
    unattributable_count = 0

    seen_lines: set[tuple[str, str]] = set()
    invoice_meta: dict[str, tuple[str, date]] = {}

    for row in sale_lines:
        if row.company != company or not start <= _date(row.posting_date) <= end:
            raise T4ContractError("Input Sales Invoice row is outside validated scope")
        if row.docstatus != 1:
            raise T4ContractError("Only submitted Sales Invoice lines are supported")
        if not row.invoice or not row.line_id or not row.item_code:
            raise T4ContractError("Invoice, row ID and item code are required")
        key = (row.invoice, row.line_id)
        if key in seen_lines:
            raise T4ContractError("Duplicate invoice item would double-count revenue")
        seen_lines.add(key)
        metadata = (row.company, _date(row.posting_date))
        if row.invoice in invoice_meta and invoice_meta[row.invoice] != metadata:
            raise T4ContractError("Inconsistent invoice header data")
        invoice_meta[row.invoice] = metadata

        value = _amount(row.base_net_amount)
        if not row.branch:
            unattributable_count += 1

        if row.item_code == "Return-Fee":
            if row.is_stock_item:
                raise T4ContractError("Return-Fee cannot be treated as stock")
            fee_income += value
            fee_by_invoice[row.invoice] = fee_by_invoice.get(row.invoice, Decimal("0")) + value
            if row.income_account != fee_account:
                flagged.append({"invoice": row.invoice, "line_id": row.line_id, "reason": "Fee Account Mismatch"})
            if row.is_return and value < 0:
                unusual_fee_count += 1
                flagged.append({"invoice": row.invoice, "line_id": row.line_id, "reason": "Unusual Historical Fee Sign"})
            continue

        if not row.is_stock_item:
            service_revenue += value
            continue

        product_count += 1
        product_revenue += value
        if row.cost_status not in COST_STATES:
            raise T4ContractError("Unknown cost evidence status")

        if row.cost_status == VERIFIED:
            if row.signed_verified_cost is None or not row.cost_evidence:
                raise T4ContractError("Verified cost requires amount AND attributable evidence")
            verified_revenue += value
            verified_cost += _amount(row.signed_verified_cost)
        else:
            # Never convert missing, unknown, negative or ambiguous cost to zero.
            missing_count += 1
            missing_revenue += value
            flagged.append({
                "invoice": row.invoice,
                "line_id": row.line_id,
                "reason": row.cost_status,
                "signed_sales": _round(value),
            })

    for posting in fee_account_postings:
        if posting.company != company or not start <= _date(posting.posting_date) <= end:
            raise T4ContractError("Income posting is outside validated scope")
        if posting.is_cancelled:
            raise T4ContractError("Cancelled GL entries must be excluded upstream")
        if posting.account != fee_account:
            raise T4ContractError("GL account does not match the fee income account")
        amount = _amount(posting.net_credit)
        if posting.voucher_type == "Sales Invoice":
            gl_by_invoice[posting.voucher_no] = gl_by_invoice.get(posting.voucher_no, Decimal("0")) + amount
        else:
            other_income_adjustments.append({
                "voucher_type": posting.voucher_type,
                "voucher_no": posting.voucher_no,
                "net_credit": _round(amount),
            })

    reconciliation: list[dict[str, object]] = []
    for invoice in sorted(set(fee_by_invoice) | set(gl_by_invoice)):
        item_value = _round(fee_by_invoice.get(invoice, Decimal("0")))
        gl_value = _round(gl_by_invoice.get(invoice, Decimal("0")))
        if abs(item_value - gl_value) > _CENT:
            reconciliation.append({
                "invoice": invoice,
                "fee_base_net": item_value,
                "gl_net_credit": gl_value,
                "difference": _round(gl_value - item_value),
            })

    has_fee_account_mismatch = any(f["reason"] == "Fee Account Mismatch" for f in flagged)
    fee_reconciled = not reconciliation and not has_fee_account_mismatch
    complete = missing_count == 0 and fee_reconciled
    product_gp = product_revenue - verified_cost if missing_count == 0 else None
    combined = product_gp + fee_income if complete and product_gp is not None else None

    return {
        "status": "Complete" if complete else "Incomplete / Not reliable",
        "product_sales_signed": _round(product_revenue),
        "product_gross_profit": _round(product_gp) if product_gp is not None else None,
        "verified_components_only": _round(verified_revenue - verified_cost + fee_income),
        "return_fee_income": _round(fee_income),
        "combined_financial_impact": _round(combined) if combined is not None else None,
        "nonstock_service_revenue_excluded": _round(service_revenue),
        "unverified_stock_sales_signed": _round(missing_revenue),
        "unverified_stock_line_count": missing_count,
        "stock_line_count": product_count,
        "unattributable_branch_line_count": unattributable_count,
        "unusual_historical_fee_count": unusual_fee_count,
        "fee_reconciled": fee_reconciled,
        "fee_voucher_discrepancies": reconciliation,
        "other_income_adjustments": other_income_adjustments,
        "quality_flags": flagged,
        "scope": {"company": company, "from_date": str(start), "to_date": str(end), "branch": "COMPANY-WIDE ONLY"},
        "warning": "Kernel only; not an authorized report or proof of cost. Verified cost inputs require independent audit.",
    }
