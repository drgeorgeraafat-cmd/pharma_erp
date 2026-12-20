"""Home destinations. Stable IDs identify navigation, never entitlements."""

from dataclasses import dataclass
from urllib.parse import quote, unquote


@dataclass(frozen=True)
class Link:
    id: str
    target: str
    en: str
    ar: str
    kind: str = "page"

    def url(self, locale):
        if self.kind == "report":
            return "/app/query-report/" + quote(self.target, safe="")
        if self.kind == "personnel":
            return f"/pharmacy-personnel?locale={locale}{self.target}"
        if self.kind == "settings":
            return "/pharma-settings?locale=" + locale
        if self.kind == "master":
            return "/app/" + self.target.lower().replace(" ", "-")
        return "/app/" + self.target


@dataclass(frozen=True)
class Section:
    id: str
    en: str
    ar: str
    links: tuple[Link, ...]


SECTIONS = (
    Section("daily", "Daily Operations", "العمليات اليومية", (
        Link("pos", "pharmacy-pos", "Pharmacy POS", "نقطة البيع"),
        Link("orders", "controlled-online-order-review", "Online Order Review", "مراجعة الطلبات الإلكترونية"),
        Link("requests", "customer-product-request-operations", "Product Requests", "طلبات الأصناف"),
        Link("reservations", "customer-reservation-operations", "Customer Reservations", "حجوزات العملاء"),
    )),
    Section("inventory", "Inventory", "المخزون", (
        Link("count", "pharmacy-inventory-count-workstation", "Inventory Count", "محطة الجرد"),
        Link("shortages", "shortage-management", "Shortages", "إدارة النواقص"),
        Link("expiry", "near-expiry-action-center", "Near Expiry", "متابعة قرب انتهاء الصلاحية"),
        Link("slow", "slow-moving-dead-stock-action-center", "Slow Moving & Dead Stock", "الراكد وبطيء الحركة"),
    )),
    Section("procurement", "Procurement", "المشتريات", (
        Link("purchases", "purchase-invoice-management", "Purchases & Invoices", "إدارة المشتريات والفواتير"),
        Link("returns", "purchase-returns-management", "Purchase Returns", "مرتجعات الموردين"),
    )),
    Section("delivery", "Delivery", "التوصيل", (
        Link("dispatch", "delivery-management", "Delivery Management", "إدارة التوصيل"),
        Link("mine", "my-deliveries", "My Deliveries", "توصيلاتي"),
        Link("drivers", "driver-delivery-summary", "Driver Delivery Summary", "ملخص توصيل السائقين"),
    )),
    Section("shifts", "Shifts & Payments", "الورديات والمدفوعات", (
        Link("shift", "pharmacy-shift-management", "Shift Management", "إدارة الورديات"),
        Link("treasury", "treasury-management", "Treasury Management", "الخزائن والبنوك ووسائل الدفع"),
    )),
    Section("reports", "Reports", "التقارير", (
        Link("movement", "Average Item Movement", "Average Item Movement", "متوسط حركة الصنف", "report"),
        Link("availability", "Warehouse Sellable Availability", "Warehouse Sellable Availability", "الكمية المتاحة للبيع", "report"),
        Link("locations", "Stock by Location", "Stock by Location", "المخزون حسب الموقع", "report"),
        Link("catalog", "Online Catalog Publishing Readiness", "Online Catalog Publishing Readiness", "جاهزية نشر الكتالوج", "report"),
        Link("funnel", "Online Order Operations Funnel", "Online Order Operations Funnel", "مسار الطلبات الإلكترونية", "report"),
        Link("cash", "Shift Cash Integrity Summary", "Shift Cash Integrity Summary", "ملخص سلامة نقدية الورديات", "report"),
        Link("review", "Treasury Daily Review", "Treasury Daily Review", "المراجعة اليومية للخزينة", "report"),
    )),
    Section("accounting", "Accounting", "الحسابات", (
        Link("supplier", "supplier-running-account", "Supplier Running Account", "الحساب الجاري للمورد"),
        Link("profit", "product-profitability", "Product Profitability", "تقرير ربحية الأصناف"),
    )),
    Section("administration", "System Administration", "إدارة النظام", (
        Link("settings", "pharma-settings", "Settings Center", "مركز الإعدادات", "settings"),
        Link("personnel", "&view=administration", "Personnel Administration", "إدارة شؤون الموظفين", "personnel"),
        Link("employees", "#employees", "Employees", "الموظفون", "personnel"),
        Link("users", "#users", "Users", "المستخدمون", "personnel"),
    )),
    Section("masters", "Master Data", "البيانات الأساسية", (
        Link("items", "Item", "Items, Medicines & Barcodes", "الأصناف والأدوية والباركود", "master"),
        Link("suppliers", "Supplier", "Suppliers", "الموردون", "master"),
        Link("customers", "Customer", "Customers", "العملاء", "master"),
        Link("units", "UOM", "Units of Measure", "وحدات القياس", "master"),
        Link("price_lists", "Price List", "Price Lists", "قوائم الأسعار", "master"),
        Link("prices", "Item Price", "Item Prices", "أسعار الأصناف", "master"),
        Link("branches", "Branch", "Branches", "الفروع", "master"),
        Link("branch_profiles", "Pharmacy Branch Profile", "Pharmacy Branch Profiles", "ملفات فروع الصيدلية", "master"),
        Link("warehouses", "Warehouse", "Warehouses", "المخازن", "master"),
        Link("warehouse_profiles", "Pharmacy Warehouse Profile", "Pharmacy Warehouse Profiles", "ملفات مخازن الصيدلية", "master"),
        Link("zones", "Delivery Zone", "Delivery Zones", "مناطق التوصيل", "master"),
        Link("payments", "Mode of Payment", "Payment Methods", "طرق الدفع", "master"),
        Link("clearing", "Payment Method Clearing Setup", "Payment Clearing Setup", "إعداد مقاصة المدفوعات", "master"),
    )),
)

QUICK_ACCESS = ("pos", "orders", "count", "dispatch", "mine", "shift", "purchases", "requests", "shortages")
DESK_PATHS = frozenset(unquote(link.url("en")) for group in SECTIONS for link in group.links if link.kind in ("master", "page", "report"))
