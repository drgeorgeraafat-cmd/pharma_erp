# Copyright (c) 2026, ZeePharaoh and contributors
# For license information, please see license.txt

from frappe.model.document import Document

from pharma_erp.pharma_erp.branch_operational_integration import resolve_role_context
from pharma_erp.pharma_erp.branch_warehouse_foundation import get_branch_profile
from pharma_erp.pharma_erp.driver_delivery_entitlement import (
    ZONE_FIELDS, guard_zone, guard_zone_delete, guard_zone_rename, omit_new_copy_evidence, tariff_form_available,
)


class DeliveryZone(Document):
    def as_dict(self, *args, **kwargs):
        return omit_new_copy_evidence(self, super().as_dict(*args, **kwargs), ZONE_FIELDS)

    def validate(self):
        profile = get_branch_profile(self.branch, require_enabled=True)
        context = resolve_role_context(
            company=profile.company,
            role="Online Fulfilment",
            requested_branch=self.branch,
            submitted_warehouse=self.warehouse,
        )
        self.branch = context["branch"]
        self.warehouse = context["warehouse"]
        guard_zone(self)

    def onload(self):
        if tariff_form_available(self):
            self.set_onload("driver_tariff_administration", True)

    def on_trash(self):
        guard_zone_delete(self)

    def before_rename(self, old, new, merge=False):
        guard_zone_rename(self)
