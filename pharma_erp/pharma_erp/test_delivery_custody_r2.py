"""R2 regression tests using installed code, mocked Documents and in-memory SQLite."""

import json
import os
import re
import sqlite3
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import frappe
from werkzeug.local import release_local

from pharma_erp.pharma_erp import delivery_attempt as attempts
from pharma_erp.pharma_erp import delivery_return_workflow as returns
from pharma_erp.pharma_erp.page.my_deliveries import my_deliveries as driver_board
from pharma_erp.pharma_erp.page.pharmacy_pos import api as pos


class Document(frappe._dict):
    @property
    def items(self):
        return self.get("items", [])

    def set(self, key, value):
        self[key] = value

    def append(self, key, values):
        row = Document(values)
        self.setdefault(key, []).append(row)
        return row

    def precision(self, field):
        return 2


def invoice(name="ORIGINAL", **values):
    doc = Document(
        name=name, doctype="Sales Invoice", docstatus=1, is_return=0,
        company="Synthetic company", customer="Synthetic customer",
        custom_order_type="Home Delivery", custom_delivery_payment_timing="Collect on Delivery",
        custom_delivery_status="Returned to Pharmacy",
        custom_driver_return_status="Returned to Pharmacy",
        custom_delivery_return_status="Awaiting Manager Review",
        custom_delivery_return_type="Full Order Cancellation",
        currency="EGP", party_account_currency="EGP", outstanding_amount=62,
        debit_to="Receivable", creation="2026-12-01", save=Mock(), check_permission=Mock(),
    )
    doc.update(values)
    return doc


class IsolatedTest(TestCase):
    def setUp(self):
        self.addCleanup(release_local, frappe.local)
        frappe.local.flags = frappe._dict()
        frappe.local.message_log = []
        frappe.local.session = frappe._dict(user="operator@example.invalid")
        self.stack = self.enterContext(ExitStack())
        self.stack.enter_context(patch("frappe.translate.get_all_translations", return_value={}))
        self.stack.enter_context(patch("frappe.get_system_settings", return_value=None))
        self.stack.enter_context(patch.object(frappe, "db", Mock()))
        frappe.db.sql.side_effect = AssertionError("Unexpected database query")


class DeliveryAttemptTest(IsolatedTest):
    def setUp(self):
        super().setUp()
        schema = Path(__file__).with_name("doctype") / "delivery_attempt" / "delivery_attempt.json"
        fields = {field["fieldname"]: Document(field) for field in json.loads(schema.read_text())["fields"]}
        metadata = Mock()
        metadata.get_field.side_effect = fields.get
        metadata.has_field.side_effect = fields.__contains__
        self.metadata = fields
        self.stack.enter_context(patch.object(frappe, "get_meta", side_effect=lambda name: (
            metadata if name == "Delivery Attempt" else Mock(has_field=Mock(return_value=True))
        )))
        frappe.db.exists.side_effect = lambda *args: args[0] in {"DocType", "Delivery Attempt"}
        self.departure = datetime(2026, 11, 30, 23, 40)
        self.arrival = datetime(2026, 12, 1, 0, 10)
        self.attempt = Document(
            name="ATT-1", doctype="Delivery Attempt", save=Mock(), attempt_outcome="Pending",
            departure_time=self.departure, return_started_at=datetime(2026, 11, 30, 23, 55),
            is_current_attempt=1,
        )

    def test_customer_return_outcomes_use_installed_options_and_one_arrival_time(self):
        expected = {
            "Customer Cancelled Order": "Cancelled",
            "Customer Refused Order": "Customer Refused Order",
            "Customer Not Answering": "Customer Not Answering",
            "Wrong Address": "Wrong Address",
            "Payment Problem": "Payment Problem",
            "Other": "Other",
            "Legacy reason": "Delivery Failed",
        }
        with patch.object(returns, "now_datetime", return_value=self.arrival), patch.object(
            frappe, "get_doc", return_value=self.attempt,
        ):
            for reason, outcome in expected.items():
                with self.subTest(reason=reason):
                    order = invoice(
                        custom_delivery_status="Returning to Pharmacy",
                        custom_current_delivery_attempt=self.attempt.name,
                        custom_delivery_return_reason=reason, custom_delivery_return_notes="Fixture notes",
                        custom_delivery_settlement="CYCLE",
                    )
                    returns.mark_invoice_returned(order, save=False)
                    self.assertIn(self.attempt.attempt_status, self.metadata["attempt_status"].options.splitlines())
                    self.assertIn(outcome, self.metadata["attempt_outcome"].options.splitlines())
                    self.assertEqual(self.attempt.attempt_outcome, outcome)
                    self.assertEqual(self.attempt.issue_reason, "Fixture notes")
                    self.assertEqual(self.attempt.closed_at, self.arrival)
                    self.assertEqual(self.attempt.returned_to_pharmacy_at, order.custom_driver_returned_at)
                    self.assertEqual(self.attempt.total_attempt_duration_mins, 30)
                    self.assertEqual(self.attempt.return_duration_mins, 15)
                    self.assertEqual(self.attempt.is_current_attempt, 0)
                    self.assertEqual(order.custom_current_delivery_attempt, "")
                    self.assertEqual(order.custom_delivery_settlement, "CYCLE")

    def test_add_on_arrival_redelivery_delivery_and_final_return(self):
        order = invoice(
            custom_delivery_status="Out for Delivery",
            custom_driver_return_status="Out With Driver",
            custom_add_on_order_status="Driver Returning",
            custom_delivery_settlement="CYCLE", custom_current_delivery_attempt="ATT-1",
        )
        with patch.object(attempts, "now_datetime", return_value=self.arrival), patch.object(
            attempts, "get_current_attempt", return_value=self.attempt,
        ):
            attempts.finish_return_to_pharmacy(order)
        self.assertEqual(order.custom_delivery_status, "Ready for Delivery")
        self.assertEqual(order.custom_driver_return_status, "Returned to Pharmacy")
        self.assertEqual(order.custom_driver_returned_at, self.attempt.closed_at)
        self.assertEqual(self.attempt.attempt_outcome, "Returned for Add-on")
        self.assertEqual(self.attempt.total_attempt_duration_mins, 30)

        returns.mark_invoice_departed(order)
        self.assertEqual(order.custom_driver_return_status, "Out With Driver")
        self.assertIsNone(order.custom_driver_returned_at)
        retry = Document(
            name="ATT-2", doctype="Delivery Attempt", previous_attempt="ATT-1",
            departure_time=datetime(2026, 12, 1, 1), save=Mock(), is_current_attempt=1,
        )
        delivered = datetime(2026, 12, 1, 1, 20)
        with patch.object(attempts, "now_datetime", return_value=delivered), patch.object(
            attempts, "get_current_attempt", return_value=retry,
        ):
            attempts.complete_delivery_attempt(order)
        final_arrival = datetime(2026, 12, 1, 1, 30)
        with patch.object(returns, "now_datetime", return_value=final_arrival), patch(
            "pharma_erp.pharma_erp.delivery_partial_return.get_active_request", return_value=None,
        ):
            returns.mark_invoice_returned(order, save=False)
        self.assertEqual(order.custom_driver_returned_at, final_arrival)
        self.assertEqual(order.custom_delivery_settlement, "CYCLE")
        self.assertEqual(retry.previous_attempt, self.attempt.name)
        self.assertEqual(retry.attempt_outcome, "Delivered")
        self.assertEqual(retry.closed_at, delivered)
        self.assertEqual(self.attempt.closed_at, self.arrival)
        self.assertEqual(self.attempt.attempt_outcome, "Returned for Add-on")


