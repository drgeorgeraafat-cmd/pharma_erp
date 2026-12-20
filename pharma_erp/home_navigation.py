"""Shared navigation integration. Do not change Desk routes, user defaults or landing pages."""

import frappe

from .home_catalog import DESK_PATHS


def staff_access():
    from .pharma_erp.stock_operator_access import operator_profile

    user = frappe.session.user
    return bool(user and user != "Guest" and not operator_profile() and frappe.db.exists(
        "User", {"name": user, "enabled": 1, "user_type": "System User"}
    ))


def desk_return(bootinfo):
    # Desk may start on a Workspace and later switch to a Pharma route.
    request = getattr(frappe.local, "request", None)
    if request and staff_access():
        bootinfo["pharma_home_enabled"] = True
        if request.path.rstrip("/") in DESK_PATHS:
            bootinfo["pharma_home_entry"] = request.path.rstrip("/")


def private_response(request, response):
    if request.path.rstrip("/") in ("/pharma-home", "/pharma-settings", "/pharmacy-personnel"):
        response.headers["Cache-Control"] = "private, no-store"
