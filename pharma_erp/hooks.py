app_name = "pharma_erp"
app_title = "Pharma Erp"
app_publisher = "ZeePharaoh"
app_description = "؛pharmacy Managment App"
app_email = "Dr.george.raafat@gmail.com"
app_license = "mit"

# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "pharma_erp",
# 		"logo": "/assets/pharma_erp/logo.png",
# 		"title": "Pharma Erp",
# 		"route": "/pharma_erp",
# 		"has_permission": "pharma_erp.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/pharma_erp/css/pharma_erp.css"
app_include_js = [
    "/assets/pharma_erp/appearance/shared.js?v=branding-r1",
    "/assets/pharma_erp/home/desk.js?v=branding-r1",
]
app_include_css = ["/assets/pharma_erp/home/desk.css?v=branding-r1"]

# include js, css files in header of web template
# web_include_css = "/assets/pharma_erp/css/pharma_erp.css"
# web_include_js = "/assets/pharma_erp/js/pharma_erp.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "pharma_erp/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "pharma_erp/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "pharma_erp.utils.jinja_methods",
# 	"filters": "pharma_erp.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "pharma_erp.install.before_install"
# after_install = "pharma_erp.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "pharma_erp.uninstall.before_uninstall"
# after_uninstall = "pharma_erp.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "pharma_erp.utils.before_app_install"
# after_app_install = "pharma_erp.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "pharma_erp.utils.before_app_uninstall"
# after_app_uninstall = "pharma_erp.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "pharma_erp.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"pharma_erp.tasks.all"
# 	],
# 	"daily": [
# 		"pharma_erp.tasks.daily"
# 	],
# 	"hourly": [
# 		"pharma_erp.tasks.hourly"
# 	],
# 	"weekly": [
# 		"pharma_erp.tasks.weekly"
# 	],
# 	"monthly": [
# 		"pharma_erp.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "pharma_erp.install.before_tests"

# Overriding Methods
# ------------------------------
#
#override_whitelisted_methods = {
    # "frappe.desk.doctype.event.event.get_events": "pharma_erp.event.get_events",
#    "erpnext.selling.page.point_of_sale.point_of_sale.get_item_details": "pharma_erp.api.custom_get_item_details"
#}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "pharma_erp.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["pharma_erp.utils.before_request"]
# after_request = ["pharma_erp.utils.after_request"]

after_request = [
    "pharma_erp.home_navigation.private_response",
    "pharma_erp.customer_order_tracking.apply_customer_tracking_response_headers",
    "pharma_erp.customer_account.apply_customer_account_response_headers",
    "pharma_erp.customer_order_notifications.apply_customer_notification_response_headers",
    "pharma_erp.customer_notification_delivery.apply_notification_delivery_response_headers",
]

# Job Events
# ----------
# before_job = ["pharma_erp.utils.before_job"]
# after_job = ["pharma_erp.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"pharma_erp.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []

doctype_js = {
    "Item": "public/js/item_online_catalog.js",
    "Purchase Invoice": "public/js/purchase_invoice.js",
    "Purchase Order": "public/js/shortage_purchase_order.js",
    "Batch": "public/js/batch_retail_label.js",
    "Internal Retail Price Lot": "public/js/internal_retail_price_lot.js",
    "Online Order Customer Notification": "public/js/online_order_customer_notification.js",
    "Online Order Notification Delivery Settings": "public/js/online_order_notification_delivery_settings.js",
}

