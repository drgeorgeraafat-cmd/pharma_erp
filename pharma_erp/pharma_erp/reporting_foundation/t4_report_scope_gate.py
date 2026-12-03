"""EC-R1 T4 Step 3E-A: pre-aggregation, fail-closed source-scope gate.

APP-OWNED SOURCE ONLY.  NOT a Frappe report, whitelisted method, Desk
registration, or authorization grant. Client-controlled rows are forbidden.

A future trusted runner MUST:
(1) authenticate a request through this gate with the real Frappe session;
(2) query only submitted SI headers/complete SI items for the approved company,
    branch and period, and linked SLE/GL vouchers (no unrelated Journal Entries);
(3) call this gate with the COMPLETE resulting rows *before* adapt_snapshot;
(4) prohibit truncating or quietly ignoring any unauthorized row;
(5) reauthorize on output if any session/routing boundary is crossed.

This gate proves each *provided* row's provenance and authorization. It does
NOT prove that SQL fetched every required row. Full extraction completeness,
fee-account configuration and end-to-end authenticated HTTP tests remain later
separate acceptance gates.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping, Sequence

from .t4_access_policy import T4AccessDenied, T4Request
from .t4_runtime_access import (
    authorize_live_invoice_item,
    authorize_live_record,
    authorize_live_request,
)

_MAX_ITEMS = 500
_MAX_LEDGER = 2000
_MAX_DAYS = 366


@dataclass(frozen=True)
class T4RawScopeCertificate:
    user: str
    company: str
    branch: str
    from_date: str
    to_date: str
    invoice_count: int
    item_count: int
    sle_count: int
    cogs_gl_count: int
    fee_gl_count: int


def _deny(message: str) -> None:
    raise T4AccessDenied(message)


def _required(row: Mapping[str, Any], key: str) -> Any:
    if not isinstance(row, Mapping) or key not in row or row[key] is None:
        _deny(f"Required internal source field missing: {key}")
    return row[key]


def _name(row: Mapping[str, Any], key: str) -> str:
    result = _required(row, key)
    if not isinstance(result, str) or not result.strip():
        _deny(f"Invalid source identity field: {key}")
    return result.strip()


def _flag(row: Mapping[str, Any], key: str) -> bool:
    value = _required(row, key)
    if value not in (0, 1, False, True, "0", "1"):
        _deny(f"Expected 0/1 flag: {key}")
    return str(value) in ("1", "True")


def _date(value: Any) -> date:
    if isinstance(value, date):
        return value
    try:
        if not isinstance(value, str):
            _deny("Invalid posting date format")
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        _deny("Invalid posting date format")


def authorize_raw_report_scope(
    *,
    company: str,
    branch: str,
    from_date: str,
    to_date: str,
    invoice_rows: Sequence[Mapping[str, Any]],
    sle_rows: Sequence[Mapping[str, Any]],
    cogs_gl_rows: Sequence[Mapping[str, Any]],
    fee_gl_rows: Sequence[Mapping[str, Any]],
    cogs_account: str,
    fee_account: str,
    api: Any | None = None,
    allow_administrator: bool = False,
) -> T4RawScopeCertificate:
    """Authorize all supplied SQL rows under the live Frappe session.

    `api` is strictly local test injection; never accept it from a web request.
    A returned certificate is an in-process diagnostic, NOT transferable proof
    of login, permission, source completeness or accounting acceptance.
    """
    if not all(isinstance(x, str) and x.strip() for x in
               (company, branch, from_date, to_date, cogs_account, fee_account)):
        _deny("Empty or invalid T4 company/branch/date/account configuration")
    start, end = _date(from_date), _date(to_date)
    if start > end or (end - start).days > _MAX_DAYS:
        _deny("Invalid or excessive T4 report period")
    for rows in (invoice_rows, sle_rows, cogs_gl_rows, fee_gl_rows):
        if not isinstance(rows, (list, tuple)):
            _deny("Internal SQL rows must be a complete list or tuple")
    if len(invoice_rows) > _MAX_ITEMS or sum(map(len, (sle_rows, cogs_gl_rows, fee_gl_rows))) > _MAX_LEDGER:
        _deny("T4 read-only preview limit exceeded; never silently truncate")

    session = dict(api=api)
    if allow_administrator:
        session['allow_administrator'] = True
    selection, proof = authorize_live_request(T4Request(company, branch, "screen"), **session)
    if selection.user != proof.user or selection.company != company or selection.branch != branch:
        _deny("T4 authorization evidence disagrees with request")
    if selection.mode != "screen" or selection.warehouse:
        _deny("T4 output mode or warehouse is not approved")

    invoices: set[str] = set()
    lines: set[tuple[str, str]] = set()
    item_identity: dict[tuple[str, str], tuple[str, str]] = {}
    for row in invoice_rows:
        inv, child = _name(row, "invoice"), _name(row, "line_id")
        key = (inv, child)
        if key in lines:
            _deny("Duplicate Sales Invoice Item in report source")
        lines.add(key)
        if _name(row, "company") != company or _name(row, "branch") != branch:
            _deny("Out-of-branch/out-of-company Sales Invoice Item in source")
        if not start <= _date(_required(row, "posting_date")) <= end:
            _deny("Invoice item outside approved report period")
        if not _flag(row, "docstatus"):
            _deny("Non-submitted Sales Invoice in report source")
        item_identity[key] = (_name(row, "item_code"), _name(row, "warehouse") if row.get("warehouse") else "")
        if inv not in invoices:
            authorize_live_record(selection, "Sales Invoice", inv, **session)
            invoices.add(inv)
        authorize_live_invoice_item(selection, inv, child, **session)

    seen_sle: set[str] = set()
    for row in sle_rows:
        source_id = _name(row, "sle_id")
        if source_id in seen_sle:
            _deny("Duplicate Stock Ledger Entry")
        seen_sle.add(source_id)
        if _name(row, "voucher_type") != "Sales Invoice" or _flag(row, "is_cancelled"):
            _deny("Unapproved stock voucher or cancelled stock ledger entry")
        inv = _name(row, "voucher_no")
        item_id = _name(row, "voucher_detail_no")
        key = (inv, item_id)
        if inv not in invoices or key not in lines:
            _deny("Orphaned or out-of-scope Stock Ledger Entry")
        item_code, warehouse = item_identity[key]
        if _name(row, "item_code") != item_code or _name(row, "warehouse") != warehouse:
            _deny("Stock ledger item/warehouse does not match invoice row")
        authorize_live_record(selection, "Stock Ledger Entry", source_id, **session)

    seen_gl: set[str] = set()
    def check_gl(rows: Sequence[Mapping[str, Any]], account: str) -> None:
        for row in rows:
            glid = _name(row, "gl_id")
            if glid in seen_gl:
                _deny("Duplicate GL Entry across financial source extracts")
            seen_gl.add(glid)
            if _name(row, "voucher_type") != "Sales Invoice":
                _deny("Non-Sales-Invoice GL source cannot be attributed to Branch")
            if _name(row, "voucher_no") not in invoices:
                _deny("Unrelated or unapproved voucher in financial source")
            if _name(row, "company") != company or _name(row, "account") != account:
                _deny("Out-of-company or unexpected financial account")
            if _flag(row, "is_cancelled"):
                _deny("Cancelled GL source")
            if not start <= _date(_required(row, "posting_date")) <= end:
                _deny("GL posting date outside approved report period")
            authorize_live_record(selection, "GL Entry", glid, **session)

    check_gl(cogs_gl_rows, cogs_account)
    check_gl(fee_gl_rows, fee_account)

    return T4RawScopeCertificate(
        user=selection.user, company=company, branch=branch,
        from_date=str(start), to_date=str(end), invoice_count=len(invoices),
        item_count=len(lines), sle_count=len(seen_sle),
        cogs_gl_count=len(cogs_gl_rows), fee_gl_count=len(fee_gl_rows),
    )