class FullReturnArrivalTest(IsolatedTest):
    arrived_at = datetime(2026, 12, 1, 0, 10, microsecond=123456)

    def setUp(self):
        super().setUp()
        self.order = invoice(
            custom_delivery_status="Returning to Pharmacy",
            custom_driver_return_status="Returning to Pharmacy",
            custom_delivery_return_status="Returning to Pharmacy",
            custom_delivery_return_reason="Customer Not Answering",
            custom_active_delivery_return_request="REQUEST",
            custom_current_delivery_attempt="ATTEMPT",
            custom_delivery_boy="DRIVER", custom_delivery_shift="SHIFT",
            custom_delivery_settlement="CYCLE", flags=Document(),
        )
        self.attempt = Document(
            name="ATTEMPT", doctype="Delivery Attempt", departure_time=datetime(2026, 11, 30, 23, 40),
            is_current_attempt=1, save=Mock(),
        )
        self.request = Document(status="Returning to Pharmacy", driver_returned_at=None)
        frappe.db.get_value.return_value = self.request
        frappe.db.exists.return_value = True
        self.clock = self.stack.enter_context(patch.object(returns, "now_datetime", return_value=self.arrived_at))
        self.stack.enter_context(patch.object(returns, "_has_field", return_value=True))
        self.stack.enter_context(patch.object(returns, "_select_options", return_value=[]))
        self.documents = {self.order.name: self.order, self.attempt.name: self.attempt}
        self.stack.enter_context(patch.object(frappe, "get_doc", side_effect=lambda doctype, name: self.documents[name]))

    def test_standalone_arrival_uses_same_timestamp_and_repeated_call_does_not_write(self):
        returns.mark_invoice_returned(self.order)
        frappe.db.get_value.assert_called_once_with(
            "Delivery Return Request", {
                "name": "REQUEST", "sales_invoice": "ORIGINAL", "company": self.order.company,
                "delivery_shift": "SHIFT", "delivery_boy": "DRIVER", "return_type": "Full Order Cancellation",
            }, ["status", "driver_returned_at"], as_dict=True, for_update=True,
        )
        frappe.db.set_value.assert_called_once_with("Delivery Return Request", "REQUEST", {
            "status": "Awaiting Manager Review", "driver_returned_at": self.arrived_at,
        })
        self.assertEqual(self.attempt.attempt_outcome, "Customer Not Answering")
        self.assertEqual(self.attempt.closed_at, self.arrived_at)
        self.assertEqual(self.attempt.returned_to_pharmacy_at, self.order.custom_driver_returned_at)
        self.assertEqual(self.order.custom_current_delivery_attempt, "")
        self.assertEqual(self.order.custom_delivery_settlement, "CYCLE")

        self.clock.return_value = datetime(2026, 12, 1, 1)
        returns.mark_invoice_returned(self.order)
        self.order.save.assert_called_once()
        self.attempt.save.assert_called_once()
        frappe.db.set_value.assert_called_once()
        self.assertEqual(self.order.custom_driver_returned_at, self.arrived_at)

    def test_trip_repeat_preserves_full_return_arrival_and_later_retry_can_record_a_new_event(self):
        other = invoice("DELIVERED", custom_delivery_status="Delivered", custom_delivery_return_type="Not Required", flags=Document())
        self.documents[other.name] = other
        with patch.object(returns, "trip_invoice_names", return_value=[self.order.name, other.name]), patch(
            "pharma_erp.pharma_erp.delivery_partial_return.get_active_request", return_value=None,
        ):
            self.assertEqual(returns.mark_trip_returned("TRIP"), [self.order.name, other.name])
            self.assertEqual(other.custom_driver_returned_at, self.arrived_at)
            self.clock.return_value = datetime(2026, 12, 1, 1)
            returns.mark_trip_returned("TRIP")
        self.assertEqual(self.order.custom_driver_returned_at, self.arrived_at)
        self.assertEqual(self.attempt.closed_at, self.arrived_at)
        frappe.db.set_value.assert_called_once()

        returns.mark_invoice_departed(self.order)
        newer = Document(name="RETRY", doctype="Delivery Attempt", previous_attempt=self.attempt.name,
                         departure_time=datetime(2026, 12, 1, 0, 30), save=Mock())
        self.documents[newer.name] = newer
        self.order.update(custom_delivery_status="Returning to Pharmacy", custom_current_delivery_attempt=newer.name,
                          custom_active_delivery_return_request="NEW-REQUEST")
        returns.mark_invoice_returned(self.order)
        frappe.db.set_value.assert_called_with("Delivery Return Request", "NEW-REQUEST", {
            "status": "Awaiting Manager Review", "driver_returned_at": self.clock.return_value,
        })
        self.assertEqual(newer.closed_at, self.order.custom_driver_returned_at)
        self.assertEqual(newer.previous_attempt, self.attempt.name)
        self.assertEqual(self.attempt.closed_at, self.arrived_at)

    def test_missing_mismatched_or_ineligible_request_never_receives_arrival_write(self):
        for request in (None, *(Document(status=status, driver_returned_at=None) for status in (
            "Requested", "Cancelled", "Full Return Completed", "Credit Note Draft",
        )), Document(status="Awaiting Manager Review", driver_returned_at=self.arrived_at),
            Document(status="Returning to Pharmacy", driver_returned_at=datetime(2026, 12, 1))):
            with self.subTest(request=request):
                frappe.db.get_value.return_value = request
                returns._sync_full_return_request_arrival(self.order, self.arrived_at)
        frappe.db.set_value.assert_not_called()

        frappe.db.get_value.reset_mock()
        self.order.custom_delivery_return_type = "Partial Item Return"
        returns._sync_full_return_request_arrival(self.order, self.arrived_at)
        self.order.custom_active_delivery_return_request = ""
        self.order.custom_delivery_return_type = "Full Order Cancellation"
        returns._sync_full_return_request_arrival(self.order, self.arrived_at)
        frappe.db.get_value.assert_not_called()

    def test_delivered_partial_return_keeps_existing_handler(self):
        self.order.update(custom_delivery_status="Delivered", custom_delivery_return_type="Partial Item Return",
                          custom_delivery_return_status="Partial Return Returning")
        with patch("pharma_erp.pharma_erp.delivery_partial_return.get_active_request", return_value=Document(
            return_type="Partial Item Return",
        )), patch("pharma_erp.pharma_erp.delivery_partial_return.mark_request_driver_returned") as mark_partial:
            returns.mark_invoice_returned(self.order)
        mark_partial.assert_called_once_with(self.order)
        frappe.db.set_value.assert_not_called()
        self.assertEqual(self.order.custom_delivery_status, "Delivered")


