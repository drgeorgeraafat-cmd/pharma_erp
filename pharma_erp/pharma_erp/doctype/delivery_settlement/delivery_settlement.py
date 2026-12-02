# Copyright (c) 2026, ZeePharaoh and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, now

from pharma_erp.pharma_erp.shift_delivery_branch_integration import (
    validate_delivery_settlement_branch,
)


from pharma_erp.pharma_erp.delivery_custody import (
    OUTSIDE, assert_cycle_membership, driver_only, matches_cycle, physical_order,
    require_custody_write,
)

class DeliverySettlement(Document):
    def validate(self):
        require_custody_write()
        validate_delivery_settlement_branch(self)
        linked = assert_cycle_membership(self, for_update=True)
        if any(row.docstatus != 1 or not matches_cycle(row, self) for row in linked):
            frappe.throw(_("Delivery custody contains an order outside this cycle."))

    def before_submit(self):
        self._validate_final_settlement()

    def before_update_after_submit(self):
        frappe.throw(_("An approved custody cycle is immutable."), frappe.PermissionError)

    def before_cancel(self):
        frappe.throw(_("An approved custody cycle cannot be cancelled."))

    def on_trash(self):
        if self.docstatus == 1 or self.invoices or assert_cycle_membership(self, for_update=True):
            frappe.throw(_("Only an empty draft delivery custody cycle can be deleted."))

    def _validate_final_settlement(self):
        if self.settlement_status not in ("Settled", "Disputed"):
            frappe.throw(
                "لا يمكن اعتماد التسوية قبل تنفيذ التسوية النهائية."
            )

        difference = flt(self.final_difference)
        if abs(difference) > 0.01 and not self.difference_reason:
            frappe.throw(
                "يوجد فرق في التسوية. برجاء تسجيل سبب الفرق."
            )

        require_custody_write()
        members = assert_cycle_membership(self, for_update=True)
        if not members:
            frappe.throw(_("Approve only a custody cycle with assigned orders."))
        by_name = {row.name: row for row in members}
        for invoice in members:
            physical = physical_order(invoice, by_name)
            if invoice.get("custom_parent_delivery_invoice") and physical.name == invoice.name:
                frappe.throw(_("The add-on and its original order must belong to the same custody cycle."))
            if invoice.docstatus != 1 or not matches_cycle(invoice, self):
                frappe.throw(_("Invalid delivery custody member: {0}").format(invoice.name))
            if (invoice.custom_delivery_status not in {"Delivered", "Cancelled"}
                    or physical.custom_driver_return_status in OUTSIDE
                    or (invoice.custom_delivery_status == "Delivered"
                        and physical.custom_driver_return_status != "Returned to Pharmacy")):
                frappe.throw(_("The driver must finish and return order {0}.").format(invoice.name))
            if (invoice.custom_collection_verification_status == "Awaiting Confirmation"
                    or (flt(invoice.custom_driver_reported_collected_amount) > 0
                        and invoice.custom_collection_verification_status != "Confirmed")):
                frappe.throw(_("Review the collection for {0} before final approval.").format(invoice.name))
        open_requests = frappe.get_all(
            "Delivery Return Request",
            filters={"sales_invoice": ["in", [row.name for row in members]],
                     "status": ["not in", ["Partial Return Completed", "Full Return Completed", "Cancelled"]]},
            pluck="name", limit_page_length=1,
        )
        if open_requests:
            frappe.throw(_("Complete delivery return {0} before final approval.").format(open_requests[0]))

        self.settled_at = now()
        self.settled_by = frappe.session.user

@frappe.whitelist()
def get_delivery_settlement_data(delivery_boy=None, shift_reference=None, settlement_name=None):
    """Return an authorized snapshot of one persisted custody cycle."""
    if driver_only():
        frappe.throw(_("Delivery settlement history is restricted."), frappe.PermissionError)
    if not settlement_name:
        frappe.throw(_("Select an existing delivery custody cycle."))
    settlement = frappe.get_doc("Delivery Settlement", settlement_name)
    settlement.check_permission("read")
    if ((delivery_boy and settlement.delivery_boy != delivery_boy)
            or (shift_reference and settlement.shift_reference != shift_reference)):
        frappe.throw(_("The selected delivery custody cycle does not match the request."))
    return {
        "items": [row.as_dict() for row in settlement.invoices],
        "total_collected": settlement.total_collected_by_driver,
        "total_handed_over": settlement.total_handed_over,
        "paid_cash": settlement.paid_cash,
        "paid_non_cash": settlement.paid_visa,
        "handover_count": settlement.handover_count,
        "last_handover_at": settlement.last_handover_at,
    }
