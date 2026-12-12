"""Isolated tests for Step 4A. No connected Frappe test runner or fixtures."""

from datetime import datetime, timedelta
from decimal import Decimal
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pharma_erp.pharma_erp import delivery_attempt as workflow
from pharma_erp.pharma_erp import driver_delivery_entitlement as service

START = datetime(2026, 12, 8, 14)
DONE = START + timedelta(minutes=30)
OLD, NEW = "a" * 32, "b" * 32
CONTEXT = dict(v=1, company="Cure", employee="E1", zone="ZONE", branch="Main Branch",
               delivery_shift="SHIFT", origin="Dispatch")
TARIFF = dict(name="ZONE", branch="Main Branch", warehouse="Stores - C", driver_rate_configured=1,
              driver_delivery_rate="15.00", driver_rate_revision=NEW)


def setUpModule():
    translation = patch.object(service, "_", side_effect=lambda message: message)
    translation.start()
    unittest.addModuleCleanup(translation.stop)


class Rejected(Exception):
    pass


def throw(message, error=None):
    raise Rejected(message)


class Doc(dict):
    def __init__(self, fields=None, *, before=None, **values):
        super().__init__(fields or {}, **values)
        self.before = before

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None

    def get_doc_before_save(self):
        return self.before

    def set(self, field, value):
        self[field] = value


def root(status="Out for Delivery", **extra):
    return Doc(**{
        "name": "INV", "docstatus": 1, "company": "Cure", "custom_order_type": "Home Delivery",
        "custom_delivery_status": status, "custom_current_delivery_attempt": "ATT",
        "custom_pharmacy_branch": "Main Branch", "custom_delivery_shift": "SHIFT",
        "custom_delivery_boy": "E1", "custom_delivery_zone": "ZONE", **extra,
    })


def attempt(**extra):
    return Doc(**{
        "name": "ATT", "company": "Cure", "parent_delivery_invoice": "INV", "delivery_boy": "E1",
        "delivery_zone": "ZONE", "attempt_status": "Out for Delivery", "is_current_attempt": 1,
        "departure_time": START, "delivery_event_context": CONTEXT.copy(), **extra,
    })


class TestDeployment(unittest.TestCase):
    @staticmethod
    def columns():
        rows = []
        for table, fields in (("tabDelivery Zone", service.ZONE_FIELDS), ("tabDelivery Attempt", service.ATTEMPT_FIELDS)):
            for field in fields:
                row = dict(table_name=table, fieldname=field, data_type="varchar", nullable="YES",
                           default_value=None, precision_value=None, scale_value=None, length_value=140)
                if field.endswith("_rate"):
                    row.update(data_type="decimal", precision_value=21, scale_value=2, nullable="NO", default_value="0.00")
                elif field == "driver_rate_configured":
                    row.update(data_type="int", nullable="NO", default_value="0")
                elif field == "delivery_event_context":
                    row.update(data_type="longtext")
                elif field in {"driver_rate_revision", "entitlement_currency", "entitlement_tariff_revision"}:
                    row.update(length_value=64)
                rows.append(row)
        return rows

    def test_absent_schema(self):
        db = Mock()
        db.sql.return_value = []
        self.assertFalse(service.storage_ready(db))
        self.assertEqual(db.sql.call_count, 1)

    def test_partial_schema(self):
        db = Mock()
        db.sql.return_value = self.columns()[:-1]
        self.assertFalse(service.storage_ready(db))
        self.assertEqual(db.sql.call_count, 1)

    def test_complete_fields_without_unique_index(self):
        db = Mock()
        db.sql.side_effect = [self.columns(), []]
        self.assertFalse(service.storage_ready(db))
        self.assertEqual(db.sql.call_count, 2)

    def test_nonnull_root_or_wrong_decimal_never_activates(self):
        for field, change in (("entitlement_root_invoice", {"nullable": "NO"}),
                              ("entitlement_rate", {"scale_value": 9})):
            with self.subTest(field=field):
                rows = self.columns()
                next(row for row in rows if row["fieldname"] == field).update(change)
                db = Mock()
                db.sql.return_value = rows
                self.assertFalse(service.storage_ready(db))

    def test_verified_storage_does_not_activate_awaiting_deployment(self):
        fake = SimpleNamespace(local=SimpleNamespace(site="cure.local"), db=Mock(), get_meta=Mock())
        with patch.object(service, "frappe", fake), patch.dict(service.os.environ, {}, clear=True):
            self.assertFalse(service.deployment_enabled())
            fake.db.sql.assert_not_called()

    def test_explicit_site_opt_in_also_requires_metadata_and_storage(self):
        fake = SimpleNamespace(local=SimpleNamespace(site="cure.local"),
                               db=Mock(), get_meta=Mock(return_value=Mock(has_field=Mock(return_value=True))))
        with patch.object(service, "frappe", fake), patch.dict(service.os.environ, {service.DEPLOYMENT_ENV:"cure.local"}):
            fake.db.sql.side_effect = [self.columns(), [{"index_name": "entitlement_root_invoice", "key_columns": 1}],
                                       [{"check_clause": "json_valid(`delivery_event_context`)"}]]
            self.assertTrue(service.deployment_enabled())
            fake.get_meta.return_value.has_field.return_value = False
            self.assertFalse(service.deployment_enabled())
            fake.local.site = "another.site"
            self.assertFalse(service.deployment_enabled())

    def test_disabled_process_does_not_register_tariff_rpc(self):
        with patch.dict(service.os.environ, {}, clear=True):
            self.assertNotIn(service.configure_tariff, service.frappe.whitelisted)