@skipUnless(os.environ.get("G3C2_R21_TEST_SOCKET"), "requires the disposable R2.1 MariaDB socket")
class FullReturnArrivalMariaDBTest(IsolatedTest):
    """Installed POST handlers and Frappe transactions with synthetic InnoDB documents."""

    def test_post_failure_rolls_back_standalone_and_trip_from_second_connection(self):
        import pymysql
        from werkzeug.test import Client
        from werkzeug.wrappers import Response

        from frappe import app
        from pharma_erp.pharma_erp import delivery_trip as trips

        socket = Path(os.environ["G3C2_R21_TEST_SOCKET"]).resolve(strict=True)
        self.assertTrue(socket.is_socket())
        self.assertEqual(socket.name, "r21-test.sock")
        self.assertRegex(str(socket.parent), r"^/tmp/g3c2-r21-review\.[a-zA-Z0-9]+$")
        connect = {"unix_socket": str(socket), "user": "root", "database": "g3c2_r21_fixture", "connect_timeout": 3}
        writer = pymysql.connect(**connect)
        self.addCleanup(writer.close)
        reader = pymysql.connect(**connect, autocommit=True)
        self.addCleanup(reader.close)

        def query(connection, statement, values=(), *, all_rows=False):
            with connection.cursor() as cursor:
                cursor.execute(statement, values)
                return cursor.fetchall() if all_rows else cursor.fetchone()

        identity = "SELECT @@datadir, @@socket, CAST(@@skip_networking AS UNSIGNED), @@event_scheduler, DATABASE(), CONNECTION_ID()"
        expected = (str(socket.parent / "db") + "/", str(socket), 1, "OFF", "g3c2_r21_fixture")
        writer_identity = query(writer, identity)
        reader_identity = query(reader, identity)
        self.assertEqual(writer_identity[:5], expected)
        self.assertEqual(reader_identity[:5], expected)
        self.assertNotEqual(writer_identity[5], reader_identity[5])
        query(writer, "CREATE TABLE IF NOT EXISTS arrival_fixture (kind VARCHAR(48), name VARCHAR(48), "
              "state JSON NOT NULL, PRIMARY KEY (kind,name)) ENGINE=InnoDB")
        self.assertEqual(query(writer, "SELECT ENGINE FROM information_schema.TABLES WHERE "
                               "TABLE_SCHEMA=DATABASE() AND TABLE_NAME='arrival_fixture'"), ("InnoDB",))

        arrived = datetime(2026, 12, 1, 0, 10, microsecond=123456)
        original = "Sales Invoice", "ORIGINAL"
        request = "Delivery Return Request", "REQUEST"
        attempt = "Delivery Attempt", "ATTEMPT"
        trip = "Delivery Trip", "TRIP"
        stock = "Stock Ledger Entry", "STOCK"
        ledger = "GL Entry", "GL"
        initial = {
            original: {"docstatus": 1, "is_return": 0, "company": "COMPANY", "custom_order_type": "Home Delivery",
                       "custom_delivery_status": "Returning to Pharmacy", "custom_driver_return_status": "Returning to Pharmacy",
                       "custom_delivery_return_status": "Returning to Pharmacy", "custom_delivery_return_reason": "Customer Not Answering",
                       "custom_delivery_return_type": "Full Order Cancellation", "custom_active_delivery_return_request": "REQUEST",
                       "custom_current_delivery_attempt": "ATTEMPT", "custom_delivery_shift": "SHIFT", "custom_delivery_boy": "DRIVER"},
            request: {"sales_invoice": "ORIGINAL", "company": "COMPANY", "delivery_shift": "SHIFT", "delivery_boy": "DRIVER",
                      "return_type": "Full Order Cancellation", "status": "Returning to Pharmacy", "driver_returned_at": None},
            attempt: {"departure_time": "2026-11-30 23:50:00", "is_current_attempt": 1},
            trip: {"employee": "DRIVER", "docstatus": 1, "custom_shift_reference": "SHIFT", "departure_time": "2026-11-30 23:50:00",
                   "custom_operational_status": "Out for Delivery", "delivery_stops": [
                       {"custom_stop_status": "Failed", "custom_parent_delivery_invoice": "ORIGINAL"}]},
            stock: {"qty": 1}, ledger: {"debit": 62},
        }

        def snapshot(connection):
            rows = query(connection, "SELECT kind,name,state FROM arrival_fixture", all_rows=True)
            return {(kind, name): json.loads(state) for kind, name, state in rows}

        def plain(value):
            if isinstance(value, dict):
                return {key: plain(item) for key, item in dict.items(value)}
            if isinstance(value, list):
                return [plain(item) for item in value]
            return value

        def store(key, value):
            query(writer, "REPLACE INTO arrival_fixture VALUES (%s,%s,%s)", (*key, json.dumps(plain(value), default=str)))

        def reset():
            query(writer, "DELETE FROM arrival_fixture")
            for key, value in initial.items():
                store(key, value)
            writer.commit()

        failure_at = None
        fault_reached = False
        failure = RuntimeError("injected fixture write failure")

        def store_and_maybe_fail(key, value):
            nonlocal fault_reached
            store(key, value)
            if key == failure_at:
                staged = snapshot(writer)
                self.assertEqual(staged[request]["driver_returned_at"], str(arrived))
                self.assertEqual(staged[attempt]["closed_at"], str(arrived))
                if key == original:
                    self.assertEqual(staged[trip]["custom_operational_status"], "Completed")
                    self.assertEqual(staged[trip]["delivery_stops"][0]["visited"], 1)
                    self.assertEqual(staged[original]["custom_driver_returned_at"], str(arrived))
                self.assertEqual(snapshot(reader), initial)
                fault_reached = True
                raise failure

        def get_doc(kind, name, *, for_update=False):
            key = kind, name
            suffix = " FOR UPDATE" if for_update else ""
            state, = query(writer, "SELECT state FROM arrival_fixture WHERE kind=%s AND name=%s" + suffix, key)
            doc = json.loads(state, object_hook=Document)
            doc.update(name=name, doctype=kind, flags=Document())
            doc.save = lambda **kwargs: store_and_maybe_fail(key, {
                field: value for field, value in dict.items(doc) if field not in {"name", "doctype", "flags", "save"}
            })
            return doc

        def get_value(kind, filters, fields, *, as_dict, for_update):
            self.assertTrue(for_update and as_dict)
            doc = get_doc(kind, filters["name"], for_update=True)
            if any(doc.get(field) != expected_value for field, expected_value in filters.items()):
                return None
            return Document({field: doc.get(field) for field in fields})

        def set_value(kind, name, values):
            doc = get_doc(kind, name)
            doc.update(values)
            doc.save()

        def init_request(http_request):
            frappe.local.request = http_request
            frappe.local.form_dict = Document()

        def handle_request(http_request):
            if http_request.path.endswith("/trip"):
                driver_board.return_my_delivery_trip("TRIP")
            else:
                driver_board.mark_my_driver_returned("ORIGINAL")
            return Response(status=200)

        def respond_to_failure(error):
            self.assertIs(error, failure)
            return Response(status=500)

        frappe.db.commit.side_effect = writer.commit
        frappe.db.rollback.side_effect = writer.rollback
        frappe.db.get_value.side_effect = get_value
        frappe.db.set_value.side_effect = set_value
        frappe.db.exists.return_value = True
        self.stack.enter_context(patch.object(frappe, "get_doc", side_effect=get_doc))
        self.stack.enter_context(patch.object(returns, "_has_field", return_value=True))
        self.stack.enter_context(patch.object(returns, "_select_options", return_value=[]))
        self.stack.enter_context(patch.object(returns, "trip_invoice_names", return_value=["ORIGINAL"]))
        arrival_clock = self.stack.enter_context(patch.object(returns, "now_datetime", return_value=arrived))
        self.stack.enter_context(patch.object(trips, "now_datetime", return_value=arrived))
        self.stack.enter_context(patch.object(trips, "_trip_has", return_value=True))
        self.stack.enter_context(patch.object(trips, "_set_if_has", side_effect=lambda doc, field, value: doc.set(field, value)))
        for function in ("lock_shift", "require_driver_trip", "recalculate_trip", "get_trip_summary"):
            self.stack.enter_context(patch.object(trips, function))
        for function in ("_validate_page_access", "_lock_driver_trip"):
            self.stack.enter_context(patch.object(driver_board, function))
        self.stack.enter_context(patch.object(driver_board, "_get_current_employee", return_value=Document(name="DRIVER")))
        self.stack.enter_context(patch.object(driver_board, "_custody_invoice", side_effect=lambda *a, **k: get_doc(*original, for_update=True)))
        self.stack.enter_context(patch.object(driver_board, "get_active_trip_for_invoice", return_value=None))
        for function in ("validate_auth", "run_after_request_hooks", "log_request", "process_response"):
            self.stack.enter_context(patch.object(app, function))
        self.stack.enter_context(patch.object(app, "init_request", side_effect=init_request))
        self.stack.enter_context(patch.object(app, "handle_exception", side_effect=respond_to_failure))
        self.stack.enter_context(patch.object(frappe.api, "handle", side_effect=handle_request))
        client = Client(app.application.__wrapped__, Response)

        for path, stage in (("/standalone", request), ("/trip", original)):
            with self.subTest(path=path):
                reset()
                failure_at = stage
                fault_reached = False
                self.assertEqual(client.post("/api/r21" + path).status_code, 500)
                self.assertTrue(fault_reached)
                self.assertEqual(snapshot(reader), initial)

        failure_at = None
        self.assertEqual(client.post("/api/r21/trip").status_code, 200)
        committed = snapshot(reader)
        self.assertEqual(committed[request]["status"], "Awaiting Manager Review")
        self.assertEqual(committed[request]["driver_returned_at"], str(arrived))
        self.assertEqual(committed[original]["custom_driver_returned_at"], str(arrived))
        self.assertEqual(committed[attempt]["closed_at"], str(arrived))
        self.assertEqual(committed[trip]["custom_operational_status"], "Completed")
        self.assertEqual(committed[trip]["delivery_stops"][0]["visited"], 1)
        self.assertEqual(committed[stock], initial[stock])
        self.assertEqual(committed[ledger], initial[ledger])
        arrival_clock.return_value = datetime(2026, 12, 1, 1)
        self.assertEqual(client.post("/api/r21/trip").status_code, 200)
        self.assertEqual(snapshot(reader), committed)


