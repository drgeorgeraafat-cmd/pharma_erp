"""Server-side access policy for the internal Driver Delivery Summary service."""

from dataclasses import dataclass

SCOPE_DOCTYPES = {
    "Company", "Branch", "Warehouse", "Employee", "Sales Invoice", "Delivery Attempt",
    "Delivery Zone", "Delivery Trip", "Delivery Stop", "Delivery Return Request",
    "Delivery Shift Transfer", "Delivery Settlement", "Online Order", "Pharmacy Shift Closing",
}


class SummaryAccessError(PermissionError):
    """The caller has no access to the requested delivery scope."""


@dataclass(frozen=True)
class Scope:
    user: str
    company: str
    branch: str
    warehouse: str
    profile: str
    employees: frozenset[str] | None
    export: bool
    print_summary: bool
    operational_only: bool = False

    @property
    def entitlement(self):
        return not self.operational_only and self.profile in {"management", "finance"}

    @property
    def exceptions(self):
        return self.profile in {"management", "finance"}

    def allows_employee(self, employee):
        return self.employees is None or employee in self.employees


def _allowed(permissions, doctype):
    # Frappe has already expanded permitted descendants. Honor rules applying to
    # a delivery source as well as global rules, even for derived aggregations.
    rules = permissions.get(doctype, ())
    common = {rule["doc"] for rule in rules if not rule.get("applicable_for")}
    specifics = {
        target: {rule["doc"] for rule in rules if rule.get("applicable_for") == target}
        for target in {rule.get("applicable_for") for rule in rules} & SCOPE_DOCTYPES
    }
    groups = [common | allowed for allowed in specifics.values()]
    if common:
        groups.append(common)
    # Dissimilar source-specific allowances must not combine to broaden history.
    return frozenset(set.intersection(*groups)) if groups else None


def report_identity(api):
    user = api.session.user
    if not user or user == "Guest" or not api.db.get_value("User", user, "enabled"):
        raise SummaryAccessError("An enabled delivery reporting account is required.")
    roles = set(api.get_roles(user))
    if roles & {"Sales Manager", "System Manager"}:
        profile = "management"
    elif {"Accounts Manager", "Pharmacy Financial Reporting"} <= roles:
        profile = "finance"
    elif "Delivery Manager" in roles:
        profile = "supervisor"
    else:
        raise SummaryAccessError("Delivery reporting is unavailable for this account.")
    return user, profile


def authorize(api, filters, resolve_context, *, operational_only=False):
    user, profile = report_identity(api)

    company, branch = filters.company, filters.branch
    permissions = api.permissions.get_user_permissions(user)
    for doctype, name in (("Company", company), ("Branch", branch)):
        if not _scope_read(api, user, permissions, doctype, name):
            raise SummaryAccessError("The requested delivery scope is unavailable.")
    # The project resolver validates enabled Company/Branch profiles and the Sales warehouse.
    context = resolve_context(company=company, requested_branch=branch, role="Sales")
    warehouse = context["warehouse"]
    if (
        context["company"] != company or context["branch"] != branch
        or (filters.warehouse and filters.warehouse != warehouse)
        or not _scope_read(api, user, permissions, "Warehouse", warehouse)
    ):
        raise SummaryAccessError("The requested delivery scope is unavailable.")

    employees = _allowed(permissions, "Employee")
    if filters.driver:
        if (
            (employees is not None and filters.driver not in employees)
            or api.db.get_value("Employee", filters.driver, "company") != company
            or (operational_only and not can_read(api, user, "Employee", filters.driver))
        ):
            raise SummaryAccessError("The requested driver is unavailable.")
    for doctype, name in (
        ("Delivery Zone", filters.zone), ("Pharmacy Shift Closing", filters.shift),
    ):
        if name:
            fields = (
                ("branch", "warehouse") if doctype == "Delivery Zone"
                else ("branch", "company")
            )
            expected = (branch, warehouse if doctype == "Delivery Zone" else company)
            if (
                not can_read(api, user, doctype, name)
                or api.db.get_value(doctype, name, fields) != expected
            ):
                raise SummaryAccessError("The requested delivery filter is unavailable.")
    # Management and finance can qualify independently for both derived outputs.
    # Supervisor print and export remain denied until separately authorized.
    return Scope(user, company, branch, warehouse, profile, employees,
                 profile != "supervisor", not operational_only and profile != "supervisor", operational_only)


def _scope_read(api, user, permissions, doctype, name):
    allowed = _allowed(permissions, doctype)
    return (allowed is None or name in allowed) and can_read(api, user, doctype, name)


def can_read(api, user, doctype, name):
    if not name or not api.has_permission(doctype, ptype="read", user=user):
        return False
    try:
        doc = api.get_doc(doctype, name)
        return bool(api.has_permission(doctype, ptype="read", user=user, doc=doc))
    except (api.DoesNotExistError, api.PermissionError):
        return False


def authorize_tariff(api, zone, company):
    """Separate tariff writer policy. Demand exact user scope and native Zone Write."""
    from pharma_erp.pharma_erp.branch_operational_integration import resolve_role_context

    user = api.session.user
    if (
        not user or user == "Guest" or not api.db.get_value("User", user, "enabled")
        or "System Manager" not in api.get_roles(user)
    ):
        raise SummaryAccessError("Driver tariff administration is unavailable.")
    rules = api.permissions.get_user_permissions(user)
    for doctype, name in (("Company", company), ("Branch", zone.branch), ("Warehouse", zone.warehouse)):
        allowed = _allowed(rules, doctype)
        if allowed is None or name not in allowed or not can_read(api, user, doctype, name):
            raise SummaryAccessError("Explicit company, branch and warehouse authorization is required.")
    context = resolve_role_context(
        company=company, requested_branch=zone.branch, submitted_warehouse=zone.warehouse, role="Sales",
    )
    if (
        (context["company"], context["branch"], context["warehouse"]) != (company, zone.branch, zone.warehouse)
        or not api.has_permission("Delivery Zone", ptype="write", user=user, doc=zone)
    ):
        raise SummaryAccessError("Driver tariff administration is unavailable for this zone.")
