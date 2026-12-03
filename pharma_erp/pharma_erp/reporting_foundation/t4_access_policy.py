"""T4 source-only, fail-closed access decisions (NOT YET WIRED TO DESK).

This module cannot authenticate a user or grant any Role/User Permission. It must
only consume **server-verified** access evidence from a future runtime adapter.
Do not create VerifiedAccessContext from report filters, query strings, JavaScript,
request JSON, or any other user-controlled input. No effective authorization
exists until integration and negative tests of the real Frappe execution paths.

Policy approved for the T4 implementation phase:
- Accounts Manager is the sole initial eligible business role.
- The legacy, unassigned-branch bucket requires a separately approved,
  company-scoped entitlement. Accounts Manager alone is insufficient.
- Multi-branch, inferred warehouse-to-branch mapping, and automatic system
  manager/administrator grants are NOT implemented by this policy module.
- Screen, export and print use the same company, branch, record and source guards.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping


NOT_ATTRIBUTABLE = "__NOT_ATTRIBUTABLE__"
ALL_BRANCHES = frozenset({"All Branches", "__ALL_PERMITTED_BRANCHES__"})
ELIGIBLE_ROLE = "Accounts Manager"
REQUIRED_SOURCE_READ = frozenset(
    {"Sales Invoice", "GL Entry", "Stock Ledger Entry", "Item", "Account"}
)
ALLOWED_MODES = frozenset({"screen", "export", "print"})


class T4AccessDenied(PermissionError):
    """No report data may be returned for this request."""


@dataclass(frozen=True)
class T4Request:
    """Untrusted filter values; never carries entitlement or permission proof."""

    company: str
    branch: str
    mode: str = "screen"
    warehouse: str | None = None


@dataclass(frozen=True)
class VerifiedAccessContext:
    """Server-side snapshot. A trusted Frappe adapter must assemble this.

    trusted_runtime_evidence=True is an integration assertion, not a secure
    token. It is never accepted from an external request or filter.
    `legacy_company_grants` must be backed by a separately approved, explicit
    permission source, independent of a user merely holding Accounts Manager.
    """

    user: str
    roles: frozenset[str] = field(default_factory=frozenset)
    readable_doctypes: frozenset[str] = field(default_factory=frozenset)
    permitted_companies: frozenset[str] = field(default_factory=frozenset)
    permitted_branches: frozenset[str] = field(default_factory=frozenset)
    legacy_company_grants: frozenset[str] = field(default_factory=frozenset)
    allowed_warehouses: frozenset[str] = field(default_factory=frozenset)
    verified_warehouse_branch_map: Mapping[str, str] = field(default_factory=dict)
    allowed_modes: frozenset[str] = field(default_factory=lambda: frozenset({"screen"}))
    trusted_runtime_evidence: bool = False


@dataclass(frozen=True)
class AuthorizedSelection:
    user: str
    company: str
    branch: str
    mode: str
    warehouse: str | None


@dataclass(frozen=True)
class VerifiedRecord:
    """Per-row proof derived from source docs and explicitly verified links.

    `branch` MUST be the canonical source Branch or a proven invoice-linked
    Branch; never a default guessed from the one branch/warehouse in the site.
    GL Entry has no direct Branch field in the audited schema.
    """

    company: str
    branch: str | None
    source_doctype: str
    source_read_verified: bool
    branch_attribution_verified: bool = False
    warehouse: str | None = None


def _require_server_evidence(proof: VerifiedAccessContext) -> None:
    if not proof.trusted_runtime_evidence:
        raise T4AccessDenied("missing trusted server-side authorization evidence")
    if not proof.user or not proof.user.strip() or proof.user == "Guest":
        raise T4AccessDenied("report requires a verified system user")
    if ELIGIBLE_ROLE not in proof.roles:
        raise T4AccessDenied("T4 requires the Accounts Manager role")
    if not REQUIRED_SOURCE_READ.issubset(proof.readable_doctypes):
        raise T4AccessDenied("required financial source read access is not verified")


def authorize_request(
    request: T4Request, proof: VerifiedAccessContext
) -> AuthorizedSelection:
    """Make a *pre-query* scope decision; not a substitute for row checks.

    A future runtime adapter must call this before any privileged SQL, obtain
    `proof` exclusively from authenticated Frappe checks, then validate every
    returned record against `authorize_record`, including totals/export/print.
    """

    _require_server_evidence(proof)
    if request.mode not in ALLOWED_MODES or request.mode not in proof.allowed_modes:
        raise T4AccessDenied("requested output mode is not separately authorized")
    if not request.company or request.company not in proof.permitted_companies:
        raise T4AccessDenied("requested company is outside permitted scope")
    if not request.branch or request.branch in ALL_BRANCHES:
        raise T4AccessDenied("an explicit single-branch or legacy scope is required")

    if request.branch == NOT_ATTRIBUTABLE:
        if request.company not in proof.legacy_company_grants:
            raise T4AccessDenied("legacy company-wide access requires a separate grant")
        if request.warehouse:
            raise T4AccessDenied("legacy unassigned branch cannot be filtered by inferred warehouse")
    elif request.branch not in proof.permitted_branches:
        raise T4AccessDenied("requested branch is not explicitly permitted")

    if request.warehouse:
        if request.warehouse not in proof.allowed_warehouses:
            raise T4AccessDenied("warehouse is outside permitted scope")
        linked_branch = proof.verified_warehouse_branch_map.get(request.warehouse)
        if not linked_branch or linked_branch != request.branch:
            raise T4AccessDenied("no verified warehouse-to-branch mapping")

    return AuthorizedSelection(
        user=proof.user,
        company=request.company,
        branch=request.branch,
        mode=request.mode,
        warehouse=request.warehouse,
    )


def authorize_record(
    selection: AuthorizedSelection,
    proof: VerifiedAccessContext,
    record: VerifiedRecord,
) -> None:
    """Fail closed for every source row, including GL and subtotal inputs.

    A returned `None` means permission passed. A denied record raises. The
    caller must not skip denial rows and still present a complete financial
    total for the original requested scope; such totals must be withheld.
    """

    _require_server_evidence(proof)
    if selection.user != proof.user:
        raise T4AccessDenied("authorization identity changed")
    # Recheck the full selection against the current trusted entitlement.
    authorize_request(
        T4Request(selection.company, selection.branch, selection.mode, selection.warehouse),
        proof,
    )
    if not record.source_read_verified:
        raise T4AccessDenied("per-document source read permission not verified")
    if record.source_doctype not in proof.readable_doctypes:
        raise T4AccessDenied("source doctype not readable")
    if record.company != selection.company:
        raise T4AccessDenied("source record is outside company scope")

    if selection.branch == NOT_ATTRIBUTABLE:
        if record.branch not in (None, ""):
            raise T4AccessDenied("attributed record cannot enter the legacy bucket")
    else:
        if not record.branch_attribution_verified:
            raise T4AccessDenied("source branch or voucher link not proven")
        if record.branch != selection.branch:
            raise T4AccessDenied("source record is outside branch scope")
        if record.branch not in proof.permitted_branches:
            raise T4AccessDenied("record branch is outside permission scope")

    if selection.warehouse and record.warehouse != selection.warehouse:
        raise T4AccessDenied("source record is outside warehouse scope")