class CancelledDriverBoardTest(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(driver_board, "_validate_page_access"))
        self.stack.enter_context(patch.object(driver_board, "_get_current_employee", return_value=Document(name="DRIVER")))

    def test_only_open_custody_cancelled_parent_is_returned_and_has_no_trip_actions(self):
        open_cancelled = invoice("OPEN", custom_delivery_status="Cancelled", outstanding_amount=0)
        add_on = invoice("ADD-ON", custom_delivery_status="Cancelled", custom_add_on_delivery_invoice=1)
        active = invoice("ACTIVE", custom_delivery_status="Delivered")
        closed = invoice("CLOSED", custom_delivery_status="Cancelled")
        foreign = invoice("FOREIGN", custom_delivery_status="Cancelled")
        trip = Document(name="TRIP", invoice_names=[open_cancelled.name, active.name], can_start=True, can_return=True)
        with patch.object(frappe, "get_all", side_effect=[["CYCLE"], [open_cancelled, add_on, active, closed, foreign]]) as get_all, patch.multiple(
            driver_board, _has_field=Mock(return_value=True),
            invoice_in_open_custody=Mock(side_effect=lambda row, employee: employee == "DRIVER" and row.name not in {"CLOSED", "FOREIGN"}),
            _attach_add_on_totals=Mock(), annotate_partial_return_orders=Mock(),
            get_employee_trip_summaries=Mock(return_value=[trip]), annotate_orders_with_trips=Mock(),
        ):
            result = driver_board.get_my_deliveries()
            driver_board.get_employee_trip_summaries.assert_called_once_with("DRIVER", invoice_names=["ACTIVE"])
            driver_board.annotate_partial_return_orders.assert_called_once_with([active], repair=False)
        self.assertIn("Cancelled", get_all.call_args.kwargs["filters"]["custom_delivery_status"][1])
        self.assertEqual(result["orders"], [{"name": "OPEN", "custom_delivery_status": "Cancelled"}, active])
        self.assertFalse(trip.can_start)
        self.assertTrue(trip.can_return)

    def test_all_direct_invoice_actions_reject_locked_cancelled_status(self):
        before = invoice(custom_delivery_status="Delivered")
        locked = invoice(custom_delivery_status="Cancelled", custom_delivery_boy="DRIVER")
        calls = [
            (driver_board.update_my_delivery_status, (locked.name, "Delivered")),
            (driver_board.declare_my_delivery_collection, (locked.name, "Cash", 62)),
            (driver_board.request_my_partial_return, (locked.name, [], "Other")),
            (driver_board.request_my_customer_return, (locked.name, "Other")),
            (driver_board.mark_my_driver_returned, (locked.name,)),
            (driver_board.request_my_add_on_return, (locked.name, "Add-on")),
            (driver_board.mark_my_returned_to_pharmacy, (locked.name,)),
        ]
        with patch.object(frappe, "get_doc", return_value=before), patch.multiple(
            driver_board, require_driver_invoice=Mock(), lock_delivery_invoice=Mock(return_value=locked),
            _require_collection_fields=Mock(),
        ):
            for fn, args in calls:
                with self.subTest(action=fn.__name__), self.assertRaises(frappe.PermissionError):
                    fn(*args)
            self.assertEqual(driver_board.lock_delivery_invoice.call_count, len(calls))
        locked.save.assert_not_called()

    def test_all_cancelled_trip_is_rejected_and_mixed_return_is_allowed(self):
        def make_stop(name, status):
            return Document(custom_parent_delivery_invoice=name, custom_stop_status=status)

        cancelled = make_stop("CANCELLED", "Returned to Pharmacy")
        active = make_stop("ACTIVE", "Delivered")
        trip = Document(delivery_stops=[cancelled], custom_shift_reference="SHIFT")
        frappe.db.get_value.side_effect = lambda doctype, name, field, **kwargs: (
            "Cancelled" if name == "CANCELLED" else "Delivered"
        )
        with patch.object(frappe, "get_doc", return_value=trip), patch.multiple(
            driver_board, lock_shift=Mock(), require_driver_trip=Mock(),
        ):
            with self.assertRaises(frappe.PermissionError):
                driver_board._lock_driver_trip("TRIP", "DRIVER")
            trip.delivery_stops.append(active)
            driver_board._lock_driver_trip("TRIP", "DRIVER")
            with self.assertRaises(frappe.PermissionError):
                driver_board._lock_driver_trip("TRIP", "DRIVER", starting=True)
            cancelled.custom_stop_status = "Returning for Add-on"
            with self.assertRaises(frappe.PermissionError):
                driver_board._lock_driver_trip("TRIP", "DRIVER")


