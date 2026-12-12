"""Pure tests for the internal delivery summary. No Frappe test runner required."""

from copy import deepcopy
from dataclasses import fields, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from types import SimpleNamespace
import unittest

from pharma_erp.pharma_erp import driver_delivery_summary as report
from pharma_erp.pharma_erp.driver_delivery_summary_access import Scope, SummaryAccessError, authorize


NOW = datetime(2026, 12, 8, 14, tzinfo=report.TIMEZONE)
VALUES = {"company": "Cure", "branch": "Main Branch", "from_date": "2026-12-01", "to_date": "2026-12-02"}
SCOPE = Scope("manager", "Cure", "Main Branch", "Stores - C", "management", None, True, True)


def at(hour=10, minute=0, day=1):
    return datetime(2026, 12, day, hour, minute)


def original(name="ROOT", **changes):
    return {
        "name": name, "company": "Cure", "branch": "Main Branch", "order_type": "Home Delivery",
        "docstatus": 1, "status": "Delivered", "shift": "SHIFT", "original_shift": "SHIFT",
        "driver": "E2", "zone": "Z", **changes,
    }


def attempt(name="DA-1", root="ROOT", **changes):
    return {
        "name": name, "root": root, "company": "Cure", "driver": "E1", "zone": "Z",
        "departed": at(), "delivered": at(10, 5), "closed": at(10, 5), "number": 1,
        "status": "Delivered", "outcome": "Delivered", **changes,
    }


def returned(name="DA-1", **changes):
    return attempt(
        name, **{"status": "Returned to Pharmacy", "outcome": "Pending", "delivered": None,
                 "returned": at(10, 5), "reason": "Customer Not Answering", **changes},
    )


def dispatch_version(row):
    return {
        "root": row["root"], "at": row["departed"] + timedelta(milliseconds=100),
        "data": json.dumps({"changed": [
            ["custom_delivery_status", "Ready for Delivery", "Out for Delivery"],
            ["custom_departure_time", None, row["departed"].strftime("%d-%m-%Y %H:%M:%S")],
        ]}),
    }


def make_data(roots=None, attempts=None, **changes):
    roots = [original()] if roots is None else roots
    attempts = [attempt()] if attempts is None else attempts
    values = {field.name: [] for field in fields(report.Evidence)}
    values.update(
        roots=roots, attempts=attempts, versions=[dispatch_version(a) for a in attempts if a.get("departed")],
        shifts=[{"name": "SHIFT", "company": "Cure", "branch": "Main Branch", "started": at(day=1, hour=0)}],
    )
    values.update(changes)
    return report.Evidence(**values)


def compute(data=None, scope=SCOPE, readable=lambda dt, name: bool(name), **filters):
    return report._calculate(
        data or make_data(), report.normalize_filters(VALUES | filters, NOW.date()), scope, readable, NOW,
    )


def count(result, field):
    return result["kpis"][field]


def details(result, event):
    return [row for row in result["details"] if row["event"] == event]


def codes(result):
    return {row["code"] for row in result["exceptions"]}