doc_events = {
    "Purchase Order": {
        "before_save": "pharma_erp.pharma_erp.shortage_purchase_order_events.validate_order",
        "before_submit": "pharma_erp.pharma_erp.shortage_purchase_order_events.validate_order",
        "before_update_after_submit": "pharma_erp.pharma_erp.shortage_purchase_order_events.validate_order",
        "before_cancel": "pharma_erp.pharma_erp.shortage_purchase_order_events.release_order",
        "on_trash": "pharma_erp.pharma_erp.shortage_purchase_order_events.release_order",
    },
    "Purchase Order Item": {
        "before_insert": "pharma_erp.pharma_erp.shortage_purchase_order_events.protect_order_child",
        "before_save": "pharma_erp.pharma_erp.shortage_purchase_order_events.protect_order_child",
        "before_submit": "pharma_erp.pharma_erp.shortage_purchase_order_events.protect_order_child",
        "before_update_after_submit": "pharma_erp.pharma_erp.shortage_purchase_order_events.protect_order_child",
        "before_cancel": "pharma_erp.pharma_erp.shortage_purchase_order_events.protect_order_child",
        "on_trash": "pharma_erp.pharma_erp.shortage_purchase_order_events.protect_order_child",
    },
    "Item": {
        "validate": "pharma_erp.online_catalog_readiness.validate_item_online_catalog_selection",
        "on_update": "pharma_erp.website_item_publishing.sync_managed_website_item_from_item",
    },
    "Website Item": {
        "validate": "pharma_erp.website_item_publishing.validate_controlled_website_item",
        "on_update": "pharma_erp.website_item_publishing.sync_website_item_publication_flag",
    },
    "Customer": {
        "before_insert": "pharma_erp.customer_events.set_customer_code"
    },
    "Online Order": {
        "before_insert": (
            "pharma_erp.customer_order_tracking."
            "prepare_online_order_tracking_identity"
        ),
    },
    "Purchase Invoice": {
        "validate": "pharma_erp.purchase_management.validate_purchase_invoice",
        "before_submit": "pharma_erp.purchase_management.before_submit_purchase_invoice",
        "on_submit": [
            "pharma_erp.purchase_management.on_submit_purchase_invoice",
            "pharma_erp.retail_price_lots.on_submit_purchase_invoice_lots",
        ],
        "before_cancel": "pharma_erp.retail_price_lots.before_cancel_purchase_invoice_lots",
        "on_cancel": "pharma_erp.retail_price_lots.on_cancel_purchase_invoice_lots",
    },
    "Purchase Receipt": {
        "on_submit": "pharma_erp.retail_price_lots.on_submit_purchase_receipt_lots",
        "before_cancel": "pharma_erp.retail_price_lots.before_cancel_purchase_receipt_lots",
        "on_cancel": "pharma_erp.retail_price_lots.on_cancel_purchase_receipt_lots",
    },
    "Sales Invoice": {
        "before_submit": "pharma_erp.retail_price_lots.before_submit_sales_invoice_lots",
        "on_submit": "pharma_erp.retail_price_lots.on_submit_sales_invoice_lots",
        "on_cancel": "pharma_erp.retail_price_lots.on_cancel_sales_invoice_lots",
    },
    "Payment Entry": {
        "validate": [
            "pharma_erp.shift_cash_integrity.validate_payment_entry_shift",
            "pharma_erp.treasury_access.validate_payment_entry",
            "pharma_erp.treasury_closing.validate_treasury_document_date",
        ],
        "before_submit": [
            "pharma_erp.shift_cash_integrity.before_submit_payment_entry_cash_guard",
            "pharma_erp.treasury_access.before_submit_payment_entry",
        ],
        "before_cancel": [
            "pharma_erp.shift_cash_integrity.before_cancel_payment_entry_link_guard",
            "pharma_erp.treasury_access.before_cancel_payment_entry",
            "pharma_erp.treasury_closing.before_cancel_treasury_document",
            "pharma_erp.pharma_erp.supplier_claim_accounting.validate_supplier_claim_payment_cancel",
        ],
    },
    "Shift Cash Movement": {
        "validate": "pharma_erp.treasury_closing.validate_treasury_document_date",
        "before_cancel": "pharma_erp.treasury_closing.before_cancel_treasury_document",
    },
    "Treasury Voucher": {
        "validate": "pharma_erp.treasury_closing.validate_treasury_document_date",
        "before_cancel": "pharma_erp.treasury_closing.before_cancel_treasury_document",
    },
    "Card Bank Settlement": {
        "validate": "pharma_erp.treasury_closing.validate_treasury_document_date",
        "before_cancel": "pharma_erp.treasury_closing.before_cancel_treasury_document",
    },
    "Journal Entry": {
        "validate": [
            "pharma_erp.shift_cash_integrity.validate_journal_entry_shift",
            "pharma_erp.treasury_closing.validate_treasury_document_date",
        ],
        "before_submit": "pharma_erp.shift_cash_integrity.before_submit_journal_entry_cash_guard",
        "before_cancel": [
            "pharma_erp.treasury_closing.before_cancel_treasury_document",
            "pharma_erp.pharma_erp.supplier_claim_accounting.validate_supplier_claim_journal_cancel",
        ],
    },
    "Pharmacy Shift Closing": {
        "validate": "pharma_erp.treasury_closing.validate_treasury_document_date",
        "before_cancel": "pharma_erp.treasury_closing.before_cancel_treasury_document",
    },
}