class UnpaidReturnTest(IsolatedTest):
    def test_allows_confirmed_partial_candidate_after_net_cod_collection(self):
        order = invoice(
            outstanding_amount=50, custom_delivery_status="Delivered",
            custom_delivery_return_type="Partial Item Return", custom_active_delivery_return_request="REQ",
        )
        request = Document(name="REQ", sales_invoice=order.name, return_type="Partial Item Return", status="Awaiting Manager Review")
        self.assertTrue(pos._is_cod_receivables_return(order, request))
        self.assertTrue(pos._is_unpaid_cod_source(order, order))
        request.status = "Cancelled"
        self.assertFalse(pos._is_cod_receivables_return(order, request))
        request.status = "Awaiting Manager Review"
        order.custom_active_delivery_return_request = "NEW-REQ"
        self.assertFalse(pos._is_cod_receivables_return(order, request))

    def test_eligibility_excludes_prepaid_paid_and_foreign_group_sources(self):
        parent = invoice(custom_delivery_payment_timing="")
        self.assertTrue(pos._is_cod_receivables_return(parent))
        addon = invoice("ADD-ON", custom_parent_delivery_invoice=parent.name, custom_delivery_payment_timing=None)
        self.assertTrue(pos._is_unpaid_cod_source(addon, parent))
        for invalid in (
            invoice("OTHER"),
            invoice(outstanding_amount=0),
            invoice(custom_prepaid_amount=20),
            invoice(custom_prepaid_payment_entry="PREPAID"),
            invoice(custom_delivery_payment_timing="Partially Prepaid"),
            invoice("ADD-ON", custom_parent_delivery_invoice=parent.name, company="Foreign"),
        ):
            with self.subTest(source=invalid.name):
                self.assertFalse(pos._is_unpaid_cod_source(invalid, parent))

    def test_application_requires_exact_eligible_total_before_save(self):
        original = invoice(outstanding_amount=50, items=[Document(name="ITEM", qty=1)])
        note = invoice(
            "NOTE", return_against=original.name, rounded_total=-50,
            items=[Document(sales_invoice_item="ITEM", qty=-1)],
            calculate_taxes_and_totals=Mock(), insert=Mock(), submit=Mock(),
        )
        frappe.db.sql.side_effect = None
        frappe.db.sql.return_value = []
        pos._validate_cod_receivables_amount(original, original, note, calculate=True)
        note.calculate_taxes_and_totals.assert_called_once()
        note.rounded_total = -60
        with self.assertRaises(frappe.ValidationError):
            pos._validate_cod_receivables_amount(original, original, note, calculate=True)
        note.insert.assert_not_called()
        note.submit.assert_not_called()
        note.rounded_total = -50
        note.return_against = "FOREIGN"
        with self.assertRaises(frappe.ValidationError):
            pos._validate_cod_receivables_amount(original, original, note)

    def test_current_return_quantities_reject_a_stale_selection(self):
        original = invoice(items=[Document(name="ITEM", qty=1)])
        note = invoice("NOTE", items=[Document(sales_invoice_item="ITEM", qty=-1)])
        frappe.db.sql.side_effect = None
        frappe.db.sql.return_value = [Document(sales_invoice_item="ITEM", qty=-1)]
        with self.assertRaises(frappe.ValidationError):
            pos._validate_cod_return_quantities(original, note)
        self.assertIn("FOR UPDATE", frappe.db.sql.call_args.args[0])

    def test_single_invoice_endpoint_keeps_full_return_fee_and_existing_stock_path(self):
        original = invoice(
            custom_pharmacy_branch="Main", items=[Document(name="ITEM", qty=1), Document(name="FEE", qty=1)],
        )
        note = invoice(
            "NOTE", is_return=1, return_against="ORIGINAL", grand_total=-62, rounded_total=-62,
            items=[
                Document(item_code="PRODUCT", sales_invoice_item="ITEM", qty=-1),
                Document(item_code="DELIVERY-FEE", sales_invoice_item="FEE", qty=-1),
            ],
            calculate_taxes_and_totals=Mock(), insert=Mock(), submit=Mock(),
        )
        frappe.db.sql.side_effect = None
        frappe.db.sql.return_value = []
        with patch.object(frappe, "get_doc", return_value=original), patch.multiple(
            pos, _get_submitted_delivery_group_docs=Mock(return_value=(original, [original])),
            _has_field=Mock(return_value=True), _get_settings=Mock(return_value={"delivery_fee_item": "DELIVERY-FEE"}),
            _sync_delivery_return_workflow=Mock(return_value={"linked": True, "complete": True}),
        ), patch(
            "erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return", return_value=note,
        ):
            result = pos.create_sales_return({
                "invoice": "ORIGINAL", "apply_to_original_invoice": 1,
                "items": [{"source_item": "ITEM", "source_invoice": "ORIGINAL", "qty": 1}],
            })
        self.assertTrue(result["delivery_return_complete"])
        self.assertEqual(note.update_stock, 1)
        self.assertEqual(note.update_outstanding_for_self, 0)
        self.assertEqual(note.payments, [])
        self.assertEqual([row.sales_invoice_item for row in note.items], ["ITEM", "FEE"])
        note.insert.assert_called_once()
        note.submit.assert_called_once()

    def test_manual_refund_or_credit_in_application_command_rejected_before_lookup(self):
        for extra in ({"payments": [{"amount": 50}]}, {"keep_as_credit": 1}, {"mode": "without_invoice"},
                      {"customer_credit_note": "should not create credit"}):
            with self.subTest(extra=extra), patch.object(frappe, "get_doc") as lookup, self.assertRaises(frappe.ValidationError):
                pos.create_sales_return({"apply_to_original_invoice": 1, "items": [{"qty": 1}], **extra})
            lookup.assert_not_called()

    def test_application_read_requires_native_permissions_on_both_documents(self):
        note = invoice("NOTE", is_return=1, return_against="ORIGINAL", payments=[])
        source = invoice()
        with patch.object(frappe, "get_doc", side_effect=[note, source]), patch.object(
            pos, "_cod_return_ledger_application",
        ) as projection:
            source.check_permission.side_effect = frappe.PermissionError
            with self.assertRaises(frappe.PermissionError):
                pos.get_delivery_return_application("NOTE")
            projection.assert_not_called()
        note.check_permission.assert_called_once_with("read")
        source.check_permission.assert_called_once_with("read")