class TestDeliveryFacts(unittest.TestCase):
    def test_normal_delivery(self):
        result = compute()
        self.assertEqual(count(result, "successful_deliveries"), 1)
        self.assertEqual(count(result, "dispatch_attempts"), 1)
        self.assertEqual(result["success_rate"]["percent"], "100.00")

    def test_return_before_delivery(self):
        result = compute(make_data(roots=[original(status="Returned to Pharmacy")], attempts=[returned()]))
        self.assertEqual(count(result, "physical_returns"), 1)
        self.assertEqual(count(result, "successful_deliveries"), 0)
        self.assertEqual(details(result, "return")[0]["entitlement"]["status"], "not_applicable")

    def test_redispatch_then_success(self):
        rows = [returned(), attempt("DA-2", number=2, previous="DA-1", departed=at(10, 10),
                                    delivered=at(10, 15), closed=at(10, 15))]
        result = compute(make_data(attempts=rows))
        self.assertEqual([count(result, k) for k in ("unique_dispatched_operations", "dispatch_attempts",
                                                     "successful_deliveries")], [1, 2, 1])
        self.assertEqual(result["success_rate"]["percent"], "50.00")

    def test_redispatch_different_drivers_branch_total_is_distinct(self):
        rows = [returned(), attempt("DA-2", driver="E2", departed=at(10, 10),
                                    delivered=at(10, 15), closed=at(10, 15))]
        result = compute(make_data(attempts=rows))
        by_driver = {d["driver"]: d for d in result["driver_summary"]}
        self.assertEqual((by_driver["E1"]["successful_deliveries"], by_driver["E2"]["successful_deliveries"]), (0, 1))
        self.assertEqual(sum(row["unique_dispatched_operations"] for row in by_driver.values()), 2)
        self.assertEqual(count(result, "unique_dispatched_operations"), 1)

    def test_addon_is_one_success_with_timed_membership(self):
        child = original("ADD", addon=1, parent="ROOT", delivered=at(10, 5))
        result = compute(make_data(addons=[child]))
        self.assertEqual(count(result, "successful_deliveries"), 1)
        self.assertEqual(details(result, "success")[0]["addons"], [{"doctype": "Sales Invoice", "name": "ADD"}])

    def test_later_addon_is_not_shown_on_earlier_attempt(self):
        child = original("ADD", addon=1, parent="ROOT", creation=at(10, 6))
        row = returned(addon="ADD", outcome="Returned for Add-on")
        result = compute(make_data(addons=[child], attempts=[row]))
        self.assertEqual(details(result, "return")[0]["addons"], [])

    def test_multiple_independent_stops_on_same_trip(self):
        rows = [attempt(f"DA-{i}", root=f"ROOT-{i}", trip="TRIP", stop=f"STOP-{i}") for i in range(3)]
        results = compute(make_data(
            roots=[original(f"ROOT-{i}") for i in range(3)], attempts=rows, versions=[],
            stops=[{"name": a["stop"], "trip": a["trip"], "root": a["root"], "company": a["company"],
                    "driver": a["driver"], "departed": at(9), "delivered": a["delivered"], "shift": "SHIFT"}
                   for a in rows],
        ))
        self.assertEqual(count(results, "successful_deliveries"), 3)
        self.assertEqual(len({r["stop"] for r in details(results, "success")}), 3)

    def test_credit_note_attempt_excluded(self):
        result = compute(make_data(
            roots=[original(), original("CREDIT", is_return=1)],
            attempts=[attempt(), attempt("CREDIT-ATTEMPT", root="CREDIT")],
        ))
        self.assertEqual(count(result, "successful_deliveries"), 1)

    def test_later_return_preserves_success_and_is_not_invalid_addon(self):
        credit = original("CREDIT", is_return=1, parent="ROOT", delivered=at(10, 5))
        result = compute(make_data(roots=[original(status="Cancelled", credit="CREDIT")], addons=[credit]))
        self.assertEqual(count(result, "successful_deliveries"), 1)
        self.assertEqual(count(result, "cancellations"), 0)
        self.assertNotIn("invalid_addon", codes(result))

    def test_unverified_later_pickup_never_becomes_a_predelivery_return(self):
        later = returned("PICKUP", departed=at(11), returned=at(11, 5), closed=at(11, 5))
        result = compute(make_data(attempts=[attempt(), later]))
        self.assertEqual(count(result, "successful_deliveries"), 1)
        self.assertEqual(count(result, "physical_returns"), 0)
        self.assertEqual(count(result, "dispatch_attempts"), 1)
        self.assertIn("unresolved_post_success_attempt", codes(result))

    def test_failed_and_returned_is_one_terminal_attempt(self):
        result = compute(make_data(attempts=[returned()]))
        self.assertEqual((count(result, "failed_deliveries"), count(result, "physical_returns")), (1, 1))
        self.assertEqual(result["success_rate"]["denominator"], 1)

    def test_failed_and_operational_cancellation(self):
        root = original(status="Cancelled", last_request="RET", credit="CR")
        request = {
            "name": "RET", "root": "ROOT", "company": "Cure", "credit": "CR",
            "status": "Full Return Completed", "return_type": "Full Order Cancellation",
            "completed": at(10, 8), "driver": "E1", "shift": "SHIFT",
        }
        result = compute(make_data(roots=[root], attempts=[returned()], returns=[request]))
        self.assertEqual((count(result, "failed_deliveries"), count(result, "cancellations")), (1, 1))
        self.assertEqual(result["success_rate"]["denominator"], 1)
        self.assertEqual(details(result, "cancellation")[0]["at"], at(10, 8))

    def test_predispatch_cancel_without_driver(self):
        root = original(status="Cancelled", credit="CR", reviewed=at(10, 30))
        version = {"root": "ROOT", "at": at(10, 30), "data":
                   '{"changed":[["custom_delivery_status","Draft","Cancelled"]]}'}
        result = compute(make_data(roots=[root], attempts=[], versions=[version]))
        self.assertIsNone(details(result, "cancellation")[0]["driver"])
        self.assertIsNone(result["success_rate"]["percent"])

    def test_cancelled_return_request_is_not_order_cancellation(self):
        result = compute(make_data(returns=[{"root": "ROOT", "status": "Cancelled", "shift": "SHIFT"}]))
        self.assertEqual(count(result, "cancellations"), 0)

    def test_duplicate_success_quarantines_whole_root_across_dates(self):
        other = attempt("DA-2", departed=at(day=4), delivered=at(10, 5, day=4), closed=at(10, 5, day=4))
        result = compute(make_data(attempts=[attempt(), other]))
        self.assertEqual(result["details"], [])
        self.assertIn("conflicting_success", codes(result))
        self.assertEqual(result["success_rate"]["denominator"], 0)

    def test_cross_midnight_belongs_to_separate_dates(self):
        row = attempt(departed=at(23, 58), delivered=at(0, 4, 2), closed=at(0, 4, 2))
        data = make_data(attempts=[row])
        day1 = compute(data, to_date="2026-12-01")
        day2 = compute(data, from_date="2026-12-02")
        self.assertEqual((count(day1, "dispatch_attempts"), count(day1, "successful_deliveries")), (1, 0))
        self.assertEqual((count(day2, "dispatch_attempts"), count(day2, "successful_deliveries")), (0, 1))
        self.assertEqual(day2["success_rate"]["denominator"], 1)

    def test_driver_uses_attempt_not_latest_invoice(self):
        result = compute()
        self.assertEqual(details(result, "success")[0]["driver"], "E1")
        self.assertEqual(count(compute(driver="E2"), "successful_deliveries"), 0)

    def test_unknown_branch_is_not_defaulted_or_leaked(self):
        data = make_data(roots=[original(branch=None, shift=None, original_shift=None)])
        result = compute(data)
        self.assertEqual(count(result, "successful_deliveries"), 0)
        self.assertEqual(result["exceptions"], [])
        self.assertIn("missing_branch", {e.code for e in report._project(
            data, report.normalize_filters(VALUES, NOW.date()), SCOPE,
        ).exceptions})

    def test_explicit_invoice_warehouse_conflict_does_not_leak(self):
        data = make_data(roots=[original(warehouse="Other Warehouse")])
        result = compute(data)
        self.assertEqual(result["details"], [])
        self.assertEqual(count(result, "successful_deliveries"), 0)
        self.assertEqual(result["exceptions"], [])

    def test_exact_shift_can_establish_legacy_branch(self):
        result = compute(make_data(roots=[original(branch=None)]))
        self.assertEqual(count(result, "successful_deliveries"), 1)

    def test_missing_shift_is_explicit_and_filter_does_not_match(self):
        data = make_data(roots=[original(shift="MUTABLE", original_shift=None)])
        self.assertIn("missing_shift", codes(compute(data)))
        self.assertEqual(count(compute(data, shift="MUTABLE"), "successful_deliveries"), 0)

    def test_conflicting_shift_evidence(self):
        data = make_data(roots=[original(shift="OTHER", original_shift="SHIFT")])
        result = compute(data)
        self.assertIn("conflicting_scope", codes(result))
        self.assertEqual(count(result, "successful_deliveries"), 0)

    def test_exact_transfer_chain_preserves_earlier_shift(self):
        root = original(shift="SHIFT-2")
        data = make_data(
            roots=[root], transfers=[{"root": "ROOT", "from_shift": "SHIFT", "to_shift": "SHIFT-2", "at": at(11)}],
            shifts=[{"name": "SHIFT", "company": "Cure", "branch": "Main Branch", "started": at(0),
                     "ended": at(11)}],
        )
        self.assertEqual(count(compute(data, shift="SHIFT"), "successful_deliveries"), 1)

    def test_reversed_legacy_timestamps_are_not_repaired(self):
        row = attempt(departed=at(10, 6))
        result = compute(make_data(attempts=[row]))
        self.assertIn("invalid_chronology", codes(result))
        self.assertEqual(result["details"], [])
        self.assertEqual(row["departed"], at(10, 6))

    def test_unverified_compatibility_departure_can_leave_valid_delivery(self):
        result = compute(make_data(versions=[]))
        self.assertEqual(count(result, "successful_deliveries"), 1)
        self.assertEqual(count(result, "dispatch_attempts"), 0)
        self.assertIn("unverified_departure", codes(result))
        self.assertEqual((result["success_rate"]["numerator"], result["success_rate"]["denominator"]), (0, 0))

    def test_rate_subset_and_unknown_pending_outcome(self):
        data = make_data(
            roots=[original(), original("ROOT-2")],
            attempts=[attempt(), returned("DA-2", root="ROOT-2", reason="Other")],
        )
        for outcome in (None, "success", "failure", "return", "cancellation", "dispatch"):
            with self.subTest(outcome=outcome):
                result = compute(data, outcome=outcome)
                rate = result["success_rate"]
                self.assertEqual((rate["numerator"], rate["denominator"], rate["percent"]), (1, 1, "100.00"))
                self.assertIn("unresolved_terminal_outcome", codes(result))

    def test_no_tariff_substitution_even_if_customer_fee_exists(self):
        result = compute(make_data(roots=[original(customer_fee=15)]))
        self.assertEqual(count(result, "entitlement"),
                         {"state": "unavailable", "known_subtotals": {}, "known_coverage_count": 0,
                          "unresolved_count": 1})
        self.assertIsNone(details(result, "success")[0]["entitlement"]["amount"])

    def test_known_decimal_zero_is_different_from_unavailable(self):
        money = report._money([report.Entitlement("confirmed", Decimal("0.00"), "EGP")])
        self.assertEqual(money["state"], "confirmed")
        self.assertEqual(money["known_subtotals"], {"EGP": "0.00"})

    def test_current_outstanding_independent_of_dates_and_outcome(self):
        data = make_data(roots=[original(status="Ready for Delivery")], attempts=[])
        result = compute(data, from_date="2026-06-01", to_date="2026-06-01", outcome="success")
        self.assertEqual(result["outstanding"]["count"], 1)
        self.assertFalse(result["outstanding"]["historical_filters_apply"])
        self.assertEqual(result["outstanding"]["as_of"], NOW.isoformat())

    def test_accounting_only_return_review_is_not_backlog(self):
        data = make_data(
            roots=[original(status="Returned to Pharmacy", return_status="Awaiting Manager Review")], attempts=[],
        )
        self.assertEqual(compute(data)["outstanding"]["count"], 0)

    def test_missing_verified_attempt_timestamps_and_invalid_addon(self):
        first = original(delivered=at())
        second = original("ROOT-2", delivered=None)
        result = compute(make_data(
            roots=[first, second], attempts=[],
            addons=[original("BAD", parent="ROOT", addon=0, delivered=at())],
        ))
        self.assertTrue({"invalid_addon", "missing_attempt", "missing_timestamp"} <= codes(result))

    def test_orphan_addon_is_visible_only_as_exception(self):
        data = make_data(
            roots=[original("ORPHAN", addon=1, parent="MISSING", delivered=at())], attempts=[],
        )
        result = compute(data)
        self.assertIn("invalid_addon", codes(result))
        self.assertEqual(count(result, "successful_deliveries"), 0)

    def test_pending_attempt_cannot_claim_physical_arrival_from_a_field_alone(self):
        row = returned(status="Out for Delivery")
        result = compute(make_data(attempts=[row]))
        self.assertEqual(count(result, "physical_returns"), 0)
        self.assertEqual(result["success_rate"]["denominator"], 0)
        self.assertIn("unresolved_terminal_outcome", codes(result))

    def test_conflicting_success_status_and_outcome_is_quarantined(self):
        result = compute(make_data(attempts=[attempt(outcome="Pending")]))
        self.assertEqual(result["details"], [])
        self.assertIn("conflicting_success", codes(result))

    def test_missing_zone_and_driver_are_explicit(self):
        result = compute(make_data(attempts=[attempt(zone=None, driver=None)]))
        self.assertTrue({"missing_zone", "missing_driver"} <= codes(result))
        self.assertEqual(count(result, "successful_deliveries"), 0)