override_whitelisted_methods = {
    "erpnext.controllers.accounts_controller.update_child_qty_rate":
        "pharma_erp.pharma_erp.shortage_purchase_order_events.update_child_qty_rate",
}

# BEGIN PHARMA PURCHASE RISK SUBMIT GUARD V1.2.10
_purchase_invoice_risk_submit_hook = (
    "pharma_erp.pharma_erp.page.purchase_invoice_management."
    "purchase_invoice_management.validate_purchase_invoice_risk_before_submit"
)
_purchase_invoice_events = doc_events.setdefault("Purchase Invoice", {})
_current_purchase_before_submit = _purchase_invoice_events.get("before_submit")

if not _current_purchase_before_submit:
    _purchase_invoice_events["before_submit"] = _purchase_invoice_risk_submit_hook
elif isinstance(_current_purchase_before_submit, str):
    if _current_purchase_before_submit != _purchase_invoice_risk_submit_hook:
        _purchase_invoice_events["before_submit"] = [
            _current_purchase_before_submit,
            _purchase_invoice_risk_submit_hook,
        ]
else:
    _purchase_before_submit_list = list(_current_purchase_before_submit)
    if _purchase_invoice_risk_submit_hook not in _purchase_before_submit_list:
        _purchase_before_submit_list.append(_purchase_invoice_risk_submit_hook)
    _purchase_invoice_events["before_submit"] = _purchase_before_submit_list
# END PHARMA PURCHASE RISK SUBMIT GUARD V1.2.10

# BEGIN ONLINE ORDER SALES INVOICE STEP 2C HOOKS

def _online_order_merge_hook(mapping, key, handler):
    current = mapping.get(key)
    if not current:
        mapping[key] = handler
    elif isinstance(current, str):
        if current != handler:
            mapping[key] = [current, handler]
    elif handler not in current:
        current.append(handler)


_online_order_sales_invoice_hooks = {
    "validate": "pharma_erp.online_order_sales_invoice_events.validate_linked_online_order_invoice",
    "before_submit": "pharma_erp.online_order_sales_invoice_events.before_submit_linked_online_order_invoice",
    "on_submit": "pharma_erp.online_order_sales_invoice_events.on_submit_linked_online_order_invoice",
    "on_update_after_submit": "pharma_erp.online_order_sales_invoice_events.sync_online_order_after_invoice_update",
    "before_cancel": "pharma_erp.online_order_sales_invoice_events.before_cancel_linked_online_order_invoice",
    "on_cancel": "pharma_erp.online_order_sales_invoice_events.on_cancel_linked_online_order_invoice",
}

_online_order_sales_invoice_events = doc_events.setdefault("Sales Invoice", {})
for _online_order_event, _online_order_handler in _online_order_sales_invoice_hooks.items():
    _online_order_merge_hook(
        _online_order_sales_invoice_events,
        _online_order_event,
        _online_order_handler,
    )

_online_order_merge_hook(
    _online_order_sales_invoice_events,
    "validate",
    "pharma_erp.pharma_erp.sales_invoice_branch_integration.validate_sales_invoice_branch",
)

# END ONLINE ORDER SALES INVOICE STEP 2C HOOKS

