"""Opt-in authenticated R1 HTTP acceptance suite for deployed synthetic fixtures.

Use only after deployment and test authorization. Set CURE_R1_HTTP_FIXTURES to a
local JSON file containing these keys:

    base_url, open_invoice, mixed_open_invoice, closed_invoice, foreign_invoice,
    open_trip, mixed_open_trip, closed_trip, foreign_trip, shared_invoice, shared_trip,
    open_proof, closed_proof, foreign_proof, cash_report

The three proof values are private file paths beginning with /private/files/.
Grant the driver explicit shares to the synthetic shared invoice and trip, both
outside each tested driver's open custody. Give the mixed driver an unrelated role in
addition to Delivery. Give the mixed finance user both Delivery and an approved
finance role with native read permission. Use fixture records only. Desk reads
may create normal viewed/seen metadata even with the upload test disabled.

Supply API authentication headers through CURE_R1_HTTP_DRIVER,
CURE_R1_HTTP_MIXED_DRIVER, CURE_R1_HTTP_MANAGER, CURE_R1_HTTP_FINANCE and
CURE_R1_HTTP_MIXED_FINANCE. The suite never prints headers or response bodies.
CURE_R1_HTTP_ALLOW_UPLOAD=1 separately enables a private test-byte upload.
"""

import base64
import json
import os
from pathlib import Path
from unittest import TestCase, main
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4


DRIVER_API = "pharma_erp.pharma_erp.page.my_deliveries.my_deliveries."


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        # Do not forward session headers to a different origin.
        return None


