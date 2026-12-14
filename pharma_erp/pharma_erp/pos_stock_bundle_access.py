"""Grant native POS bundle posting only for its validated Sales Invoice row."""

from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import SerialandBatchBundle

from pharma_erp.pharma_erp.pos_shift_posting import posting_can_write_bundle


class POSSerialAndBatchBundle(SerialandBatchBundle):
    def has_permission(self, permtype="read", *, debug=False, user=None):
        if posting_can_write_bundle(self, permtype, user):
            return True
        return super().has_permission(permtype, debug=debug, user=user)
