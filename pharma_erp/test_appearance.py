"""Scope, persistence and safe image contracts without any site changes."""

import base64
import json
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from PIL import Image

from pharma_erp import appearance as app


def image_url(fmt="PNG", size=(800, 320)):
    buffer = BytesIO()
    Image.new("RGB", size, "#366292").save(buffer, format=fmt)
    return f"data:{app.MIME[fmt]};base64," + base64.b64encode(buffer.getvalue()).decode()


class AppearanceTests(unittest.TestCase):
    def test_roundtrip_supported_formats(self):
        for fmt in ("PNG", "JPEG", "WEBP"):
            logo = app.logo_value(image_url(fmt))
            self.assertEqual(app.logo_value(logo, stored=True), logo)
            self.assertTrue(logo.startswith("data:image/webp;base64,"))
            with Image.open(BytesIO(base64.b64decode(logo.split(",")[1]))) as image:
                self.assertLessEqual(image.width, 512)
                self.assertAlmostEqual(image.width / image.height, 2.5, delta=0.02)

    def test_logo_rejections(self):
        for value in ("https://example.invalid/logo.png", "data:image/svg+xml;base64,PHN2Zy8+",
                      image_url().replace("image/png", "image/jpeg"), image_url(size=(4097, 8)),
                      "data:image/png;base64,AAAA", "data:image/png;base64," + "A" * 2900000):
            with self.assertRaises((ValueError, OSError)):
                app.logo_value(value)
        with self.assertRaises(ValueError):
            app.logo_value(image_url("PNG"), stored=True)

    def test_invalid_values_and_unrelated_fields(self):
        self.assertEqual(app.validate(app.FACTORY), app.FACTORY)
        for key, value in (("company_name", "ignored"), ("name_en", "<i>"), ("name_ar", "  "),
                           ("name_ar", "a" * 61), ("name_en", "test\u202e"), ("sidebar", "hidden"),
                           ("font", "3"), ("language", "invalid"), ("navigation", "none"),
                           ("background", "#123"), ("accent", "#1234567"), ("primary", 2)):
            with self.assertRaises(ValueError):
                app.validate({**app.FACTORY, key: value})

    def test_missing_and_invalid_storage(self):
        with patch.object(app, "frappe") as api:
            api.db.get_value.return_value = None
            self.assertEqual(app._read(api=api), (app.FACTORY, "initial", False))
            for malformed in ("{", "[]", '{"revision":"bad"}', json.dumps({
                "revision": "a" * 32, "values": {**app.FACTORY, "logo": "bad"},
            })):
                api.db.get_value.return_value = malformed
                self.assertEqual(app._read(api=api), (app.FACTORY, "invalid", True))

    def test_native_permissions_required(self):
        with patch.object(app, "staff_access", return_value=True), patch(
            "pharma_erp.pharma_erp.delivery_custody.driver_only", return_value=False
        ), patch.object(app.frappe, "has_permission") as permission:
            for allowed in ("read", "write"):
                permission.side_effect = lambda dt, action, **kw: action == allowed
                self.assertFalse(app.can_manage())
            permission.side_effect = lambda dt, action, **kw: dt == "Navbar Settings" and kw["ignore_share_permissions"]
            self.assertTrue(app.can_manage())

    def test_permission_checked_before_parse_or_write(self):
        with patch.object(frappe, "local", SimpleNamespace(request=True)), patch.object(
            app, "can_manage", return_value=False
        ), patch.object(app, "_read") as read:
            with self.assertRaises(frappe.PermissionError):
                app.save_appearance("invalid", "initial")
            read.assert_not_called()

    def test_locale_precedence(self):
        with patch.object(app, "_read") as read:
            for org, requested, expected in (("auto", None, "ar"), ("en", None, "en"), ("en", "ar", "ar")):
                read.return_value = ({**app.FACTORY, "language": org}, "initial", False)
                context = SimpleNamespace()
                api = SimpleNamespace(form_dict={"locale": requested}, local=SimpleNamespace(lang="ar"))
                app.configure(context, api)
                self.assertEqual(context.locale, expected)
                self.assertFalse(hasattr(context, "revision"))
