"""EC-R1 T4 Step 4A: source-only, fail-closed read-only preview presentation.

NOT a Frappe report, API, whitelisted method, SQL runner, permission grant,
registration, Desk route, or an attestation of extraction completeness.

The trusted future runner must first:
  1. authorize the current session and complete branch/date/company extraction;
  2. pass every raw row through authorize_raw_report_scope before aggregation;
  3. create AdaptedSnapshot from exactly those rows; and only then
  4. call this purely presentational formatter in the *same trusted context*.

A T4RawScopeCertificate is NOT a cryptographic/security token. This pure
function cannot establish that the caller really checked the database scope.
Do not expose this function directly to HTTP or accept certificate/snapshot
objects from any untrusted request or browser payload.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from .t4_access_policy import NOT_ATTRIBUTABLE, T4AccessDenied
from .t4_data_adapter import AdaptedSnapshot
from .t4_profit_return_fee import classify, T4ContractError
from .t4_report_scope_gate import T4RawScopeCertificate

_CENT = Decimal("0.01")


@dataclass(frozen=True)
class PreviewMeasure:
    """A value is None when the component is not safe to claim complete."""

    key: str
    label: str
    value: str | None
    state: str
    note: str


@dataclass(frozen=True)
class T4Preview:
    """An internal screen-only view model, never an output authorization."""

    title: str
    scope: tuple[tuple[str, str], ...]
    measures: tuple[PreviewMeasure, ...]
    diagnostics: tuple[tuple[str, str], ...]
    warnings: tuple[str, ...]
    output_mode: str
    report_registered: bool
    final_acceptance: bool
    disclaimer: str


def _deny(message: str) -> None:
    raise T4AccessDenied(message)


def _money(value: Any) -> str:
    """Never coerce absent/bool/non-finite financial data to a zero or float."""
    if value is None or isinstance(value, bool):
        _deny("Missing/invalid financial preview amount")
    try:
        val = Decimal(str(value))
        if not val.is_finite():
            _deny("Non-finite financial preview amount")
        return f"{val.quantize(_CENT, rounding=ROUND_HALF_UP):,.2f}"
    except (ValueError, InvalidOperation, TypeError) as exc:
        raise T4AccessDenied("Invalid financial preview amount") from exc


def build_t4_source_only_preview(
    *,
    certificate: T4RawScopeCertificate,
    snapshot: AdaptedSnapshot,
    fee_account: str,
) -> T4Preview:
    """Produce no more than safe, summary-only screen measures.

    Only *internal*, already-authorized upstream instances are acceptable.
    No user-supplied filters, rows, permissions, or app request objects.
    The caller remains responsible for fully scoped SQL completeness, ledger
    reconciliation, authentication and independent finance acceptance.
    """
    if not isinstance(certificate, T4RawScopeCertificate):
        _deny("Missing internal T4 source-scope certificate")
    if not isinstance(snapshot, AdaptedSnapshot):
        _deny("Missing internal T4 adapted snapshot")
    if not isinstance(fee_account, str) or not fee_account.strip():
        _deny("Missing configured fee income account")
    if not all(isinstance(s, str) and s.strip() for s in (
        certificate.user, certificate.company, certificate.branch,
        certificate.from_date, certificate.to_date,
    )):
        _deny("Invalid certificate identity/scope")
    if certificate.user in ("Administrator", "Guest"):
        _deny("Untrusted preview user")
    if certificate.branch in (NOT_ATTRIBUTABLE, "All Branches", "__ALL_PERMITTED_BRANCHES__"):
        _deny("Legacy or all-branch preview is not approved")
    if not isinstance(snapshot.sale_lines, tuple) or not isinstance(snapshot.fee_income_postings, tuple):
        _deny("Internal snapshot rows must be immutable tuples")
    if len(snapshot.sale_lines) != certificate.item_count:
        _deny("Certificate does not cover all invoice items")
    if len(snapshot.fee_income_postings) != certificate.fee_gl_count:
        _deny("Certificate does not cover all fee GL rows")
    for value in (certificate.invoice_count, certificate.item_count,
                  certificate.sle_count, certificate.cogs_gl_count,
                  certificate.fee_gl_count):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            _deny("Invalid certified source-row counts")

    invoices: set[str] = set()
    for row in snapshot.sale_lines:
        if row.company != certificate.company or row.branch != certificate.branch:
            _deny("Snapshot invoice item is outside certificate company/branch")
        if row.posting_date < certificate.from_date or row.posting_date > certificate.to_date:
            _deny("Snapshot invoice item is outside certificate date range")
        invoices.add(row.invoice)
    if len(invoices) != certificate.invoice_count:
        _deny("Certificate does not cover all invoices")
    for posting in snapshot.fee_income_postings:
        if (posting.voucher_type != "Sales Invoice" or posting.voucher_no not in invoices
                or posting.company != certificate.company or posting.account != fee_account):
            _deny("Non-invoice, unrelated, or out-of-scope fee posting")

    try:
        summary = classify(
            snapshot.sale_lines, snapshot.fee_income_postings,
            company=certificate.company, from_date=certificate.from_date,
            to_date=certificate.to_date, fee_account=fee_account,
        )
    except T4ContractError as exc:
        raise T4AccessDenied("Financial input failed revalidation") from exc

    if (not isinstance(snapshot.diagnostics, dict) or
            snapshot.diagnostics.get("kernel_summary") != summary):
        _deny("Adapter summary mismatch; refuse stale or tampered numbers")

    # IMPORTANT: An empty dataset must not be displayed as a verified zero-profit period.
    no_data = certificate.item_count == 0
    cost_complete = summary["unverified_stock_line_count"] == 0 and not no_data
    fee_reconciled = summary["fee_reconciled"] is True and not no_data
    whole_complete = summary["status"] == "Complete" and cost_complete and fee_reconciled
    product_value = summary["product_gross_profit"] if cost_complete else None
    # Never disclose a provisional Return-Fee value when invoice GL does not reconcile.
    fee_value = summary["return_fee_income"] if fee_reconciled else None
    combined_value = summary["combined_financial_impact"] if whole_complete else None
    if whole_complete and (product_value is None or combined_value is None):
        _deny("Complete result cannot omit product or combined amount")
    if not whole_complete and combined_value is not None:
        _deny("Incomplete result must not claim a combined amount")
    if cost_complete and product_value is None:
        _deny("Verified product scope cannot omit product gross profit")
    if no_data and (snapshot.fee_income_postings or summary["stock_line_count"]):
        _deny("Empty source contains unexplained financial entries")

    measures = (
        PreviewMeasure(
            "product_gross_profit", "Product Gross Profit",
            _money(product_value) if product_value is not None else None,
            "Verified Supplied Rows" if cost_complete else "Incomplete / Not reliable",
            "Stock products only; source cost must be proven by direct SLE and COGS GL.",
        ),
        PreviewMeasure(
            "return_fee_income", "Return-Fee Income (Signed)",
            _money(fee_value) if fee_value is not None else None,
            "Reconciled Supplied Rows" if fee_reconciled else "Reconciliation / Coverage Pending",
            "Submitted Return-Fee items only; unrelated Journal Entries excluded.",
        ),
        PreviewMeasure(
            "combined_financial_impact", "Combined Financial Impact",
            _money(combined_value) if combined_value is not None else None,
            "Verified Supplied Rows" if whole_complete else "WITHHELD — Incomplete",
            "Product Gross Profit plus Return-Fee Income; NOT pharmacy net profit.",
        ),
    )

    warnings: list[str] = []
    if no_data:
        warnings.append("No submitted invoice items in supplied scope: no financial zero/complete claim.")
    if not cost_complete and not no_data:
        warnings.append("Product cost evidence is incomplete: product GP and combined impact withheld.")
    if not fee_reconciled and not no_data:
        warnings.append("Return-Fee income reconciliation is incomplete: fee amount and combined impact withheld.")
    if summary["unattributable_branch_line_count"]:
        _deny("Unattributable historical rows are forbidden in authorized branch preview")
    if summary["unusual_historical_fee_count"]:
        warnings.append("Negative historical Return-Fee lines exist; signed amounts retained.")
    warnings.append("Source-only preview, NOT a registered or user-authorized financial report.")

    diagnostics = (
        ("invoice_count", str(certificate.invoice_count)),
        ("invoice_item_count", str(certificate.item_count)),
        ("stock_line_count", str(summary["stock_line_count"])),
        ("unverified_stock_line_count", str(summary["unverified_stock_line_count"])),
        ("unverified_stock_sales_signed", _money(summary["unverified_stock_sales_signed"])),
        ("fee_voucher_discrepancy_count", str(len(summary["fee_voucher_discrepancies"]))),
        ("excluded_nonstock_service_sales_signed", _money(summary["nonstock_service_revenue_excluded"])),
        ("unusual_historical_fee_count", str(summary["unusual_historical_fee_count"])),
        ("source_sle_count", str(certificate.sle_count)),
        ("source_cogs_gl_count", str(certificate.cogs_gl_count)),
        ("source_fee_gl_count", str(certificate.fee_gl_count)),
    )
    return T4Preview(
        title="Product Profitability & Return-Fee — Internal Preview",
        scope=(("company", certificate.company), ("branch", certificate.branch),
               ("from_date", certificate.from_date), ("to_date", certificate.to_date)),
        measures=measures,
        diagnostics=diagnostics,
        warnings=tuple(warnings),
        output_mode="screen-only (not enabled)",
        report_registered=False,
        final_acceptance=False,
        disclaimer=(
            "Derived exclusively from supplied, previously scoped evidence. "
            "Not an attestation of SQL completeness, source permissions, or a Desk report. "
            "Combined Financial Impact is NOT net profit. Export and print remain disabled."
        ),
    )
