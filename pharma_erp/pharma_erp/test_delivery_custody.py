"""Isolated custody contract tests. These tests never connect to a site."""

from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from werkzeug.local import release_local

import frappe

from pharma_erp.pharma_erp import delivery_custody as custody
from pharma_erp.pharma_erp import delivery_custody_access as access
from pharma_erp.pharma_erp import delivery_collection as collections
from pharma_erp import hooks
from pharma_erp.pharma_erp import delivery_trip as trips
from pharma_erp.pharma_erp import payment_card_management as cash
from pharma_erp.pharma_erp.doctype.delivery_settlement import delivery_settlement as settlement_controller


SHIFT = frappe._dict(name="SHIFT-TEST", company="Cure", branch="Main Branch")
DRIVER = "DRIVER-A"
FOREIGN = "DRIVER-B"
TOKEN = "a" * 32


def invoice(name="COD", employee=DRIVER, cycle="CYCLE", **fields):
    row = frappe._dict(
        name=name, docstatus=1, company=SHIFT.company, custom_pharmacy_branch=SHIFT.branch,
        custom_delivery_boy=employee, custom_delivery_shift=SHIFT.name, custom_order_type="Home Delivery",
        custom_delivery_status="Delivered", custom_driver_return_status="Returned to Pharmacy",
        custom_collection_verification_status="Confirmed", custom_delivery_settlement=cycle,
        customer_name="Fixture",
    )
    row.update(fields)
    return row


def open_cycle(name="CYCLE", **fields):
    row = frappe._dict(
        name=name, docstatus=0, settlement_status="Open", branch=SHIFT.branch,
        delivery_boy=DRIVER, shift_reference=SHIFT.name,
    )
    row.update(fields)
    return row


def source(invoice_name, amount):
    return frappe._dict(
        sales_invoice=invoice_name, payment_source_key=invoice_name,
        payment_entry="PAY-" + invoice_name, original_amount=amount, delivery_boy=DRIVER,
        sales_shift=SHIFT.name, delivery_shift=SHIFT.name,
    )


