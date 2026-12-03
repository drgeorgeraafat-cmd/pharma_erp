"""EC-R1 T4 Step 4F — source-only exact-ID-gated internal preview.

NOT a web API, report registration, financial result authorization, SQL runner,
permission grant or visible Desk report. Only a trusted internal server process
may call this function, with (1) independently queried canonical SQL ID
manifests, and (2) the complete matching detail rows from the SAME database
read-only snapshot. Never accept manifest, row data, or financial accounts from
client-controlled payloads or construct a manifest from detail rows.

A successful ID match proves only input identity coverage RELATIVE to the
independently queried manifest. It does not prove SQL predicate correctness,
financial accuracy, missing historical stock costs, or rights to view source
rows. After matching identities, the unchanged live-scope gate authenticates
and authorizes ALL rows before cost adaptation and preview formatting.
The entire request MUST fail closed on an unauthorized invoice/item/SLE/GL:
never omit denied rows, fabricate zero cost, widen Employee permissions, or
reinterpret legacy invoices as Main Branch. No export/print/warehouse/all-
branches/historical-access or financial acceptance is granted by this code.
"""
from __future__ import annotations

from typing import Any, Mapping

from .t4_extraction_completeness import (
    T4ExpectedSourceIds,
    verify_t4_extraction_completeness,
)
from .t4_internal_preview_pipeline import build_t4_internal_scoped_preview
from .t4_report_presentation import T4Preview


def build_t4_complete_internal_preview(
    *,
    expected: T4ExpectedSourceIds,
    company: str,
    branch: str,
    from_date: str,
    to_date: str,
    cogs_account: str,
    fee_account: str,
    invoice_rows: tuple[Mapping[str, Any], ...],
    sle_rows: tuple[Mapping[str, Any], ...],
    cogs_gl_rows: tuple[Mapping[str, Any], ...],
    fee_gl_rows: tuple[Mapping[str, Any], ...],
) -> T4Preview:
    """Verify exact row identities; next authorize the SAME rows; then adapt.

    Pure composition only. The current-session permission checks are enforced
    by the existing internal preview pipeline, not by the manifest or the
    completeness gate. A trusted caller must enforce a real snapshot boundary.
    """
    verify_t4_extraction_completeness(
        expected=expected,
        invoice_rows=invoice_rows,
        sle_rows=sle_rows,
        cogs_gl_rows=cogs_gl_rows,
        fee_gl_rows=fee_gl_rows,
    )
    return build_t4_internal_scoped_preview(
        company=company,
        branch=branch,
        from_date=from_date,
        to_date=to_date,
        cogs_account=cogs_account,
        fee_account=fee_account,
        invoice_rows=invoice_rows,
        sle_rows=sle_rows,
        cogs_gl_rows=cogs_gl_rows,
        fee_gl_rows=fee_gl_rows,
    )
