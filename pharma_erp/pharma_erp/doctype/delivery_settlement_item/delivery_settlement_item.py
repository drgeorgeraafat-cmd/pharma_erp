# Copyright (c) 2026, ZeePharaoh and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class DeliverySettlementItem(Document):
    def reject_direct_change(self):
        # Frappe persists child rows through the parent with db_insert/db_update.
        frappe.throw(_("Change custody members through their settlement."), frappe.PermissionError)

    before_insert = validate = before_update_after_submit = before_cancel = on_trash = reject_direct_change
