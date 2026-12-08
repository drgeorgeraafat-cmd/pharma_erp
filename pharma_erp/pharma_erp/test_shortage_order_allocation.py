import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from pharma_erp.pharma_erp import shortage_order_allocation as allocation
from pharma_erp.pharma_erp import shortage_purchase_order_events as events


class ShortageOrderAllocationTest(unittest.TestCase):
    def setUp(self):
        self.source = frappe._dict(material_request="MR-1", request_line="LINE-1", shortage="CASE-1",
            ordered_item="A", company="Cure", warehouse="Stores - C", stock_uom="Box",
            requested=Decimal("10.250000"), request_status=0,
            row=frappe._dict(uom="Box", conversion_factor=1, modified="2026-12-05 10:00:00"))
        self.lines = {self.source.request_line: self.source}
        self.order = frappe._dict(name="PO-LINE", parent="PO-1", material_request="MR-1",
            material_request_item="LINE-1", item_code="A", warehouse="Stores - C", company="Cure",
            supplier="Supplier A", uom="Carton", stock_uom="Box", qty="1.25", stock_qty="5",
            conversion_factor="4", docstatus=0)

    def states(self, rows, **options):
        with patch.object(allocation.frappe, "db", frappe._dict(sql=lambda *args, **kwargs: rows)):
            return allocation.allocation_states(self.lines, **options)["LINE-1"]

    def test_multi_supplier_allocation_in_stock_uom(self):
        submitted = frappe._dict(self.order, name="PO-LINE-2", parent="PO-2", docstatus=1,
            supplier="Supplier B", qty="0.75", stock_qty="3")
        cancelled = frappe._dict(self.order, name="PO-LINE-3", parent="PO-3", docstatus=2)
        ordinary = frappe._dict(self.order, name="ORDINARY-PO-LINE", parent="PO-4",
            material_request_item="LINE-2", native_request="MR-1", native_item="A")
        state = self.states([self.order, submitted, cancelled, ordinary])
        self.assertEqual((state.used, state.remaining), (Decimal("8"), Decimal("2.25")))
        self.assertEqual(state.revision, self.states([self.order, submitted, cancelled]).revision)
        self.assertNotEqual(state.revision, self.states([self.order, submitted]).revision)

    def test_edit_excludes_its_own_amount_but_keeps_the_review_revision(self):
        original = self.states([self.order])
        edit = self.states([self.order], exclude_order="PO-1")
        self.assertEqual(edit.remaining, Decimal("10.250000"))
        self.assertEqual(edit.revision, original.revision)

    def test_partial_receipt_invalidates_review_without_releasing_allocation(self):
        submitted = frappe._dict(self.order, docstatus=1, received_qty=0)
        initial = self.states([submitted])
        partial = self.states([frappe._dict(submitted, received_qty="0.25")])
        self.assertEqual(partial.remaining, initial.remaining)
        self.assertNotEqual(partial.revision, initial.revision)

    def test_review_breakdown_tracks_draft_submitted_and_current_order(self):
        submitted = frappe._dict(self.order, name="B", parent="PO-2", docstatus=1, qty=".75", stock_qty=3)
        cancelled = frappe._dict(self.order, name="C", parent="PO-3", docstatus=2)
        state = self.states([self.order, submitted, cancelled], current_order="PO-1")
        self.assertEqual((state.used, state.draft, state.submitted, state.current, state.remaining),
                         (Decimal(8), Decimal(5), Decimal(3), Decimal(5), Decimal("2.25")))

    def test_mixed_request_uses_exact_repeated_lines_and_keeps_incompatible_uoms(self):
        first = frappe._dict(name="LINE-1", item_code="A")
        repeated = frappe._dict(name="LINE-2", item_code="A", item_name="A", warehouse="Stores - C",
                                stock_uom="Box", stock_qty=7, uom="Box")
        different = frappe._dict(name="LINE-3", item_code="B", warehouse="Stores - C",
                                 stock_uom="Strip", stock_qty=2, uom="Strip")
        ordinary_po = frappe._dict(self.order, name="PO-L2", material_request_item="LINE-2",
                                   native_request="MR-1", native_item="A")
        request = SimpleNamespace(name="MR-1", company="Cure", items=[first, repeated, different])
        db = frappe._dict(sql=lambda *args, **kwargs: [self.order, ordinary_po])
        with (patch.object(frappe, "db", db), patch.object(frappe, "has_permission", return_value=True)):
            result = allocation.request_allocation_summary(request, self.lines)
        self.assertTrue(result["complete"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual([(line["line"], line["uom"], line["allocated"], line["remaining"]) for line in result["lines"]],
                         [("LINE-1", "Box", Decimal(5), Decimal("5.25")), ("LINE-2", "Box", Decimal(5), Decimal(2)),
                          ("LINE-3", "Strip", Decimal(0), Decimal(2))])

    def test_stale_partial_confirmation_rejected_even_with_enough_remaining(self):
        state = self.states([self.order])
        viewed = self.states([])
        self.assertGreaterEqual(state.remaining, Decimal(4))
        row = {"shortage_allocation_revision": viewed.revision, "qty": 4}
        db = frappe._dict(get_value=lambda *args, **kwargs: None)
        with (patch.object(allocation.frappe, "db", db),
              patch.object(allocation.frappe, "session", frappe._dict(user="buyer")),
              patch.object(allocation, "allocation_states", return_value={"LINE-1": state}),
              patch.object(allocation, "changed", side_effect=allocation.PurchaseRequestChanged)):
            with self.assertRaises(allocation.PurchaseRequestChanged):
                allocation.validate_draft({"shortage_order_token": "a" * 32}, [(row, self.source)])

    def test_missing_native_child_identity_fails_closed(self):
        ambiguous = frappe._dict(self.order, material_request_item=None, native_request=None, native_item=None)
        with (patch.object(allocation, "_", side_effect=lambda message: message),
              patch.object(allocation.frappe, "throw", side_effect=frappe.ValidationError)):
            with self.assertRaises(frappe.ValidationError):
                self.states([ambiguous])

    def test_proposed_alternate_uom_uses_verified_item_conversion(self):
        row = {"uom": "Carton", "qty": "0.5625", "conversion_factor": 4}
        db = frappe._dict(get_value=lambda *args, **kwargs: 4)
        with patch.object(allocation.frappe, "db", db):
            self.assertEqual(allocation._proposed_quantity(row, self.source), Decimal("2.25"))
        self.assertEqual(row["material_request_item"], "LINE-1")


class MandatoryPurchaseOrderReviewTest(unittest.TestCase):
    def setUp(self):
        self.sources = {"LINE-1": frappe._dict(request_status=1)}
        self.review = {"LINE-1": "current-revision"}
        self.row = frappe._dict(name="PO-ITEM", material_request_item="LINE-1")
        self.before = SimpleNamespace(name="PO-1", items=[self.row], modified="current-version")
        self.flags = frappe._dict()

        def reject(message=None):
            raise allocation.PurchaseRequestChanged(message)

        self.enterContext(patch.multiple(events, _check_references=lambda *args, **kwargs: None,
            _check_lineage=lambda *args, **kwargs: None, _check_child_ownership=lambda *args: None,
            _sources=lambda *args, **kwargs: (self.sources, {})))
        self.enterContext(patch.multiple(allocation, changed=reject,
            document_quantities=lambda *args, **kwargs: {"LINE-1": Decimal("4")},
            allocation_states=lambda *args, **kwargs: {"LINE-1": frappe._dict(revision="current-revision")},
            check_capacity=lambda *args: None))
        self.enterContext(patch.object(events.frappe, "flags", self.flags))
        self.enterContext(patch.object(events, "_", lambda message: message))
        self.enterContext(patch.object(allocation, "_", lambda message: message))

    def order(self, **fields):
        return SimpleNamespace(items=[self.row], amended_from=None, get=fields.get)

    def test_protected_creation_requires_current_review_without_request_context(self):
        for review in (None, {"LINE-1": "stale"}):
            with self.subTest(review=review), self.assertRaises(allocation.PurchaseRequestChanged):
                events._validate(self.order(shortage_order_review=review), None)
        protected, proposed = events._validate(self.order(shortage_order_review=self.review), None)
        self.assertEqual((protected, proposed), (self.sources, {"LINE-1": Decimal("4")}))

    def test_existing_edit_requires_its_own_current_version_with_a_current_source_review(self):
        for version in (None, "old-version"):
            with self.subTest(version=version), self.assertRaises(allocation.PurchaseRequestChanged):
                events._validate(self.order(shortage_order_review=self.review,
                    shortage_order_review_modified=version), self.before)
        protected, proposed = events._validate(self.order(shortage_order_review=self.review,
            shortage_order_review_modified=self.before.modified), self.before)
        self.assertEqual((protected, proposed), (self.sources, {"LINE-1": Decimal("4")}))

    def test_csv_guidance_applies_to_protected_purchases_only(self):
        self.flags.in_import = True
        with self.assertRaisesRegex(allocation.PurchaseRequestChanged, "CSV Data Import cannot review"):
            events._validate(self.order(), None)
        self.sources = {}
        self.assertEqual(events._validate(self.order(), None), ({}, {}))
