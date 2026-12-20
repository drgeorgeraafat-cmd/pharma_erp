"""Site presentation defaults. Never write Company, print, website or user settings."""

import base64
import json
import re
import struct
import unicodedata
import uuid
from io import BytesIO

import frappe
from PIL import Image, ImageOps

from .home_navigation import staff_access

PARENT = "__pharma_appearance"
KEY = "pharma_brand_v1"
FACTORY = {
    "name_en": "Cure Pharmacy", "name_ar": "صيدلية كيور", "logo": "",
    "primary": "#C04A08", "accent": "#ED610D", "background": "#F6F7F9",
    "navigation": "light", "font": "16", "language": "auto", "sidebar": "expanded",
}
CHOICES = {
    "navigation": ("light", "tinted", "dark"), "font": ("15", "16", "17", "18"),
    "language": ("auto", "ar", "en"), "sidebar": ("expanded", "collapsed"),
}
MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
MAX_BYTES = 2 * 1024 * 1024
INVALID_DATA = (KeyError, TypeError, ValueError, OSError, SyntaxError, Image.DecompressionBombError,
                OverflowError, RecursionError, struct.error)


def can_manage():
    from .pharma_erp.delivery_custody import driver_only

    return staff_access() and not driver_only() and all(
        frappe.has_permission("Navbar Settings", action, ignore_share_permissions=True)
        for action in ("read", "write")
    )


def logo_value(value, stored=False):
    if not value:
        return ""
    header, sep, body = value.partition(",")
    if not sep or len(body) > (MAX_BYTES * 4 // 3 + 4):
        raise ValueError
    data = base64.b64decode(body, validate=True)
    if len(data) > MAX_BYTES:
        raise ValueError
    with Image.open(BytesIO(data), formats=list(MIME)) as src:
        if header != "data:" + MIME[src.format] + ";base64":
            raise ValueError
        if max(src.size) > 4096 or src.width * src.height > 8000000 or getattr(src, "n_frames", 1) != 1:
            raise ValueError
        src.verify()
    with Image.open(BytesIO(data), formats=list(MIME)) as src:
        src.load()
        if stored:
            if src.format != "WEBP" or src.width > 512 or src.height > 256 or len(data) > 39000:
                raise ValueError
            return value
        image = ImageOps.exif_transpose(src).convert("RGBA")
        image.info.clear()
    for width in (512, 384, 256, 192):
        image.thumbnail((width, width // 2), Image.Resampling.LANCZOS)
        buffer = BytesIO()
        image.save(buffer, format="WEBP", quality=90)
        if buffer.tell() <= 39000:
            return "data:image/webp;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    raise ValueError


def validate(values, stored=False):
    if not isinstance(values, dict) or values.keys() != FACTORY.keys():
        raise ValueError
    if not all(isinstance(x, str) for x in values.values()):
        raise ValueError
    result = values.copy()
    for key in ("name_ar", "name_en"):
        name = values[key].strip()
        if not 1 <= len(name) <= 60 or any(
            c in "<>" or unicodedata.category(c).startswith("C") for c in name
        ):
            raise ValueError
        result[key] = name
    for field, allowed in CHOICES.items():
        if values[field] not in allowed:
            raise ValueError
    for field in ("primary", "accent", "background"):
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", values[field]):
            raise ValueError
        result[field] = values[field].upper()
    result["logo"] = logo_value(values["logo"], stored)
    return result


def _read(lock=False, api=frappe):
    raw = api.db.get_value("DefaultValue", {"parent": PARENT, "defkey": KEY},
                              "defvalue", for_update=lock)
    if raw is None:
        return FACTORY.copy(), "initial", False
    try:
        data = json.loads(raw)
        if not re.fullmatch("[a-f0-9]{32}", data["revision"]):
            raise ValueError
        return validate(data["values"], stored=True), data["revision"], False
    except INVALID_DATA:
        return FACTORY.copy(), "invalid", True


def configure(context, api=frappe, *, editing=False):
    values, revision, invalid = _read(api=api)
    requested = api.form_dict.get("locale")
    language = requested if requested in ("ar", "en") else values["language"]
    context.locale = ("ar" if api.local.lang == "ar" else "en") if language == "auto" else language
    context.brand_json = json.dumps(values, ensure_ascii=False)
    context.brand_name = values["name_" + context.locale]
    if editing:
        context.factory_json = json.dumps(FACTORY, ensure_ascii=False)
        context.revision = revision
        context.invalid = invalid


@frappe.whitelist(methods=["POST"])
def save_appearance(values, revision):
    """Only the request transaction commits. A stale tab may never overwrite another save."""
    if not can_manage():
        raise frappe.PermissionError
    try:
        if isinstance(values, str):
            values = json.loads(values)
        if not isinstance(values, dict):
            raise ValueError
        keep = values.get("logo") == "keep"
        clean = validate({**values, "logo": ""} if keep else values)
    except INVALID_DATA:
        frappe.throw(frappe._("Invalid display settings or unsupported logo."))
    # Serialize even the first insertion on a stable native metadata row, with no update to it.
    frappe.db.get_value("DocType", "Navbar Settings", "name", for_update=True)
    current, expected, _ = _read(lock=True)
    if revision != expected:
        frappe.throw(frappe._("Settings changed. Reload before saving."), frappe.TimestampMismatchError)
    if keep:
        clean["logo"] = current["logo"]
    state = {"revision": uuid.uuid4().hex, "values": clean}
    frappe.db.set_default(KEY, json.dumps(state, ensure_ascii=False), parent=PARENT)
    return state