class TestReportShape(unittest.TestCase):
    def test_pagination_has_stable_exact_source_tie_breakers_and_totals(self):
        rows = [attempt(f"DA-{i}", root=f"ROOT-{i}") for i in (2, 1, 3)]
        data = make_data(roots=[original(row["root"]) for row in rows], attempts=rows)
        result = compute(data, outcome="success")
        first = report._page(deepcopy(result), 0, 2, None, "details")
        second = report._page(deepcopy(result), 2, 2, first["fingerprint"], "details")
        self.assertEqual([r["attempt"]["name"] for r in first["details"]["rows"] + second["details"]["rows"]],
                         ["DA-1", "DA-2", "DA-3"])
        self.assertEqual((first["details"]["total"], second["kpis"]["successful_deliveries"]), (3, 3))
        self.assertIsNone(second["details"]["next_offset"])

    def test_pagination_rejects_changed_fingerprint(self):
        result = compute()
        with self.assertRaisesRegex(ValueError, "Refresh"):
            report._page(result, 1, 50, "old-digest", "details")

    def test_fingerprint_reacts_to_native_read_changes(self):
        allowed = compute(readable=lambda dt, name: bool(name))
        denied = compute(readable=lambda dt, name: False)
        self.assertNotEqual(allowed["fingerprint"], denied["fingerprint"])
        self.assertEqual(allowed["kpis"], denied["kpis"])

    def test_defaults_and_exact_92_days(self):
        values = {"company": "Cure", "branch": "Main Branch"}
        filters = report.normalize_filters(values, NOW.date())
        self.assertEqual((filters.from_date, filters.to_date), (date(2026, 12, 2), date(2026, 12, 8)))
        period = report.normalize_filters(values | {"from_date": "2026-01-01", "to_date": "2026-04-02"}, NOW.date())
        self.assertEqual((period.end - period.start).days, 92)

    def test_bad_dates_range_names_and_unknown_filters(self):
        for values in (
            {"from_date": "2026-2-01"}, {"from_date": "2026-12-03"}, {"from_date": "2026-01-01"},
            {"outcome": "invalid"}, {"branch": " "}, {"user": "Administrator"}, {"driver": "A\nB"},
            {"to_date": "9999-12-31"},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                report.normalize_filters(VALUES | values, NOW.date())

    def test_supervisor_no_monetary_fields_or_exception_population(self):
        supervisor = replace(SCOPE, profile="supervisor", export=False, print_summary=False)
        result = compute(scope=supervisor)
        payload = json.dumps(result, default=str)
        for forbidden in ('"currency"', '"rate"', '"unresolved_count"', '"settlements"', "missing_historical_tariff"):
            self.assertNotIn(forbidden, payload)
        self.assertNotIn("entitlement", result["kpis"])
        self.assertNotIn("entitlement", details(result, "success")[0])
        self.assertEqual(result["exceptions"], [])

    def test_independent_native_document_restrictions_remove_ids(self):
        def read(doctype, name):
            return bool(name) and doctype == "Sales Invoice" and name == "ROOT"

        result = compute(make_data(addons=[original("ADD", addon=1, parent="ROOT", delivered=at(10, 5))]),
                         readable=read)
        row = details(result, "success")[0]
        self.assertEqual(row["addons"], [])
        for key in ("attempt", "zone", "shift", "trip", "stop"):
            self.assertIsNone(row[key])
        self.assertNotIn("DA-1", json.dumps(result, default=str))

    def test_missing_invoice_read_removes_identifiers_not_aggregate(self):
        result = compute(readable=lambda dt, name: dt != "Sales Invoice" and bool(name))
        self.assertEqual(result["details"], [])
        self.assertEqual(count(result, "successful_deliveries"), 1)
        self.assertNotIn("ROOT", json.dumps(result, default=str))
        self.assertNotIn("DA-1", json.dumps(result, default=str))

    def test_employee_restriction_applies_to_counts_and_exceptions(self):
        scope = replace(SCOPE, employees=frozenset({"E2"}))
        result = compute(scope=scope)
        self.assertEqual(count(result, "successful_deliveries"), 0)
        self.assertEqual(result["exceptions"], [])

    def test_projection_preserves_source_objects(self):
        data = make_data()
        before = deepcopy(data)
        compute(data)
        self.assertEqual(before, data)

    def test_repository_uses_only_selects_on_existing_fields(self):
        class ReadOnly:
            def sql(self, query, args, *, as_dict):
                if not query.lstrip().startswith("SELECT") or not as_dict or not args:
                    raise AssertionError("Expected a parameterized read")
                if "entitlement_rate" in query or "delivery_event_context" in query:
                    raise AssertionError("Prospective schema is unavailable")
                if "FOR UPDATE" in query.upper() or "LIMIT" in query.upper():
                    raise AssertionError("Unexpected lock or truncation")
                return [{"name": "ROOT"}] if "AS name" in query else []

        filters = report.normalize_filters(VALUES, NOW.date())
        results = report._read_evidence(ReadOnly(), filters, SCOPE)
        self.assertEqual(results.roots, [])
        self.assertEqual(compute(results)["details"], [])


class MockFrappe:
    class DoesNotExistError(Exception):
        pass

    class PermissionError(Exception):
        pass

    def __init__(self, roles, *, rules=None, user="operator", enabled=True, denies=()):
        self.session = SimpleNamespace(user=user)
        self.roles = roles
        self.denies = set(denies)
        self.db = SimpleNamespace(get_value=lambda dt, name, key: {
            "User": enabled, "Employee": "Cure", "Delivery Zone": ("Main Branch", "Stores - C"),
            "Pharmacy Shift Closing": ("Main Branch", "Cure"),
        }.get(dt))
        self.permissions = SimpleNamespace(get_user_permissions=lambda user: rules or {})

    def get_roles(self, user):
        return self.roles

    def has_permission(self, doctype, **kwargs):
        return doctype not in self.denies

    def get_doc(self, doctype, name):
        return {"doctype": doctype, "name": name}


class TestAccess(unittest.TestCase):
    def access(self, roles, values=None, context=None, **api):
        filters = report.normalize_filters(VALUES | (values or {}), NOW.date())
        context = context or dict(company="Cure", branch="Main Branch", warehouse="Stores - C")
        return authorize(MockFrappe(roles, **api), filters, lambda **kwargs: context)

    def test_management_capabilities_and_exact_scope(self):
        scope = self.access(["Sales Manager"])
        self.assertEqual((scope.profile, scope.company, scope.branch, scope.warehouse),
                         ("management", "Cure", "Main Branch", "Stores - C"))
        self.assertTrue(scope.entitlement and scope.exceptions and scope.export and scope.print_summary)

    def test_finance_requires_both_roles(self):
        self.assertEqual(self.access(["Accounts Manager", "Pharmacy Financial Reporting"]).profile, "finance")
        for role in ("Accounts Manager", "Pharmacy Financial Reporting"):
            with self.subTest(role=role), self.assertRaises(SummaryAccessError):
                self.access([role])

    def test_supervisor_has_operational_capability_only(self):
        scope = self.access(["Delivery Manager"])
        self.assertEqual(scope.profile, "supervisor")
        self.assertFalse(scope.entitlement or scope.exceptions or scope.export or scope.print_summary)

    def test_driver_pos_buyer_disabled_and_guest_are_denied(self):
        for roles, extra in (
            (["Delivery"], {}), (["POS User", "Sales User"], {}), (["Purchase User"], {}),
            (["Sales Manager"], {"enabled": False}), (["System Manager"], {"user": "Guest"}),
        ):
            with self.subTest(roles=roles, extra=extra), self.assertRaises(SummaryAccessError):
                self.access(roles, **extra)

    def test_company_branch_warehouse_permissions(self):
        for doctype in ("Company", "Branch", "Warehouse"):
            with self.subTest(doctype=doctype), self.assertRaises(SummaryAccessError):
                self.access(["System Manager"], rules={doctype: [{"doc": "OTHER"}]})

    def test_scope_requires_native_reads_and_canonical_warehouse(self):
        with self.assertRaises(SummaryAccessError):
            self.access(["Sales Manager"], denies=["Branch"])
        with self.assertRaises(SummaryAccessError):
            self.access(["Sales Manager"], values={"warehouse": "Other Warehouse"})
        with self.assertRaises(SummaryAccessError):
            self.access(["Sales Manager"], values={"company": "Other"})

    def test_employee_scope_and_source_specific_rules(self):
        with self.assertRaises(SummaryAccessError):
            self.access(["Accounts Manager", "Pharmacy Financial Reporting"], values={"driver": "E1"},
                        rules={"Employee": [{"doc": "E2", "applicable_for": "Sales Invoice"}]})
        scope = self.access(["Sales Manager"], rules={"Employee": [
            {"doc": "E1", "applicable_for": "Sales Invoice"},
            {"doc": "E2", "applicable_for": "Delivery Attempt"},
        ]})
        self.assertFalse(scope.allows_employee("E1"))
        self.assertFalse(scope.allows_employee("E2"))

    def test_shift_and_zone_filters_require_native_access(self):
        with self.assertRaises(SummaryAccessError):
            self.access(["Delivery Manager"], values={"zone": "Z"}, denies=["Delivery Zone"])
        with self.assertRaises(SummaryAccessError):
            self.access(["Sales Manager"], values={"shift": "SHIFT"},
                        denies=["Pharmacy Shift Closing"])


class TestProspectiveEvidence(unittest.TestCase):
    def sealed(self, name="DA-1", root="ROOT", amount="15.20", revision="abc01234" * 4, **changes):
        return attempt(name, root, **{
            "delivery_event_context": {
                "v": 1, "company": "Cure", "employee": "E1", "zone": "Z", "branch": "Main Branch",
                "delivery_shift": "SHIFT", "origin": "Dispatch",
            },
            "entitlement_root_invoice": root,
            "entitlement_status": "Confirmed", "entitlement_rate": amount,
            "entitlement_currency": "EGP", "entitlement_tariff_revision": revision,
            "entitlement_unresolved_reason": None, **changes,
        })

    def test_historical_tariff_bands_include_exact_revisions(self):
        rows = [self.sealed(), self.sealed("DA-2", "ROOT-2", "15.20", "b" * 32),
                self.sealed("DA-3", "ROOT-3", "16.05", "c" * 32)]
        result = compute(make_data(roots=[original(row["root"]) for row in rows], attempts=rows, versions=[]))
        self.assertEqual(count(result, "entitlement")["known_subtotals"], {"EGP": "46.45"})
        self.assertEqual(len(result["zone_summary"]), 3)
        self.assertEqual({band["revision"] for band in result["zone_summary"]}, {r["entitlement_tariff_revision"] for r in rows})
        self.assertEqual(result["success_rate"]["numerator"], result["success_rate"]["denominator"])
        self.assertEqual(result["success_rate"]["denominator"], 3)

    def test_configured_zero_does_not_mask_unresolved(self):
        rows = [self.sealed(amount="0.00"),
                self.sealed("DA-2", "ROOT-2", "0.00", entitlement_status="Unresolved",
                            entitlement_unresolved_reason="Missing Driver Rate")]
        result = compute(make_data(roots=[original(row["root"]) for row in rows], attempts=rows, versions=[]))
        self.assertEqual(count(result, "entitlement"), {
            "state":"partial", "known_subtotals":{"EGP":"0.00"},
            "known_coverage_count":1, "unresolved_count":1,
        })
        self.assertEqual([item["entitlement"]["amount"] for item in details(result, "success")], ["0.00", None])

    def test_conflicting_claim_or_currency_or_time_is_not_paid(self):
        for overrides in ({"entitlement_root_invoice":"OTHER"}, {"entitlement_currency":"USD"},
                          {"closed":at(10, 6)}, {"departed":None}, {"entitlement_tariff_revision":"FAKE"}):
            with self.subTest(overrides=overrides):
                result = compute(make_data(attempts=[self.sealed(**overrides)]))
                self.assertEqual(count(result, "entitlement")["known_subtotals"], {})
                self.assertIn("invalid_sealed_evidence", codes(result))

    def test_duplicate_seals_never_doubled(self):
        rows = [self.sealed(), self.sealed("DA-2", departed=at(11), delivered=at(11, 5), closed=at(11, 5))]
        result = compute(make_data(attempts=rows))
        self.assertEqual(count(result, "successful_deliveries"), 0)
        self.assertEqual(count(result, "entitlement")["known_subtotals"], {})
        self.assertIn("conflicting_success", codes(result))

    def test_compatibility_explicitly_excluded_from_dispatch_and_rate(self):
        row = self.sealed(entitlement_status="Unresolved", entitlement_rate="0.00",
                          entitlement_unresolved_reason="Missing Dispatch Evidence")
        row["delivery_event_context"]["origin"] = "Compatibility"
        result = compute(make_data(attempts=[row]))
        self.assertEqual(count(result, "successful_deliveries"), 1)
        self.assertEqual(count(result, "dispatch_attempts"), 0)
        self.assertEqual(result["success_rate"]["denominator"], 0)

    def test_supervisor_sees_success_but_no_rate_or_revision(self):
        supervisor = replace(SCOPE, profile="supervisor", export=False, print_summary=False)
        result = compute(make_data(attempts=[self.sealed()]), scope=supervisor)
        self.assertEqual(count(result, "successful_deliveries"), 1)
        payload = json.dumps(result, default=str)
        for token in ('"currency"', '"rate"', '"revision"', '15.20', 'abc01234', '"unresolved_count"'):
            self.assertNotIn(token, payload)

    def test_multiple_operations_and_addons_use_one_decimal_rate_per_root(self):
        rows = [self.sealed(), self.sealed("DA-2", "OTHER", "0.10")]
        data = make_data(
            roots=[original(), original("OTHER")], attempts=rows,
            addons=[original("ADD", parent="ROOT", addon=1, delivered=at(10, 5))],
        )
        result = compute(data)
        self.assertEqual(count(result, "successful_deliveries"), 2)
        self.assertEqual(count(result, "entitlement")["known_subtotals"], {"EGP":"15.30"})
        self.assertEqual(details(result, "success")[0]["addons"][0]["name"], "ADD")


class TestDayOneOperational(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        import frappe
        from pharma_erp.pharma_erp.page.driver_delivery_summary import driver_delivery_summary as page

        self.enterContext(patch.object(frappe.local, "flags", frappe._dict(), create=True))
        self.enterContext(patch.object(page, "_", lambda value: value))
        self.scope = replace(SCOPE, operational_only=True, print_summary=False)
        self.filters = report.normalize_filters(VALUES, NOW.date())

    def test_retries_share_one_original_and_outcomes_overlap(self):
        first = returned()
        second = attempt("DA-2", departed=at(11), delivered=at(11, 5), closed=at(11, 5),
                         previous="DA-1", number=2)
        result = compute(make_data(attempts=[first, second]), scope=self.scope)
        self.assertEqual(
            [count(result, key) for key in (
                "unique_orders_with_activity", "unique_dispatched_operations", "dispatch_attempts",
                "successful_deliveries", "physical_returns", "failed_deliveries",
            )],
            [1, 1, 2, 1, 1, 1],
        )

    def test_delivery_without_in_window_dispatch_counts_as_activity(self):
        row = attempt(departed=at(23, 55), delivered=at(0, 5, 2), closed=at(0, 5, 2))
        result = compute(make_data(attempts=[row]), scope=self.scope,
                         from_date="2026-12-02", to_date="2026-12-02")
        self.assertEqual(count(result, "unique_orders_with_activity"), 1)
        self.assertEqual(count(result, "unique_dispatched_operations"), 0)
        self.assertEqual(count(result, "successful_deliveries"), 1)

    def test_operational_data_cannot_become_money_or_settlement_output(self):
        from unittest.mock import patch

        evidence = make_data(
            attempts=[attempt(entitlement_root_invoice="ROOT", entitlement_status="Confirmed", entitlement_rate="9")],
            settlements=[{"root": "ROOT", "name": "HIDDEN-SETTLEMENT", "driver": "E1",
                          "branch": "Main Branch", "shift": "SHIFT"}],
        )
        with patch.object(report, "_read_seal", side_effect=AssertionError("Monetary derivation was called")):
            result = compute(evidence, scope=self.scope)
        encoded = json.dumps(result, default=str)
        for marker in ('"entitlement"', '"currency"', '"rate"', '"revision"', '"settlements"', 'HIDDEN-SETTLEMENT',
                       "missing_historical_tariff"):
            self.assertNotIn(marker, encoded)
        self.assertTrue(result["capabilities"]["export"])

    def test_operational_reader_does_not_fetch_protected_amounts_or_settlements(self):
        from unittest.mock import Mock, patch

        roots = [{"name": "ROOT"}]
        actual_roots = [original()]
        cursor = Mock()
        cursor.sql.side_effect = lambda query, *_args, **_kwargs: (
            actual_roots if query.startswith(report.INVOICES + " WHERE name")
            else roots if query in (report.ROOT_CANDIDATES, report.ATTEMPT_CANDIDATES, report.RETURN_CANDIDATES)
            else []
        )
        # The SELECT projection needs all aliased root keys when finding context.
        actual_roots[0].update(parent=None, sales_shift=None)
        with patch.object(report, "storage_ready", return_value=True):
            report._read_evidence(cursor, self.filters, self.scope)
        queries = "\n".join(call.args[0] for call in cursor.sql.call_args_list)
        self.assertIn("delivery_event_context", queries)
        for marker in ("entitlement_rate", "entitlement_status", "entitlement_root_invoice",
                       "tabDelivery Settlement", "driver_delivery_rate"):
            self.assertNotIn(marker, queries)

    def test_operational_roles_and_scope(self):
        base = dict(company="Cure", branch="Main Branch", warehouse="Stores - C")
        for roles, allowed in (
            (["Sales Manager"], True), (["System Manager"], True),
            (["Accounts Manager", "Pharmacy Financial Reporting"], True), (["Delivery Manager"], False),
        ):
            with self.subTest(roles=roles):
                scope = authorize(MockFrappe(roles), self.filters, lambda **kw: base, operational_only=True)
                self.assertEqual(scope.export, allowed)
                self.assertFalse(scope.entitlement or scope.print_summary)
        for roles in (["Delivery"], ["POS User"], ["Accounts Manager"], ["Purchase Manager"]):
            with self.subTest(roles=roles), self.assertRaises(SummaryAccessError):
                authorize(MockFrappe(roles), self.filters, lambda **kw: base, operational_only=True)
        driver_filter = replace(self.filters, driver="E1")
        with self.assertRaises(SummaryAccessError):
            authorize(MockFrappe(["Sales Manager"], denies=["Employee"]), driver_filter,
                      lambda **kw: base, operational_only=True)

    def test_operational_continuation_is_bound_to_authorized_projection(self):
        first = compute(scope=self.scope)
        second = compute(scope=replace(self.scope, user="other"))
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        with self.assertRaises(ValueError):
            report._page(second, 1, 50, first["fingerprint"], "details")

    def test_workbook_formula_safety_cap_and_freshness(self):
        from io import BytesIO
        from unittest.mock import patch
        from openpyxl import load_workbook
        from pharma_erp.pharma_erp.page.driver_delivery_summary import driver_delivery_summary as page

        root = "=Root"
        result = compute(make_data(roots=[original(root)], attempts=[attempt(root=root)]), scope=self.scope)
        with patch.object(page, "frappe", SimpleNamespace(session=SimpleNamespace(user="manager"))):
            book = load_workbook(BytesIO(page._workbook(result, result["fingerprint"])))
        rows = list(book.active.iter_rows(values_only=True))
        header = rows[0]
        details_rows = [row for row in rows if row[0] == "Detail"]
        self.assertEqual(len(details_rows), len(result["details"]))
        self.assertTrue(all(row[header.index("Original invoice")] == "'=Root" for row in details_rows))
        self.assertFalse(any(cell.data_type == "f" for cells in book.active.iter_rows() for cell in cells))
        with self.assertRaisesRegex(ValueError, "Refresh"):
            page._workbook(result, "stale")
        with patch.object(page, "MAX_EXPORT_ROWS", 0), self.assertRaisesRegex(ValueError, "Narrow"):
            page._workbook(result, result["fingerprint"])

    def test_transport_denies_export_and_unrecognized_input(self):
        from unittest.mock import patch
        from pharma_erp.pharma_erp.page.driver_delivery_summary import driver_delivery_summary as page

        def denied(values, *, operational_only, require_export):
            self.assertTrue(operational_only and require_export)
            raise SummaryAccessError("supervisor")
        with patch.object(page, "summary_snapshot", side_effect=denied):
            response = page.export_xlsx(VALUES, "live")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertEqual(page.screen({**VALUES, "operational_only": False}).status_code, 422)
        self.assertEqual(page.get_options("Customer", "Cure", "Main Branch").status_code, 422)

    def test_scope_routes_filter_by_canonical_scope(self):
        from unittest.mock import Mock, patch
        from pharma_erp.pharma_erp.page.driver_delivery_summary import driver_delivery_summary as page

        class API(MockFrappe):
            as_json = staticmethod(json.dumps)
            ValidationError = ValueError

        scoped = API(["Sales Manager"])
        scoped.get_all = Mock(return_value=[
            SimpleNamespace(company="Cure", branch="Main Branch"),
            SimpleNamespace(company="Other", branch="Other Branch"),
        ])
        scoped.get_list = Mock(return_value=[report_row := FakeOption("Z", "Main zone")])
        with patch.object(page, "frappe", scoped), patch.object(
            page, "resolve_role_context", return_value={"company": "Cure", "branch": "Main Branch", "warehouse": "Stores - C"},
        ):
            visible = page.get_scopes().get_json()
            self.assertEqual(visible, [{"company": "Cure", "branch": "Main Branch", "export": True}])
            options = page.get_options("zone", "Cure", "Main Branch").get_json()
            self.assertEqual(options, [{"value": report_row.name, "label": "Main zone"}])
            self.assertEqual(scoped.get_list.call_args.kwargs["filters"], {"branch": "Main Branch", "warehouse": "Stores - C"})
            scoped.denies.add("Delivery Zone")
            self.assertEqual(page.get_options("zone", "Cure", "Main Branch").get_json(), [])


class FakeOption(dict):
    def __init__(self, name, label):
        super().__init__(name=name, zone_name=label)
        self.name = name