class TestTariff(unittest.TestCase):
    def setUp(self):
        self.zone = Mock()
        self.zone.branch, self.zone.warehouse = "Main Branch", "Stores - C"
        self.api = SimpleNamespace(
            local=SimpleNamespace(request=SimpleNamespace(method="POST")),
            session=SimpleNamespace(user="manager"),
            get_roles=Mock(return_value=["System Manager"]), get_doc=Mock(return_value=self.zone),
            throw=throw, PermissionError=Rejected,
        )
        for target, value in (
            ("frappe", self.api), ("deployment_enabled", Mock(return_value=True)),
            ("_zone_tariff", Mock(return_value=TARIFF.copy())),
            ("_zone_scope", Mock(return_value="Cure")),
            ("now_datetime", Mock(return_value=DONE)),
            ("uuid4", Mock(return_value=SimpleNamespace(hex=OLD))),
        ):
            patcher = patch.object(service, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_valid_rate_and_audit_changed(self):
        result = service.configure_tariff("ZONE", NEW, 1, "Review <signed>", "17.25")
        self.assertEqual(result, {"revision": OLD, "changed": True})
        self.zone.update.assert_called_once_with(dict(driver_rate_configured=1, driver_delivery_rate=Decimal("17.25"),
                                                       driver_rate_revision=OLD))
        self.zone.save.assert_called_once_with(ignore_permissions=True, ignore_version=False)
        note = self.zone.add_comment.call_args.args[1]
        for text in ("15.00", "17.25", OLD, NEW, "manager", "EGP", "Review &lt;signed&gt;", "14:30:00"):
            self.assertIn(text, note)
        self.assertNotIn("delivery_fee", str(self.zone.update.call_args))

    def test_configured_zero_is_valid(self):
        service.configure_tariff("ZONE", NEW, "true", "Zero approved", "0.00")
        self.assertEqual(self.zone.update.call_args.args[0]["driver_rate_configured"], 1)
        self.assertEqual(self.zone.update.call_args.args[0]["driver_delivery_rate"], Decimal("0.00"))

    def test_unconfigure_keeps_own_revision(self):
        service.configure_tariff("ZONE", NEW, 0, "Stop rate")
        self.assertEqual(self.zone.update.call_args.args[0], dict(driver_rate_configured=0,
                         driver_delivery_rate=Decimal("0.00"), driver_rate_revision=OLD))

    def test_unchanged_configuration_is_noop(self):
        self.assertEqual(service.configure_tariff("ZONE", NEW, 1, "Checked", "15.00"),
                         {"changed": False, "revision": NEW})
        self.zone.save.assert_not_called()
        self.zone.add_comment.assert_not_called()

    def test_stale_edit_after_first_commit(self):
        self.assertTrue(service.configure_tariff("ZONE", NEW, 1, "First buyer", "12")["changed"])
        service._zone_tariff.return_value.update(driver_rate_revision=OLD, driver_delivery_rate="12.00")
        with self.assertRaisesRegex(Rejected, "changed"):
            service.configure_tariff("ZONE", NEW, 1, "Old buyer", "14")
        self.assertEqual(self.zone.save.call_count, 1)

    def test_invalid_input_and_overflow(self):
        for bad in ("-0.00", "-1", "NaN", "inf", "1.001", "10000000000000000000", "bad", None, True,
                    "1234567890123456789.01"):
            with self.subTest(rate=bad), self.assertRaises(Rejected):
                service.configure_tariff("ZONE", NEW, 1, "Reason", bad)
        self.zone.save.assert_not_called()

    def test_reason_and_method_required(self):
        for reason in ("", "   ", "a" * 501):
            with self.subTest(reason=repr(reason[:15])), self.assertRaises(Rejected):
                service.configure_tariff("ZONE", NEW, 1, reason, "10")
        self.api.local.request.method = "GET"
        with self.assertRaises(Rejected):
            service.configure_tariff("ZONE", NEW, 1, "Reason", "10")

    def test_unauthorized_account_and_scope(self):
        for roles in (["Accounts Manager", "Pharmacy Financial Reporting"], ["Delivery Manager"], ["Delivery"], ["POS User"]):
            with self.subTest(roles=roles), self.assertRaises(Rejected):
                self.api.get_roles.return_value = roles
                service.configure_tariff("ZONE", NEW, 1, "Reason", "10")
        self.api.get_doc.assert_not_called()
        self.api.get_roles.return_value = ["System Manager"]
        from pharma_erp.pharma_erp.driver_delivery_summary_access import SummaryAccessError
        service._zone_scope.side_effect = SummaryAccessError
        with self.assertRaises(Rejected):
            service.configure_tariff("ZONE", NEW, 1, "Reason", "10")
        service._zone_tariff.assert_not_called()

    def test_save_failure_does_not_emit_audit_or_continue(self):
        self.zone.save.side_effect = RuntimeError("simulated storage failure")
        with self.assertRaises(RuntimeError):
            service.configure_tariff("ZONE", NEW, 1, "Reason", "16")
        self.zone.add_comment.assert_not_called()


class TestAttemptEvidence(unittest.TestCase):
    def setUp(self):
        def get_value(dt, name, field, **kwargs):
            if dt == "Pharmacy Shift Closing":
                return {"company": "Cure", "branch": "Main Branch"}
            if dt == "Company":
                return "EGP"

        self.db = Mock(get_value=Mock(side_effect=get_value), exists=Mock(return_value=True), sql=Mock(return_value=[]))
        self.exact = attempt()
        fake = SimpleNamespace(db=self.db, get_doc=Mock(return_value=self.exact), throw=throw,
                               PermissionError=Rejected)
        for target, value in (
            ("frappe", fake), ("_locked_root", Mock(return_value=root())),
            ("_zone_tariff", Mock(return_value=TARIFF.copy())), ("_scope_matches", Mock(return_value=True)),
            ("deployment_enabled", Mock(return_value=True)),
        ):
            patcher = patch.object(service, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_genuine_context_at_dispatch(self):
        invoice, row = root("Ready for Delivery"), attempt(delivery_event_context=None)
        service._locked_root.return_value = invoice
        row.insert = Mock(side_effect=lambda **kw: service._authorized("dispatch", row))
        self.assertTrue(service.insert_attempt(invoice, row, "Dispatch"))
        self.assertEqual(row.delivery_event_context, CONTEXT)
        self.assertFalse(service._authorized("dispatch", row))

    def test_shift_mismatch_does_not_invent_branch_or_shift(self):
        invoice = root(custom_pharmacy_branch="Other")
        service._locked_root.return_value = invoice
        self.exact.insert = Mock()
        service.insert_attempt(invoice, self.exact, "Compatibility")
        result = self.exact.delivery_event_context
        self.assertIsNone(result["branch"])
        self.assertIsNone(result["delivery_shift"])
        self.assertIsNone(result["zone"])
        self.assertEqual(result["origin"], "Compatibility")

    def test_internal_writers_refuse_when_deployment_disabled(self):
        service.deployment_enabled.return_value = False
        with self.assertRaises(Rejected):
            service.insert_attempt(root("Ready for Delivery"), self.exact, "Dispatch")
        with self.assertRaises(Rejected):
            service.save_success(self.exact, {"entitlement_rate": 10})
        self.assertFalse(self.exact.get("entitlement_rate"))

    def test_use_rate_at_success_and_preserve_snapshot_after_later_update(self):
        def clock():
            service._zone_tariff.assert_called_once_with("ZONE")
            return DONE

        exact, now, seal = service.complete_attempt_evidence(root(), self.exact, clock)
        self.assertIs(exact, self.exact)
        self.assertEqual(now, DONE)
        self.assertEqual(seal["entitlement_rate"], Decimal("15.00"))
        self.assertEqual(seal["entitlement_tariff_revision"], NEW)
        service._zone_tariff.return_value.update(driver_delivery_rate="20.00", driver_rate_revision=OLD)
        self.assertEqual((seal["entitlement_rate"], seal["entitlement_tariff_revision"]), (Decimal("15.00"), NEW))

    def test_missing_rate_completes_as_unresolved(self):
        service._zone_tariff.return_value.update(driver_rate_configured=0)
        _, _, seal = service.complete_attempt_evidence(root(), self.exact, lambda: DONE)
        self.assertEqual(seal["entitlement_status"], "Unresolved")
        self.assertEqual(seal["entitlement_unresolved_reason"], "Missing Driver Rate")
        self.assertEqual(seal["entitlement_root_invoice"], "INV")

    def test_inflight_compatibility_does_not_earn_when_timestamps_are_ordered(self):
        for context in (None, {**CONTEXT, "origin": "Compatibility"}):
            with self.subTest(context=context):
                self.exact["delivery_event_context"] = context
                _, _, seal = service.complete_attempt_evidence(root(), self.exact, lambda: DONE)
                self.assertEqual(seal["entitlement_unresolved_reason"], "Missing Dispatch Evidence")

    def test_missing_tariff_revision_cannot_confirm(self):
        service._zone_tariff.return_value.update(driver_rate_revision=None)
        _, _, seal = service.complete_attempt_evidence(root(), self.exact, lambda: DONE)
        self.assertEqual(seal["entitlement_unresolved_reason"], "Missing Rate Revision")

    def test_credit_note_and_addon_cannot_claim_original(self):
        for modifier in ({"is_return":1}, {"custom_add_on_delivery_invoice":1}, {"custom_parent_delivery_invoice":"OTHER"}):
            with self.subTest(modifier=modifier), self.assertRaises(Rejected):
                service._locked_root.return_value = root(**modifier)
                service.complete_attempt_evidence(root(), self.exact, lambda: DONE)

    def test_duplicate_or_completed_attempt_conflicts(self):
        self.db.sql.return_value = [{"name":"OTHER-DELIVERED"}]
        with self.assertRaisesRegex(Rejected, "already"):
            service.complete_attempt_evidence(root(), self.exact, lambda: DONE)
        self.db.sql.return_value = []
        service._locked_root.return_value = root("Delivered")
        with self.assertRaisesRegex(Rejected, "no longer"):
            service.complete_attempt_evidence(root(), self.exact, lambda: DONE)
        service._zone_tariff.assert_not_called()

    def test_reassignment_credits_locked_current_attempt(self):
        self.exact["delivery_boy"] = "E2"
        self.exact["delivery_event_context"] = {**CONTEXT, "employee": "E2"}
        service._locked_root.return_value = root(custom_delivery_boy="E2")
        _, _, seal = service.complete_attempt_evidence(root(), self.exact, lambda: DONE)
        self.assertEqual(seal["entitlement_status"], "Confirmed")

    def test_rate_selection_date_with_scope_conflict_is_unresolved(self):
        service._locked_root.return_value = root(custom_delivery_shift="SHIFT2")
        _, _, seal = service.complete_attempt_evidence(root(), self.exact, lambda: DONE)
        self.assertEqual(seal["entitlement_unresolved_reason"], "Scope Conflict")

    def test_free_or_discounted_sale_uses_tariff_only(self):
        service._locked_root.return_value.update(custom_delivery_fee=0, discount_amount=50)
        _, _, seal = service.complete_attempt_evidence(root(), self.exact, lambda: DONE)
        self.assertEqual(seal["entitlement_rate"], Decimal("15.00"))


class TestImmutableEvidence(unittest.TestCase):
    def setUp(self):
        self.api = SimpleNamespace(throw=throw, PermissionError=Rejected, db=Mock())
        for target, value in (("frappe", self.api), ("deployment_enabled", Mock(return_value=True))):
            patcher = patch.object(service, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def sealed(self):
        return attempt(entitlement_root_invoice="INV", entitlement_status="Confirmed", entitlement_rate=15,
                       entitlement_currency="EGP", entitlement_tariff_revision=NEW, is_current_attempt=0,
                       attempt_status="Delivered", attempt_outcome="Delivered", delivered_at=DONE, closed_at=DONE)

    def test_client_flags_cannot_authorize_evidence(self):
        row = attempt(flags={"ignore_permissions":True, "writer":True}, entitlement_root_invoice="INV")
        with self.assertRaises(Rejected):
            service.guard_attempt(row)

    def test_external_delivered_insert_is_rejected(self):
        row = attempt(delivery_event_context=None, attempt_status="Delivered",
                      delivered_at=DONE, is_current_attempt=0)
        with self.assertRaisesRegex(Rejected, "successful delivery"):
            service.guard_attempt(row)

    def test_root_claim_and_success_protected_even_on_writer_rollback(self):
        service.deployment_enabled.return_value = False
        old = self.sealed()
        for field, value in (("entitlement_root_invoice", None), ("delivered_at", START), ("delivery_boy", "E2"),
                             ("delivery_zone", "OTHER"), ("delivery_event_context", None),
                             ("entitlement_rate", 23), ("entitlement_tariff_revision", OLD)):
            with self.subTest(field=field), self.assertRaises(Rejected):
                row = Doc(old, before=old)
                row[field] = value
                service.guard_attempt(row)

    def test_immutable_fields_cannot_be_deleted(self):
        with self.assertRaises(Rejected):
            service.guard_attempt_delete(self.sealed())
        with self.assertRaises(Rejected):
            service.guard_attempt_delete(attempt())

    def test_return_annotation_preserves_snapshot_and_native_json_representation(self):
        old = self.sealed()
        row = Doc(old, before=old, notes="Verified legitimate return annotation")
        row["delivery_event_context"] = json.dumps(CONTEXT)
        service.guard_attempt(row)
        self.assertEqual(row.entitlement_rate, 15)
        self.assertEqual(row.delivered_at, DONE)

    def test_noninternal_active_attempt_creation_rejected(self):
        with self.assertRaises(Rejected):
            service.guard_attempt(attempt(delivery_event_context=None))

    def test_returned_attempt_can_receive_ordinary_addon_annotation(self):
        old = attempt(attempt_status="Returned to Pharmacy", attempt_outcome="Returned for Add-on",
                      is_current_attempt=0, closed_at=DONE)
        row = Doc(old, before=old, add_on_invoice="INV-ADD")
        row.save = Mock(side_effect=lambda **kw: service.guard_attempt(row))
        service._save_attempt_transition(row, root(), "add_on_link")
        self.assertFalse(row.get("entitlement_root_invoice"))

    def test_guard_blocks_root_zone_and_pointer_replacement(self):
        old = root()
        self.api.db.get_value.return_value = attempt()
        for updates in ({"custom_delivery_zone":"OTHER"}, {"custom_current_delivery_attempt":""},
                        {"custom_current_delivery_attempt":"FAKE"}):
            with self.subTest(updates=updates), self.assertRaises(Rejected):
                service.guard_invoice_zone(Doc(old, **updates), old)

    def test_guard_rejects_addon_zone_edit_when_active(self):
        old = root(custom_parent_delivery_invoice="INV", name="ADD")
        self.api.db.get_value.side_effect = [root(), attempt()]
        with self.assertRaises(Rejected):
            service.guard_invoice_zone(Doc(old, custom_delivery_zone="OTHER"), old)

    def test_guard_allows_pointer_clear_after_verified_attempt_close(self):
        old = root()
        self.api.db.get_value.return_value = self.sealed()
        service.guard_invoice_zone(Doc(old, custom_current_delivery_attempt=""), old)

    def test_guard_allows_verified_dispatch_pointer(self):
        old = root("Ready for Delivery", custom_current_delivery_attempt="")
        self.api.db.get_value.return_value = attempt()
        service.guard_invoice_zone(Doc(old, custom_current_delivery_attempt="ATT",
                                       custom_departure_time=START, custom_delivery_status="Out for Delivery"), old)

    def test_zone_native_rate_edit_and_renaming_are_denied(self):
        configured = Doc(TARIFF, before=Doc(TARIFF))
        configured["driver_delivery_rate"] = Decimal("22.00")
        with self.assertRaises(Rejected):
            service.guard_zone(configured)
        with self.assertRaises(Rejected):
            service.guard_zone_delete(Doc(TARIFF))
        with self.assertRaises(Rejected):
            service.guard_zone_rename(Doc(TARIFF))

    def test_unnamed_copy_has_no_protected_evidence_even_when_no_copy_is_ignored(self):
        for fields, original in ((service.ATTEMPT_FIELDS, self.sealed()), (service.ZONE_FIELDS, Doc(TARIFF))):
            with self.subTest(fields=fields):
                payload = dict(original, name=None, __islocal=1)
                new = service.omit_new_copy_evidence(payload, payload.copy(), fields)
                self.assertTrue(set(fields).isdisjoint(new))
                self.assertEqual(service.omit_new_copy_evidence(original, dict(original), fields), dict(original))

    def test_copy_metadata_is_readonly_and_no_copy(self):
        from pathlib import Path
        here = Path(__file__).resolve().parent / "doctype"
        for name, names in (("delivery_attempt", service.ATTEMPT_FIELDS), ("delivery_zone", service.ZONE_FIELDS)):
            meta = json.loads((here / name / f"{name}.json").read_bytes())
            fields = {row["fieldname"]: row for row in meta["fields"]}
            for key in names:
                self.assertTrue(all(fields[key][prop] == 1 for prop in ("read_only", "no_copy", "permlevel")))
            if name == "delivery_attempt":
                claim = fields["entitlement_root_invoice"]
                self.assertEqual((claim["fieldtype"], claim["options"], claim["unique"]), ("Link", "Sales Invoice", 1))
                self.assertNotIn("default", claim)


class TestCommonCompletion(unittest.TestCase):
    def completion(self, *, enabled, current=None, error=None):
        invoice = root()
        row = current if current is not None else attempt()
        row["save"] = Mock()
        clock = Mock(side_effect=[DONE, DONE + timedelta(seconds=1)])
        depart = Mock(side_effect=lambda invoice, **kwargs: row.set("departure_time", clock()) or row)
        def seal(invoice, current_attempt, clock):
            return current_attempt, clock(), {"entitlement_root_invoice": invoice.name}

        def write(attempt, evidence):
            if error:
                raise error
            attempt.update(evidence)
            attempt.save(ignore_permissions=True)

        with (
            patch.object(workflow, "get_current_attempt", return_value=current),
            patch.object(workflow, "attempt_doctype_exists", return_value=True),
            patch.object(workflow, "start_delivery_attempt", depart),
            patch.object(workflow, "now_datetime", clock),
            patch.object(workflow, "set_attempt_value", side_effect=lambda d, k, v: d.set(k, v)),
            patch.object(workflow, "set_invoice_value", side_effect=lambda d, k, v: d.set(k, v)),
            patch.object(workflow, "sales_invoice_has", return_value=False),
            patch.object(service, "deployment_enabled", return_value=enabled),
            patch.object(service, "complete_attempt_evidence", side_effect=seal) as sealed,
            patch.object(service, "save_success", side_effect=write),
        ):
            if error:
                with self.assertRaises(type(error)):
                    workflow.complete_delivery_attempt(invoice)
                self.assertIsNone(invoice.get("custom_delivery_time"))
                row.save.assert_not_called()
            else:
                workflow.complete_delivery_attempt(invoice)
            return invoice, row, depart, sealed

    def test_legacy_inactive_path_reproduces_chronology_defect(self):
        invoice, row, depart, sealed = self.completion(enabled=False)
        self.assertGreater(row.departure_time, row.delivered_at)
        self.assertEqual(invoice.custom_delivery_time, row.delivered_at)
        self.assertTrue(depart.call_args.kwargs["compatibility"])
        sealed.assert_not_called()

    def test_corrected_order_with_one_success_time(self):
        invoice, row, depart, _ = self.completion(enabled=True)
        self.assertGreater(row.delivered_at, row.departure_time)
        self.assertEqual(row.delivered_at, row.closed_at)
        self.assertEqual(invoice.custom_delivery_time, row.delivered_at)
        self.assertEqual(row.entitlement_root_invoice, "INV")
        self.assertTrue(depart.call_args.kwargs["compatibility"])

    def test_genuine_departure_is_unchanged(self):
        invoice, row, depart, _ = self.completion(enabled=True, current=attempt())
        depart.assert_not_called()
        self.assertEqual(row.departure_time, START)
        self.assertEqual(row.closed_at, invoice.custom_delivery_time)

    def test_normal_delivery_outputs_match_control_except_entitlement(self):
        old_invoice, old_row, _, _ = self.completion(enabled=False, current=attempt())
        new_invoice, new_row, _, _ = self.completion(enabled=True, current=attempt())
        self.assertEqual(old_invoice, new_invoice)
        self.assertEqual(
            {k: v for k, v in new_row.items() if k != "save" and not k.startswith("entitlement_")},
            {k: v for k, v in old_row.items() if k != "save"},
        )
        self.assertEqual(new_row.entitlement_root_invoice, "INV")

    def test_persistence_failure_is_raised_before_mirroring(self):
        self.completion(enabled=True, current=attempt(), error=RuntimeError("database conflict"))

    def test_writer_rollback_keeps_ordinary_completion_for_unsealed_dispatch(self):
        invoice, row, _, sealed = self.completion(enabled=False, current=attempt())
        self.assertEqual(row.delivery_event_context, CONTEXT)
        self.assertFalse(row.get("entitlement_root_invoice"))
        self.assertEqual(invoice.custom_delivery_time, row.delivered_at)
        sealed.assert_not_called()


class TestTariffAccess(unittest.TestCase):
    def test_explicit_scope_and_native_write_are_required(self):
        from pharma_erp.pharma_erp import driver_delivery_summary_access as access
        from pharma_erp.pharma_erp.branch_operational_integration import resolve_role_context
        from pharma_erp.pharma_erp.test_driver_delivery_summary import MockFrappe

        zone = Doc(branch="Main Branch", warehouse="Stores - C")
        rules = {dt: [{"doc": name}] for dt,name in (
            ("Company", "Cure"), ("Branch", "Main Branch"), ("Warehouse", "Stores - C"),
        )}
        with patch(f"{resolve_role_context.__module__}.resolve_role_context",
                   return_value={"company":"Cure", "branch":"Main Branch", "warehouse":"Stores - C"}):
            access.authorize_tariff(MockFrappe(["System Manager"], rules=rules), zone, "Cure")
            for dt in rules:
                other = rules | {dt:[{"doc":"unapproved"}]}
                with self.subTest(doctype=dt), self.assertRaises(access.SummaryAccessError):
                    access.authorize_tariff(MockFrappe(["System Manager"], rules=other), zone, "Cure")
            with self.assertRaises(access.SummaryAccessError):
                access.authorize_tariff(MockFrappe(["System Manager"], rules=rules, denies={"Delivery Zone"}), zone, "Cure")


class TestR1SchemaGate(unittest.TestCase):
    def storage(self, checks, columns=None):
        db = Mock()
        db.sql.side_effect = [columns or TestDeployment.columns(), [{"index_name": "root", "key_columns": 1}],
                              [{"check_clause": clause} for clause in checks]]
        return db

    def test_absent_json_constraint(self):
        self.assertFalse(service.storage_ready(self.storage([])))

    def test_wrong_field_or_permissive_expression_is_rejected(self):
        for clause in ("json_valid(`other_context`)", "json_valid(`delivery_event_context`) or 1",
                       "char_length(`delivery_event_context`) > 0", "not json_valid(`delivery_event_context`)"):
            with self.subTest(clause=clause):
                self.assertFalse(service.storage_ready(self.storage([clause])))

    def test_native_json_constraint_scoped_to_attempt_table(self):
        db = self.storage(["json_valid(`other_context`)", "JSON_VALID ( `delivery_event_context` )"])
        self.assertTrue(service.storage_ready(db))
        db.sql.assert_called_with(service.JSON_CHECK_SQL, as_dict=True)
        self.assertIn("CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME='tabDelivery Attempt'", service.JSON_CHECK_SQL)

    def test_incorrect_json_shape_is_rejected_even_with_valid_constraint(self):
        for change in ({"nullable": "NO"}, {"data_type": "text"}, {"default_value": "'{}'"}):
            with self.subTest(change=change):
                columns = TestDeployment.columns()
                next(col for col in columns if col["fieldname"] == "delivery_event_context").update(change)
                self.assertFalse(service.storage_ready(self.storage(["json_valid(`delivery_event_context`)"], columns)))


def _controller():
    path = Path(__file__).parent / "doctype/delivery_attempt/delivery_attempt.py"
    spec = spec_from_file_location("isolated_delivery_attempt_controller", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DeliveryAttempt


class TestR1LifecycleProtection(unittest.TestCase):
    def setUp(self):
        self.controller = _controller()
        self.enterContext(patch.object(service, "frappe", SimpleNamespace(throw=throw, PermissionError=Rejected)))
        self.enabled = self.enterContext(patch.object(service, "deployment_enabled", return_value=True))
        self.active = attempt(attempt_outcome="Pending", attempt_number=2, previous_attempt="FIRST", delivery_trip="TRIP",
                              delivery_trip_stop_row="STOP", trip_stop_sequence=1, company="Cure",
                              delivery_user="driver", creation=START, expected_collection_at_departure=Decimal("202.50"))

    def reject(self, changes, before=None):
        prior = self.active if before is None else before
        with self.assertRaises(Rejected):
            self.controller.before_validate(Doc(prior, before=prior, **changes))

    def test_original_five_field_change_is_rejected(self):
        self.reject(dict(attempt_status="Returned to Pharmacy", attempt_outcome="Returned for Add-on",
                         is_current_attempt=0, returned_to_pharmacy_at=DONE, closed_at=DONE))

    def test_single_lifecycle_field_changes_are_rejected(self):
        for field, value in (
            ("attempt_status", "Failed"), ("attempt_outcome", "Delivery Failed"), ("is_current_attempt", 0),
            ("return_started_at", START), ("returned_to_pharmacy_at", DONE), ("closed_at", DONE),
            ("delivered_at", DONE), ("delivery_issue", "Wrong Address"), ("issue_reason", "Forged"),
            ("delivery_duration_mins", 10), ("return_duration_mins", 10), ("total_attempt_duration_mins", 10),
            ("add_on_requested", 1), ("add_on_request_notes", "Forged"), ("add_on_invoice", "ADD"),
        ):
            with self.subTest(field=field):
                self.reject({field: value})

    def test_identity_chronology_and_relationships_are_immutable(self):
        for field, value in (
            ("name", "OTHER"), ("parent_delivery_invoice", "OTHER"), ("previous_attempt", "OTHER"),
            ("company", "OTHER"), ("delivery_boy", "E2"), ("delivery_user", "another-driver"),
            ("delivery_zone", "OTHER"), ("delivery_trip", "OTHER"), ("delivery_trip_stop_row", "OTHER"),
            ("trip_stop_sequence", 2), ("attempt_number", 1), ("attempt_type", "Manager Retry"),
            ("creation", DONE), ("departure_time", DONE), ("expected_collection_at_departure", 0),
        ):
            with self.subTest(field=field):
                self.reject({field: value})

    def test_closed_and_legacy_attempts_cannot_be_reopened_or_rewritten(self):
        for status in ("Returned to Pharmacy", "Failed", "Delivered"):
            prior = attempt(attempt_status=status, is_current_attempt=0, closed_at=DONE, delivery_event_context=None)
            with self.subTest(status=status):
                self.reject(dict(attempt_status="Out for Delivery", is_current_attempt=1, closed_at=None), prior)
                self.reject(dict(closed_at=START), prior)
        self.reject(dict(returned_to_pharmacy_at=DONE), attempt(delivery_event_context=None))

    def test_external_fabricated_drafts_deletes_and_renames_are_rejected(self):
        for status in ("Out for Delivery", "Returning to Pharmacy", "Returned to Pharmacy", "Failed", "Delivered"):
            row = attempt(attempt_status=status, is_current_attempt=0, delivery_event_context=None)
            for action in (self.controller.before_validate, self.controller.on_trash,
                           lambda doc: self.controller.before_rename(doc, "ATT", "NEW")):
                with self.subTest(status=status, action=action.__name__), self.assertRaises(Rejected):
                    action(row)

    def test_client_flag_does_not_skip_guard_in_frappe_save_order(self):
        from frappe.model.document import Document

        row = Doc(self.active, before=self.active, attempt_status="Failed")
        row.flags = SimpleNamespace(ignore_validate=True, ignore_permissions=True, writer="full_return_close")
        row._action = "save"
        row.reset_seen = Mock()
        row.run_method = Mock(side_effect=lambda method: getattr(self.controller, method)(row))
        with self.assertRaises(Rejected):
            Document.run_before_save_methods(row)
        row.run_method.assert_called_once_with("before_validate")

    def test_wrong_document_invoice_operation_or_extra_field_is_rejected(self):
        row = Doc(self.active, before=self.active, attempt_status="Returning to Pharmacy", return_started_at=DONE)
        copy = Doc(row, before=self.active)
        with service._writer("full_return_start", row, invoice="INV"), self.assertRaises(Rejected):
            self.controller.before_validate(copy)
        row.save = Mock(side_effect=lambda **kw: self.controller.before_validate(row))
        for operation, invoice in (("full_return_start", root(name="OTHER")), ("full_return_close", root())):
            with self.subTest(operation=operation, invoice=invoice.name), self.assertRaises(Rejected):
                service._save_attempt_transition(row, invoice, operation)
        row["delivery_boy"] = "E2"
        with self.assertRaises(Rejected):
            service._save_attempt_transition(row, root(), "full_return_start")
        row["delivery_boy"] = "E1"
        row["add_on_invoice"] = "UNRELATED"
        with self.assertRaises(Rejected):
            service._save_attempt_transition(row, root(), "full_return_start")

    def test_writer_authority_is_cleared_after_rejection_and_persistence_failure(self):
        row = Doc(self.active, before=self.active, return_started_at=DONE, attempt_status="Returning to Pharmacy")
        def validate_and_fail(**kwargs):
            self.controller.before_validate(row)
            raise RuntimeError("simulated persistence failure")

        row.save = Mock(side_effect=validate_and_fail)
        with self.assertRaisesRegex(RuntimeError, "simulated persistence failure"):
            service._save_attempt_transition(row, root(), "full_return_start")
        self.assertIsNone(service._AUTHORITY.get())
        with self.assertRaises(Rejected):
            self.controller.before_validate(row)

    def test_note_save_allows_equivalent_native_datetime_currency_and_json(self):
        proposal = Doc(self.active, before=self.active, notes="Operator note", departure_time=str(START),
                       creation=START.isoformat(), expected_collection_at_departure=202.50,
                       delivery_event_context=json.dumps(CONTEXT), entitlement_rate="0.00")
        self.controller.before_validate(proposal)

    def test_add_on_reference_cannot_be_set_or_replaced_by_native_save(self):
        prior = attempt(attempt_status="Returned to Pharmacy", is_current_attempt=0, closed_at=DONE,
                        returned_to_pharmacy_at=DONE, attempt_outcome="Returned for Add-on")
        self.reject(dict(add_on_invoice="ADD"), prior)
        prior["add_on_invoice"] = "EXISTING-ADD"
        self.reject(dict(add_on_invoice="REPLACEMENT"), prior)

    def test_captured_and_sealed_evidence_remains_protected_without_opt_in(self):
        self.enabled.return_value = False
        self.reject(dict(attempt_status="Failed"))
        sealed = attempt(attempt_status="Delivered", attempt_outcome="Delivered", delivered_at=DONE, closed_at=DONE,
                         is_current_attempt=0, entitlement_root_invoice="INV", entitlement_status="Confirmed",
                         entitlement_rate=15)
        self.reject(dict(delivery_issue="Other"), sealed)
        with self.assertRaises(Rejected):
            self.controller.on_trash(sealed)
        legacy = attempt(delivery_event_context=None)
        self.controller.before_validate(Doc(legacy, before=legacy, notes="Available under legacy behavior"))

    def test_success_authority_cannot_seal_without_the_success_transition(self):
        row = Doc(self.active, before=self.active)
        row.save = Mock(side_effect=lambda **kwargs: self.controller.before_validate(row))
        with self.assertRaises(Rejected):
            service.save_success(row, dict(entitlement_root_invoice="INV", entitlement_status="Confirmed"))
        self.assertIsNone(service._AUTHORITY.get())


class TestR1DeliveryWorkflow(unittest.TestCase):
    def setUp(self):
        from pharma_erp.pharma_erp import delivery_partial_return, delivery_return_workflow

        self.returns = delivery_return_workflow
        self.partial = delivery_partial_return
        self.controller = _controller()
        self.rows, self.invoices, self.saved = {}, {}, []
        self.time = START
        fields_path = Path(__file__).parent / "doctype/delivery_attempt/delivery_attempt.json"
        self.fields = {field["fieldname"]: field for field in json.loads(fields_path.read_bytes())["fields"]}
        self.db = SimpleNamespace(exists=self.exists, get_value=self.get_value, sql=Mock(return_value=[]))
        api = SimpleNamespace(db=self.db, get_doc=self.get_doc, new_doc=self.new_doc, get_meta=self.get_meta,
                              get_all=self.get_all, throw=throw, PermissionError=Rejected,
                              session=SimpleNamespace(user="driver"), _dict=lambda data: SimpleNamespace(**data),
                              format_value=lambda value, options: str(value))
        for module in (workflow, service, self.returns):
            self.enterContext(patch.object(module, "frappe", api))
            self.enterContext(patch.object(module, "now_datetime", side_effect=lambda: self.time))
        for module in (workflow, self.returns):
            self.enterContext(patch.object(module, "_", side_effect=lambda message: message))
        self.enabled = self.enterContext(patch.object(service, "deployment_enabled", return_value=True))
        self.enterContext(patch.object(service, "_locked_root", side_effect=self.invoices.__getitem__))
        self.enterContext(patch.object(service, "_zone_tariff", return_value=TARIFF.copy()))
        self.enterContext(patch.object(service, "_scope_matches", return_value=True))
        snapshot = SimpleNamespace(grand_total=100, prepaid_amount=25, outstanding_amount=75, item_count=2)
        self.enterContext(patch.object(workflow, "delivery_group_snapshot", return_value=snapshot))
        self.ensure_request = self.enterContext(patch.object(self.partial, "ensure_full_return_request", return_value=None))
        self.enterContext(patch.object(self.partial, "get_active_request", return_value=None))
        self.arrival = self.enterContext(patch.object(self.returns, "_sync_full_return_request_arrival"))
        self.enterContext(patch.object(self.returns, "_mark_trip_stop_failed", return_value=""))

    def new_invoice(self, name="INV", status="Ready for Delivery", driver="E1"):
        class Invoice(Doc):
            def __setattr__(self, name, value):
                if name in self:
                    self[name] = value
                else:
                    super().__setattr__(name, value)

        invoice = Invoice(root(status, name=name, custom_current_delivery_attempt="", custom_delivery_boy=driver,
                               doctype="Sales Invoice", customer="CUSTOMER", customer_address="ADDRESS",
                               currency="EGP", outstanding_amount=0))
        invoice.flags = SimpleNamespace()
        invoice.save = Mock()
        invoice.add_comment = Mock()
        invoice.check_permission = Mock()
        self.invoices[name] = invoice
        return invoice

    def exists(self, doctype, name):
        if doctype == "Delivery Attempt":
            return name in self.rows
        if doctype == "Sales Invoice":
            return name in self.invoices
        return doctype in {"DocType", "Employee"}

    def get_value(self, doctype, name, field, **kwargs):
        if doctype == "Pharmacy Shift Closing":
            return {"company": "Cure", "branch": "Main Branch"}
        if doctype == "Company":
            return "EGP"
        if doctype == "Delivery Zone":
            return name
        if doctype == "Employee":
            return {"user_id": "agent"}
        return self.rows[name].get(field)

    def get_doc(self, doctype, name, **kwargs):
        table = self.rows if doctype == "Delivery Attempt" else self.invoices
        return table[name]

    def get_meta(self, doctype):
        def get_field(field):
            return SimpleNamespace(options=self.fields.get(field, {}).get("options"))
        return SimpleNamespace(has_field=lambda field: doctype != "Delivery Attempt" or field in self.fields,
                               get_field=get_field)

    def get_all(self, doctype, filters, **kwargs):
        if doctype != "Delivery Attempt":
            return []
        rows = [row for row in self.rows.values() if all(row.get(k) == v for k, v in filters.items())]
        return sorted(rows, key=lambda row: row.get("attempt_number") or 0, reverse=True)

    def new_doc(self, doctype):
        row = Doc(doctype=doctype, name=f"ATT-{len(self.rows) + 1}", creation=self.time)
        def persist(**kwargs):
            self.controller.before_validate(row)
            self.rows[row.name] = row
            row.before = Doc(row)
            self.saved.append((row.name, row.attempt_status))
            return row

        row.insert = persist
        row.save = persist
        return row

    def test_dispatch_success_with_established_entitlement_rules(self):
        invoice = self.new_invoice()
        row = workflow.start_delivery_attempt(invoice)
        self.time = DONE
        workflow.complete_delivery_attempt(invoice)
        self.assertEqual((row.departure_time, row.delivered_at, row.closed_at), (START, DONE, DONE))
        self.assertEqual((row.entitlement_root_invoice, row.entitlement_rate, row.entitlement_status),
                         (invoice.name, Decimal("15.00"), "Confirmed"))
        self.assertEqual(self.saved, [(row.name, "Out for Delivery"), (row.name, "Delivered")])
        self.assertIsNone(service._AUTHORITY.get())

    def test_customer_return_start_arrival_and_repeat_preserve_first_arrival(self):
        invoice = self.new_invoice()
        row = workflow.start_delivery_attempt(invoice)
        self.time += timedelta(minutes=10)
        self.returns.request_customer_return(invoice, "Customer Refused Order", "Refused on arrival")
        self.assertEqual((row.attempt_status, row.return_started_at, row.issue_reason),
                         ("Returning to Pharmacy", self.time, "Refused on arrival"))
        self.assertTrue(row.is_current_attempt)
        self.ensure_request.assert_called_once()
        self.time = DONE
        self.returns.mark_invoice_returned(invoice)
        self.assertEqual((row.attempt_status, row.attempt_outcome, row.is_current_attempt),
                         ("Returned to Pharmacy", "Customer Refused Order", 0))
        self.assertEqual((row.returned_to_pharmacy_at, row.closed_at, row.return_duration_mins), (DONE, DONE, 20))
        self.assertEqual(invoice.get(workflow.CURRENT_ATTEMPT_FIELD), "")
        snapshot = self.saved.copy()
        self.time += timedelta(minutes=5)
        self.returns.mark_invoice_returned(invoice)
        self.assertEqual(self.saved, snapshot)
        self.assertEqual(row.closed_at, DONE)
        self.arrival.assert_called_once()

    def test_failed_return_closes_only_the_expected_attempt(self):
        invoice = self.new_invoice()
        row = workflow.start_delivery_attempt(invoice)
        original = self.returns._select_options
        def select_options(doctype, field):
            return ["Failed"] if field == "attempt_status" else original(doctype, field)

        with patch.object(self.returns, "_select_options", side_effect=select_options):
            self.returns._close_attempt_for_return(invoice, "Unknown Failure", "Failure note", DONE)
        self.assertEqual((row.attempt_status, row.attempt_outcome, row.issue_reason, row.closed_at),
                         ("Failed", "Delivery Failed", "Failure note", DONE))

    def test_add_on_withdrawal_resumes_open_attempt_then_allow_return_and_link(self):
        invoice = self.new_invoice()
        row = workflow.start_delivery_attempt(invoice)
        self.time += timedelta(minutes=10)
        workflow.request_add_on_return(invoice, "Additional item")
        workflow.cancel_add_on_request(invoice, "Customer withdrew", actor="manager")
        self.assertEqual((row.attempt_status, row.is_current_attempt, row.return_started_at), ("Out for Delivery", 1, None))
        workflow.request_add_on_return(invoice, "New additional item")
        self.time = DONE
        workflow.finish_return_to_pharmacy(invoice)
        self.assertEqual((row.attempt_outcome, row.returned_to_pharmacy_at), ("Returned for Add-on", DONE))
        workflow.mark_add_on_invoice_created(invoice, "ADD")
        self.assertEqual((row.add_on_invoice, row.closed_at, row.is_current_attempt), ("ADD", DONE, 0))
        self.time += timedelta(minutes=5)
        next_row = workflow.start_delivery_attempt(invoice)
        self.assertEqual((next_row.previous_attempt, next_row.attempt_type), (row.name, "Redelivery After Add-on"))

    def test_full_return_redispatch_and_reassignment_leave_history_unchanged(self):
        from pharma_erp.pharma_erp import delivery_trip

        invoice = self.new_invoice()
        first = workflow.start_delivery_attempt(invoice)
        request = Doc(name="RETURN", return_type=self.partial.RETURN_TYPE_FULL, status=self.partial.STATUS_RETURNING)
        request.flags = SimpleNamespace()
        request.save = Mock()
        self.ensure_request.return_value = request
        self.returns.request_customer_return(invoice, "Customer Not Answering")
        self.time = DONE
        self.returns.mark_invoice_returned(invoice)
        history = dict(first)
        with (patch.object(self.partial, "get_active_request", return_value=request),
              patch.object(delivery_trip, "get_active_trip_for_invoice", return_value=None),
              patch.object(delivery_trip, "clear_invoice_trip_link")):
            self.returns.reopen_returned_order_for_redelivery(invoice.name, actor="manager")
        invoice["custom_delivery_boy"] = "E2"
        self.time += timedelta(minutes=5)
        retry = workflow.start_delivery_attempt(invoice)
        self.time += timedelta(minutes=10)
        workflow.complete_delivery_attempt(invoice)
        self.assertEqual(dict(first), history)
        self.assertEqual((retry.attempt_number, retry.previous_attempt, retry.attempt_type), (2, first.name, "Manager Retry"))
        self.assertEqual((retry.delivery_boy, retry.entitlement_status, retry.entitlement_rate),
                         ("E2", "Confirmed", Decimal("15.00")))

    def test_trip_stop_context_is_distinct_and_transition_is_local(self):
        first_root, second_root = self.new_invoice(), self.new_invoice("SECOND")
        one = workflow.start_delivery_attempt(first_root, delivery_trip="TRIP", delivery_trip_stop_row="ONE", trip_stop_sequence=1)
        two = workflow.start_delivery_attempt(second_root, delivery_trip="TRIP", delivery_trip_stop_row="TWO", trip_stop_sequence=2)
        self.time = DONE
        workflow.complete_delivery_attempt(first_root)
        self.assertEqual((one.delivery_trip_stop_row, one.trip_stop_sequence, one.attempt_status), ("ONE", 1, "Delivered"))
        self.assertEqual((two.delivery_trip_stop_row, two.trip_stop_sequence, two.attempt_status), ("TWO", 2, "Out for Delivery"))
        self.assertFalse(two.get("entitlement_root_invoice"))

    def test_trip_arrival_closes_only_returning_attempt_and_is_idempotent(self):
        delivered, returning = self.new_invoice(), self.new_invoice("SECOND")
        one = workflow.start_delivery_attempt(delivered, delivery_trip="TRIP", delivery_trip_stop_row="ONE", trip_stop_sequence=1)
        two = workflow.start_delivery_attempt(returning, delivery_trip="TRIP", delivery_trip_stop_row="TWO", trip_stop_sequence=2)
        self.returns.request_customer_return(returning, "Customer Not Answering")
        self.time = DONE
        workflow.complete_delivery_attempt(delivered)
        sealed = dict(one)
        with patch.object(self.returns, "trip_invoice_names", return_value=[delivered.name, returning.name]):
            self.returns.mark_trip_returned("TRIP")
            saved = self.saved.copy()
            self.time += timedelta(minutes=5)
            self.returns.mark_trip_returned("TRIP")
        self.assertEqual(self.saved, saved)
        self.assertEqual(dict(one), sealed)
        self.assertEqual((two.attempt_outcome, two.closed_at, two.is_current_attempt), ("Customer Not Answering", DONE, 0))

    def test_compatibility_chronology_uses_real_dispatch_and_success_guards(self):
        invoice = self.new_invoice(status="Out for Delivery")
        with patch.object(workflow, "now_datetime", side_effect=[START, DONE]):
            workflow.complete_delivery_attempt(invoice)
        row = self.rows["ATT-1"]
        self.assertLess(row.departure_time, row.delivered_at)
        self.assertEqual((row.entitlement_status, row.entitlement_unresolved_reason), ("Unresolved", "Missing Dispatch Evidence"))

    def test_partial_return_after_success_preserves_the_original_seal(self):
        invoice = self.new_invoice()
        row = workflow.start_delivery_attempt(invoice)
        self.time = DONE
        workflow.complete_delivery_attempt(invoice)
        history = dict(row)
        partial = Doc(return_type=self.partial.RETURN_TYPE_PARTIAL)
        with (patch.object(self.partial, "get_active_request", return_value=partial),
              patch.object(self.partial, "mark_request_driver_returned") as mark_returned):
            self.returns.mark_invoice_returned(invoice)
        mark_returned.assert_called_once_with(invoice)
        self.assertEqual(dict(row), history)

    def test_reverting_opt_in_preserves_existing_operation_and_snapshot(self):
        invoice = self.new_invoice()
        row = workflow.start_delivery_attempt(invoice)
        context = row.delivery_event_context.copy()
        self.enabled.return_value = False
        self.time = DONE
        workflow.complete_delivery_attempt(invoice)
        self.assertEqual((row.attempt_status, row.closed_at, row.delivery_event_context), ("Delivered", DONE, context))
        self.assertFalse(row.get("entitlement_root_invoice"))