# BEGIN ONLINE ORDER PAYMENT ENTRY STEP 2D HOOKS

_online_order_payment_entry_hooks = {
    "validate": "pharma_erp.online_order_payment_entry_events.validate_linked_online_order_payment",
    "on_submit": "pharma_erp.online_order_payment_entry_events.on_submit_linked_online_order_payment",
    "before_cancel": "pharma_erp.online_order_payment_entry_events.before_cancel_linked_online_order_payment",
    "on_cancel": "pharma_erp.online_order_payment_entry_events.on_cancel_linked_online_order_payment",
    "on_trash": "pharma_erp.online_order_payment_entry_events.on_trash_linked_online_order_payment",
}

_online_order_payment_entry_events = doc_events.setdefault("Payment Entry", {})
for _online_order_event, _online_order_handler in _online_order_payment_entry_hooks.items():
    _online_order_merge_hook(
        _online_order_payment_entry_events,
        _online_order_event,
        _online_order_handler,
    )

# END ONLINE ORDER PAYMENT ENTRY STEP 2D HOOKS

# BEGIN STEP 4A.2 CUSTOMER PORTAL NAVIGATION
# Frappe renders its standard /me account entry separately from portal_menu_items.
# Keep only My Orders here to avoid generating a second account row server-side.
portal_menu_items = [
    {"title": "طلباتي", "route": "/pharmacy-orders"},
]

web_include_js = [
    "/assets/pharma_erp/js/customer_portal_navigation.js?v=step4a2-r7",
]
# END STEP 4A.2 CUSTOMER PORTAL NAVIGATION

# BEGIN PHARMA STEP 4B LIVE STATUS TIMELINE
_step4b_online_order_events = doc_events.setdefault("Online Order", {})
_step4b_status_hook = (
    "pharma_erp.customer_order_status_timeline.sync_customer_status_event"
)
for _step4b_event in ("before_save", "before_update_after_submit"):
    _step4b_current = _step4b_online_order_events.get(_step4b_event)
    if not _step4b_current:
        _step4b_online_order_events[_step4b_event] = _step4b_status_hook
    elif isinstance(_step4b_current, str):
        if _step4b_current != _step4b_status_hook:
            _step4b_online_order_events[_step4b_event] = [
                _step4b_current,
                _step4b_status_hook,
            ]
    elif _step4b_status_hook not in _step4b_current:
        _step4b_current.append(_step4b_status_hook)
# END PHARMA STEP 4B LIVE STATUS TIMELINE


# BEGIN PHARMA STEP 4C CONTROLLED CUSTOMER NOTIFICATION FOUNDATION
_step4c_online_order_events = doc_events.setdefault("Online Order", {})
_step4c_notification_hook = (
    "pharma_erp.customer_order_notifications.capture_order_notification_intents"
)
for _step4c_event in ("on_update", "on_update_after_submit"):
    _step4c_current = _step4c_online_order_events.get(_step4c_event)
    if not _step4c_current:
        _step4c_online_order_events[_step4c_event] = _step4c_notification_hook
    elif isinstance(_step4c_current, str):
        if _step4c_current != _step4c_notification_hook:
            _step4c_online_order_events[_step4c_event] = [
                _step4c_current,
                _step4c_notification_hook,
            ]
    elif _step4c_notification_hook not in _step4c_current:
        _step4c_current.append(_step4c_notification_hook)
# END PHARMA STEP 4C CONTROLLED CUSTOMER NOTIFICATION FOUNDATION


# BEGIN PHARMA STEP 4E CONTROLLED PILOT EMAIL RECONCILIATION
try:
    scheduler_events
except NameError:
    scheduler_events = {}

_step4e_cron_events = scheduler_events.setdefault("cron", {})
_step4e_reconcile_handler = (
    "pharma_erp.customer_notification_delivery.reconcile_pending_dispatches"
)
_step4e_reconcile_schedule = "*/5 * * * *"
_step4e_existing_handlers = _step4e_cron_events.get(
    _step4e_reconcile_schedule
)
if not _step4e_existing_handlers:
    _step4e_cron_events[_step4e_reconcile_schedule] = [
        _step4e_reconcile_handler
    ]