class GroupedReturnHandlerTest(IsolatedTest):
    """Exercise the public POS submit handler with fake storage and ERPNext posting."""

    def setUp(self):
        super().setUp()
        self.orders = {
            "PARENT": invoice("PARENT", outstanding_amount=112, custom_pharmacy_branch="Main", items=[
                Document(name="P-ITEM", item_code="PRODUCT", qty=2, rate=50, custom_pack_size=1),
                Document(name="FEE", item_code="DELIVERY-FEE", qty=1, rate=12, custom_pack_size=1),
            ]),
            "ADD-ON": invoice(
                "ADD-ON", outstanding_amount=40, custom_parent_delivery_invoice="PARENT",
                custom_delivery_payment_timing="", custom_pharmacy_branch="Main",
                items=[Document(name="A-ITEM", item_code="ADDITIONAL", qty=2, rate=20, custom_pack_size=1)],
            ),
        }
        self.parent = self.orders["PARENT"]
        self.addon = self.orders["ADD-ON"]
        self.request = Document(
            name="REQ", sales_invoice="PARENT", return_type="Partial Item Return",
            status="Awaiting Manager Review", company=self.parent.company, customer=self.parent.customer,
            items=[
                Document(source_item="P-ITEM", source_invoice="PARENT", return_qty=1, return_box_qty=1, item_code="PRODUCT"),
                Document(source_item="A-ITEM", source_invoice="ADD-ON", return_qty=2, return_box_qty=2, item_code="ADDITIONAL"),
            ],
        )
        self.notes = {}
        self.calls = []
        self.staged = {}
        self.fail_on = None
        self.stack.enter_context(patch.object(pos, "_has_field", return_value=True))
        self.stack.enter_context(patch.object(pos, "_get_settings", return_value={"delivery_fee_item": "DELIVERY-FEE"}))
        self.stack.enter_context(patch.object(pos, "_get_submitted_delivery_group_docs", return_value=(
            self.parent, list(self.orders.values()),
        )))
        self.stack.enter_context(patch.object(frappe, "get_doc", side_effect=lambda kind, name, **kw: (
            self.request if kind == "Delivery Return Request" else self.orders[name]
        )))
        self.stack.enter_context(patch.object(pos, "_sync_delivery_return_workflow", side_effect=self.sync))
        self.stack.enter_context(patch(
            "pharma_erp.pharma_erp.delivery_partial_return._resolve_pack_size", return_value=1,
        ))
        self.stack.enter_context(patch(
            "erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return",
            side_effect=self.make_note,
        ))
        frappe.db.exists.return_value = True
        frappe.db.sql.side_effect = self.sql
        frappe.db.rollback.side_effect = self.staged.clear

    def sql(self, query, params, **kwargs):
        if "FOR UPDATE" in query:
            self.calls.append(("quantity", params["source"]))
            return []
        self.assertIn("SUM(ABS(rii.qty))", query)
        return [(0,)]

    def make_note(self, source_name):
        source = self.orders[source_name]
        note = invoice(
            "NOTE-" + source_name, return_against=source_name, is_return=1, docstatus=0,
            outstanding_amount=0, items=[
                Document(sales_invoice_item=row.name, item_code=row.item_code, qty=-row.qty, rate=row.rate)
                for row in source.items
            ],
        )

        def calculate():
            self.calls.append(("calculate", source_name))
            note.grand_total = note.rounded_total = sum(row.qty * row.rate for row in note.items)

        def submit():
            self.calls.append(("submit", source_name))
            if note.grand_total is None:
                calculate()
            self.staged[source_name] = (-note.grand_total, [row.sales_invoice_item for row in note.items])
            if self.fail_on == source_name:
                raise frappe.ValidationError("Simulated second Credit Note submission failure")
            note.docstatus = 1

        note.calculate_taxes_and_totals = Mock(side_effect=calculate)
        note.insert = Mock(side_effect=lambda: self.calls.append(("insert", source_name)))
        note.submit = Mock(side_effect=submit)
        self.notes[source_name] = note
        return note

    def sync(self, source, note, request_name=None):
        self.calls.append(("link", source.name, note.return_against, request_name))
        return frappe._dict(linked=True, complete=len(self.staged) == 2)

    def payload(self, *, partial):
        return {
            "invoice": "PARENT", "delivery_return_request": "REQ" if partial else "",
            "apply_to_original_invoice": 1,
            "items": [
                {"source_invoice": "PARENT", "source_item": "P-ITEM", "qty": 1 if partial else 2,
                 "box_qty": 99 if partial else 2},
                {"source_invoice": "ADD-ON", "source_item": "A-ITEM", "qty": 2, "box_qty": 2},
            ],
        }

    def assert_prevalidated(self):
        self.assertEqual(self.calls[:4], [
            ("quantity", "PARENT"), ("calculate", "PARENT"),
            ("quantity", "ADD-ON"), ("calculate", "ADD-ON"),
        ])

    def test_partial_posts_exact_request_quantities_to_the_two_sources_and_retains_fee(self):
        result = pos.create_sales_return(self.payload(partial=True))
        self.assert_prevalidated()
        self.assertEqual(result["credit_notes"], ["NOTE-PARENT", "NOTE-ADD-ON"])
        self.assertTrue(result["delivery_return_complete"])
        self.assertEqual(self.staged, {"PARENT": (50, ["P-ITEM"]), "ADD-ON": (40, ["A-ITEM"])})
        self.assertEqual(self.notes["PARENT"].items[0].custom_box_qty, -1)
        self.assertEqual([call for call in self.calls if call[0] == "link"], [
            ("link", "PARENT", "PARENT", "REQ"), ("link", "ADD-ON", "ADD-ON", "REQ"),
        ])
        for note in self.notes.values():
            self.assertEqual((note.payments, note.is_pos, note.update_stock, note.update_outstanding_for_self),
                             ([], 0, 1, 0))

    def test_full_adds_one_automatic_fee_and_preserves_each_note_source(self):
        result = pos.create_sales_return(self.payload(partial=False))
        self.assert_prevalidated()
        self.assertEqual(result["grand_total"], -152)
        self.assertEqual(self.staged, {"PARENT": (112, ["P-ITEM", "FEE"]), "ADD-ON": (40, ["A-ITEM"])})
        self.assertEqual([call for call in self.calls if call[0] == "link"], [("link", "PARENT", "ADD-ON", None)])
        self.assertEqual([note.return_against for note in self.notes.values()], ["PARENT", "ADD-ON"])
        self.assertTrue(all(note.payments == [] and note.update_stock for note in self.notes.values()))

    def test_mixed_paid_unpaid_and_unresolved_group_stops_before_first_insert(self):
        for partial, amount in ((True, 0), (False, 0), (True, 39), (False, 39)):
            with self.subTest(partial=partial, source_outstanding=amount):
                self.addon.outstanding_amount = amount
                with self.assertRaises(frappe.ValidationError):
                    pos.create_sales_return(self.payload(partial=partial))
                self.assertFalse(any(call[0] == "insert" for call in self.calls))
        self.assertEqual(self.staged, {})

    def test_preview_requires_finance_for_mixed_group_instead_of_generic_refund(self):
        self.addon.outstanding_amount = 0
        for request_name in ("REQ", None):
            with self.subTest(request=request_name):
                detail = pos.get_returnable_invoice("PARENT", request_name)
                self.assertTrue(detail["delivery_return_review_required"])
                self.assertFalse(detail["apply_to_original_invoice"])

    def test_legacy_mixed_group_payload_cannot_fall_back_to_cash_or_customer_credit(self):
        for partial in (True, False):
            with self.subTest(partial=partial):
                data = self.payload(partial=partial)
                del data["apply_to_original_invoice"]
                data["payments"] = [{"mode_of_payment": "Cash", "amount": 40}]
                with self.assertRaises(frappe.ValidationError):
                    pos.create_sales_return(data)
        self.assertEqual(self.notes, {})

    def test_single_paid_linked_invoice_keeps_native_cash_refund_path(self):
        self.parent.outstanding_amount = 0
        pos._get_submitted_delivery_group_docs.return_value = (self.parent, [self.parent])
        detail = pos.get_returnable_invoice("PARENT")
        self.assertFalse(detail["delivery_return_review_required"])
        self.assertFalse(detail["apply_to_original_invoice"])
        data = self.payload(partial=False)
        del data["apply_to_original_invoice"]
        data["items"] = data["items"][:1]
        data["payments"] = [{"mode_of_payment": "Cash", "amount": 112}]
        with patch.object(pos, "_mode_of_payment_account", return_value="Till"):
            result = pos.create_sales_return(data)
        note = self.notes["PARENT"]
        self.assertEqual(result["name"], note.name)
        self.assertEqual(note.is_pos, 1)
        self.assertEqual(note.payments[0], {"mode_of_payment": "Cash", "amount": -112, "account": "Till"})

    def test_invalid_partial_quantity_fails_before_mapping(self):
        data = self.payload(partial=True)
        data["items"][1]["qty"] = 1
        with self.assertRaises(frappe.ValidationError):
            pos.create_sales_return(data)
        self.assertEqual(self.notes, {})

    def test_duplicate_or_foreign_selection_fails_before_note_creation(self):
        for partial in (True, False):
            with self.subTest(partial=partial):
                data = self.payload(partial=partial)
                data["items"].append(data["items"][0].copy())
                with self.assertRaises(frappe.ValidationError):
                    pos.create_sales_return(data)
                data = self.payload(partial=partial)
                data["items"][1]["source_invoice"] = "PARENT"
                with self.assertRaises(frappe.ValidationError):
                    pos.create_sales_return(data)
        self.assertEqual(self.notes, {})

    def test_second_note_failure_rolls_back_both_group_handlers(self):
        for partial in (True, False):
            with self.subTest(partial=partial):
                self.fail_on = "ADD-ON"
                with self.assertRaisesRegex(frappe.ValidationError, "Simulated second"):
                    pos.create_sales_return(self.payload(partial=partial))
                self.assertIn(("submit", "PARENT"), self.calls)
                self.assertEqual(self.staged, {})
        self.assertEqual(frappe.db.rollback.call_count, 2)
        frappe.db.commit.assert_not_called()


