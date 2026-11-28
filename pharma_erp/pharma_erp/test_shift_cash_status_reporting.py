"""EC-R1-01 T2: Shift cash status reporting regression tests."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pharma_erp.pharma_erp.reporting_foundation import pilots


class TestShiftCashStatusReporting(unittest.TestCase):

    def test_classification_matrix(self):
        cases = [
            ("Open", 0, 0, True,
             ("Open / Draft", "Pending Closure")),
            ("Open", 0, None, False,
             ("Open / Draft", "Pending Closure")),
            ("Closed", 1, 0, True,
             ("Closed / Submitted", "Control Balanced")),
            ("Closed", 1, -500, True,
             ("Closed / Submitted", "Review Required")),
            ("Closed", 1, 20, True,
             ("Closed / Submitted", "Review Required")),
            ("Closed", 1, None, False,
             ("Closed / Submitted", "Incomplete Mapping")),
            ("Closed", 1, 0, False,
             ("Closed / Submitted", "Incomplete Mapping")),
            ("Closed", 0, 0, True,
             ("Closed / Draft", "Review Required")),
            ("Open", 1, 0, True,
             ("Open / Submitted", "Review Required")),
            ("Closed", 2, 0, True,
             ("Cancelled", "Cancelled")),
            ("Open", 2, 0, True,
             ("Cancelled", "Cancelled")),
        ]

        for status, docstatus, diff, complete, expected in cases:
            with self.subTest(
                status=status,
                docstatus=docstatus,
                difference=diff,
                complete=complete,
            ):
                self.assertEqual(
                    pilots._shift_control_status(
                        status, docstatus, diff, complete
                    ),
                    expected,
                )

    def test_cash_difference_tolerance(self):
        classify = pilots._shift_control_status

        self.assertEqual(
            classify("Closed", 1, 0.005, True)[1],
            "Control Balanced",
        )

        self.assertEqual(
            classify("Closed", 1, 0.01, True)[1],
            "Review Required",
        )

        self.assertEqual(
            classify("Closed", 1, -0.01, True)[1],
            "Review Required",
        )

    def test_runner_exposes_separate_statuses(self):
        cases = [
            ("Open / Draft", "Pending Closure"),
            ("Closed / Submitted", "Control Balanced"),
            ("Closed / Submitted", "Review Required"),
        ]

        for operational, reconciliation in cases:
            with self.subTest(
                operational=operational,
                reconciliation=reconciliation,
            ):
                snapshot = {
                    "metrics": {
                        "expected_cash": 3090.0,
                        "counted_cash": 3090.0,
                        "cash_difference": 0.0,
                    },
                    "sources": {},
                    "operational_status": operational,
                    "reconciliation_status": reconciliation,
                }

                context = SimpleNamespace(
                    scope=SimpleNamespace(
                        normalized_filters={
                            "shift": "TEST-SHIFT"
                        }
                    )
                )

                with patch.object(
                    pilots,
                    "canonical_shift_snapshot",
                    return_value=snapshot,
                ):
                    result = pilots._shift_runner(context)

                statuses = {
                    row["metric"]: row["status"]
                    for row in result.rows
                }

                self.assertEqual(
                    statuses["Operational Status"],
                    operational,
                )
                self.assertEqual(
                    statuses["Reconciliation Status"],
                    reconciliation,
                )

                self.assertEqual(
                    result.summary["operational_status"],
                    operational,
                )
                self.assertEqual(
                    result.summary["reconciliation_status"],
                    reconciliation,
                )

    def test_runner_preserves_cash_values(self):
        values = {
            "opening_float": 200.0,
            "driver_expected_cash": 1740.0,
            "driver_handed_over_cash": 1740.0,
            "expected_cash": 3090.0,
            "counted_cash": 3090.0,
            "cash_difference": 0.0,
        }

        snapshot = {
            "metrics": dict(values),
            "sources": {},
            "operational_status": "Closed / Submitted",
            "reconciliation_status": "Control Balanced",
        }

        context = SimpleNamespace(
            scope=SimpleNamespace(
                normalized_filters={"shift": "TEST-SHIFT"}
            )
        )

        with patch.object(
            pilots,
            "canonical_shift_snapshot",
            return_value=snapshot,
        ):
            result = pilots._shift_runner(context)

        for key, amount in values.items():
            self.assertEqual(
                result.summary[key],
                amount,
            )


if __name__ == "__main__":
    unittest.main()