elif isinstance(_step4e_existing_handlers, str):
    if _step4e_existing_handlers != _step4e_reconcile_handler:
        _step4e_cron_events[_step4e_reconcile_schedule] = [
            _step4e_existing_handlers,
            _step4e_reconcile_handler,
        ]
elif _step4e_reconcile_handler not in _step4e_existing_handlers:
    _step4e_existing_handlers.append(_step4e_reconcile_handler)
# END PHARMA STEP 4E CONTROLLED PILOT EMAIL RECONCILIATION


# BEGIN PHARMA STEP 4F CONTROLLED CUSTOMER TRANSACTIONAL EMAIL DISPATCH
try:
    scheduler_events
except NameError:
    scheduler_events = {}

_step4f_cron_events = scheduler_events.setdefault("cron", {})
_step4f_dispatch_handler = (
    "pharma_erp.customer_notification_delivery."
    "dispatch_eligible_customer_notifications"
)
_step4f_dispatch_schedule = "*/5 * * * *"
_step4f_existing_handlers = _step4f_cron_events.get(
    _step4f_dispatch_schedule
)
if not _step4f_existing_handlers:
    _step4f_cron_events[_step4f_dispatch_schedule] = [
        _step4f_dispatch_handler
    ]
elif isinstance(_step4f_existing_handlers, str):
    if _step4f_existing_handlers != _step4f_dispatch_handler:
        _step4f_cron_events[_step4f_dispatch_schedule] = [
            _step4f_existing_handlers,
            _step4f_dispatch_handler,
        ]
elif _step4f_dispatch_handler not in _step4f_existing_handlers:
    _step4f_existing_handlers.append(_step4f_dispatch_handler)
# END PHARMA STEP 4F CONTROLLED CUSTOMER TRANSACTIONAL EMAIL DISPATCH


# BEGIN PHARMA v0.9.2 STEP2B STANDARD RESERVATION FOUNDATION
def _step2b_merge_hook(mapping, event, handler):
    current = mapping.get(event)
    if not current:
        mapping[event] = handler
    elif isinstance(current, str):
        if current != handler:
            mapping[event] = [current, handler]
    elif handler not in current:
        current.append(handler)


_step2b_sales_order_events = doc_events.setdefault("Sales Order", {})
for _step2b_event in ("validate", "before_submit"):
    _step2b_merge_hook(
        _step2b_sales_order_events,
        _step2b_event,
        "pharma_erp.pharma_erp.standard_reservation_service."
        "validate_sales_order_reservation_context",
    )

_step2b_sre_events = doc_events.setdefault("Stock Reservation Entry", {})
_step2b_sre_hooks = {
    "validate": (
        "pharma_erp.pharma_erp.standard_reservation_service."
        "prepare_standard_reservation_entry"
    ),
    "before_submit": (
        "pharma_erp.pharma_erp.standard_reservation_service."
        "validate_before_submit_standard_reservation"
    ),
    "on_submit": (
        "pharma_erp.pharma_erp.standard_reservation_service."
        "sync_standard_reservation_contract"
    ),
    "on_update_after_submit": (
        "pharma_erp.pharma_erp.standard_reservation_service."
        "sync_standard_reservation_contract"
    ),
    "before_cancel": (
        "pharma_erp.pharma_erp.standard_reservation_service."
        "before_cancel_standard_reservation"
    ),
    "on_cancel": (
        "pharma_erp.pharma_erp.standard_reservation_service."
        "on_cancel_standard_reservation"
    ),
}
for _step2b_event, _step2b_handler in _step2b_sre_hooks.items():
    _step2b_merge_hook(_step2b_sre_events, _step2b_event, _step2b_handler)

try:
    scheduler_events
except NameError:
    scheduler_events = {}

