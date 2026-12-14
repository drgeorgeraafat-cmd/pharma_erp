"""Shared drawer authorization and transactional receipts for Pharmacy POS."""

from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import re

import frappe
from frappe import _
from frappe.permissions import get_allowed_docs_for_doctype, get_user_permissions
from frappe.utils import cint

POS_ROLES = {"POS User", "Sales User", "System Manager"}
RPC_PREFIX = "pharma_erp.pharma_erp.page.pharmacy_pos.api."
SHIFTS = "Pharmacy Shift Closing"
SERVICE = "Pharma ERP Pharmacy POS posting"
SHIFT_FIELDS = (
    "name", "company", "branch", "docstatus", "status", "end_time",
    "custom_shift_operational_status", "custom_sales_cutoff_at",
    "custom_cash_drawer", "cash_account",
)
DRAWER_FIELDS = ("name", "branch", "company", "enabled", "cash_account", "current_active_shift")
RETURN_SOURCE = ContextVar("pos_return_source", default=None)
POSTING_INVOICE = ContextVar("pos_posting_invoice", default=None)


def operator_allowed():
    return (
        frappe.session.user not in (None, "Guest")
        and bool(POS_ROLES.intersection(frappe.get_roles()))
    )


def require_operator():
    if not operator_allowed():
        frappe.throw(_("You are not authorized to operate Pharmacy POS."), frappe.PermissionError)
    return frappe.session.user


def authorize_request():
    """Protect the Desk route and POS RPC without changing native Finance access."""
    request = getattr(frappe.local, "request", None)
    if not request or request.method == "OPTIONS":
        return
    path = request.path.rstrip("/")
    arguments = frappe.form_dict
    method = arguments.get("cmd") or ""
    if path.startswith("/api/"):
        parts = path.split("/")
        if len(parts) >= 4 and parts[-2] == "method":
            method = parts[-1]
    if path in ("/app/pharmacy-pos", "/desk/pharmacy-pos"):
        if frappe.session.user != "Guest":  # the standard Desk login redirect handles Guest
            require_operator()
    elif (
        method.startswith(RPC_PREFIX) and method != RPC_PREFIX + "get_stock_source_label_data"
    ) or (method == "frappe.desk.desk_page.getpage" and arguments.get("name") == "pharmacy-pos"):
        require_operator()


def configure_desk(bootinfo):
    allowed = operator_allowed()
    bootinfo["pharmacy_pos_authorized"] = allowed
    if not allowed:
        (bootinfo.get("page_info") or {}).pop("pharmacy-pos", None)


def _check_scope(company, branch, warehouse=None, drawer=None):
    user = require_operator()
    permissions = get_user_permissions(user)
    for doctype, name in (
        ("Company", company), ("Branch", branch), ("Warehouse", warehouse), ("Cash Drawer", drawer),
    ):
        if not name:
            continue
        allowed = set(get_allowed_docs_for_doctype(permissions.get(doctype, []), "Sales Invoice"))
        if doctype == "Cash Drawer":
            shift_allowed = set(get_allowed_docs_for_doctype(
                permissions.get(doctype, []), SHIFTS,
            ))
            if shift_allowed:
                allowed = allowed & shift_allowed if allowed else shift_allowed
                if not allowed:
                    frappe.throw(_("There is no authorized Cash Drawer."), frappe.PermissionError)
        if allowed and name not in allowed:
            frappe.throw(_("Pharmacy POS scope is not authorized for {0}.").format(doctype), frappe.PermissionError)
        if user == "Administrator" or "System Manager" in frappe.get_roles():
            continue
        if not allowed and doctype == "Company":
            default = frappe.defaults.get_user_default("Company") or frappe.db.get_single_value(
                "Global Defaults", "default_company"
            )
            if name != default:
                frappe.throw(_("Select an authorized POS Company."), frappe.PermissionError)
        if not allowed and doctype == "Branch":
            profiles = frappe.get_all(
                "Pharmacy Branch Profile", filters={"company": company, "disabled": 0},
                pluck="branch", limit=2,
            )
            if profiles != [name]:
                frappe.throw(_("Assign a Branch scope before using Pharmacy POS."), frappe.PermissionError)


def _active(shift, drawer):
    return (
        shift and drawer
        and cint(drawer.enabled) and drawer.current_active_shift == shift.name
        and bool(drawer.cash_account) and drawer.cash_account == shift.cash_account
        and shift.custom_cash_drawer == drawer.name
        and shift.company == drawer.company and drawer.branch in (None, "", shift.branch)
        and cint(shift.docstatus) == 0 and shift.status == "Open"
        and shift.custom_shift_operational_status in (None, "", "Active")
        and not shift.end_time and not shift.custom_sales_cutoff_at
    )


