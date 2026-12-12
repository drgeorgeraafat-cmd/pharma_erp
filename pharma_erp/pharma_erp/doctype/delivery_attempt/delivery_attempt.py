# Copyright (c) 2026, ZeePharaoh and contributors
# For license information, please see license.txt

from frappe.model.document import Document

from pharma_erp.pharma_erp.driver_delivery_entitlement import (
    ATTEMPT_FIELDS, guard_attempt, guard_attempt_delete, guard_attempt_rename, omit_new_copy_evidence,
)


class DeliveryAttempt(Document):
    def as_dict(self, *args, **kwargs):
        return omit_new_copy_evidence(self, super().as_dict(*args, **kwargs), ATTEMPT_FIELDS)

    def before_validate(self):
        guard_attempt(self)

    def on_trash(self):
        guard_attempt_delete(self)

    def before_rename(self, old, new, merge=False):
        guard_attempt_rename(self)
