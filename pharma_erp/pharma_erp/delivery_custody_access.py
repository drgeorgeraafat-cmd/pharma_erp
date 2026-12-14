"""Enforce the driver boundary before native document shares can grant access."""

import json

import frappe
from frappe import _
from frappe.core.doctype.file.file import File
from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice
from erpnext.stock.doctype.delivery_trip.delivery_trip import DeliveryTrip

from pharma_erp.pharma_erp.delivery_custody import (
    driver_only, employee_for_user, invoice_in_open_custody, trip_in_open_custody,
)

NAMED_DOCUMENTS = {"Sales Invoice", "Delivery Trip"}
CUSTODY_DOCUMENTS = NAMED_DOCUMENTS | {
    "Sales Invoice Item", "Sales Invoice Payment", "Delivery Stop", "Delivery Settlement",
    "Delivery Settlement Item", "Delivery Handover", "Delivery Handover Allocation",
    "Delivery Attempt", "Delivery Return Request",
}
DRIVER_API = "pharma_erp.pharma_erp.page.my_deliveries.my_deliveries."
DRIVER_METHODS = {
    "get_my_deliveries", "get_my_delivery_card_terminals", "start_my_delivery_trip",
    "return_my_delivery_trip", "update_my_delivery_status", "declare_my_delivery_collection",
    "get_my_partial_return_items", "request_my_partial_return", "request_my_customer_return",
    "mark_my_driver_returned", "request_my_add_on_return", "mark_my_returned_to_pharmacy",
}
NAMED_READS = {"frappe.client.get", "frappe.desk.form.load.getdoc"}
DESK_METADATA = "frappe.desk.form.load.getdoctype"
SINGLE_PDF = "frappe.utils.print_format.download_pdf"
FILE_DISCOVERY = {
    "frappe.core.api.file.get_files_in_folder", "frappe.core.api.file.get_files_by_search_text",
    "frappe.core.api.file.zip_files", "frappe.core.api.file.unzip_file",
    "frappe.utils.file_manager.add_attachments",
}


class CustodySalesInvoice(SalesInvoice):
    def has_permission(self, permtype="read", *, debug=False, user=None):
        from pharma_erp.pharma_erp.pos_shift_posting import mapping_can_read
        if mapping_can_read(self, permtype, user):
            return True
        if not self.flags.ignore_permissions and driver_only(user):
            if permtype != "read" or not invoice_in_open_custody(self, employee_for_user(user)):
                return False
        return super().has_permission(permtype, debug=debug, user=user)


class CustodyDeliveryTrip(DeliveryTrip):
    def has_permission(self, permtype="read", *, debug=False, user=None):
        if not self.flags.ignore_permissions and driver_only(user):
            if permtype != "read" or not trip_in_open_custody(self, employee_for_user(user)):
                return False
        return super().has_permission(permtype, debug=debug, user=user)


class CustodyFile(File):
    def _can_read_custody_attachment(self, user=None):
        if not driver_only(user):
            return True
        parent_type = self.get("attached_to_doctype")
        if parent_type in CUSTODY_DOCUMENTS:
            parent_name = self.get("attached_to_name")
            if parent_type not in NAMED_DOCUMENTS or not parent_name:
                return False
            try:
                return frappe.get_doc(parent_type, parent_name).has_permission("read", user=user)
            except frappe.DoesNotExistError:
                return False
        url = self.get("file_url")
        return not url or not frappe.db.exists(
            "File", {"file_url": url, "attached_to_doctype": ["in", sorted(CUSTODY_DOCUMENTS)]},
        )

    def has_permission(self, permtype="read", *, debug=False, user=None):
        if not self.flags.ignore_permissions and not self._can_read_custody_attachment(user):
            return False
        return super().has_permission(permtype, debug=debug, user=user)

    def is_downloadable(self):
        return self._can_read_custody_attachment() and super().is_downloadable()


def _sensitive_args(args):
    # Desk sends some list and search arguments as serialized JSON.
    text = json.dumps(dict(args), ensure_ascii=False, default=str).casefold()
    return any(doctype.casefold() in text for doctype in CUSTODY_DOCUMENTS)


def _deny():
    frappe.throw(_("Use My Deliveries to access your open delivery custody."), frappe.PermissionError)


def authorize_driver_request():
    """Limit generic discovery routes, which can OR explicit shares into their results."""
    request = getattr(frappe.local, "request", None)
    user = frappe.session.user
    if (not request or request.method == "OPTIONS"
            or not user or user in ("Guest", "Administrator") or not driver_only(user)):
        return

    args = frappe.form_dict or {}
    path = request.path.strip("/").split("/")
    if path[:1] == ["api"]:
        resource = path[2:] if path[1:2] in (["v1"], ["v2"]) else path[1:]
    else:
        resource = []
    if len(resource) >= 2 and resource[0] in {"resource", "document", "doctype", "method"}:
        if resource[1].casefold() == "file" or _sensitive_args({"doctype": resource[1]}):
            if resource[0] == "doctype" and resource[2:] == ["meta"] and request.method == "GET":
                return
            if (resource[0] not in {"resource", "document"} or len(resource) != 3
                    or request.method != "GET" or any(args.get(key) for key in ("run_method", "expand", "expand_links"))
                    or resource[1] not in (NAMED_DOCUMENTS | {"File"})):
                _deny()
            frappe.get_doc(resource[1], resource[2]).check_permission("read")
            return

    command = args.get("cmd") or (resource[1] if resource[:1] == ["method"] and len(resource) > 1 else "")
    if command.startswith(DRIVER_API) and command.removeprefix(DRIVER_API) in DRIVER_METHODS:
        return
    if (command.startswith(("pharma_erp.", "frappe.desk.query_report."))
            or command in FILE_DISCOVERY):
        _deny()

    if command in {"upload_file", "frappe.handler.upload_file"}:
        if args.get("method"):
            _deny()
        if args.get("library_file_name"):
            frappe.get_doc("File", args["library_file_name"]).check_permission("read")

    doctype = args.get("doctype")
    named_file = doctype == "File"
    if _sensitive_args(args) or named_file:
        single_print = path == ["printview"] or command == SINGLE_PDF
        if single_print:
            if doctype not in NAMED_DOCUMENTS or not args.get("name") or args.get("doc"):
                _deny()
            frappe.get_doc(doctype, args["name"]).check_permission("read")
        elif command in NAMED_READS and (doctype in NAMED_DOCUMENTS or named_file) and args.get("name"):
            frappe.get_doc(doctype, args["name"]).check_permission("read")
        elif command != DESK_METADATA:
            _deny()
