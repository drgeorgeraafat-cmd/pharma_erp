"""EC-R1 T4: Frappe runtime authorization adapter, fail-closed (source only).

NOT an API endpoint, report runner, implicit grant, or a company-wide data access path.
No Desk registration. Client filters may contain only T4Request fields; this code
obtains identity/roles/read evidence independently from the authenticated Frappe
session. Historical (__NOT_ATTRIBUTABLE__) scope, warehouse filtering,
export and print remain DENIED until separately approved runtime grants exist.

Calling this module does not make an arbitrary SQL query safe. A future T4
report runner MUST authorize the request before data extraction, apply company
and branch in SQL, verify every contributing invoice/ledger row with this
adapter, and withhold complete totals if any row is denied or unverified.
"""

from __future__ import annotations

from typing import Any

from .t4_access_policy import (
    ELIGIBLE_ROLE,
    REQUIRED_SOURCE_READ,
    T4AccessDenied,
    T4Request,
    VerifiedAccessContext,
    VerifiedRecord,
    AuthorizedSelection,
    authorize_record,
    authorize_request,
)


# The source schema was audited at cure.local on 2026-11-28.
_CANONICAL_SI_BRANCH = "custom_pharmacy_branch"
_INTERNAL_SOURCES = frozenset({"Sales Invoice", "GL Entry", "Stock Ledger Entry"})


def _fail(reason: str) -> None:
    raise T4AccessDenied(reason)


def _field(doc: Any, name: str, default: Any = None) -> Any:
    if isinstance(doc, dict):
        return doc.get(name, default)
    return getattr(doc, name, default)


def _frappe(api: Any | None) -> Any:
    if api is not None:
        # Injection is for trusted, local unit tests only; NEVER take 'api'
        # from a whitelisted method or a browser request.
        return api
    import frappe
    return frappe


def _active_session_user(api: Any, *, allow_administrator: bool = False) -> str:
    user = str(_field(getattr(api, "session", None), "user", "") or "")
    if not user or user == "Guest" or (user == "Administrator" and not allow_administrator):
        _fail("T4 requires an eligible logged-in System User")
    user_data = api.db.get_value("User", user, ["enabled", "user_type"], as_dict=True)
    if not user_data or not bool(int(_field(user_data, "enabled", 0) or 0)):
        _fail("T4 requires an enabled user")
    if _field(user_data, "user_type") != "System User":
        _fail("T4 requires a System User")
    return user


def _has_permission(api: Any, doctype: str, user: str, ptype: str = "read", doc: Any = None) -> bool:
    try:
        return bool(api.has_permission(doctype, ptype=ptype, doc=doc, user=user))
    except Exception as exc:
        # Permission inspection must never grant on API errors.
        raise T4AccessDenied(f"Cannot verify {doctype} {ptype} permission") from exc


def _require_doc(api: Any, doctype: str, name: str, user: str) -> Any:
    if not name:
        _fail("Missing document identity")
    try:
        doc = api.get_doc(doctype, name)
    except Exception as exc:
        raise T4AccessDenied(f"Cannot locate or verify {doctype} document") from exc
    if not _has_permission(api, doctype, user, doc=doc):
        _fail(f"No document-level read permission for {doctype}")
    return doc


def authorize_live_request(
    request: T4Request, *, api: Any | None = None, allow_administrator: bool = False
) -> tuple[AuthorizedSelection, VerifiedAccessContext]:
    """Authenticate *from the server session* and authorize a strict request.

    Return value is for a trusted server-side runner only; do not whitelist
    or expose it as a client-callable API. Does not confer a database grant.
    """
    if not isinstance(request, T4Request):
        _fail("Invalid T4 request type")
    # Refuse unsupported capabilities before reading sensitive records.
    if request.mode != "screen":
        _fail("T4 export and print have not been approved")
    if request.warehouse:
        _fail("T4 warehouse-to-branch mapping has not been proven")
    if not request.branch or request.branch in {"__NOT_ATTRIBUTABLE__", "All Branches", "__ALL_PERMITTED_BRANCHES__"}:
        _fail("Unattributed and multi-branch scope remain disabled")

    f = _frappe(api)
    user = _active_session_user(f, allow_administrator=allow_administrator)
    try:
        roles = frozenset(f.get_roles(user))
    except Exception as exc:
        raise T4AccessDenied("Cannot verify user roles") from exc
    if ELIGIBLE_ROLE not in roles:
        _fail("T4 requires Accounts Manager")
    if not _has_permission(f, "Sales Invoice", user, ptype="report"):
        _fail("No Sales Invoice report permission")

    readable = frozenset(
        source for source in REQUIRED_SOURCE_READ
        if _has_permission(f, source, user, ptype="read")
    )
    if not REQUIRED_SOURCE_READ.issubset(readable):
        _fail("Missing required financial source read permission")

    company_doc = _require_doc(f, "Company", request.company, user)
    branch_doc = _require_doc(f, "Branch", request.branch, user)
    if _field(company_doc, "name") != request.company or _field(branch_doc, "name") != request.branch:
        _fail("Company/Branch source identity mismatch")

    # The audited Branch DocType does not have a canonical company link.
    # This establishes permission to select a named branch, NOT an inferred
    # Company/Branch relationship. Every later invoice must match BOTH values.
    proof = VerifiedAccessContext(
        user=user,
        roles=roles,
        readable_doctypes=readable,
        permitted_companies=frozenset({request.company}),
        permitted_branches=frozenset({request.branch}),
        legacy_company_grants=frozenset(),  # no approved source; always DENY
        allowed_warehouses=frozenset(),
        verified_warehouse_branch_map={},
        allowed_modes=frozenset({"screen"}),
        trusted_runtime_evidence=True,
    )
    return authorize_request(request, proof), proof