class CreditNoteLinkTest(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.source = invoice("ADD-ON", custom_parent_delivery_invoice="PARENT", items=[Document(name="ITEM", qty=2)])
        self.note = invoice(
            "NOTE", is_return=1, return_against="ADD-ON", payments=[],
            items=[Document(sales_invoice_item="ITEM", qty=-1)],
        )
        self.request = Document(
            name="REQ", sales_invoice="PARENT", return_type="Partial Item Return", status="Partial Return Completed",
            company=self.source.company, customer=self.source.customer,
            items=[
                Document(source_invoice="PARENT", source_item="P-ITEM", return_qty=1, credit_note="PARENT-NOTE"),
                Document(source_invoice="ADD-ON", source_item="ITEM", return_qty=1, credit_note="NOTE"),
            ],
        )
        self.doc = self.stack.enter_context(patch.object(frappe, "get_doc", side_effect=lambda _kind, name: {
            "NOTE": self.note, "ADD-ON": self.source, "REQ": self.request,
        }[name]))
        self.links = self.stack.enter_context(patch.object(frappe, "get_all", return_value=["REQ"]))
        self.ledger = self.stack.enter_context(patch.object(pos, "_cod_return_ledger_application", return_value={"confirmed": True}))

    def test_grouped_partial_requires_exact_note_and_quantities_on_add_on_request_rows(self):
        self.source.custom_delivery_return_type = "Not Required"
        self.assertTrue(pos.get_delivery_return_application("NOTE")["confirmed"])
        self.links.assert_called_once_with("Delivery Return Item", filters={
            "parenttype": "Delivery Return Request", "parentfield": "items", "credit_note": "NOTE",
        }, pluck="parent", distinct=True)
        self.ledger.assert_called_once_with(self.source, self.note)

    def test_partial_parent_uses_legacy_same_invoice_item_mapping_if_source_is_empty(self):
        self.source.custom_parent_delivery_invoice = ""
        self.request.sales_invoice = "ADD-ON"
        self.request.items = [Document(source_item="ITEM", return_qty=1, credit_note="NOTE")]
        self.assertTrue(pos.get_delivery_return_application("NOTE")["confirmed"])

    def test_type_or_header_truthiness_without_a_proven_link_is_rejected(self):
        self.source.custom_delivery_return_type = "Not Required"
        self.source.custom_delivery_return_credit_note = "NOTE"
        self.links.return_value = []
        with self.assertRaises(frappe.ValidationError):
            pos.get_delivery_return_application("NOTE")
        self.ledger.assert_not_called()

    def test_partial_rejects_cross_source_cancelled_and_mismatched_allocations(self):
        tests = (
            (self.request.items[0], "credit_note", "NOTE"),
            (self.request.items[1], "return_qty", 2),
            (self.request, "sales_invoice", "OTHER"),
            (self.request, "status", "Cancelled"),
        )
        for doc, field, bad in tests:
            good = doc[field]
            doc[field] = bad
            with self.subTest(field=field), self.assertRaises(frappe.ValidationError):
                pos.get_delivery_return_application("NOTE")
            doc[field] = good
        self.ledger.assert_not_called()

    def test_full_requires_matching_source_pointer_and_exact_workflow_type(self):
        self.source.custom_delivery_return_type = "Full Order Cancellation"
        self.source.custom_delivery_return_status = "Return Completed"
        self.source.custom_delivery_return_credit_note = "NOTE"
        self.assertTrue(pos.get_delivery_return_application("NOTE")["confirmed"])
        self.links.assert_not_called()
        self.source.custom_delivery_return_credit_note = "SOME-OTHER-NOTE"
        self.links.return_value = []
        with self.assertRaises(frappe.ValidationError):
            pos.get_delivery_return_application("NOTE")
        self.assertEqual(self.ledger.call_count, 1)


class PaymentLedgerQueryTest(IsolatedTest):
    """Execute the real SELECT and pairing on in-memory rows. No site or MariaDB."""

    def setUp(self):
        super().setUp()
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE `tabPayment Ledger Entry` (
                company, party_type, party, account_type, account, account_currency,
                voucher_type, voucher_no, against_voucher_type, against_voucher_no,
                amount_in_account_currency, delinked
            );
            CREATE TABLE `tabJournal Entry` (
                name, docstatus, company, voucher_type, is_system_generated
            );
            CREATE TABLE `tabJournal Entry Account` (parent, parenttype, parentfield);
        """)
        self.source = invoice()
        self.note = invoice("NOTE", is_return=1, return_against=self.source.name)

        def sql(query, params, as_dict=False):
            self.assertTrue(as_dict)
            statement = re.sub(r"%\((\w+)\)s", r":\1", query)
            return [Document(row) for row in self.conn.execute(statement, params)]

        frappe.db.sql.side_effect = sql

    def row(self, voucher_type, voucher_no, target, amount, *, delinked=0, party=None):
        self.conn.execute(
            "INSERT INTO `tabPayment Ledger Entry` VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.source.company, "Customer", party or self.source.customer, "Receivable",
             self.source.debit_to, "EGP", voucher_type, voucher_no, "Sales Invoice", target, amount, delinked),
        )

    def journal(self, name, *, docstatus=1, system_generated=1, account_count=2):
        self.conn.execute("INSERT INTO `tabJournal Entry` VALUES (?, ?, ?, ?, ?)",
                          (name, docstatus, self.source.company, "Credit Note", system_generated))
        self.conn.executemany("INSERT INTO `tabJournal Entry Account` VALUES (?, ?, ?)",
                              [(name, "Journal Entry", "accounts")] * account_count)

    def application(self):
        return pos._cod_return_ledger_application(self.source, self.note)

    def test_direct_full_application_with_delivery_fee(self):
        self.row("Sales Invoice", "ORIGINAL", "ORIGINAL", 62)
        self.row("Sales Invoice", "NOTE", "ORIGINAL", -62)
        self.row("Sales Invoice", "NOTE", "ORIGINAL", -62, delinked=1)
        self.row("Sales Invoice", "NOTE", "ORIGINAL", -8, party="Foreign")
        actual = self.application()
        self.assertEqual(actual["amount_applied"], 62)
        self.assertEqual(actual["original_outstanding"], 0)
        self.assertEqual(actual["credit_note_outstanding"], 0)
        self.assertTrue(actual["confirmed"])

    def test_reconciliation_pair_credited_once_and_other_receipt_excluded(self):
        self.row("Sales Invoice", "ORIGINAL", "ORIGINAL", 110)
        self.row("Payment Entry", "RECEIPT", "ORIGINAL", -60)
        self.row("Sales Invoice", "NOTE", "NOTE", -50)
        self.journal("RECONCILIATION")
        self.row("Journal Entry", "RECONCILIATION", "ORIGINAL", -50)
        self.row("Journal Entry", "RECONCILIATION", "NOTE", 50)
        actual = self.application()
        self.assertEqual(actual["amount_applied"], 50)
        self.assertEqual(actual["original_outstanding"], 0)
        self.assertEqual(actual["credit_note_outstanding"], 0)
        self.assertTrue(actual["confirmed"])

    def test_direct_and_journal_components_are_additive_without_double_counting(self):
        self.row("Sales Invoice", "ORIGINAL", "ORIGINAL", 80)
        self.row("Sales Invoice", "NOTE", "ORIGINAL", -30)
        self.row("Sales Invoice", "NOTE", "NOTE", -20)
        self.journal("RECONCILIATION")
        self.row("Journal Entry", "RECONCILIATION", "ORIGINAL", -20)
        self.row("Journal Entry", "RECONCILIATION", "NOTE", 20)
        actual = self.application()
        self.assertEqual(actual["amount_applied"], 50)
        self.assertEqual(actual["original_outstanding"], 30)
        self.assertTrue(actual["confirmed"])

    def test_unmatched_cancelled_or_shared_journal_cannot_confirm_allocation(self):
        self.row("Sales Invoice", "ORIGINAL", "ORIGINAL", 62)
        self.row("Sales Invoice", "NOTE", "NOTE", -62)
        self.journal("UNMATCHED")
        self.row("Journal Entry", "UNMATCHED", "ORIGINAL", -62)
        self.row("Journal Entry", "UNMATCHED", "OTHER", 62)
        self.journal("RETIRED", docstatus=2)
        self.row("Journal Entry", "RETIRED", "ORIGINAL", -62, delinked=1)
        self.row("Journal Entry", "RETIRED", "NOTE", 62, delinked=1)
        self.journal("SHARED", account_count=3)
        self.row("Journal Entry", "SHARED", "ORIGINAL", -10)
        self.row("Journal Entry", "SHARED", "NOTE", 10)
        actual = self.application()
        self.assertEqual(actual["amount_applied"], 0)
        self.assertFalse(actual["confirmed"])

    def test_duplicate_amount_exceeding_issued_credit_is_unverified(self):
        self.row("Sales Invoice", "ORIGINAL", "ORIGINAL", 62)
        self.row("Sales Invoice", "NOTE", "ORIGINAL", -62)
        self.journal("UNEXPECTED")
        self.row("Journal Entry", "UNEXPECTED", "ORIGINAL", -62)
        self.row("Journal Entry", "UNEXPECTED", "NOTE", 62)
        actual = self.application()
        self.assertIsNone(actual["amount_applied"])
        self.assertFalse(actual["confirmed"])
