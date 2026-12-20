"""Navigation discovery only. Each destination still enforces its own authorization."""

import json

import frappe
import frappe.sessions
from frappe.boot import get_allowed_pages, get_allowed_reports
from frappe.desk.desktop import get_workspace_sidebar_items
from frappe.desk.query_report import get_report_doc

from pharma_erp.appearance import can_manage, configure
from pharma_erp.home_catalog import QUICK_ACCESS, SECTIONS
from pharma_erp.home_navigation import staff_access
from pharma_erp.pharma_erp import (
    inventory_count_service, near_expiry_service, pos_shift_posting, shortage_core,
    slow_moving_dead_stock_service,
)
from pharma_erp.pharma_erp.branch_operational_integration import resolve_pos_context
from pharma_erp.pharma_erp.delivery_custody import driver_only
from pharma_erp.pharma_erp.page.delivery_management import delivery_management
from pharma_erp.pharma_erp.page.driver_delivery_summary import driver_delivery_summary
from pharma_erp.pharma_erp.page.my_deliveries import my_deliveries
from pharma_erp.pharma_erp.page.purchase_returns_management import purchase_returns_management
from pharma_erp.pharma_erp.page.supplier_running_account import supplier_running_account
from pharma_erp.pharma_erp.reporting_foundation import t4_live_report
from pharma_erp.pharma_erp.unified_stock_availability import _canonical_context
from pharma_erp.treasury_access import can_view_treasury

no_cache = 1


def checked(check, default=False):
    """Fail closed per entry. Never send a failed permission probe's messages to the page."""
    log = frappe.local.message_log
    offset = len(log)
    try:
        return check()
    except (frappe.PermissionError, PermissionError, frappe.DoesNotExistError, frappe.ValidationError, ValueError):
        return default
    except Exception as exc:
        # A broken optional destination must not publish its link or disrupt unrelated navigation.
        frappe.logger().warning("Home access check unavailable (%s)", type(exc).__name__)
        return default
    finally:
        del log[offset:]


def readable(*types):
    return all(frappe.has_permission(dt, "read", ignore_share_permissions=True) for dt in types)


def in_scope(key, profile):
    company, branch = profile.company, profile.branch
    if key == "drivers":
        return bool(driver_delivery_summary._scope({"company": company, "branch": branch}))
    if key == "shortages":
        return bool(shortage_core.scope_for(company, branch))
    if key == "availability":
        warehouse = _canonical_context(branch=branch, operational_role="Sales").warehouse
        return frappe.has_permission("Warehouse", "read", doc=warehouse, ignore_share_permissions=True)
    if key == "count":
        profiles = frappe.get_all("Pharmacy Warehouse Profile", filters={
            "company": company, "branch": branch, "physicality": "Physical", "disabled": 0,
        }, pluck="warehouse")
        return bool(profiles and frappe.get_list(
            "Warehouse", filters={"name": ["in", profiles]}, pluck="name", limit_page_length=1
        ))
    if key == "pos":
        context = resolve_pos_context(company=company, requested_branch=branch)
        pos_shift_posting._check_scope(company, branch, context["warehouse"])
        return True
    return False


def stock_access(service):
    service._require_read_access()
    company = service._default_company()
    return bool(company and any(
        service._visible_warehouse_profiles(company, branch=branch)
        for branch in service._visible_branch_names(company)
    ))


def page_access(key, scopes):
    if key in ("pos", "drivers", "shortages", "count"):
        if key == "pos" and not pos_shift_posting.operator_allowed():
            return False
        if key == "count" and not inventory_count_service.inventory_count_enabled():
            return False
        return any(checked(lambda: in_scope(key, p)) for p in scopes)
    if key == "expiry":
        return stock_access(near_expiry_service)
    if key == "slow":
        return stock_access(slow_moving_dead_stock_service)
    if key == "treasury":
        return can_view_treasury()
    if key == "profit":
        t4_live_report.authorize_live_request(
            t4_live_report.T4Request(t4_live_report.COMPANY, t4_live_report.BRANCH),
            allow_administrator=True,
        )
        return True
    required = {"orders": "Online Order", "requests": "Customer Product Request", "reservations": "Sales Order"}
    if key in required:
        return readable(required[key])
    if key == "purchases":
        # This module initializes translated labels, so load it only inside the site request.
        from pharma_erp.pharma_erp.page.purchase_invoice_management import purchase_invoice_management

        purchase_invoice_management._require_read_access()
        return True
    # These existing guards raise on denial and return None on success.
    guards = {
        "returns": purchase_returns_management._require_read,
        "supplier": supplier_running_account._require_read_access,
        "dispatch": delivery_management._validate_management_access,
        "mine": my_deliveries._validate_page_access,
        "shift": lambda: frappe.only_for("System Manager"),
    }
    if key not in guards:
        return False
    guards[key]()
    return True


