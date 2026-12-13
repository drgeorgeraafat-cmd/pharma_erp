"""Explicit bench entry points for the approved A3-R1 metadata and test account."""

import frappe
from frappe import _

from . import stock_operator_access as access

ORIGINAL_WSA = {"Stock Manager", "System Manager"}
ORIGINAL_NEAC = {"Accounts Manager", "Accounts User", "Purchase Manager", "Purchase User",
                 "Stock Manager", "Stock User", "System Manager"}
OPERATOR_ROLES = access.READERS | {access.ROLE}
HOOK = "pharma_erp.pharma_erp.stock_operator_access.authorize_operator_request"


def _require_site():
    if frappe.local.site != "cure.local" or frappe.session.user != "Administrator" or getattr(frappe.local, "request", None):
        frappe.throw(_("Use the authorized local provisioning process."), frappe.PermissionError)


def _custom_gate(field, name, roles, *, insert=False):
    names = frappe.get_all("Custom Role", filters={field: name}, pluck="name", limit=2)
    if names:
        if len(names) != 1:
            raise ValueError("Conflicting stock reporting metadata")
        doc = frappe.get_doc("Custom Role", names[0])
        assigned = [role.role for role in doc.roles]
        if len(assigned) != len(roles) or set(assigned) != roles:
            raise ValueError("Conflicting stock reporting metadata")
        return doc.name
    if not insert:
        raise ValueError("Required stock reporting metadata is absent")
    return frappe.get_doc({"doctype": "Custom Role", field: name,
                           "roles": [{"role": role} for role in sorted(roles)]}).insert().name


def _normal_roles(doctype, name):
    return {r.role for r in frappe.get_doc(doctype, name).roles}


def prepare_metadata():
    _require_site()
    if _normal_roles("Report", access.WSA) != ORIGINAL_WSA or _normal_roles("Page", access.NEAC) != ORIGINAL_NEAC:
        raise ValueError("Existing WSA or NEAC role list drifted")
    report = frappe.get_doc("Report", access.WSA)
    if report.disabled or report.prepared_report or report.ref_doctype != "Item" or report.report_type != "Script Report":
        raise ValueError("Unexpected WSA report definition")
    if not frappe.db.exists("Role", access.ROLE):
        frappe.get_doc({"doctype": "Role", "role_name": access.ROLE, "desk_access": 1, "is_custom": 1}).insert()
    _verify_dedicated_role()
    receipt = {
        "role": access.ROLE,
        "report_override": _custom_gate("report", access.WSA, ORIGINAL_WSA | {access.ROLE}, insert=True),
        "page_override": _custom_gate("page", access.NEAC, {access.ROLE}, insert=True),
    }
    frappe.cache.delete_value("app_hooks")
    frappe.clear_cache(doctype="Report")
    frappe.clear_cache(doctype="Page")
    return receipt


def _verify_dedicated_role():
    role = frappe.get_doc("Role", access.ROLE)
    if role.disabled or not role.desk_access or not role.is_custom:
        raise ValueError("Unexpected Stock Operator role definition")
    for dt in ("DocPerm", "Custom DocPerm"):
        if frappe.db.exists(dt, {"role": access.ROLE}):
            raise ValueError("The scoped role cannot have native DocType grants")
    holders = set(frappe.get_all("Has Role", filters={"parenttype": "User", "role": access.ROLE}, pluck="parent"))
    if holders - {access.USER}:
        raise ValueError("Unexpected Stock Operator assignment")


def activate_test_account():
    _require_site()
    _verify_dedicated_role()
    _custom_gate("report", access.WSA, ORIGINAL_WSA | {access.ROLE})
    _custom_gate("page", access.NEAC, {access.ROLE})
    if HOOK not in frappe.get_hooks("auth_hooks"):
        raise ValueError("The stock reporting request boundary is inactive")
    frappe.db.sql("SELECT name FROM `tabUser` WHERE name=%s FOR UPDATE", access.USER)
    account = frappe.get_doc("User", access.USER)
    if not account.enabled or account.user_type != "System User" or account.time_zone != "Africa/Cairo":
        raise ValueError("Unexpected named account state")
    filters = {"user": access.USER}
    assigned = {r.role for r in account.roles} - {"All", "Guest", "Desk User"}
    expected = {("Company", access.COMPANY), ("Branch", access.BRANCH)} | {
        ("Warehouse", warehouse) for warehouse in access.WAREHOUSES}
    existing = frappe.get_all("User Permission", filters=filters,
        fields=["allow", "for_value", "apply_to_all_doctypes", "hide_descendants", "is_default"], limit=8)
    if assigned == OPERATOR_ROLES:
        if len(existing) == 6 and {(p.allow, p.for_value) for p in existing
                                 if p.apply_to_all_doctypes and p.hide_descendants} == expected:
            return {"account": access.USER, "roles": sorted(assigned), "scopes": 6, "already_active": True}
        raise ValueError("Existing operator scope differs")
    if assigned != {"Stock User"} or existing:
        raise ValueError("The baseline account roles or permissions changed")
    permission_names = []
    for doctype, value in sorted(expected):
        record = frappe.get_doc({
            "doctype": "User Permission", "user": access.USER, "allow": doctype, "for_value": value,
            "apply_to_all_doctypes": 1, "hide_descendants": 1,
            "is_default": int(doctype != "Warehouse" or value == access.STORES),
        }).insert()
        permission_names.append(record.name)
    # Update only the role children. Saving User would enqueue contact/Gravatar work.
    stock_rows = [r for r in account.roles if r.role == "Stock User"]
    if len(stock_rows) != 1:
        raise ValueError("The baseline Stock User assignment is ambiguous")
    frappe.db.delete("Has Role", {"name": stock_rows[0].name, "parent": access.USER, "parenttype": "User"})
    for index, role in enumerate(sorted(OPERATOR_ROLES), start=1):
        frappe.get_doc({"doctype": "Has Role", "parenttype": "User", "parentfield": "roles",
                        "parent": access.USER, "role": role, "idx": index}).insert()

    def clear_operator_cache():
        frappe.clear_document_cache("User", access.USER)
        frappe.clear_cache(user=access.USER)

    frappe.db.after_commit.add(clear_operator_cache)
    return {"account": access.USER, "roles": sorted(OPERATOR_ROLES), "scopes": permission_names}


def suspend_test_capability():
    """Fail closed for the named account only. Never restore its broad baseline role."""
    _require_site()
    frappe.db.delete("Has Role", {"parent": access.USER, "parenttype": "User", "parentfield": "roles",
                                 "role": ("in", (access.ROLE, "Stock User"))})

    def clear_operator_cache():
        frappe.clear_document_cache("User", access.USER)
        frappe.clear_cache(user=access.USER)

    frappe.db.after_commit.add(clear_operator_cache)
    return {"account": access.USER, "scoped_and_broad_stock_capabilities": "disabled"}