def get_context(company, branch, warehouse, drawer=None):
    _check_scope(company, branch, warehouse, drawer)
    drawers = frappe.get_all(
        "Cash Drawer", filters={"company": company, "enabled": 1},
        fields=DRAWER_FIELDS, order_by="name",
    )
    choices = []
    for record in drawers:
        shift = frappe.db.get_value(SHIFTS, record.current_active_shift, SHIFT_FIELDS, as_dict=True) if record.current_active_shift else None
        if not _active(shift, record) or shift.branch != branch:
            continue
        try:
            _check_scope(company, branch, warehouse, record.name)
        except frappe.PermissionError:
            continue
        choices.append({"drawer": record.name, "shift": shift.name})
    selected = next((choice for choice in choices if choice["drawer"] == drawer), None)
    if not drawer and len(choices) == 1:
        selected = choices[0]
    return {
        "has_open_shift": cint(bool(selected)),
        "open_shift": selected["shift"] if selected else "",
        "cash_drawer": selected["drawer"] if selected else "",
        "drawer_choices": choices,
    }


def _authorized_context(data, scope):
    company, branch, warehouse = scope.company, scope.branch, scope.warehouse
    drawer_name = str(data.get("cash_drawer") or "")
    shift_name = str(data.get("expected_shift") or "")
    if not drawer_name or not shift_name:
        frappe.throw(_("Refresh Pharmacy POS and select an eligible shared drawer shift."))
    for field, canonical in (("company", company), ("branch", branch), ("warehouse", warehouse)):
        if data.get(field) and data[field] != canonical:
            frappe.throw(_("Pharmacy POS posting scope changed. Refresh the POS."), frappe.PermissionError)
    _check_scope(company, branch, warehouse, drawer_name)
    # Freeze and rollover take the same shift row lock before touching its drawer.
    shift = frappe.db.get_value(SHIFTS, shift_name, SHIFT_FIELDS, as_dict=True, for_update=True)
    if not shift or (shift.company, shift.branch, shift.custom_cash_drawer) != (company, branch, drawer_name):
        frappe.throw(_("The identified shift is outside the authorized POS scope."), frappe.PermissionError)
    drawer = frappe.db.get_value("Cash Drawer", drawer_name, DRAWER_FIELDS, as_dict=True, for_update=True)
    if not drawer or drawer.company != company or drawer.branch not in (None, "", branch):
        frappe.throw(_("The identified drawer is outside the authorized POS scope."), frappe.PermissionError)
    shift.warehouse = warehouse
    return shift, drawer


def run_posting(operation, data, scope, post, *, reference_doctype="Sales Invoice"):
    actor = require_operator()
    token = data.get("operation_id")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        frappe.throw(_("This POS request is missing its operation identity. Refresh the POS."))
    shift, drawer = _authorized_context(data, scope)
    key = sha256(f"{SERVICE}:{actor}:{token}".encode()).hexdigest()
    serialized = json.dumps([operation, data], sort_keys=True, separators=(",", ":"), allow_nan=False)
    fingerprint = sha256(serialized.encode()).hexdigest()
    stored = frappe.db.get_value(
        "Integration Request", key, ["integration_request_service", "data"],
        as_dict=True, for_update=True,
    )
    if stored:
        previous = frappe.parse_json(stored.data)
        if stored.integration_request_service != SERVICE or previous.get("fingerprint") != fingerprint:
            frappe.throw(_("This POS operation was already used with different values."))
        return previous["result"]
    if not _active(shift, drawer):
        frappe.throw(_("This drawer shift is no longer open. Refresh Pharmacy POS."))
    result = post(shift)
    reference = result.get("name") or result.get("payment_entry")
    if not result.get("success") or not reference:
        frappe.throw(_("Pharmacy POS did not produce a posted document or draft."))
    receipt = frappe.get_doc({
        "doctype": "Integration Request",
        "integration_request_service": SERVICE,
        "status": "Completed",
        "reference_doctype": reference_doctype,
        "reference_docname": reference,
        "data": frappe.as_json({
            "actor": actor, "shift": shift.name, "drawer": drawer.name, "operation": operation,
            "fingerprint": fingerprint, "result": result,
        }),
    })
    receipt.flags._name = key
    receipt.insert(ignore_permissions=True)
    # A locking read can be newer than a closer's repeatable-read snapshot.
    # Advance the shift revision within the same commit as cash, stock and receipt.
    frappe.db.set_value(SHIFTS, shift.name, "modified", frappe.utils.now_datetime())
    return result


def validate_tender(shift, mode, account):
    payment = frappe.db.get_value("Mode of Payment", mode, ["enabled", "type"], as_dict=True)
    if not payment or not payment.enabled or not account:
        frappe.throw(_("Select an enabled payment method with an account."))
    if (payment.type == "Cash") != (account == shift.cash_account):
        frappe.throw(_("The payment method and paying drawer account do not match."))


