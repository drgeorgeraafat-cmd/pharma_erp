"""Fail-closed scope and Desk entry points for the A3-R1 reporting profile."""

from functools import wraps
import json
import re
from urllib.parse import unquote

import frappe
from frappe import _
from frappe.utils import cint
from werkzeug.exceptions import abort
from werkzeug.utils import redirect
from werkzeug.wrappers import Response

ROLE = "Pharmacy Stock Operator"
USER = "stock.test@cure.local"
READERS = {"Pharmacy Company Reader", "Pharmacy Branch Reader", "Pharmacy Warehouse Reader"}
COMPANY = "Cure"
BRANCH = "Main Branch"
STORES = "Stores - C"
WAREHOUSES = {
    STORES: ("Sales", "General", 1),
    "Recall Quarantine - C": ("Recall / Quarantine", "Quarantine", 0),
    "Returns With Supplier - C": ("Supplier Return", "Supplier Holding", 0),
    "Expired Drugs - C": ("Expired", "Expired", 0),
}
WSA = "Warehouse Sellable Availability"
NEAC = "near-expiry-action-center"
LANDING_PAGE = "/app/" + NEAC
LANDING_ALIASES = {"", "/app", "/desk", "/app/home", "/desk/home", "/login", "/pharmacy-account"}
P = "pharma_erp.pharma_erp."
WSA_SEARCH = P + "report.warehouse_sellable_availability.warehouse_sellable_availability.search_items"
NEAC_API = P + "page.near_expiry_action_center.near_expiry_action_center."
OPERATOR_API = P + "stock_operator_reports."
REPORT_API = "frappe.desk.query_report."
SEARCH = "frappe.desk.search.search_link"
ROUTE_HISTORY_PATH = "/api/method/frappe.desk.doctype.route_history.route_history.deferred_insert"


def deny():
    frappe.flags.disable_traceback = True
    frappe.throw(_("This operation is outside the authorized stock reporting scope."), frappe.PermissionError)


class ReportInputError(frappe.ValidationError):
    """A controlled operator-facing validation message."""


def quantity_boundary(method):
    @wraps(method)
    def safe(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except frappe.PermissionError:
            frappe.flags.disable_traceback = True
            frappe.local.message_log = []
            raise frappe.PermissionError(_("This operation is outside the authorized stock reporting scope.")) from None
        except ReportInputError as error:
            frappe.flags.disable_traceback = True
            frappe.local.message_log = []
            frappe.response["message"] = str(error)
            raise
        except Exception:
            frappe.flags.disable_traceback = True
            frappe.local.message_log = []
            raise frappe.ValidationError(_("Unable to load the scoped stock result. Check the filters and try again.")) from None
    return safe


def operator_profile():
    user = frappe.session.user
    return user not in ("Guest", "Administrator", None, "") and ROLE in frappe.get_roles()


def text_filter(value, default="", *, maximum=140):
    if value is None or value == "":
        return default
    if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value):
        deny()
    return value


def bounded_int(value, default, low, high):
    if value is None or value == "":
        return default
    if type(value) is int:
        number = value
    elif isinstance(value, str) and len(value) <= 6 and value.isascii() and value.isdecimal():
        number = int(value)
    else:
        deny()
    if not low <= number <= high:
        deny()
    return number


def company_branch(company=None, branch=None):
    if text_filter(company, COMPANY) != COMPANY or text_filter(branch, BRANCH) != BRANCH:
        deny()
    return COMPANY, BRANCH


def scope(company=None, branch=None, warehouse=None, *, sales=False):
    """Validate current named permissions and physical/canonical mappings on every read."""
    user = frappe.session.user
    roles = set(frappe.get_roles())
    if user != USER or roles - {"All", "Desk User", "Guest"} != READERS | {ROLE}:
        deny()
    company, branch = company_branch(company, branch)
    warehouse = text_filter(warehouse, STORES)
    if warehouse not in WAREHOUSES or (sales and warehouse != STORES):
        deny()
    exact = {(item.allow, item.for_value) for item in frappe.get_all(
        "User Permission",
        filters={"user": user, "apply_to_all_doctypes": 1, "hide_descendants": 1},
        fields=["allow", "for_value"], limit=8,
    )}
    expected = {("Company", COMPANY), ("Branch", BRANCH)} | {("Warehouse", w) for w in WAREHOUSES}
    if exact != expected or frappe.db.count("User Permission", {"user": user}) != len(expected):
        deny()
    profiles = frappe.get_all("Pharmacy Branch Profile",
        filters={"company": company, "branch": branch, "disabled": 0}, pluck="name", limit=2)
    if len(profiles) != 1:
        deny()
    operation, operational_class, sellable = WAREHOUSES[warehouse]
    mappings = frappe.get_all("Pharmacy Branch Warehouse Role",
        filters={"parent": profiles[0], "parenttype": "Pharmacy Branch Profile", "operational_role": operation},
        pluck="warehouse", limit=2)
    if mappings != [warehouse] or not frappe.db.exists("Pharmacy Warehouse Profile", {
        "warehouse": warehouse, "company": company, "branch": branch, "physicality": "Physical",
        "operational_class": operational_class, "is_sellable": sellable, "disabled": 0,
    }) or not frappe.db.exists("Warehouse", {
        "name": warehouse, "company": company, "disabled": 0, "is_group": 0,
    }):
        deny()
    return frappe._dict(company=company, branch=branch, warehouse=warehouse, operational_class=operational_class,
                        is_sellable=sellable, operation=operation)