def branch_scopes():
    companies = set(frappe.get_list("Company", pluck="name", limit_page_length=0))
    branches = set(frappe.get_list("Branch", pluck="name", limit_page_length=0))
    if not companies or not branches:
        return []
    return frappe.get_all("Pharmacy Branch Profile", fields=["company", "branch"], filters={
        "disabled": 0, "company": ["in", list(companies)], "branch": ["in", list(branches)],
    })


def navigation(locale):
    pages = checked(get_allowed_pages, {})
    driver = driver_only()
    reports = {} if driver else checked(get_allowed_reports, {})
    personnel = checked(lambda: readable("Employee", "User"))
    scopes = [] if driver else checked(branch_scopes, [])
    blocked = set(frappe.get_cached_doc("User", frappe.session.user).get_blocked_modules())

    def visible(link):
        if link.kind == "personnel":
            return personnel
        if driver and link.id != "mine":
            return False
        if link.kind == "settings":
            return can_manage()
        if link.kind == "master":
            if not readable(link.target):
                return False
            meta = frappe.get_meta(link.target)
            return (not meta.istable and not meta.issingle and not meta.get("is_virtual")
                    and meta.module not in blocked)
        if link.kind == "report":
            if link.target not in reports:
                return False
            doc = get_report_doc(link.target)
            if doc.module in blocked or not readable(doc.ref_doctype):
                return False
            if link.id == "review":
                return can_view_treasury()
            if link.id == "availability":
                return readable("Item", "Warehouse") and any(checked(lambda: in_scope(link.id, p)) for p in scopes)
            return True
        if link.kind != "page" or link.target not in pages:
            return False
        page = frappe.get_doc("Page", link.target)
        return page.module not in blocked and page.is_permitted() and page_access(link.id, scopes)

    sections, available = [], {}
    for group in SECTIONS:
        entries = []
        for link in group.links:
            if checked(lambda: visible(link)):
                entry = dict(id=link.id, label=getattr(link, locale), url=link.url(locale), icon=group.id)
                entries.append(entry)
                available[link.id] = entry
        if entries:
            sections.append(dict(id=group.id, label=getattr(group, locale), links=entries))
    return sections, [available[key] for key in QUICK_ACCESS if key in available][:4]


def get_context(context):
    context.no_cache = 1
    if not staff_access():
        raise frappe.PermissionError
    configure(context, frappe)
    context.groups, context.shortcuts = navigation(context.locale)
    if frappe.form_dict.get("desk_header") == "1":
        # Keep the fragment inside the same staff and per-destination checks as Home.
        context.desk_header = json.dumps({
            "brand": json.loads(context.brand_json),
            "paths": [link["url"] for group in context.groups for link in group["links"]
                      if link["url"].startswith("/app/")],
        }, ensure_ascii=False)
        return
    context.form_token = frappe.sessions.get_csrf_token()
    context.account = checked(account_name, "")
    context.branch = checked(own_branch, "")
    context.profile = checked(lambda: frappe.get_doc("Page", "user-profile").is_permitted())
    context.workspace = checked(lambda: any(
        p.name == "Pharmacy" and p.public and not p.is_hidden for p in get_workspace_sidebar_items()["pages"]
    ))

def account_name():
    name = frappe.db.get_value("User", frappe.session.user, "full_name")
    return name if name and "@" not in name else ""


def own_branch():
    if not readable("Employee", "Branch"):
        return ""
    rows = frappe.get_list("Employee", filters={"user_id": frappe.session.user, "status": "Active"},
                           fields=["branch"], limit_page_length=2)
    if len(rows) == 1 and rows[0].get("branch") and frappe.has_permission(
        "Branch", "read", doc=rows[0].branch, ignore_share_permissions=True
    ):
        return rows[0].branch
    return ""
