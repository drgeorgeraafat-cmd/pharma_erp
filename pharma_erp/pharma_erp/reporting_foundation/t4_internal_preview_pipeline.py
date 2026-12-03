"""EC-R1 T4 Step 4B: source-only composition of existing protected T4 layers.

Internal, trusted-process helper ONLY.  This is deliberately NOT an ERPNext
Report, Frappe whitelist, web route, SQL extractor, permission grant, financial
attestation, or approved Desk preview.  It cannot independently establish that
the trusted upstream database extraction returned ALL in-scope headers, invoice
items, SLE or GL entries.  It cannot be used to bypass a denied Sales Invoice.

The trusted future runner must verify SQL completeness and current login, then
call this function with complete server-extracted rows.  Never accept these raw
rows from browser payloads, direct API clients or user-controlled report data.
No export, printing, legacy bucket, all-branches or warehouse scope is enabled.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .t4_access_policy import T4AccessDenied
from .t4_data_adapter import adapt_snapshot
from .t4_report_presentation import T4Preview, build_t4_source_only_preview
from .t4_report_scope_gate import authorize_raw_report_scope


def build_t4_internal_scoped_preview(
    *,
    company: str,
    branch: str,
    from_date: str,
    to_date: str,
    cogs_account: str,
    fee_account: str,
    invoice_rows: Sequence[Mapping[str, Any]],
    sle_rows: Sequence[Mapping[str, Any]],
    cogs_gl_rows: Sequence[Mapping[str, Any]],
    fee_gl_rows: Sequence[Mapping[str, Any]],
) -> T4Preview:
    """Authorize ALL provided source rows before any financial calculation.

    Order is intentional and mandatory:
      1. validate separate cost and fee-account inputs;
      2. reauthorize selected scope/record permissions using Frappe session;
      3. transform exact same source row collections into cost/GL evidence;
      4. format summary-only values without granting/reporting output.

    This is NOT an authorization entry point; it is only safe from future
    trusted server-internal code with independently complete SQL extraction.
    It must not be registered as @frappe.whitelist or called from Desk.
    """
    if not all(isinstance(a, str) and a.strip() for a in (cogs_account, fee_account)):
        raise T4AccessDenied("Explicit nonempty COGS and Return-Fee accounts required")
    if cogs_account.strip() == fee_account.strip():
        raise T4AccessDenied("COGS and Return-Fee income accounts must be distinct")
    # A lazy generator may change its contents between authorization and
    # conversion. Do not consume streaming or mutable outer row collections.
    row_groups = (invoice_rows, sle_rows, cogs_gl_rows, fee_gl_rows)
    if not all(isinstance(rows, tuple) for rows in row_groups):
        raise T4AccessDenied("Trusted source collections must be materialized tuples")
    for rows in row_groups:
        if not all(isinstance(row, Mapping) for row in rows):
            raise T4AccessDenied("Invalid internal source row")

    certificate = authorize_raw_report_scope(
        company=company,
        branch=branch,
        from_date=from_date,
        to_date=to_date,
        invoice_rows=invoice_rows,
        sle_rows=sle_rows,
        cogs_gl_rows=cogs_gl_rows,
        fee_gl_rows=fee_gl_rows,
        cogs_account=cogs_account,
        fee_account=fee_account,
    )
    snapshot = adapt_snapshot(
        invoice_lines=invoice_rows,
        stock_ledger_rows=sle_rows,
        cogs_gl_rows=cogs_gl_rows,
        fee_gl_rows=fee_gl_rows,
        company=company,
        from_date=from_date,
        to_date=to_date,
        fee_account=fee_account,
        cogs_account=cogs_account,
    )
    return build_t4_source_only_preview(
        certificate=certificate,
        snapshot=snapshot,
        fee_account=fee_account,
    )