class CustodyContractTest(TestCase):
    def setUp(self):
        frappe.local.flags = frappe._dict()
        frappe.local.session = frappe._dict(user="driver@example.invalid")
        frappe.local.form_dict = frappe._dict()
        self.addCleanup(release_local, frappe.local)
        for target, value in (("frappe.translate.get_all_translations", {}),
                              ("frappe.get_system_settings", None)):
            context = patch(target, return_value=value)
            context.start()
            self.addCleanup(context.stop)

    def test_open_custody_is_independent_of_calendar_and_foreign_driver(self):
        order = invoice(custom_delivery_time=datetime(2026, 12, 1, 23, 55))
        active = open_cycle(settlement_status="Partial Handover")
        with (patch.object(custody, "invoice_cycle", return_value=active),
              patch.object(custody, "has_membership", return_value=True),
              patch.object(frappe, "db", SimpleNamespace(get_value=MagicMock(return_value=SHIFT)))):
            for now in (datetime(2026, 12, 1, 23, 59), datetime(2026, 12, 2, 0, 1)):
                with patch.object(custody, "now_datetime", return_value=now):
                    self.assertTrue(custody.invoice_in_open_custody(order, DRIVER))
                    self.assertFalse(custody.invoice_in_open_custody(order, FOREIGN))
            active.docstatus = 1
            active.settlement_status = "Settled"
            self.assertFalse(custody.invoice_in_open_custody(order, DRIVER))

    def test_ambiguous_unlinked_order_is_denied(self):
        self.assertFalse(custody.invoice_in_open_custody(invoice(cycle=None), DRIVER))

    def test_trip_checks_every_stop_and_reports_no_foreign_or_closed_payload(self):
        trip = frappe._dict(employee=DRIVER, docstatus=1, company=SHIFT.company, custom_shift_reference=SHIFT.name,
                           delivery_stops=[frappe._dict(custom_parent_delivery_invoice="COD"),
                                           frappe._dict(custom_parent_delivery_invoice="PREPAID")])
        with (patch.object(frappe, "get_doc", side_effect=lambda _, name, **kwargs: invoice(name)),
              patch.object(custody, "invoice_in_open_custody", side_effect=[True, False])):
            self.assertFalse(custody.trip_in_open_custody(trip, DRIVER))
        with (patch.object(frappe, "get_doc", side_effect=lambda _, name, **kwargs: invoice(name)),
              patch.object(custody, "invoice_in_open_custody", return_value=True)):
            self.assertTrue(custody.trip_in_open_custody(trip, DRIVER))
            self.assertFalse(custody.trip_in_open_custody(trip, FOREIGN))

    def test_explicit_share_cannot_open_a_closed_trip(self):
        doc = object.__new__(access.CustodyDeliveryTrip)
        doc.flags = frappe._dict()
        with (patch.object(access, "driver_only", return_value=True),
              patch.object(access, "employee_for_user", return_value=DRIVER),
              patch.object(access, "trip_in_open_custody", return_value=False),
              patch.object(access.DeliveryTrip, "has_permission", return_value=True) as native):
            self.assertFalse(doc.has_permission("read"))
            native.assert_not_called()

    def test_open_cycle_selection_uses_current_reads_and_rejects_duplicates(self):
        rows = MagicMock(side_effect=[["FIRST"], ["SECOND"], ["THIRD"], ["THIRD", "DUPLICATE"]])
        with (patch.object(frappe, "db", SimpleNamespace(get_values=rows)),
              patch.object(frappe, "get_doc", side_effect=lambda _, name, **kwargs: open_cycle(name)),
              patch.object(frappe, "throw", side_effect=frappe.ValidationError)):
            for name in ("FIRST", "SECOND", "THIRD"):
                self.assertEqual(custody.open_cycle(SHIFT, DRIVER).name, name)
            with self.assertRaises(frappe.ValidationError):
                custody.open_cycle(SHIFT, DRIVER)
            self.assertTrue(all(call.kwargs["for_update"] for call in rows.call_args_list))
            self.assertTrue(all(call.kwargs["filters"]["docstatus"] == 0 for call in rows.call_args_list))

    def test_assignment_and_handover_share_the_operational_row_lock(self):
        shift_row = SHIFT.copy()
        shift_row.update(docstatus=0, status="Open", end_time=None)
        get_value = MagicMock(return_value=frappe._dict(shift_row))
        with patch.object(frappe, "db", SimpleNamespace(get_value=get_value)):
            custody.lock_shift(SHIFT.name)
            cash.lock_shift(SHIFT.name, allow_review=True)
        self.assertEqual(get_value.call_count, 2)
        for request in get_value.call_args_list:
            self.assertEqual(request.args[:2], ("Pharmacy Shift Closing", SHIFT.name))
            self.assertTrue(request.kwargs["for_update"])

    def test_reassignment_moves_open_membership_and_rejects_closed_membership(self):
        order = MagicMock()
        order.docstatus = 1
        order.company = SHIFT.company
        order.name = "READY"
        order.customer_name = "Fixture"
        order.get.side_effect = invoice(employee=FOREIGN, custom_delivery_status="Ready for Delivery").get
        old = open_cycle()
        new = MagicMock(name="replacement-cycle")
        new.name = "NEW"
        with (patch.object(custody, "lock_shift", return_value=SHIFT),
              patch.object(custody, "require_eligible_driver"),
              patch.object(custody, "invoice_cycle", return_value=old),
              patch.object(custody, "has_membership", return_value=True),
              patch.object(custody, "assert_cycle_membership"),
              patch.object(frappe, "db", SimpleNamespace(exists=lambda *args: None, set_value=MagicMock())),
              patch.object(custody, "open_cycle", return_value=new),
              patch.object(custody, "detach_invoice") as detach,
              patch.object(frappe, "throw", side_effect=frappe.ValidationError)):
            custody.assign_invoice(order)
            detach.assert_called_once_with(order, old)
            new.append.assert_called_once_with("invoices", {"invoice_number": "READY", "customer_name": "Fixture"})
            order.set.assert_called_once_with(custody.SETTLEMENT_FIELD, "NEW")
            old.docstatus = 1
            with self.assertRaises(frappe.ValidationError):
                custody.assign_invoice(order)

    def test_partial_cash_coverage_never_removes_mixed_membership(self):
        cycle = open_cycle(invoices=[frappe._dict(invoice_number=name)
                                    for name in ("COD", "COD2", "PREPAID")])
        paid = frappe._dict(payment_source_key="COD", amount=110)
        for allocations, expected in (([paid], [0, 62]),
                                      ([paid, frappe._dict(payment_source_key="COD2", amount=20)], [0, 42])):
            with (patch.object(cash, "_all_delivery_cash_rows",
                               return_value=[source("COD", 110), source("COD2", 62)]) as get_sources,
                  patch.object(cash, "_submitted_handover_allocations", return_value=allocations)):
                result = cash._custody_cash_rows(cycle, for_update=True)
                self.assertEqual([row.remaining_amount for row in result], expected)
                self.assertEqual([row.invoice_number for row in cycle.invoices], ["COD", "COD2", "PREPAID"])
                self.assertTrue(get_sources.call_args.kwargs["for_update"])

    def test_shortage_allocates_only_remaining_cash_in_the_current_cycle(self):
        row = source("NEW-COD", 110)
        row.remaining_amount = 110
        entries = cash._build_delivery_allocations([row], 100, 10, SHIFT.name)
        self.assertEqual([(x["sales_invoice"], x["allocation_type"], x["amount"]) for x in entries],
                         [("NEW-COD", "Cash Handover", 100), ("NEW-COD", "Shortage", 10)])
        self.assertEqual(row.remaining_amount, 0)

    def test_final_validation_uses_members_and_add_on_inherits_physical_return(self):
        cycle = open_cycle(settlement_status="Settled", final_difference=0)
        cycle.invoices = [frappe._dict(invoice_number=name) for name in ("STANDALONE", "ADDON")]
        parent = invoice("STANDALONE")
        add_on = invoice("ADDON", custom_parent_delivery_invoice=parent.name,
                         custom_driver_return_status=None)
        with (custody.custody_write(),
              patch.object(settlement_controller, "assert_cycle_membership", return_value=[parent, add_on]) as members,
              patch.object(frappe, "get_all", return_value=[]),
              patch.object(settlement_controller, "now", return_value="2026-12-02 00:10:00")):
            settlement_controller.DeliverySettlement._validate_final_settlement(cycle)
        members.assert_called_once_with(cycle, for_update=True)
        self.assertEqual(cycle.settled_at, "2026-12-02 00:10:00")

    def test_pending_return_blocks_final_approval(self):
        cycle = open_cycle(settlement_status="Settled", final_difference=0,
                           invoices=[frappe._dict(invoice_number="RETURN")])
        returned = invoice("RETURN", custom_delivery_status="Returned to Pharmacy")
        with (custody.custody_write(),
              patch.object(settlement_controller, "assert_cycle_membership", return_value=[returned]),
              patch.object(frappe, "throw", side_effect=frappe.ValidationError)):
            with self.assertRaises(frappe.ValidationError):
                settlement_controller.DeliverySettlement._validate_final_settlement(cycle)
        returned.custom_delivery_status = "Delivered"
        with (custody.custody_write(),
              patch.object(settlement_controller, "assert_cycle_membership", return_value=[returned]),
              patch.object(frappe, "get_all", return_value=["RETURN-REQUEST"]),
              patch.object(frappe, "throw", side_effect=frappe.ValidationError)):
            with self.assertRaises(frappe.ValidationError):
                settlement_controller.DeliverySettlement._validate_final_settlement(cycle)

    def _post(self, cycle, amount, summary=None, previous=None, handover_type="Final Settlement"):
        db = SimpleNamespace(get_value=MagicMock(return_value=previous), commit=MagicMock())
        with (patch.object(frappe, "db", db),
              patch.object(frappe, "get_doc", return_value=cycle),
              patch.object(frappe, "new_doc") as new_doc,
              patch.object(frappe, "only_for"),
              patch.object(cash, "lock_shift", return_value=SHIFT) as lock,
              patch.object(cash, "open_cycle", return_value=cycle),
              patch.object(cash, "_custody_cash_summary", return_value=summary),
              patch.object(cash, "assert_cycle_membership"),
              patch.object(cash, "_has_field", return_value=False),
              patch.object(cash, "driver_outside_orders", return_value=[]),
              patch.object(cash, "_refresh_payment_entry_collection_shifts") as refresh):
            try:
                return cash.submit_delivery_handover(
                    SHIFT.name, DRIVER, handover_type, amount, settlement_name=cycle.name, request_id=TOKEN,
                ), new_doc
            finally:
                db.commit.assert_not_called()
                lock.assert_called_once_with(SHIFT.name, allow_review=True)
                if cycle.submit.side_effect:
                    refresh.assert_not_called()

    def _editable_cycle(self):
        return open_cycle(invoices=[frappe._dict(invoice_number="PREPAID")], flags=frappe._dict(),
                          save=MagicMock(), submit=MagicMock())

    def test_prepaid_zero_cash_closure_creates_no_handover_or_financial_document(self):
        cycle = self._editable_cycle()
        summary = frappe._dict(
            can_receive_handover=True, can_finalize=True, remaining_amount=0, cash_sources=[],
            handed_over_amount=0, expected_amount=0, handover_count=0, last_handover_at=None,
        )
        result, new_doc = self._post(cycle, 0, summary)
        new_doc.assert_not_called()
        cycle.submit.assert_called_once()
        self.assertIsNone(result["handover"])
        self.assertEqual(result["settlement_status"], "Settled")
        cycle.docstatus = 1
        result, new_doc = self._post(cycle, 0)
        self.assertIsNone(result["handover"])
        new_doc.assert_not_called()

    def test_full_partial_handover_then_zero_final_and_retry(self):
        cycle = self._editable_cycle()
        cycle.invoices[0].invoice_number = "COD"
        row = source("COD", 172)
        row.remaining_amount = 172
        summary = frappe._dict(
            can_receive_handover=True, can_finalize=True, remaining_amount=172, cash_sources=[row],
            handed_over_amount=0, expected_amount=172, handover_count=0, last_handover_at=None,
        )
        self._post(cycle, 172, summary, handover_type="Partial Handover")
        cycle.submit.assert_not_called()
        self.assertEqual(cycle.remaining_with_driver, 0)
        self.assertEqual(cycle.settlement_status, "Partial Handover")
        summary.update(remaining_amount=0, handed_over_amount=172, handover_count=1)
        approved, created = self._post(cycle, 0, summary)
        created.assert_not_called()
        self.assertEqual(approved["expected_amount"], 172)
        cycle.docstatus = 1
        retried, created = self._post(cycle, 0)
        self.assertEqual(approved, retried)
        created.assert_not_called()
        cycle.submit.assert_called_once()

    def test_submitted_updates_invoke_the_real_frappe_lifecycle_guard(self):
        cycle = object.__new__(settlement_controller.DeliverySettlement)
        cycle.flags = frappe._dict()
        cycle._action = "update_after_submit"
        # Run the installed Document dispatch, without a site or a database write.
        with (patch.object(type(cycle), "reset_seen"),
              patch.object(type(cycle), "run_method", side_effect=lambda method: getattr(cycle, method)()) as dispatch,
              patch.object(frappe, "throw", side_effect=frappe.PermissionError)):
            with self.assertRaises(frappe.PermissionError):
                cycle.run_before_save_methods()
        dispatch.assert_called_once_with("before_update_after_submit")

    def test_direct_invoice_link_updates_and_duplicate_membership_fail_closed(self):
        original = invoice()
        changed = invoice(cycle="OTHER-CYCLE")
        changed.get_doc_before_save = lambda: original
        with patch.object(frappe, "throw", side_effect=frappe.PermissionError):
            with self.assertRaises(frappe.PermissionError):
                custody.guard_invoice_membership(changed)
        cycle = open_cycle(invoices=[frappe._dict(invoice_number=original.name)] * 2)
        with (patch.object(custody, "cycle_invoices", return_value=[original]),
              patch.object(frappe, "throw", side_effect=frappe.ValidationError)):
            with self.assertRaises(frappe.ValidationError):
                custody.assert_cycle_membership(cycle)
        with patch.object(frappe, "db", SimpleNamespace(
            get_values=MagicMock(return_value=["CYCLE", "OTHER-CYCLE"]),
        )):
            self.assertFalse(custody.has_membership(original.name, "CYCLE"))

    def test_payment_header_requires_full_same_shift_coverage_for_each_reference(self):
        refs = [frappe._dict(name="PARENT", allocated_amount=110),
                frappe._dict(name="ADDON", allocated_amount=62)]
        sources = [frappe._dict(payment_source_key=f"PE::{r.name}", original_amount=r.allocated_amount)
                   for r in refs]
        parent = frappe._dict(payment_source_key="PE::PARENT", amount=110, collection_shift=SHIFT.name)
        add_on = frappe._dict(payment_source_key="PE::ADDON", amount=62, collection_shift=SHIFT.name)
        self.assertEqual(cash._payment_collection_shift(refs, sources, [parent]), "")
        self.assertEqual(cash._payment_collection_shift(refs, sources[:1], [parent]), "")
        self.assertEqual(cash._payment_collection_shift(refs, sources, [parent, add_on]), SHIFT.name)
        add_on.collection_shift = "OTHER-SHIFT"
        self.assertEqual(cash._payment_collection_shift(refs, sources, [parent, add_on]), "")
        parent.amount, add_on.amount, add_on.collection_shift = 100, 72, SHIFT.name
        self.assertEqual(cash._payment_collection_shift(refs, sources, [parent, add_on]), "")

    def test_collection_includes_open_add_on_and_rejects_stale_add_on(self):
        parent = invoice("PARENT")
        child = invoice("ADDON", custom_parent_delivery_invoice=parent.name)
        db = SimpleNamespace(get_values=MagicMock(return_value=[child.name]))
        with (patch.object(frappe, "db", db),
              patch.object(frappe, "get_doc", return_value=child),
              patch.object(custody, "require_driver_invoice") as require):
            self.assertEqual(collections.get_custody_collection_invoices(parent), [parent, child])
            require.assert_any_call(child, DRIVER, for_update=True)

            def deny_foreign(member, employee, **kwargs):
                if member.name == child.name:
                    raise frappe.PermissionError

            require.side_effect = deny_foreign
            with self.assertRaises(frappe.PermissionError):
                collections.get_custody_collection_invoices(parent)

    def test_direct_reassignment_of_an_assigned_invoice_requires_the_dispatch_workflow(self):
        original = invoice()
        changed = invoice(employee=FOREIGN)
        changed.get_doc_before_save = lambda: original
        with patch.object(frappe, "throw", side_effect=frappe.PermissionError):
            with self.assertRaises(frappe.PermissionError):
                custody.guard_invoice_membership(changed)

    def test_non_cash_collection_requires_verification_before_zero_cash_approval(self):
        current = open_cycle(settlement_status="Settled", final_difference=0,
                             invoices=[frappe._dict(invoice_number="CARD")])
        card = invoice("CARD", custom_driver_reported_collected_amount=172,
                       custom_collection_verification_status="Awaiting Confirmation")
        with (custody.custody_write(),
              patch.object(settlement_controller, "assert_cycle_membership", return_value=[card]),
              patch.object(frappe, "get_all", return_value=[]),
              patch.object(settlement_controller, "now", return_value="2026-12-02 00:10:00"),
              patch.object(frappe, "throw", side_effect=frappe.ValidationError)):
            with self.assertRaises(frappe.ValidationError):
                settlement_controller.DeliverySettlement._validate_final_settlement(current)
            card.custom_collection_verification_status = "Confirmed"
            settlement_controller.DeliverySettlement._validate_final_settlement(current)
        self.assertEqual(current.settled_at, "2026-12-02 00:10:00")

    def test_framework_resolves_the_configured_override_classes(self):
        from frappe.model.base_document import import_controller

        schema = SimpleNamespace(get_value=MagicMock(return_value=frappe._dict(custom=0)))
        with (patch.object(frappe, "db", schema),
              patch.object(frappe, "get_hooks", return_value={
                  name: [path] for name, path in hooks.override_doctype_class.items()
              })):
            for doctype, cls in [("Sales Invoice", access.CustodySalesInvoice),
                                 ("Delivery Trip", access.CustodyDeliveryTrip),
                                 ("File", access.CustodyFile)]:
                self.assertIs(import_controller(doctype), cls)

    def test_framework_auth_hook_runs_after_api_key_authentication(self):
        from frappe import auth

        def identify(_):
            frappe.session.user = "driver@example.invalid"

        frappe.session.user = "Guest"
        frappe.local.request = SimpleNamespace(path="/api/v2/document/Sales Invoice", method="GET")
        with (patch.object(frappe, "get_request_header", return_value="token placeholder"),
              patch.object(auth, "validate_oauth"),
              patch.object(auth, "validate_auth_via_api_keys", side_effect=identify),
              patch.object(frappe, "get_hooks", return_value=hooks.auth_hooks),
              patch.object(frappe, "get_installed_apps", return_value=["pharma_erp"]),
              patch.object(frappe, "get_roles", return_value=["Delivery", "Desk User"]),
              patch.object(access, "_deny", side_effect=frappe.PermissionError)):
            with self.assertRaises(frappe.PermissionError):
                auth.validate_auth()

    def test_closed_attachment_denied_even_if_owned_or_shared(self):
        proof = object.__new__(access.CustodyFile)
        proof.flags = frappe._dict()
        proof.attached_to_doctype = "Sales Invoice"
        proof.attached_to_name = "CLOSED"
        with (patch.object(access, "driver_only", return_value=True),
              patch.object(frappe, "get_doc", return_value=SimpleNamespace(has_permission=lambda *a, **k: False)),
              patch.object(access.File, "is_downloadable", return_value=True) as native):
            self.assertFalse(proof.is_downloadable())
            native.assert_not_called()

    def test_driver_proof_linking_requires_a_private_upload_owned_by_the_driver(self):
        proof = frappe._dict(name="FILE", file_name="proof.png", owner=frappe.session.user,
                             attached_to_doctype=None, attached_to_name=None, is_private=1)
        db = SimpleNamespace(get_values=MagicMock(return_value=[proof]), set_value=MagicMock())
        with (patch.object(frappe, "db", db),
              patch.object(frappe, "throw", side_effect=frappe.PermissionError)):
            self.assertEqual(collections.validate_collection_proof("Card", "/private/files/proof.png", "COD"),
                             "/private/files/proof.png")
            db.set_value.assert_called_once()
            db.set_value.reset_mock()
            proof.owner = "other-driver@example.invalid"
            with self.assertRaises(frappe.PermissionError):
                collections.validate_collection_proof("Card", "/private/files/proof.png", "COD")
            db.set_value.assert_not_called()

    def test_returned_trips_share_one_open_cycle_until_approval(self):
        tours = {
            name: frappe._dict(name=name, employee=DRIVER, docstatus=1, company=SHIFT.company,
                              custom_shift_reference=SHIFT.name,
                              delivery_stops=[frappe._dict(custom_parent_delivery_invoice=stop)])
            for name, stop in [("TRIP-1", "COD"), ("TRIP-2", "PREPAID")]
        }
        orders = {name: invoice(name) for name in ("COD", "PREPAID")}
        cycle = open_cycle(settlement_status="Partial Handover")
        with (patch.object(frappe, "get_all", return_value=list(tours)),
              patch.object(frappe, "get_doc",
                           side_effect=lambda doctype, name, **kwargs: (
                               tours[name] if doctype == "Delivery Trip" else orders[name]
                           )),
              patch.object(custody, "invoice_cycle", return_value=cycle),
              patch.object(custody, "has_membership", return_value=True),
              patch.object(frappe, "db", SimpleNamespace(get_value=MagicMock(return_value=SHIFT))),
              patch.object(trips, "get_trip_summary", side_effect=tours.__getitem__)):
            self.assertEqual([trip.name for trip in trips.get_employee_trip_summaries(DRIVER)], list(tours))
            cycle.docstatus = 1
            cycle.settlement_status = "Settled"
            self.assertEqual(trips.get_employee_trip_summaries(DRIVER), [])

    def test_second_cycle_cash_is_separate_from_shift_rollup(self):
        new_order = invoice("NEW-COD")
        row = source(new_order.name, 110)
        row.remaining_amount = 110
        current = open_cycle()
        previous_receipt = frappe._dict(
            delivery_boy=DRIVER, delivery_settlement="OLD", handover_type="Final Settlement",
            amount=172, received_at=None,
        )
        def rows(doctype, *args, **kwargs):
            return {
                "Delivery Handover": [previous_receipt],
                "Driver Shortage": [],
                "Delivery Settlement": [open_cycle("OLD", docstatus=1, settlement_status="Settled")],
                "Employee": [frappe._dict(name=DRIVER, employee_name="Driver A")],
            }.get(doctype, [])

        with (patch.object(frappe, "get_all", side_effect=rows),
              patch.object(frappe, "db", SimpleNamespace(get_value=MagicMock(return_value="Driver A"),
                                                        get_values=MagicMock(return_value=[]),
                                                        exists=MagicMock(return_value=True))),
              patch.object(cash, "_delivery_outstanding_rows", return_value=[row]),
              patch.object(cash, "_custody_cash_rows", return_value=[row]),
              patch.object(cash, "cycle_invoices", return_value=[new_order]),
              patch.object(cash, "driver_outside_orders", return_value=[]),
              patch.object(cash, "_active_delivery_orders", return_value=[]),
              patch.object(cash, "_outside_delivery_orders_for_shift", return_value=[])):
            cycle_totals = cash._custody_cash_summary(current)
            shift_totals = cash._delivery_driver_summaries(SHIFT)[0]
        self.assertEqual((cycle_totals.expected_amount, cycle_totals.handed_over_amount,
                          cycle_totals.remaining_amount), (110, 0, 110))
        self.assertEqual((shift_totals.expected_amount, shift_totals.handed_over_amount,
                          shift_totals.remaining_amount), (282, 172, 110))

    def test_redelivery_keeps_membership_when_only_operational_state_changes(self):
        current = MagicMock()
        before = invoice(custom_delivery_status="Returned to Pharmacy")
        after = invoice(custom_delivery_status="Ready for Delivery")
        current.get.side_effect = after.get
        current.get_doc_before_save.return_value = before
        with patch.object(custody, "assign_invoice") as assign:
            custody.on_invoice_reassignment(current)
        assign.assert_not_called()

    def test_management_and_finance_keep_their_existing_authority(self):
        for roles, is_driver in [
            (["Delivery", "Desk User"], True),
            (["Delivery", "System Manager"], False),
            (["Delivery", "Pharmacy Financial Reporting"], False),
            (["Accounts Manager"], False),
        ]:
            with patch.object(frappe, "get_roles", return_value=roles):
                self.assertEqual(custody.driver_only(), is_driver)

    def test_duplicate_handover_request_reads_previous_result(self):
        cycle = self._editable_cycle()
        previous = frappe._dict(name="HANDOVER", docstatus=1, handover_type="Final Settlement",
                                amount=110, driver_shortage=None)
        result, new_doc = self._post(cycle, 110, previous=previous)
        self.assertEqual(result["handover"], "HANDOVER")
        new_doc.assert_not_called()
        cycle.save.assert_not_called()
        cycle.submit.assert_not_called()

    def test_failed_approval_does_not_commit_or_refresh_payment_attribution(self):
        cycle = self._editable_cycle()
        cycle.submit.side_effect = frappe.ValidationError
        row = source("PREPAID", 110)
        row.remaining_amount = 110
        summary = frappe._dict(
            can_receive_handover=True, can_finalize=True, remaining_amount=110, cash_sources=[row],
            handed_over_amount=0, expected_amount=110, handover_count=0, last_handover_at=None,
        )
        with self.assertRaises(frappe.ValidationError):
            self._post(cycle, 110, summary)

    def test_sales_invoice_custody_denial_precedes_native_share_permission(self):
        doc = object.__new__(access.CustodySalesInvoice)
        doc.flags = frappe._dict()
        with (patch.object(access, "driver_only", return_value=True),
              patch.object(access, "employee_for_user", return_value=DRIVER),
              patch.object(access, "invoice_in_open_custody", return_value=False),
              patch.object(access.SalesInvoice, "has_permission", return_value=True) as native):
            self.assertFalse(doc.has_permission("read"))
            native.assert_not_called()
        with (patch.object(access, "driver_only", return_value=False),
              patch.object(access.SalesInvoice, "has_permission", return_value=True) as native):
            self.assertTrue(doc.has_permission("read"))
            native.assert_called_once()

    def test_driver_generic_invoice_list_and_pos_history_denied(self):
        with (patch.object(access, "driver_only", return_value=True),
              patch.object(access, "_deny", side_effect=frappe.PermissionError)):
            for path, args in (
                ("/api/resource/Sales Invoice", {}),
                ("/api/v2/doctype/Delivery Trip/count", {}),
                ("/api/method/frappe.client.get_list", {"doctype": "Sales Invoice"}),
                ("/api/method/pharma_erp.pharma_erp.page.pharmacy_pos.api.get_invoice_history_details", {}),
            ):
                frappe.local.request = SimpleNamespace(path=path, method="GET")
                frappe.local.form_dict = frappe._dict(args)
                with self.assertRaises(frappe.PermissionError, msg=path):
                    access.authorize_driver_request()

    @staticmethod
    def _raise_validation(message):
        raise frappe.ValidationError(message)

    def test_mixed_driver_trip_is_rejected_before_creating_any_trip(self):
        left = invoice("LEFT", custom_delivery_status="Ready for Delivery")
        right = invoice("RIGHT", employee=FOREIGN, custom_delivery_status="Ready for Delivery")
        docs = {row.name: MagicMock(wraps=row) for row in (left, right)}
        for row in (left, right):
            docs[row.name].docstatus = row.docstatus
            docs[row.name].company = row.company
        with (patch.object(frappe, "get_doc", side_effect=lambda _, name: docs[name]),
              patch.object(trips, "can_depart", return_value=True),
              patch.object(trips, "_active_trip_name_from_invoice", return_value=None),
              patch.object(trips, "_invoice_address", return_value="ADDRESS"),
              patch.object(frappe, "throw", side_effect=lambda message: self._raise_validation(message)),
              patch.object(frappe, "new_doc") as create):
            with self.assertRaisesRegex(frappe.ValidationError, "نفس الطيار"):
                trips.create_trip(["LEFT", "RIGHT"])
            create.assert_not_called()
