"""Offline B1 contracts. Never provision a user or save a document."""

import json
import unittest
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

page = import_module("pharma_erp.www.pharmacy-personnel.index")


class TestPersonnel(unittest.TestCase):
	def setUp(self):
		mock = patch.object(page, "frappe")
		self.frappe = mock.start()
		self.addCleanup(mock.stop)
		self.frappe.PermissionError = PermissionError
		self.frappe.STANDARD_USERS = ("Guest", "Administrator")
		self.frappe.session.user = "reader@example.invalid"
		self.frappe.local.lang = "ar"

	def test_guest(self):
		self.frappe.session.user = "Guest"
		with self.assertRaises(PermissionError):
			page.get_context(SimpleNamespace())
		self.frappe.get_list.assert_not_called()

	def test_requires_both_reads(self):
		for allowed in ("User", "Employee"):
			self.frappe.has_permission.side_effect = lambda dt, *a, **kw: dt == allowed
			with self.assertRaises(PermissionError):
				page.get_context(SimpleNamespace())
		self.frappe.get_list.assert_not_called()

	def test_empty(self):
		self.frappe.get_list.return_value = []
		context = SimpleNamespace()
		page.get_context(context)
		self.assertEqual(context.no_cache, 1)
		self.assertEqual(context.directory_language, "ar")
		self.assertEqual(json.loads(context.personnel_json), [])
		self.assertEqual(self.frappe.get_list.call_count, 1)

	def test_links(self):
		employees = [
			{"name": "E1", "user_id": "staff", "status": "Active"},
			{"name": "E2", "user_id": None},
			{"name": "E3", "user_id": "hidden"},
			{"name": "E4", "user_id": "website"},
			{"name": "E5"},
			{"name": "E6", "user_id": "Administrator"},
		]
		users = [
			{"name": "staff", "enabled": 0, "user_type": "System User", "extra": "omit"},
			{"name": "website", "user_type": "Website User"},
		]
		self.frappe.get_list.side_effect = [employees, users]
		rows = page.directory()
		self.assertEqual(rows[0]["status"], "Active")
		self.assertEqual(rows[0]["account"], {"name": "staff", "enabled": 0, "username": None})
		self.assertIsNone(rows[1]["account"])
		for row in rows[2:]:
			self.assertNotIn("account", row)
		for row in rows:
			self.assertNotIn("user_id", row)
		self.assertEqual(
			self.frappe.get_list.call_args.kwargs["filters"],
			{"name": ["in", ["hidden", "staff", "website"]]},
		)

	def test_navigation_and_previews_do_not_query_personnel(self):
		for view in ("administration", "wizard", "review", "lifecycle"):
			self.frappe.form_dict = {"view": view, "locale": "en"}
			context = SimpleNamespace()
			page.get_context(context)
			self.assertEqual(context.personnel_view, view)
			self.assertEqual(context.directory_language, "en")
			self.assertFalse(hasattr(context, "personnel_json"))
			self.frappe.get_list.assert_not_called()
			self.frappe.session.user = "Guest"
			with self.assertRaises(PermissionError):
				page.get_context(SimpleNamespace())
			self.frappe.session.user = "reader@example.invalid"