_step2b_expiry_handler = (
    "pharma_erp.pharma_erp.standard_reservation_service.expire_due_reservations"
)
_step2b_hourly_handlers = scheduler_events.setdefault("hourly", [])
if isinstance(_step2b_hourly_handlers, str):
    if _step2b_hourly_handlers != _step2b_expiry_handler:
        scheduler_events["hourly"] = [
            _step2b_hourly_handlers,
            _step2b_expiry_handler,
        ]
elif _step2b_expiry_handler not in _step2b_hourly_handlers:
    _step2b_hourly_handlers.append(_step2b_expiry_handler)
# END PHARMA v0.9.2 STEP2B STANDARD RESERVATION FOUNDATION


# BEGIN PHARMA v0.9.2 STEP2C CUSTOMER RESERVATION OPERATIONS
_step2c_sales_order_events = doc_events.setdefault("Sales Order", {})
for _step2c_event in ("validate", "before_submit"):
    _step2b_merge_hook(
        _step2c_sales_order_events,
        _step2c_event,
        "pharma_erp.pharma_erp.customer_reservation_service."
        "validate_customer_reservation_sales_order",
    )

_step2c_sales_invoice_events = doc_events.setdefault("Sales Invoice", {})
_step2c_sales_invoice_hooks = {
    "validate": (
        "pharma_erp.pharma_erp.customer_reservation_service."
        "validate_customer_reservation_invoice"
    ),
    "before_submit": (
        "pharma_erp.pharma_erp.customer_reservation_service."
        "validate_customer_reservation_invoice"
    ),
    "on_submit": (
        "pharma_erp.pharma_erp.customer_reservation_service."
        "on_submit_customer_reservation_invoice"
    ),
    "on_cancel": (
        "pharma_erp.pharma_erp.customer_reservation_service."
        "on_cancel_customer_reservation_invoice"
    ),
    "on_update_after_submit": (
        "pharma_erp.pharma_erp.customer_reservation_service."
        "on_update_after_submit_customer_reservation_invoice"
    ),
}
for _step2c_event, _step2c_handler in _step2c_sales_invoice_hooks.items():
    _step2b_merge_hook(
        _step2c_sales_invoice_events,
        _step2c_event,
        _step2c_handler,
    )
# END PHARMA v0.9.2 STEP2C CUSTOMER RESERVATION OPERATIONS


# BEGIN PHARMA v0.9.2 STEP2D CUSTOMER PRODUCT REQUEST
_step2d_purchase_receipt_events = doc_events.setdefault("Purchase Receipt", {})
_step2b_merge_hook(
    _step2d_purchase_receipt_events,
    "on_submit",
    "pharma_erp.pharma_erp.customer_product_request_service."
    "on_submit_purchase_receipt_match_requests",
)

_step2d_purchase_invoice_events = doc_events.setdefault("Purchase Invoice", {})
_step2b_merge_hook(
    _step2d_purchase_invoice_events,
    "on_submit",
    "pharma_erp.pharma_erp.customer_product_request_service."
    "on_submit_purchase_invoice_match_requests",
)
# END PHARMA v0.9.2 STEP2D CUSTOMER PRODUCT REQUEST

# BEGIN STEP2B POS LOCATION CANCEL REVERSAL R1
_pos_location_cancel_hook = (
    "pharma_erp.pharma_erp.pos_location_control.reverse_pos_consumption_before_cancel"
)
_pos_location_sales_invoice_events = doc_events.setdefault("Sales Invoice", {})
_pos_location_existing_before_cancel = _pos_location_sales_invoice_events.get("before_cancel")
if not _pos_location_existing_before_cancel:
    _pos_location_sales_invoice_events["before_cancel"] = _pos_location_cancel_hook
elif isinstance(_pos_location_existing_before_cancel, str):
    if _pos_location_existing_before_cancel != _pos_location_cancel_hook:
        _pos_location_sales_invoice_events["before_cancel"] = [
            _pos_location_existing_before_cancel,
            _pos_location_cancel_hook,
        ]
else:
    _pos_location_before_cancel_list = list(_pos_location_existing_before_cancel)
    if _pos_location_cancel_hook not in _pos_location_before_cancel_list:
        _pos_location_before_cancel_list.append(_pos_location_cancel_hook)
    _pos_location_sales_invoice_events["before_cancel"] = _pos_location_before_cancel_list
