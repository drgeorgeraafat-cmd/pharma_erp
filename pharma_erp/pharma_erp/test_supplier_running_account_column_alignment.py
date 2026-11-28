"""EC-R1-01 T3: Supplier Running Account column alignment."""

import re
import unittest
from pathlib import Path


SOURCE = (
    Path(__file__).resolve().parent
    / "page"
    / "supplier_running_account"
    / "supplier_running_account.js"
)

HEADERS = [
    "Date",
    "Type",
    "Document",
    "Supplier Invoice No",
    "Settlement Classification",
    "Outstanding",
    "Debit",
    "Credit",
    "صافي المورد / Net Supplier Balance",
    "Status",
    "Return Case",
    "Supplier Claim",
    "Next Action",
    "Notes",
]

CELL_FIELDS = [
    "row.posting_date",
    "row.type",
    "row.document_type, row.document",
    "row.supplier_invoice_no",
    "row.settlement_classification",
    "row.outstanding_amount",
    "row.debit",
    "row.credit",
    "row.running_balance",
    "row.status",
    "row.related_return_case",
    "row.related_supplier_claim",
    "this.actionBadge(row)",
    "row.notes",
]


class TestSupplierRunningAccountColumns(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.source = SOURCE.read_text(encoding="utf-8")

    def test_main_header_order(self):
        section = self.source.split(
            "    renderRows() {", 1
        )[1].split(
            "    rowTypeKey(row) {", 1
        )[0]

        header = section.split(
            "        const header = `", 1
        )[1].split(
            "        const body = displayRows.map(", 1
        )[0]

        labels = re.findall(
            r'<th>\$\{__\("([^"]+)"\)\}</th>',
            header,
        )

        self.assertEqual(labels, HEADERS)

    def test_row_cells_match_headers(self):
        row = self.source.split(
            '        return `<tr class="${classes}">', 1
        )[1].split(
            "        </tr>`;", 1
        )[0]

        cells = re.findall(
            r"<td\b[^>]*>(.*?)</td>",
            row,
            re.DOTALL,
        )

        self.assertEqual(len(cells), len(HEADERS))

        for label, expected, cell in zip(
            HEADERS, CELL_FIELDS, cells
        ):
            with self.subTest(column=label):
                self.assertIn(expected, cell)

    def test_colgroup_layout(self):
        section = self.source.split(
            "    renderColgroup() {", 1
        )[1].split(
            "    renderRows() {", 1
        )[0]

        widths = [
            int(value)
            for value in re.findall(
                r'<col style="width:(\d+)%"',
                section,
            )
        ]

        self.assertEqual(len(widths), len(HEADERS))
        self.assertEqual(sum(widths), 100)

    def test_csv_header_value_alignment(self):
        section = self.source.split(
            "    exportCsv() {", 1
        )[1]

        header_source = section.split(
            "const headers = [", 1
        )[1].split("];", 1)[0]

        csv_headers = re.findall(
            r'"([^"]+)"',
            header_source,
        )

        expected_headers = [
            "Date", "Type", "Document Type",
            "Document", "Supplier Invoice No",
            "Settlement Classification",
            "Outstanding", "Debit", "Credit",
            "Net Supplier Balance", "Status",
            "Related Return Case",
            "Related Supplier Claim",
            "Next Action", "Notes",
        ]

        self.assertEqual(
            csv_headers,
            expected_headers,
        )

        values_source = section.split(
            "const lines = [headers].concat(rows.map(row => [",
            1,
        )[1].split("]));", 1)[0]

        actual_fields = re.findall(
            r"row\.[a-z_]+|this\.nextActionLabel\(row\)",
            values_source,
        )

        expected_fields = [
            "row.posting_date", "row.type",
            "row.document_type", "row.document",
            "row.supplier_invoice_no",
            "row.settlement_classification",
            "row.outstanding_amount",
            "row.debit", "row.credit",
            "row.running_balance", "row.status",
            "row.related_return_case",
            "row.related_supplier_claim",
            "this.nextActionLabel(row)",
            "row.notes",
        ]

        self.assertEqual(
            actual_fields,
            expected_fields,
        )


if __name__ == "__main__":
    unittest.main()
