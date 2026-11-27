"""Regression tests for R1 T1 reporting date boundaries."""

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from pharma_erp.pharma_erp.reporting_foundation import pilots


class FakeMeta:
    fields = {
        "posting_date": "Date",
        "event_time": "Datetime",
    }

    def has_field(self, name):
        return name in self.fields

    def get_field(self, name):
        kind = self.fields.get(name)
        return SimpleNamespace(fieldtype=kind) if kind else None


class TestReportingDateBoundary(unittest.TestCase):

    def setUp(self):
        self.meta_patch = patch.object(
            pilots,
            "_meta",
            return_value=FakeMeta(),
        )
        self.meta_patch.start()
        self.addCleanup(self.meta_patch.stop)

    def filters(self, field, start, end):
        return pilots._sql_conditions(
            doctype="Online Order",
            from_date=start,
            to_date=end,
            date_field=field,
            alias="o",
        )

    def test_creation_uses_exclusive_next_day(self):
        conditions, params = self.filters(
            "creation", "2026-07-01", "2026-07-31"
        )

        self.assertEqual(conditions, [
            "`o`.`creation` >= %(from_date)s",
            "`o`.`creation` < %(to_date_exclusive)s",
        ])

        self.assertEqual(params, {
            "from_date": "2026-07-01",
            "to_date_exclusive": "2026-08-01",
        })

    def test_datetime_metadata_field(self):
        conditions, params = self.filters(
            "event_time", "2026-07-01", "2026-07-31"
        )

        self.assertIn(
            "`o`.`event_time` < %(to_date_exclusive)s",
            conditions,
        )
        self.assertEqual(
            params["to_date_exclusive"], "2026-08-01"
        )

    def test_date_field_remains_inclusive(self):
        conditions, params = self.filters(
            "posting_date", "2026-07-01", "2026-07-31"
        )

        self.assertEqual(conditions, [
            "`o`.`posting_date` between "
            "%(from_date)s and %(to_date)s",
        ])

        self.assertEqual(params, {
            "from_date": "2026-07-01",
            "to_date": "2026-07-31",
        })

    def test_calendar_boundaries(self):
        cases = [
            ("2026-07-31", "2026-08-01"),
            ("2028-02-29", "2028-03-01"),
            ("2026-12-31", "2027-01-01"),
        ]

        for end, expected in cases:
            with self.subTest(end=end):
                _, params = self.filters(
                    "creation", end, end
                )
                self.assertEqual(
                    params["to_date_exclusive"],
                    expected,
                )

    def test_last_day_includes_microseconds(self):
        _, params = self.filters(
            "creation", "2026-07-01", "2026-07-31"
        )

        boundary = datetime.fromisoformat(
            params["to_date_exclusive"]
        )

        self.assertLess(
            datetime(2026, 7, 31, 23, 59, 59, 999999),
            boundary,
        )
        self.assertFalse(
            datetime(2026, 8, 1, 0, 0) < boundary
        )

    def test_missing_dates_adds_no_date_filter(self):
        conditions, params = self.filters(
            "creation", None, "2026-07-31"
        )

        self.assertEqual(conditions, [])
        self.assertEqual(params, {})


if __name__ == "__main__":
    unittest.main()