class AuthenticatedCustodyAcceptance(TestCase):
    @classmethod
    def setUpClass(cls):
        manifest = os.environ.get("CURE_R1_HTTP_FIXTURES")
        if not manifest:
            from unittest import SkipTest
            raise SkipTest("Supply an approved synthetic fixture manifest after deployment.")
        cls.fixtures = json.loads(Path(manifest).read_text())
        cls.origin = cls.fixtures["base_url"].rstrip("/")
        origin = urlsplit(cls.origin)
        if (origin.scheme not in {"https", "http"} or origin.hostname != "cure.local"
                or origin.username or origin.password or origin.path or origin.query or origin.fragment):
            raise ValueError("The fixture origin must be cure.local.")
        for key in ("open_proof", "closed_proof", "foreign_proof"):
            if not cls.fixtures[key].startswith("/private/files/"):
                raise ValueError("Proof fixtures must use the private download path.")
        cls.client = build_opener(RejectRedirect())
        cls.actors = {
            role: os.environ["CURE_R1_HTTP_" + role]
            for role in ("DRIVER", "MIXED_DRIVER", "MANAGER", "FINANCE", "MIXED_FINANCE")
        }

    def request(self, actor, path, *, params=None, data=None, content_type=None):
        headers = {"Authorization": self.actors[actor], "Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        url = self.origin + path
        if params:
            url += "?" + urlencode(params)
        try:
            with self.client.open(Request(url, data=data, headers=headers), timeout=20) as response:
                return response.status, response.read()
        except HTTPError as response:
            return response.code, b""

    def document_routes(self, doctype, name):
        path = "/".join(quote(part, safe="") for part in (doctype, name))
        return (
            ("/api/resource/" + path, None),
            ("/api/v2/document/" + path, None),
            ("/api/method/frappe.desk.form.load.getdoc", {"doctype": doctype, "name": name}),
            ("/api/method/frappe.client.get", {"doctype": doctype, "name": name}),
        )

    def test_driver_native_rest_and_shared_document_boundaries(self):
        for actor in ("DRIVER", "MIXED_DRIVER"):
            for doctype, suffix in (("Sales Invoice", "invoice"), ("Delivery Trip", "trip")):
                for state in ("open", "closed", "foreign", "shared"):
                    key = f"{state}_{suffix}"
                    if state == "open" and actor == "MIXED_DRIVER":
                        key = "mixed_" + key
                    name = self.fixtures[key]
                    for route, params in self.document_routes(doctype, name):
                        with self.subTest(actor=actor, doctype=doctype, state=state, route=route):
                            status, body = self.request(actor, route, params=params)
                            self.assertEqual(status, 200 if state == "open" else 403)
                            if state == "open":
                                self.assertIn(name.encode(), body)

    def test_management_and_finance_use_native_permissions(self):
        for actor in ("MANAGER", "FINANCE", "MIXED_FINANCE"):
            name = self.fixtures["closed_invoice"]
            for route, params in self.document_routes("Sales Invoice", name):
                with self.subTest(actor=actor, route=route):
                    status, body = self.request(actor, route, params=params)
                    self.assertEqual(status, 200)
                    self.assertIn(name.encode(), body)
        for route, params in self.document_routes("Delivery Trip", self.fixtures["closed_trip"]):
            self.assertEqual(self.request("MANAGER", route, params=params)[0], 200)

    def test_generic_list_search_report_and_pos_history(self):
        cases = (
            ("/api/resource/Sales%20Invoice", {}),
            ("/api/v2/document/Delivery%20Trip", {}),
            ("/api/method/frappe.client.get_list", {"doctype": "Sales Invoice"}),
            ("/api/method/frappe.desk.search.search_link", {"doctype": "Delivery Trip", "txt": ""}),
            ("/api/method/frappe.desk.query_report.run", {"report_name": self.fixtures["cash_report"]}),
            ("/api/method/pharma_erp.pharma_erp.page.pharmacy_pos.api.get_invoice_history_details",
             {"invoice": self.fixtures["closed_invoice"]}),
        )
        for actor in ("DRIVER", "MIXED_DRIVER"):
            for route, params in cases:
                with self.subTest(actor=actor, route=route):
                    self.assertEqual(self.request(actor, route, params=params)[0], 403)

    def test_driver_board_contains_only_open_fixtures(self):
        status, body = self.request("DRIVER", "/api/method/" + DRIVER_API + "get_my_deliveries")
        self.assertEqual(status, 200)
        payload = json.loads(body)["message"]
        order_ids = {row["name"] for row in payload["orders"]}
        trip_ids = {row["name"] for row in payload["trips"]}
        self.assertIn(self.fixtures["open_invoice"], order_ids)
        self.assertIn(self.fixtures["open_trip"], trip_ids)
        for state in ("closed", "foreign", "shared"):
            self.assertNotIn(self.fixtures[state + "_invoice"], order_ids)
            self.assertNotIn(self.fixtures[state + "_trip"], trip_ids)

    def test_print_and_private_download(self):
        for state in ("open", "closed", "foreign"):
            with self.subTest(state=state):
                invoice = self.fixtures[state + "_invoice"]
                path = quote(self.fixtures[state + "_proof"], safe="/")
                self.assertEqual(self.request("DRIVER", path)[0], 200 if state == "open" else 403)
                args = {"doctype": "Sales Invoice", "name": invoice, "format": "Standard"}
                status, _ = self.request("DRIVER", "/printview", params=args)
                if state == "open":
                    self.assertEqual(status, 200)
                else:
                    self.assertEqual(status, 403)
                    self.assertEqual(self.request(
                        "DRIVER", "/api/method/frappe.utils.print_format.download_pdf", params=args,
                    )[0], 403)

    def test_driver_can_upload_a_private_proof_from_the_device(self):
        if os.environ.get("CURE_R1_HTTP_ALLOW_UPLOAD") != "1":
            self.skipTest("The private fixture upload requires separate write approval.")
        boundary = uuid4().hex
        filename = f"g3-c2-r1-{boundary}.png"
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0TYAAAAASUVORK5CYII="
        )
        form = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="is_private"\r\n\r\n1\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode() + png + f"\r\n--{boundary}--\r\n".encode()
        status, body = self.request("DRIVER", "/api/method/upload_file", data=form,
                                    content_type=f"multipart/form-data; boundary={boundary}")
        self.assertEqual(status, 200)
        proof = json.loads(body)["message"]
        self.assertEqual(int(proof["is_private"]), 1)
        self.assertTrue(proof["file_url"].startswith("/private/files/"))
        self.assertFalse(proof.get("attached_to_name"))


if __name__ == "__main__":
    main()