def allowed_customers():
    return get_allowed_docs_for_doctype(
        get_user_permissions(frappe.session.user).get("Customer", []), "Sales Invoice",
    )


def validate_customer(customer, *, require_enabled=True):
    filters = {"name": customer}
    if require_enabled:
        filters["disabled"] = 0
    if not frappe.db.exists("Customer", filters):
        frappe.throw(_("Select an available Customer."))
    allowed = allowed_customers()
    if allowed and customer not in allowed:
        frappe.throw(_("The Customer is outside your POS scope."), frappe.PermissionError)


def get_committed_sale(token):
    actor = require_operator()
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        frappe.throw(_("Invalid POS operation identity."))
    key = sha256(f"{SERVICE}:{actor}:{token}".encode()).hexdigest()
    stored = frappe.db.get_value(
        "Integration Request", {"name": key, "integration_request_service": SERVICE, "status": "Completed"},
        ["data", "reference_docname"], as_dict=True,
    )
    if not stored:
        return None
    prior = frappe.parse_json(stored.data)
    result = prior.get("result") or {}
    if prior.get("actor") != actor or not result.get("success") or result.get("name") != stored.reference_docname:
        return None
    invoice = frappe.db.get_value(
        "Sales Invoice", stored.reference_docname,
        ["name", "company", "customer", "docstatus", "custom_pharmacy_branch", "set_warehouse"],
        as_dict=True,
    )
    if not invoice or invoice.docstatus == 2:
        return None
    _check_scope(invoice.company, invoice.custom_pharmacy_branch, invoice.set_warehouse, prior.get("drawer"))
    validate_customer(invoice.customer, require_enabled=False)
    return {"name": invoice.name, "docstatus": invoice.docstatus}


def bind_invoice(doc, shift):
    if doc.doctype != "Sales Invoice" or doc.company != shift.company:
        frappe.throw(_("The POS transaction does not match its company."), frappe.PermissionError)
    if doc.get("custom_pharmacy_branch") not in (None, "", shift.branch):
        frappe.throw(_("The POS transaction does not match its branch."), frappe.PermissionError)
    if not doc.meta.has_field("custom_pharmacy_shift"):
        frappe.throw(_("The Pharmacy POS shift link is unavailable."))
    validate_customer(doc.customer)
    for row in doc.items:
        if row.warehouse and row.warehouse != shift.warehouse:
            frappe.throw(_("A POS item uses a different operational warehouse."), frappe.PermissionError)
    for row in doc.payments:
        validate_tender(shift, row.mode_of_payment, row.account)
    doc.custom_pharmacy_branch = shift.branch
    doc.custom_pharmacy_shift = shift.name


def map_linked_return(source_name, shift):
    from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

    source = frappe.get_doc("Sales Invoice", source_name)
    if source.docstatus != 1 or source.is_return or source.company != shift.company:
        frappe.throw(_("Select an eligible submitted POS sale."), frappe.PermissionError)
    if source.get("custom_pharmacy_branch") not in (None, "", shift.branch):
        frappe.throw(_("The original sale is outside this POS Branch."), frappe.PermissionError)
    validate_customer(source.customer)
    for row in source.items:
        if row.warehouse and row.warehouse != shift.warehouse:
            frappe.throw(_("The original sale is outside the authorized POS warehouse."), frappe.PermissionError)
    target = frappe.new_doc("Sales Invoice")
    target.flags.ignore_permissions = True
    access = RETURN_SOURCE.set((frappe.session.user, source.name))
    try:
        return make_sales_return(source.name, target_doc=target)
    finally:
        RETURN_SOURCE.reset(access)
        target.flags.ignore_permissions = False


def mapping_can_read(doc, permtype, user=None):
    return permtype == "read" and RETURN_SOURCE.get() == (user or frappe.session.user, doc.name)

@contextmanager
def submit_invoice_children(invoice):
    grant = POSTING_INVOICE.set((frappe.session.user, invoice))
    try:
        yield
    finally:
        POSTING_INVOICE.reset(grant)


def posting_can_write_bundle(bundle, permtype, user=None):
    posting = POSTING_INVOICE.get()
    if not posting or permtype not in {"create", "write", "submit", "read"}:
        return False
    actor, invoice = posting
    if (
        actor != (user or frappe.session.user) or not invoice.name
        or bundle.voucher_type != "Sales Invoice" or bundle.voucher_no != invoice.name
        or bundle.company != invoice.company
    ):
        return False
    return any(
        row.name == bundle.voucher_detail_no and row.item_code == bundle.item_code and row.warehouse == bundle.warehouse
        for row in [*invoice.items, *invoice.get("packed_items", [])]
    )