def authorize_operator_request():
    """Apply a profile-only allowlist after authentication and before request dispatch."""
    request = getattr(frappe.local, "request", None)
    if not request or not operator_profile():
        return
    args = frappe.form_dict or {}
    path = request.path.rstrip("/")
    if (
        request.method in {"GET", "HEAD"}
        and path in LANDING_ALIASES
        and set(args) <= ({"redirect-to"} if path == "/login" else set())
    ):
        # The standard login page gives its redirect-to URL argument priority
        # over home_page. Redirect the portal/Desk entry without rendering it.
        response = redirect(LANDING_PAGE)
        response.headers["Cache-Control"] = "private, no-store"
        abort(response)
    if (request.method == "POST" and "Authorization" not in request.headers
            and frappe.local.login_manager.user == frappe.session.user):
        if request.path == "/api/method/frappe.sessions.clear" and not args:
            # This only refreshes the Desk caller's session and user cache.
            return
        if request.path == ROUTE_HISTORY_PATH and _is_wsa_route_history(args):
            # Desk queues this after opening WSA. Acknowledge it without calling
            # the native endpoint or recording the operator's route history.
            abort(Response('{"message":null}', mimetype="application/json"))
    validate_operator_request(request.path, request.method, args)
    if request.method == "POST" and (args.get("cmd") == "login" or request.path == "/api/method/login"):
        if frappe.response.get("message") == "Logged In":
            frappe.response.update(home_page=LANDING_PAGE, redirect_to=LANDING_PAGE)


def _is_wsa_route_history(args):
    payload = args.get("routes")
    if set(args) != {"routes"} or not isinstance(payload, str) or len(payload) > 2048:
        return False
    try:
        routes = json.loads(payload)
    except ValueError:
        return False
    if not isinstance(routes, list) or not 1 <= len(routes) <= 10:
        return False
    return all(
        isinstance(entry, dict)
        and set(entry) == {"route", "creation"}
        and entry["route"] == "query-report/" + WSA
        and isinstance(entry["creation"], str)
        and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", entry["creation"])
        for entry in routes
    )


def configure_operator_desk(bootinfo):
    if not operator_profile():
        return
    # Desk's Home link otherwise resolves to a Workspace and starts its RPCs.
    bootinfo.home_page = NEAC
    bootinfo.allowed_workspaces = []
    # Keep generic notification RPCs closed without triggering them at boot.
    if bootinfo.get("desk_settings"):
        bootinfo.desk_settings = frappe._dict(bootinfo.desk_settings, notifications=0)


def validate_operator_request(path, method, args):
    path = unquote(path).rstrip("/")
    if method == "OPTIONS":
        return
    if method not in {"GET", "POST", "HEAD"}:
        deny()
    legacy = args.get("cmd")
    if method == "POST" and (
        (legacy == "login" and path in ("", "/login", "/api/method/login"))
        or (not legacy and path == "/api/method/login")
    ):
        # The standard LoginManager has already authenticated this request.
        return
    if legacy and path not in ("", "/app"):
        deny()
    if legacy:
        command = text_filter(legacy)
    else:
        prefix = next((part for part in ("/api/method/", "/api/v1/method/", "/api/v2/method/") if path.startswith(part)), None)
        command = path[len(prefix):] if prefix else ""
    if not command:
        if method in {"GET", "HEAD"} and path in ("", "/app", "/desk", "/app/" + NEAC, "/desk/" + NEAC,
                "/app/query-report/" + WSA, "/desk/query-report/" + WSA, "/login"):
            return
        deny()
    if command in {OPERATOR_API + "get_detail", OPERATOR_API + "export",
                   NEAC_API + "get_bootstrap", NEAC_API + "get_action_center",
                   "frappe.auth.get_logged_user", "logout"}:
        return
    if command == "frappe.desk.form.load.getdoc" and args.get("doctype") == "Report" and args.get("name") == WSA:
        return
    if command == "frappe.desk.form.load.getdoctype":
        # PageView loads Page metadata before the script. QueryReport loads the
        # fixed report's Item metadata. Frappe sends with_parent=1 for both.
        if (
            method == "GET"
            and args.get("doctype") in ("Page", "Item")
            and args.get("with_parent") in (None, "", 0, "0", 1, "1")
            and set(args) <= {"cmd", "doctype", "with_parent", "cached_timestamp", "_"}
        ):
            text_filter(args.get("cached_timestamp"), maximum=40)
            return
    if command == "frappe.desk.desk_page.getpage" and args.get("name") in (NEAC, "query-report"):
        return
    if command in {REPORT_API + "get_script", REPORT_API + "run"} and args.get("report_name") == WSA:
        if set(args) <= {"cmd", "report_name", "filters", "ignore_prepared_report", "is_tree",
                         "parent_field", "are_default_filters", "_", "_lang"}:
            return
    if command == SEARCH:
        if set(args) <= {"cmd", "doctype", "txt", "query", "filters", "page_length", "searchfield",
                         "reference_doctype", "link_fieldname", "ignore_user_permissions", "_"}:
            if cint(args.get("ignore_user_permissions")):
                deny()
            if args.get("doctype") == "Item" and args.get("query") == WSA_SEARCH:
                return
            if args.get("doctype") == "Branch" and not args.get("query") and args.get("filters") in (None, "", "{}", {}):
                return
    deny()
