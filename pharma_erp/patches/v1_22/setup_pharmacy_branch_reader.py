"""Provision the read-only Branch role for scoped operational accounts."""

import frappe
from frappe import _
from frappe.permissions import rights, setup_custom_perms


ROLE = "Pharmacy Branch Reader"


def execute():
    role = frappe.db.get_value("Role", ROLE, ["disabled", "desk_access"], as_dict=True)
    if role and (role.disabled or role.desk_access):
        frappe.throw(_("Review the existing Pharmacy Branch Reader role before provisioning it."))

    for permission_type in ("DocPerm", "Custom DocPerm"):
        permissions = frappe.get_all(permission_type, filters={"role": ROLE}, fields=["*"])
        for permission in permissions:
            if (permission.parent != "Branch" or permission.permlevel or permission.if_owner or
                    [right for right in rights if permission.get(right)] != ["read"]):
                frappe.throw(_("Pharmacy Branch Reader may have only Branch Read at level zero without an owner condition."))

    if not role:
        frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 0, "is_custom": 1}).insert()

    # Activate standard rules as custom rules on fresh sites only. Keep existing rules wherever present.
    setup_custom_perms("Branch")
    if not frappe.db.exists("Custom DocPerm", {"parent": "Branch", "role": ROLE}):
        frappe.get_doc({
            "doctype": "Custom DocPerm", "parent": "Branch", "parenttype": "DocType",
            "parentfield": "permissions", "role": ROLE, "permlevel": 0, "if_owner": 0,
            **{right: int(right == "read") for right in rights},
        }).insert()