# END STEP2B POS LOCATION CANCEL REVERSAL R1

# BEGIN PHARMA v0.9.3 AUTOMATIC PUTAWAY STOCK-IN R1
for _apw_source_type, _apw_suffix in (
    ("Purchase Receipt", "purchase_receipt"),
    ("Purchase Invoice", "purchase_invoice"),
):
    _apw_source_events = doc_events.setdefault(_apw_source_type, {})
    _step2b_merge_hook(
        _apw_source_events,
        "on_submit",
        f"pharma_erp.automatic_putaway.on_submit_{_apw_suffix}",
    )
    _step2b_merge_hook(
        _apw_source_events,
        "before_cancel",
        f"pharma_erp.automatic_putaway.before_cancel_{_apw_suffix}",
    )
# END PHARMA v0.9.3 AUTOMATIC PUTAWAY STOCK-IN R1

# BEGIN ONLINE STOCK AND LOCATION FULFILMENT R1
_online_stock_events = {
    "Online Order": {"before_save": "before_order_save"},
    "Stock Reservation Entry": {"before_submit": "validate_online_sre", "before_update_after_submit": "validate_online_sre", "before_cancel": "guard_sre_cancel"},
    "Sales Order": {"before_cancel": "guard_owner_lifecycle", "before_update_after_submit": "guard_owner_lifecycle"},
    "Delivery Note": {"validate": "guard_stock_path"},
    "Sales Invoice": {"before_submit": "generic_before_submit", "on_submit": "on_invoice_submit", "before_cancel": "before_invoice_cancel", "on_cancel": "on_invoice_cancel"},
}
for _os_dt, _os_events in _online_stock_events.items():
    for _os_event, _os_handler in _os_events.items():
        _step2b_merge_hook(doc_events.setdefault(_os_dt, {}), _os_event, "pharma_erp.online_stock." + _os_handler)
# END ONLINE STOCK AND LOCATION FULFILMENT R1

# Delivery custody is enforced after REST authentication and before RPC dispatch.
_delivery_custody = "pharma_erp.pharma_erp.delivery_custody."
override_doctype_class = {
    "Sales Invoice": "pharma_erp.pharma_erp.delivery_custody_access.CustodySalesInvoice",
    "Integration Request": "pharma_erp.pharma_erp.pos_integration_request.POSIntegrationRequest",
    "Serial and Batch Bundle": "pharma_erp.pharma_erp.pos_stock_bundle_access.POSSerialAndBatchBundle",
    "Delivery Trip": "pharma_erp.pharma_erp.delivery_custody_access.CustodyDeliveryTrip",
    "File": "pharma_erp.pharma_erp.delivery_custody_access.CustodyFile",
}
auth_hooks = [
    "pharma_erp.pharma_erp.delivery_custody_access.authorize_driver_request",
    "pharma_erp.pharma_erp.stock_operator_access.authorize_operator_request",
    "pharma_erp.pharma_erp.pos_shift_posting.authorize_request",
]
extend_bootinfo = [
    "pharma_erp.home_navigation.desk_return",
    "pharma_erp.pharma_erp.stock_operator_access.configure_operator_desk",
    "pharma_erp.pharma_erp.pos_shift_posting.configure_desk",
]
for _custody_event, _custody_handler in {
    "before_validate": "guard_invoice_membership",
    "before_update_after_submit": "guard_invoice_membership",
    "on_submit": "on_invoice_submit",
    "on_update_after_submit": "on_invoice_reassignment",
    "before_cancel": "before_invoice_cancel",
}.items():
    _step2b_merge_hook(doc_events["Sales Invoice"], _custody_event, _delivery_custody + _custody_handler)

# Keep the accepted native Credit Note default independent of POSAwesome.
fixtures = [
    {
        "dt": "Property Setter",
        "filters": [["name", "=", "Sales Invoice-update_outstanding_for_self-default"]],
    }
]