def _read_invoice(api: Any, name: str, user: str, company: str) -> Any:
    inv = _require_doc(api, "Sales Invoice", name, user)
    if _field(inv, "name") != name or _field(inv, "company") != company:
        _fail("Invoice outside company or mismatched identity")
    if int(_field(inv, "docstatus", -1)) != 1:
        _fail("Invoice is not submitted")
    return inv


def authorize_live_record(
    selection: AuthorizedSelection,
    source_doctype: str,
    source_name: str,
    *,
    api: Any | None = None,
    allow_administrator: bool = False,
) -> None:
    """Verify a real source voucher and linked submitted Sales Invoice.

    Non-invoice journals are not assignable to a branch and are refused.
    This function never trusts a branch field supplied by the caller.
    """
    if source_doctype not in _INTERNAL_SOURCES:
        _fail("Unsupported source document")
    if not isinstance(selection, AuthorizedSelection):
        _fail("Invalid preauthorized selection")
    f = _frappe(api)
    current, proof = authorize_live_request(
        T4Request(selection.company, selection.branch, selection.mode, selection.warehouse),
        api=f,
        allow_administrator=allow_administrator,
    )
    if current != selection:
        _fail("Selection changed after authorization")
    user = current.user
    if source_doctype == "Sales Invoice":
        si = _read_invoice(f, source_name, user, selection.company)
        source_company = selection.company
        source_warehouse = None
    else:
        source = _require_doc(f, source_doctype, source_name, user)
        if _field(source, "name") != source_name:
            _fail("Source identity mismatch")
        if int(_field(source, "is_cancelled", 0) or 0):
            _fail("Cancelled source voucher")
        if _field(source, "voucher_type") != "Sales Invoice":
            _fail("Source has no verified Sales Invoice branch link")
        source_company = _field(source, "company")
        if source_company != selection.company:
            _fail("Ledger company outside selected company")
        si = _read_invoice(f, _field(source, "voucher_no"), user, selection.company)
        source_warehouse = _field(source, "warehouse") if source_doctype == "Stock Ledger Entry" else None
        if source_doctype == "Stock Ledger Entry":
            row_id = _field(source, "voucher_detail_no")
            if not row_id:
                _fail("Stock Ledger Entry lacks invoice item linkage")
            item_row = f.db.get_value(
                "Sales Invoice Item", row_id,
                ["parent", "item_code", "warehouse"], as_dict=True,
            )
            if not item_row or _field(item_row, "parent") != _field(si, "name"):
                _fail("Stock entry is not linked to invoice item")
            if _field(item_row, "item_code") != _field(source, "item_code"):
                _fail("Stock item code mismatch")
            if _field(item_row, "warehouse") != source_warehouse:
                _fail("Stock warehouse mismatch")

    branch = _field(si, _CANONICAL_SI_BRANCH)
    if not branch:
        _fail("Invoice has no canonical Branch; legacy scope is closed")
    record = VerifiedRecord(
        company=source_company,
        branch=branch,
        source_doctype=source_doctype,
        source_read_verified=True,
        branch_attribution_verified=True,
        warehouse=source_warehouse,
    )
    authorize_record(current, proof, record)


def authorize_live_invoice_item(
    selection: AuthorizedSelection, invoice_name: str, item_row_name: str,
    *, api: Any | None = None, allow_administrator: bool = False,
) -> None:
    """Verify a child item belongs to a readable, submitted in-scope invoice.

    A child row alone is never treated as an independent permission grant.
    """
    f = _frappe(api)
    authorize_live_record(selection, "Sales Invoice", invoice_name, api=f,
                          allow_administrator=allow_administrator)
    item_row = f.db.get_value(
        "Sales Invoice Item", item_row_name,
        ["parent", "item_code"], as_dict=True,
    )
    if not item_row or _field(item_row, "parent") != invoice_name:
        _fail("Item row does not belong to the authorized invoice")
    _require_doc(f, "Item", _field(item_row, "item_code"), selection.user)
