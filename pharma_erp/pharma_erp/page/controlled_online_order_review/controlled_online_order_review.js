frappe.pages["controlled-online-order-review"].on_page_load = function (wrapper) {
    const page = frappe.ui.make_app_page({
        parent: wrapper,
        title: __("Controlled Online Order Review"),
        single_column: true,
    });

    const reviewPage = new ControlledOnlineOrderReviewPage(wrapper, page);
    page.set_primary_action(__("Refresh"), () => reviewPage.load_orders(), "refresh");
};


class ControlledOnlineOrderReviewPage {
    constructor(wrapper, page) {
        this.wrapper = wrapper;
        this.page = page;
        this.$main = $(wrapper).find(".layout-main-section");
        this.orders = [];
        this.filterState = {
            actionable_only: 1,
            include_completed: 0,
            unconverted_only: 0,
            enable_date_range: 0,
            from_date: "",
            to_date: "",
        };
        this.setup_page();
        this.setup_events();
        this.load_orders();
    }

    setup_page() {
        this.statusField = this.page.add_field({
            label: __("Status"),
            fieldtype: "Select",
            fieldname: "status",
            options: [
                "",
                "Placed",
                "Under Review",
                "Prescription Review",
                "Stock Review",
                "Partially Available",
                "Awaiting Customer Decision",
                "Ready for Payment",
                "Payment Verification",
                "Confirmed",
                "Preparing",
                "Ready for Pickup",
                "Ready for Delivery",
                "Out for Delivery",
                "Delivered",
                "Returned",
                "Completed",
                "On Hold",
            ].join("\n"),
            change: () => this.load_orders(),
        });

        this.searchField = this.page.add_field({
            label: __("Search"),
            fieldtype: "Data",
            fieldname: "search",
            placeholder: __("Order, customer, mobile or website reference"),
            change: () => this.load_orders(),
        });

        this.$main.html(`
            <div class="coor-page" dir="rtl">
                <div class="coor-banner">
                    <div>
                        <div class="coor-banner-title">مراجعة وتشغيل طلبات الموقع</div>
                        <div class="coor-banner-subtitle">
                            عرض تشغيلي مختصر بدون تمرير أفقي، مع فلاتر للطلبات التي تحتاج إجراء، والطلبات غير المحولة، وفترة زمنية اختيارية من–إلى.
                        </div>
                    </div>
                    <span class="indicator-pill blue">Step 3B.10</span>
                </div>
                <div class="coor-filter-panel">
                    <label class="coor-check">
                        <input type="checkbox" class="coor-actionable-only coor-quick-filter" checked>
                        <span>الطلبات التي تحتاج إجراء فقط</span>
                    </label>
                    <label class="coor-check">
                        <input type="checkbox" class="coor-unconverted-only coor-quick-filter">
                        <span>غير المحولة إلى فاتورة فقط</span>
                    </label>
                    <label class="coor-check">
                        <input type="checkbox" class="coor-include-completed coor-quick-filter">
                        <span>إظهار الطلبات المكتملة</span>
                    </label>
                    <label class="coor-check coor-date-toggle">
                        <input type="checkbox" class="coor-enable-date-range">
                        <span>تفعيل الفترة الزمنية</span>
                    </label>
                    <div class="coor-date-field">
                        <label>من تاريخ</label>
                        <input type="date" class="form-control coor-from-date" disabled>
                    </div>
                    <div class="coor-date-field">
                        <label>إلى تاريخ</label>
                        <input type="date" class="form-control coor-to-date" disabled>
                    </div>
                    <div class="coor-filter-note text-muted">الافتراضي يعرض الطلبات التي ما زالت تحتاج إجراء فقط.</div>
                </div>
                <div class="coor-summary"></div>
                <div class="coor-loading text-muted">جاري تحميل طلبات الموقع...</div>
                <div class="coor-orders"></div>
            </div>
        `);
        this.add_styles();
    }

    add_styles() {
        $("#coor-page-styles").remove();
        $("<style id='coor-page-styles'>").text(`
            .coor-page { padding:4px 0 28px; max-width:100%; overflow:hidden; }
            .coor-banner {
                display:flex; align-items:center; justify-content:space-between; gap:16px;
                padding:18px 20px; border:1px solid var(--border-color); border-radius:12px;
                background:var(--fg-color); margin-bottom:12px;
            }
            .coor-banner-title { font-size:18px; font-weight:700; margin-bottom:4px; }
            .coor-banner-subtitle { color:var(--text-muted); line-height:1.7; }
            .coor-filter-panel {
                display:grid; grid-template-columns:repeat(4,minmax(175px,1fr)) repeat(2,minmax(150px,190px));
                gap:10px; align-items:end; padding:14px 16px; margin-bottom:14px;
                border:1px solid var(--border-color); border-radius:12px; background:var(--fg-color);
            }
            .coor-check {
                min-height:38px; display:flex; align-items:center; gap:8px; margin:0;
                padding:8px 10px; border-radius:8px; background:var(--subtle-fg); cursor:pointer;
            }
            .coor-check input { margin:0; }
            .coor-date-field label { display:block; margin-bottom:5px; color:var(--text-muted); font-size:12px; }
            .coor-date-field input:disabled { opacity:.55; cursor:not-allowed; }
            .coor-filter-note { grid-column:1 / -1; font-size:12px; padding-top:2px; }
            .coor-summary { display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:10px; margin-bottom:14px; }
            .coor-card { border:1px solid var(--border-color); border-radius:10px; background:var(--fg-color); padding:12px 14px; }
            .coor-card-label { color:var(--text-muted); font-size:12px; }
            .coor-card-value { font-size:22px; font-weight:700; margin-top:3px; }
            .coor-order-list { display:grid; gap:10px; }
            .coor-order-card {
                border:1px solid var(--border-color); border-radius:12px; background:var(--fg-color);
                padding:14px 16px; min-width:0;
            }
            .coor-order-head { display:flex; align-items:flex-start; justify-content:space-between; gap:12px; margin-bottom:12px; }
            .coor-order-title { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
            .coor-order-link { font-size:15px; font-weight:700; }
            .coor-order-time { color:var(--text-muted); font-size:12px; white-space:nowrap; }
            .coor-order-grid {
                display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px 12px; margin-bottom:12px;
            }
            .coor-meta { padding:8px 10px; border-radius:8px; background:var(--subtle-fg); min-width:0; }
            .coor-meta-label { color:var(--text-muted); font-size:11px; margin-bottom:3px; }
            .coor-meta-value { font-size:13px; line-height:1.55; overflow-wrap:anywhere; }
            .coor-actions { display:flex; gap:6px; flex-wrap:wrap; padding-top:10px; border-top:1px solid var(--border-color); }
            .coor-empty { padding:40px 20px; text-align:center; color:var(--text-muted); border:1px solid var(--border-color); border-radius:12px; background:var(--fg-color); }
            .coor-dialog-summary { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; margin-bottom:12px; }
            .coor-dialog-summary > div { padding:8px 10px; border-radius:8px; background:var(--subtle-fg); }
            .coor-blockers { margin:8px 0 0; padding-right:18px; }
            @media (max-width:1200px) {
                .coor-filter-panel { grid-template-columns:repeat(3,minmax(160px,1fr)); }
                .coor-order-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }
            }
            @media (max-width:768px) {
                .coor-banner { align-items:flex-start; flex-direction:column; }
                .coor-filter-panel { grid-template-columns:1fr; }
                .coor-filter-note { grid-column:auto; }
                .coor-order-head { flex-direction:column; }
                .coor-order-grid { grid-template-columns:1fr; }
                .coor-dialog-summary { grid-template-columns:1fr; }
            }
        `).appendTo("head");
    }

    setup_events() {
        this.$main.on("change", ".coor-quick-filter", async () => {
            await this.load_orders();
        });
        this.$main.on("change", ".coor-enable-date-range", async (event) => {
            const enabled = $(event.currentTarget).is(":checked");
            this.toggle_date_fields(enabled);
            if (enabled) {
                const today = frappe.datetime.get_today();
                if (!this.$main.find(".coor-from-date").val()) {
                    this.$main.find(".coor-from-date").val(frappe.datetime.add_days(today, -30));
                }
                if (!this.$main.find(".coor-to-date").val()) {
                    this.$main.find(".coor-to-date").val(today);
                }
            }
            await this.load_orders();
        });
        this.$main.on("change", ".coor-from-date, .coor-to-date", async () => {
            if (this.$main.find(".coor-enable-date-range").is(":checked")) {
                await this.load_orders();
            }
        });
        this.$main.on("click", ".coor-open-order", (event) => {
            frappe.set_route("Form", "Online Order", $(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-start-review", async (event) => {
            await this.start_review($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-prescription-review", async (event) => {
            await this.open_prescription_dialog($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-stock-review", async (event) => {
            await this.open_stock_dialog($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-view-snapshot", async (event) => {
            await this.show_snapshot($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-customer-resolution", async (event) => {
            await this.open_customer_resolution_dialog($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-delivery-zone", async (event) => {
            await this.open_delivery_zone_dialog($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-final-readiness", async (event) => {
            await this.verify_final_readiness($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-payment-selection", async (event) => {
            await this.open_payment_selection_dialog($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-confirmation-readiness", async (event) => {
            await this.verify_confirmation_readiness($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-confirm-order", async (event) => {
            await this.confirm_order($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-conversion-readiness", async (event) => {
            await this.verify_conversion_readiness($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-create-invoice-draft", async (event) => {
            await this.create_sales_invoice_draft($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-post-conversion-integrity", async (event) => {
            await this.verify_post_conversion_integrity($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-submit-readiness", async (event) => {
            await this.verify_sales_invoice_submit_readiness($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-submit-invoice", async (event) => {
            await this.submit_controlled_sales_invoice($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-delivery-sync", async (event) => {
            await this.sync_controlled_delivery_execution($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-delivery-completion-readiness", async (event) => {
            await this.verify_delivery_completion_readiness($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-complete-delivery", async (event) => {
            await this.complete_controlled_home_delivery($(event.currentTarget).data("order"));
        });
        this.$main.on("click", ".coor-open-delivery-management", () => {
            frappe.set_route("delivery-management");
        });
        this.$main.on("click", ".coor-open-sales-invoice", (event) => {
            frappe.set_route("Form", "Sales Invoice", $(event.currentTarget).data("invoice"));
        });
    }

    async call(method, args = {}) {
        const response = await frappe.call({ method, args, freeze: true });
        return response.message || {};
    }

    toggle_date_fields(enabled) {
        this.$main.find(".coor-from-date, .coor-to-date").prop("disabled", !enabled);
    }

    current_filter_values() {
        return {
            actionable_only: this.$main.find(".coor-actionable-only").is(":checked") ? 1 : 0,
            include_completed: this.$main.find(".coor-include-completed").is(":checked") ? 1 : 0,
            unconverted_only: this.$main.find(".coor-unconverted-only").is(":checked") ? 1 : 0,
            enable_date_range: this.$main.find(".coor-enable-date-range").is(":checked") ? 1 : 0,
            from_date: this.$main.find(".coor-from-date").val() || "",
            to_date: this.$main.find(".coor-to-date").val() || "",
        };
    }

    async load_orders() {
        const quickFilters = this.current_filter_values();
        if (quickFilters.enable_date_range) {
            if (!quickFilters.from_date || !quickFilters.to_date) {
                frappe.msgprint(__("Choose both From Date and To Date."));
                return;
            }
            if (quickFilters.from_date > quickFilters.to_date) {
                frappe.msgprint(__("From Date cannot be after To Date."));
                return;
            }
        }

        this.$main.find(".coor-loading").show();
        this.$main.find(".coor-orders").empty();
        try {
            const result = await this.call(
                "pharma_erp.controlled_online_order_review.get_review_queue",
                {
                    status: this.statusField.get_value() || "",
                    search: this.searchField.get_value() || "",
                    ...quickFilters,
                    page_length: 100,
                }
            );
            this.orders = result.orders || [];
            this.filterState = result.filter_state || quickFilters;
            this.render_filter_note();
            this.render_summary(result);
            this.render_orders();
        } finally {
            this.$main.find(".coor-loading").hide();
        }
    }

    render_filter_note() {
        const parts = [];
        if (Number(this.filterState.actionable_only || 0)) parts.push("تحتاج إجراء");
        if (Number(this.filterState.unconverted_only || 0)) parts.push("غير محولة لفاتورة");
        if (!Number(this.filterState.include_completed || 0)) parts.push("المكتملة مخفية");
        if (Number(this.filterState.enable_date_range || 0)) {
            parts.push(`الفترة ${this.filterState.from_date} إلى ${this.filterState.to_date}`);
        }
        this.$main.find(".coor-filter-note").text(
            parts.length ? `الفلاتر الحالية: ${parts.join(" — ")}` : "يتم عرض جميع الطلبات المتاحة."
        );
    }

    render_summary(result) {
        const counts = result.counts || {};
        const reviewCount = [
            "Under Review",
            "Prescription Review",
            "Stock Review",
            "Partially Available",
        ].reduce((total, status) => total + Number(counts[status] || 0), 0);
        const cards = [
            ["الطلبات المعروضة", result.total || 0],
            ["طلبات جديدة", counts["Placed"] || 0],
            ["قيد المراجعة", reviewCount],
            ["قرار العميل", counts["Awaiting Customer Decision"] || 0],
            ["جاهز للدفع/التأكيد", (counts["Ready for Payment"] || 0) + (counts["Payment Verification"] || 0)],
            ["مؤكد بلا فاتورة", this.orders.filter((row) => ["Confirmed", "Preparing"].includes(row.status) && !row.sales_invoice).length],
            ["توصيل قيد التنفيذ", (counts["Ready for Delivery"] || 0) + (counts["Out for Delivery"] || 0)],
            ["تم التسليم ويحتاج إغلاق", counts["Delivered"] || 0],
        ];
        this.$main.find(".coor-summary").html(cards.map(([label, value]) => `
            <div class="coor-card">
                <div class="coor-card-label">${this.escape(label)}</div>
                <div class="coor-card-value">${this.escape(value)}</div>
            </div>
        `).join(""));
    }

    render_orders() {
        const $container = this.$main.find(".coor-orders");
        if (!this.orders.length) {
            $container.html(`<div class="coor-empty">لا توجد طلبات مطابقة للفلاتر الحالية.</div>`);
            return;
        }

        const preConfirmationStatuses = [
            "Placed",
            "Under Review",
            "Prescription Review",
            "Stock Review",
            "Partially Available",
            "Awaiting Customer Decision",
            "Ready for Payment",
            "Payment Verification",
            "On Hold",
        ];

        const cards = this.orders.map((order) => {
            const reviewActive = preConfirmationStatuses.includes(order.status);
            const startButton = order.status === "Placed"
                ? `<button class="btn btn-default btn-xs coor-start-review" data-order="${this.escape(order.name)}">بدء المراجعة</button>`
                : "";
            const prescriptionButton = reviewActive && Number(order.prescription_required || 0)
                ? `<button class="btn btn-default btn-xs coor-prescription-review" data-order="${this.escape(order.name)}">مراجعة الوصفة</button>`
                : "";
            const stockButton = reviewActive && order.status !== "Placed"
                ? `<button class="btn btn-primary btn-xs coor-stock-review" data-order="${this.escape(order.name)}">مراجعة المخزون</button>`
                : "";
            const customerButton = reviewActive && order.status !== "Placed"
                ? `<button class="btn btn-default btn-xs coor-customer-resolution" data-order="${this.escape(order.name)}">ربط العميل</button>`
                : "";
            const deliveryButton = reviewActive && order.status !== "Placed"
                ? `<button class="btn btn-default btn-xs coor-delivery-zone" data-order="${this.escape(order.name)}">منطقة التوصيل</button>`
                : "";
            const finalReadinessButton = reviewActive && order.status !== "Placed"
                ? `<button class="btn btn-success btn-xs coor-final-readiness" data-order="${this.escape(order.name)}">تأكيد الجاهزية</button>`
                : "";
            const paymentButton = ["Ready for Payment", "Payment Verification"].includes(order.status)
                ? `<button class="btn btn-default btn-xs coor-payment-selection" data-order="${this.escape(order.name)}">اختيار الدفع</button>`
                : "";
            const readinessButton = ["Ready for Payment", "Payment Verification"].includes(order.status)
                ? `<button class="btn btn-warning btn-xs coor-confirmation-readiness" data-order="${this.escape(order.name)}">جاهزية التأكيد</button>`
                : "";
            const confirmButton = ["Ready for Payment", "Payment Verification"].includes(order.status)
                && order.custom_order_confirmation_readiness_status === "Ready"
                ? `<button class="btn btn-success btn-xs coor-confirm-order" data-order="${this.escape(order.name)}">تأكيد الطلب</button>`
                : "";
            const conversionButton = ["Confirmed", "Preparing"].includes(order.status) && !order.sales_invoice
                ? `<button class="btn btn-primary btn-xs coor-conversion-readiness" data-order="${this.escape(order.name)}">جاهزية التحويل</button>`
                : "";
            const createDraftButton = ["Confirmed", "Preparing"].includes(order.status)
                && order.custom_conversion_readiness_status === "Ready"
                && !order.sales_invoice
                ? `<button class="btn btn-success btn-xs coor-create-invoice-draft" data-order="${this.escape(order.name)}">إنشاء مسودة الفاتورة</button>`
                : "";
            const integrityButton = order.sales_invoice
                && order.custom_post_conversion_integrity_status !== "Ready"
                && order.custom_submit_execution_status !== "Submitted"
                ? `<button class="btn btn-warning btn-xs coor-post-conversion-integrity" data-order="${this.escape(order.name)}">إعادة فحص سلامة التحويل</button>`
                : "";
            const submitReadinessButton = order.sales_invoice
                && order.custom_post_conversion_integrity_status === "Ready"
                && order.custom_submit_execution_status !== "Submitted"
                ? `<button class="btn btn-primary btn-xs coor-submit-readiness" data-order="${this.escape(order.name)}">جاهزية اعتماد الفاتورة</button>`
                : "";
            const submitInvoiceButton = order.sales_invoice
                && order.custom_submit_readiness_status === "Ready"
                && order.custom_submit_execution_status !== "Submitted"
                ? `<button class="btn btn-danger btn-xs coor-submit-invoice" data-order="${this.escape(order.name)}">اعتماد الفاتورة</button>`
                : "";
            const openInvoiceButton = order.sales_invoice
                ? `<button class="btn btn-default btn-xs coor-open-sales-invoice" data-invoice="${this.escape(order.sales_invoice)}">فتح الفاتورة</button>`
                : "";
            const deliveryOperational = order.fulfilment_method === "Home Delivery"
                && order.custom_submit_execution_status === "Submitted";
            const deliveryManagementButton = deliveryOperational && order.status !== "Completed"
                ? `<button class="btn btn-default btn-xs coor-open-delivery-management">إدارة التوصيل</button>`
                : "";
            const deliverySyncButton = deliveryOperational && order.status !== "Completed"
                ? `<button class="btn btn-primary btn-xs coor-delivery-sync" data-order="${this.escape(order.name)}">مزامنة التوصيل والتحصيل</button>`
                : "";
            const deliveryCompletionReadinessButton = deliveryOperational && order.status === "Delivered"
                ? `<button class="btn btn-warning btn-xs coor-delivery-completion-readiness" data-order="${this.escape(order.name)}">جاهزية إكمال التوصيل</button>`
                : "";
            const completeDeliveryButton = deliveryOperational
                && order.status === "Delivered"
                && order.custom_delivery_completion_readiness_status === "Ready"
                ? `<button class="btn btn-success btn-xs coor-complete-delivery" data-order="${this.escape(order.name)}">إكمال الطلب</button>`
                : "";
            const detailsButton = `<button class="btn btn-default btn-xs coor-view-snapshot" data-order="${this.escape(order.name)}">التفاصيل والجاهزية</button>`;

            const conversionText = order.sales_invoice
                ? `${this.escape(order.sales_invoice)} — ${this.escape(order.custom_submit_execution_status || "Pending")}`
                : `${this.escape(order.custom_conversion_readiness_status || "Pending")} / ${this.escape(order.custom_conversion_execution_status || "Pending")}`;
            const deliveryText = order.fulfilment_method === "Home Delivery"
                ? `${this.escape(order.delivery_status_snapshot || order.status || "-")} / ${this.escape(order.custom_delivery_sync_status || "Pending")}`
                : this.escape(order.status || "-");

            return `
                <div class="coor-order-card">
                    <div class="coor-order-head">
                        <div class="coor-order-title">
                            <a href="#" class="coor-order-link coor-open-order" data-order="${this.escape(order.name)}">${this.escape(order.name)}</a>
                            ${this.status_badge(order.status)}
                        </div>
                        <div class="coor-order-time">${this.escape(frappe.datetime.str_to_user(order.creation))}</div>
                    </div>
                    <div class="coor-order-grid">
                        <div class="coor-meta"><div class="coor-meta-label">المخزون والحجز</div><div class="coor-meta-value">${this.escape(order.stock_fulfilment_status || "Legacy")}<br>${this.escape(order.reservation_order || "-")}</div></div>
                        <div class="coor-meta">
                            <div class="coor-meta-label">العميل والموبايل</div>
                            <div class="coor-meta-value">${this.escape(order.customer_name || order.customer || "غير مربوط")}<br><span dir="ltr">${this.escape(order.mobile_no || "-")}</span></div>
                        </div>
                        <div class="coor-meta">
                            <div class="coor-meta-label">الاستلام والإجمالي</div>
                            <div class="coor-meta-value">${this.escape(order.fulfilment_method || "-")}<br><b>${this.escape(this.money(order.grand_total, order.currency))}</b></div>
                        </div>
                        <div class="coor-meta">
                            <div class="coor-meta-label">الدفع والتأكيد</div>
                            <div class="coor-meta-value">${this.escape(order.payment_method || "-")} — ${this.escape(order.payment_status || "-")}<br>جاهزية التأكيد: ${this.escape(order.custom_order_confirmation_readiness_status || "Pending")}</div>
                        </div>
                        <div class="coor-meta">
                            <div class="coor-meta-label">التحويل والتوصيل</div>
                            <div class="coor-meta-value">${conversionText}<br>${deliveryText}${order.delivery_boy ? `<br>${this.escape(order.delivery_boy)}` : ""}</div>
                        </div>
                    </div>
                    <div class="coor-actions">
                        ${startButton}
                        ${prescriptionButton}
                        ${stockButton}
                        ${customerButton}
                        ${deliveryButton}
                        ${finalReadinessButton}
                        ${paymentButton}
                        ${readinessButton}
                        ${confirmButton}
                        ${conversionButton}
                        ${createDraftButton}
                        ${integrityButton}
                        ${submitReadinessButton}
                        ${submitInvoiceButton}
                        ${deliveryManagementButton}
                        ${deliverySyncButton}
                        ${deliveryCompletionReadinessButton}
                        ${completeDeliveryButton}
                        ${openInvoiceButton}
                        ${detailsButton}
                    </div>
                </div>
            `;
        }).join("");

        $container.html(`<div class="coor-order-list">${cards}</div>`);
    }

    async start_review(orderName) {
        await this.call("pharma_erp.controlled_online_order_review.start_review", {
            online_order: orderName,
        });
        frappe.show_alert({ message: __("Controlled review started."), indicator: "green" });
        await this.load_orders();
    }

    async get_snapshot(orderName) {
        return this.call("pharma_erp.controlled_online_order_review.get_review_snapshot", {
            online_order: orderName,
        });
    }

    async show_snapshot(orderName) {
        const snapshot = await this.get_snapshot(orderName);
        const reviewBlockers = snapshot.review_blockers || [];
        const confirmationBlockers = snapshot.confirmation_blockers || [];
        const dialog = new frappe.ui.Dialog({
            title: `جاهزية ${snapshot.name}`,
            size: "large",
            fields: [{
                fieldname: "summary_html",
                fieldtype: "HTML",
            }],
        });
        dialog.fields_dict.summary_html.$wrapper.html(`
            <div dir="rtl">
                <div class="coor-dialog-summary">
                    <div><b>الحالة:</b> ${this.escape(snapshot.status)}</div>
                    <div><b>الإجمالي:</b> ${this.escape(this.money(snapshot.grand_total, snapshot.currency))}</div>
                    <div><b>الوصفة:</b> ${Number(snapshot.prescription_required) ? "مطلوبة" : "غير مطلوبة"}</div>
                    <div><b>قرار الوصفة:</b> ${this.escape(snapshot.prescription_review_status || "-")}</div>
                    <div><b>كود العميل:</b> ${this.escape(snapshot.customer || "غير مربوط")}</div>
                    <div><b>حالة الربط:</b> ${this.escape(snapshot.customer_resolution_status || "Unresolved")}</div>
                    <div><b>منطقة التوصيل:</b> ${this.escape(snapshot.delivery_zone || "غير محددة")}</div>
                    <div><b>رسوم التوصيل:</b> ${this.escape(this.money(snapshot.delivery_fee, snapshot.currency))}</div>
                    <div><b>الجاهزية النهائية:</b> ${this.escape(snapshot.final_confirmation_readiness_status || "Pending")}</div>
                    <div><b>طريقة الدفع:</b> ${this.escape(snapshot.payment_method || "غير محددة")}</div>
                    <div><b>حالة الدفع:</b> ${this.escape(snapshot.payment_status || "-")}</div>
                    <div><b>جاهزية التأكيد:</b> ${this.escape(snapshot.order_confirmation_readiness_status || "Pending")}</div>
                    <div><b>جاهزية التحويل:</b> ${this.escape(snapshot.conversion_readiness_status || "Pending")}</div>
                </div>
                <h5>عوائق إكمال المراجعة</h5>
                ${this.blocker_list(reviewBlockers, "لا توجد عوائق مراجعة حالية.")}
                <h5>عوائق التأكيد اللاحقة</h5>
                ${this.blocker_list(confirmationBlockers, "الطلب جاهز للتأكيد بعد المراجعة.")}
            </div>
        `);
        dialog.show();
    }

    async open_prescription_dialog(orderName) {
        const snapshot = await this.get_snapshot(orderName);
        if (!Number(snapshot.prescription_required || 0)) {
            frappe.msgprint(__("This order does not require a prescription."));
            return;
        }

        const rows = (snapshot.items || [])
            .filter((row) => Number(row.requires_prescription || 0))
            .map((row) => ({
                child_name: row.name,
                item_code: row.item_code,
                item_name: row.item_name,
                decision: row.prescription_item_status === "Approved" ? "Approved" : "",
                alternative_item: row.alternative_item || "",
                notes: row.prescription_item_notes || "",
            }));

        const dialog = new frappe.ui.Dialog({
            title: `مراجعة وصفة ${snapshot.name}`,
            size: "extra-large",
            fields: [
                {
                    fieldname: "attachment_info",
                    fieldtype: "HTML",
                    options: snapshot.prescription_attachment
                        ? `<div class="alert alert-success">تم إرفاق الوصفة: <a href="${this.escape(snapshot.prescription_attachment)}" target="_blank">فتح الملف</a></div>`
                        : `<div class="alert alert-warning">لا يوجد مرفق وصفة. لا يمكن اعتماد Approved أو Partially Approved.</div>`,
                },
                {
                    fieldname: "decision",
                    label: __("Header Decision"),
                    fieldtype: "Select",
                    options: "Approved\nPartially Approved\nRejected\nReplacement Requested",
                    reqd: 1,
                    default: snapshot.prescription_review_status === "Approved" ? "Approved" : "",
                },
                {
                    fieldname: "item_decisions",
                    label: __("Prescription Items"),
                    fieldtype: "Table",
                    cannot_add_rows: true,
                    cannot_delete_rows: true,
                    data: rows,
                    fields: [
                        { fieldname: "child_name", fieldtype: "Data", hidden: 1 },
                        { fieldname: "item_code", label: __("Item Code"), fieldtype: "Data", read_only: 1, in_list_view: 1, columns: 2 },
                        { fieldname: "item_name", label: __("Item Name"), fieldtype: "Data", read_only: 1, in_list_view: 1, columns: 2 },
                        { fieldname: "decision", label: __("Decision"), fieldtype: "Select", options: "Approved\nRejected\nAlternative Suggested", reqd: 1, in_list_view: 1, columns: 2 },
                        { fieldname: "alternative_item", label: __("Alternative Item"), fieldtype: "Link", options: "Item", in_list_view: 1, columns: 2 },
                        { fieldname: "notes", label: __("Notes"), fieldtype: "Small Text", in_list_view: 1, columns: 2 },
                    ],
                },
                {
                    fieldname: "notes",
                    label: __("Review Notes"),
                    fieldtype: "Small Text",
                    default: snapshot.prescription_review_notes || "",
                },
            ],
            primary_action_label: __("Apply Prescription Review"),
            primary_action: async (values) => {
                await this.call("pharma_erp.controlled_online_order_review.apply_prescription_review", {
                    online_order: snapshot.name,
                    decision: values.decision,
                    notes: values.notes || "",
                    item_decisions: JSON.stringify(values.item_decisions || []),
                });
                dialog.hide();
                frappe.show_alert({ message: __("Prescription review saved."), indicator: "green" });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    async open_stock_dialog(orderName) {
        const snapshot = await this.get_snapshot(orderName);
        const rows = (snapshot.items || []).map((row) => ({
            child_name: row.name,
            item_code: row.item_code,
            item_name: row.item_name,
            requested_qty: row.requested_qty,
            actual_qty: row.actual_qty,
            approved_qty: row.approved_qty,
            warehouse: row.warehouse || snapshot.warehouse || "",
            availability_status: row.display_availability_status === "Pending Review"
                ? "Available"
                : row.display_availability_status,
            alternative_item: row.alternative_item || "",
        }));

        const dialog = new frappe.ui.Dialog({
            title: `مراجعة مخزون ${snapshot.name}`,
            size: "extra-large",
            fields: [
                {
                    fieldname: "stock_help",
                    fieldtype: "HTML",
                    options: `<div class="alert alert-info">القيمة Actual Qty المعروضة حسب المخزن الحالي عند فتح النافذة. السيرفر يعيد التحقق من المخزون عند الحفظ.</div>`,
                },
                {
                    fieldname: "rows",
                    label: __("Order Items"),
                    fieldtype: "Table",
                    cannot_add_rows: true,
                    cannot_delete_rows: true,
                    data: rows,
                    fields: [
                        { fieldname: "child_name", fieldtype: "Data", hidden: 1 },
                        { fieldname: "item_code", label: __("Item"), fieldtype: "Data", read_only: 1, in_list_view: 1, columns: 1 },
                        { fieldname: "item_name", label: __("Item Name"), fieldtype: "Data", read_only: 1, in_list_view: 1, columns: 2 },
                        { fieldname: "requested_qty", label: __("Requested"), fieldtype: "Float", read_only: 1, in_list_view: 1, columns: 1 },
                        { fieldname: "actual_qty", label: __("Actual Qty"), fieldtype: "Float", read_only: 1, in_list_view: 1, columns: 1 },
                        { fieldname: "approved_qty", label: __("Approved"), fieldtype: "Float", reqd: 1, in_list_view: 1, columns: 1 },
                        { fieldname: "warehouse", label: __("Warehouse"), fieldtype: "Link", options: "Warehouse", in_list_view: 1, columns: 2 },
                        { fieldname: "availability_status", label: __("Decision"), fieldtype: "Select", options: "Available\nPartially Available\nUnavailable\nRemoved\nAlternative Suggested", reqd: 1, in_list_view: 1, columns: 2 },
                        { fieldname: "alternative_item", label: __("Alternative"), fieldtype: "Link", options: "Item", in_list_view: 1, columns: 2 },
                    ],
                },
                {
                    fieldname: "notes",
                    label: __("Stock Review Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Apply Stock Review"),
            primary_action: async (values) => {
                await this.call("pharma_erp.controlled_online_order_review.apply_stock_review", {
                    online_order: snapshot.name,
                    rows: JSON.stringify(values.rows || []),
                    notes: values.notes || "",
                });
                dialog.hide();
                frappe.show_alert({ message: __("Stock review saved."), indicator: "green" });
                await this.load_orders();
            },
        });
        dialog.show();
    }


    async open_customer_resolution_dialog(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_review.get_customer_resolution_context",
            { online_order: orderName }
        );
        const candidates = context.candidates || [];
        const candidateHtml = candidates.length
            ? `<div class="alert alert-info"><b>مطابقات مقترحة:</b><ul>${candidates.map((row) =>
                `<li>${this.escape(row.customer_code)} — ${this.escape(row.customer_name)} (${this.escape((row.match_methods || []).join(", "))})</li>`
            ).join("")}</ul></div>`
            : `<div class="alert alert-warning">لا توجد مطابقة فريدة تلقائية. يمكن اختيار العميل يدويًا بعد التحقق.</div>`;

        const dialog = new frappe.ui.Dialog({
            title: `ربط العميل ${context.online_order}`,
            size: "large",
            fields: [
                { fieldname: "candidate_info", fieldtype: "HTML", options: candidateHtml },
                {
                    fieldname: "customer",
                    label: __("Customer"),
                    fieldtype: "Link",
                    options: "Customer",
                    reqd: 1,
                    default: context.customer || (candidates.length === 1 ? candidates[0].name : ""),
                },
                {
                    fieldname: "resolution_method",
                    label: __("Resolution Method"),
                    fieldtype: "Select",
                    options: "Website User\nMobile\nEmail\nManual Confirmation",
                    reqd: 1,
                    default: context.customer_resolution_method || (
                        candidates.length === 1 && Number(candidates[0].website_user_match || 0)
                            ? "Website User"
                            : "Manual Confirmation"
                    ),
                },
                {
                    fieldname: "address_name",
                    label: __("Saved Address"),
                    fieldtype: "Select",
                    options: "",
                },
                {
                    fieldname: "notes",
                    label: __("Resolution Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Apply Customer Resolution"),
            primary_action: async (values) => {
                await this.call(
                    "pharma_erp.controlled_online_order_review.apply_customer_resolution",
                    {
                        online_order: context.online_order,
                        customer: values.customer,
                        resolution_method: values.resolution_method,
                        address_name: values.address_name || "",
                        notes: values.notes || "",
                    }
                );
                dialog.hide();
                frappe.show_alert({ message: __("Customer resolution saved."), indicator: "green" });
                await this.load_orders();
            },
        });

        const setAddresses = async (customer) => {
            const field = dialog.fields_dict.address_name;
            if (!customer) {
                field.df.options = "";
                field.refresh();
                return;
            }
            const profile = await this.call(
                "pharma_erp.controlled_online_order_review.get_customer_profile",
                { customer }
            );
            const addresses = profile.addresses || [];
            field.df.options = ["", ...addresses.map((row) => row.name)];
            field.refresh();
            if (context.customer === customer && context.customer_address) {
                field.set_value(context.customer_address);
            }
        };
        dialog.fields_dict.customer.df.onchange = async () => {
            await setAddresses(dialog.get_value("customer"));
        };
        dialog.show();
        await setAddresses(dialog.get_value("customer"));
    }

    async open_delivery_zone_dialog(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_review.get_delivery_zone_context",
            { online_order: orderName }
        );
        if (context.fulfilment_method !== "Home Delivery") {
            frappe.msgprint(__("Delivery Zone is only used for Home Delivery orders."));
            return;
        }
        const zones = context.zones || [];
        if (!zones.length) {
            frappe.msgprint(__("No active Delivery Zone matches the reviewed Warehouse."));
            return;
        }
        const zoneMap = Object.fromEntries(zones.map((zone) => [zone.name, zone]));
        const dialog = new frappe.ui.Dialog({
            title: `منطقة توصيل ${context.online_order}`,
            size: "large",
            fields: [
                {
                    fieldname: "current_info",
                    fieldtype: "HTML",
                    options: `<div class="alert alert-info">المخزن المعتمد: <b>${this.escape(context.warehouse || "-")}</b> — إجمالي المنتجات: <b>${this.money(context.products_subtotal, "EGP")}</b></div>`,
                },
                {
                    fieldname: "delivery_zone",
                    label: __("Delivery Zone"),
                    fieldtype: "Select",
                    options: zones.map((zone) => zone.name),
                    reqd: 1,
                    default: context.delivery_zone || zones[0].name,
                },
                { fieldname: "zone_info", fieldtype: "HTML" },
                { fieldname: "notes", label: __("Notes"), fieldtype: "Small Text" },
            ],
            primary_action_label: __("Apply Delivery Zone"),
            primary_action: async (values) => {
                await this.call(
                    "pharma_erp.controlled_online_order_review.apply_delivery_zone",
                    {
                        online_order: context.online_order,
                        delivery_zone: values.delivery_zone,
                        notes: values.notes || "",
                    }
                );
                dialog.hide();
                frappe.show_alert({ message: __("Delivery Zone saved."), indicator: "green" });
                await this.load_orders();
            },
        });
        const showZone = () => {
            const zone = zoneMap[dialog.get_value("delivery_zone")] || {};
            dialog.fields_dict.zone_info.$wrapper.html(`
                <div class="coor-dialog-summary">
                    <div><b>المخزن:</b> ${this.escape(zone.warehouse || "-")}</div>
                    <div><b>الرسوم الأساسية:</b> ${this.money(zone.delivery_fee, "EGP")}</div>
                    <div><b>الحد الأدنى:</b> ${this.money(zone.minimum_order_amount, "EGP")}</div>
                    <div><b>التوصيل المجاني فوق:</b> ${this.money(zone.free_delivery_above, "EGP")}</div>
                    <div><b>الوقت المتوقع:</b> ${this.escape(zone.estimated_time_mins || 0)} دقيقة</div>
                </div>
            `);
        };
        dialog.fields_dict.delivery_zone.df.onchange = showZone;
        dialog.show();
        showZone();
    }

    async verify_final_readiness(orderName) {
        const snapshot = await this.get_snapshot(orderName);
        const blockers = [
            ...(snapshot.review_blockers || []),
            ...(snapshot.confirmation_blockers || []),
        ];
        if (blockers.length) {
            frappe.msgprint({
                title: __("Final Confirmation Readiness Blocked"),
                indicator: "orange",
                message: this.blocker_list(blockers, ""),
            });
            return;
        }
        const dialog = new frappe.ui.Dialog({
            title: `تأكيد الجاهزية النهائية ${snapshot.name}`,
            fields: [
                {
                    fieldname: "summary",
                    fieldtype: "HTML",
                    options: `<div class="alert alert-success">العميل والعنوان ومنطقة التوصيل والمخزون جاهزة. لن يتم إنشاء فاتورة أو قيد أو حركة مخزون.</div>`,
                },
                { fieldname: "notes", label: __("Readiness Notes"), fieldtype: "Small Text" },
            ],
            primary_action_label: __("Verify Final Readiness"),
            primary_action: async (values) => {
                await this.call(
                    "pharma_erp.controlled_online_order_review.verify_final_confirmation_readiness",
                    { online_order: snapshot.name, notes: values.notes || "" }
                );
                dialog.hide();
                frappe.show_alert({ message: __("Final readiness verified."), indicator: "green" });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    async open_payment_selection_dialog(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_payment_selection_context",
            { online_order: orderName }
        );
        const options = context.payment_options || [];
        if (!options.length) {
            frappe.msgprint(__("No controlled payment options are available."));
            return;
        }
        const optionMap = Object.fromEntries(options.map((row) => [row.name, row]));
        const defaultMethod = context.payment_method && optionMap[context.payment_method]
            ? context.payment_method
            : options[0].name;
        const dialog = new frappe.ui.Dialog({
            title: `اختيار الدفع ${context.online_order}`,
            size: "large",
            fields: [
                {
                    fieldname: "payment_summary",
                    fieldtype: "HTML",
                    options: `<div class="alert alert-info">الإجمالي النهائي: <b>${this.escape(this.money(context.grand_total, context.currency))}</b> — الاستلام: <b>${this.escape(context.fulfilment_method)}</b></div>`,
                },
                {
                    fieldname: "payment_method",
                    label: __("Payment Method"),
                    fieldtype: "Select",
                    options: options.map((row) => row.name),
                    default: defaultMethod,
                    reqd: 1,
                },
                {
                    fieldname: "currency",
                    fieldtype: "Data",
                    default: context.currency || "EGP",
                    hidden: 1,
                },
                {
                    fieldname: "declared_paid_amount",
                    label: __("Declared Paid Amount"),
                    fieldtype: "Currency",
                    options: "currency",
                    default: Number(context.declared_paid_amount || context.grand_total || 0),
                },
                {
                    fieldname: "transaction_reference",
                    label: __("Transaction Reference"),
                    fieldtype: "Data",
                    default: context.transaction_reference || "",
                },
                {
                    fieldname: "payment_proof",
                    label: __("Payment Proof"),
                    fieldtype: "Attach",
                    default: context.payment_proof || "",
                },
                {
                    fieldname: "notes",
                    label: __("Payment Review Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Apply Payment Selection"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.apply_payment_selection",
                    {
                        online_order: context.online_order,
                        payment_method: values.payment_method,
                        declared_paid_amount: values.declared_paid_amount || 0,
                        transaction_reference: values.transaction_reference || "",
                        payment_proof: values.payment_proof || "",
                        notes: values.notes || "",
                    }
                );
                dialog.hide();
                frappe.show_alert({
                    message: result.payment_selection_status === "Ready"
                        ? __("Controlled payment selection is Ready.")
                        : __("Payment selection is awaiting verification."),
                    indicator: result.payment_selection_status === "Ready" ? "green" : "orange",
                });
                await this.load_orders();
            },
        });
        const refreshPaymentFields = () => {
            const option = optionMap[dialog.get_value("payment_method")] || {};
            const prepaid = Number(option.prepaid || 0) === 1;
            dialog.set_df_property("declared_paid_amount", "read_only", prepaid ? 0 : 1);
            dialog.set_df_property("declared_paid_amount", "reqd", prepaid ? 1 : 0);
            dialog.set_df_property("transaction_reference", "reqd", prepaid ? 1 : 0);
            dialog.set_df_property("transaction_reference", "hidden", prepaid ? 0 : 1);
            dialog.set_df_property("payment_proof", "hidden", prepaid ? 0 : 1);
            if (prepaid) {
                dialog.set_value("declared_paid_amount", Number(context.grand_total || 0));
            } else {
                dialog.set_value("declared_paid_amount", 0);
                dialog.set_value("transaction_reference", "");
                dialog.set_value("payment_proof", "");
            }
        };
        dialog.fields_dict.payment_method.df.onchange = refreshPaymentFields;
        dialog.show();
        refreshPaymentFields();
    }

    async verify_confirmation_readiness(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_payment_selection_context",
            { online_order: orderName }
        );
        const blockers = context.confirmation_blockers || [];
        const dialog = new frappe.ui.Dialog({
            title: `جاهزية تأكيد الطلب ${context.online_order}`,
            size: "large",
            fields: [
                {
                    fieldname: "readiness_summary",
                    fieldtype: "HTML",
                    options: blockers.length
                        ? `<div class="alert alert-warning"><b>عوائق التأكيد:</b>${this.blocker_list(blockers, "")}</div>`
                        : `<div class="alert alert-success">الطلب جاهز للتأكيد. لن يتم إنشاء Sales Invoice أو Payment Entry أو حركة مخزون.</div>`,
                },
                {
                    fieldname: "notes",
                    label: __("Confirmation Readiness Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Verify Confirmation Readiness"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.verify_order_confirmation_readiness",
                    { online_order: context.online_order, notes: values.notes || "" }
                );
                dialog.hide();
                const ready = result.order_confirmation_readiness_status === "Ready";
                frappe.show_alert({
                    message: ready ? __("Order confirmation readiness is Ready.") : __("Order confirmation readiness is Blocked."),
                    indicator: ready ? "green" : "orange",
                });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    async confirm_order(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_payment_selection_context",
            { online_order: orderName }
        );
        const blockers = context.confirmation_blockers || [];
        if (context.order_confirmation_readiness_status !== "Ready" || blockers.length) {
            frappe.msgprint({
                title: __("Order Confirmation Blocked"),
                indicator: "orange",
                message: this.blocker_list(blockers.length ? blockers : ["Verify order confirmation readiness first."], ""),
            });
            return;
        }
        const dialog = new frappe.ui.Dialog({
            title: `تأكيد الطلب ${context.online_order}`,
            fields: [
                {
                    fieldname: "confirmation_summary",
                    fieldtype: "HTML",
                    options: `<div class="alert alert-success">سيتم تغيير الحالة إلى Confirmed وقفل بيانات الطلب التجارية. لن يتم إنشاء فاتورة أو قيد أو حركة مخزون.</div>`,
                },
                {
                    fieldname: "notes",
                    label: __("Confirmation Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Confirm Online Order"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.confirm_online_order",
                    { online_order: context.online_order, notes: values.notes || "" }
                );
                dialog.hide();
                frappe.show_alert({
                    message: __("Online Order {0} confirmed.", [result.online_order]),
                    indicator: "green",
                });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    async verify_conversion_readiness(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_conversion_readiness",
            { online_order: orderName }
        );
        const blockers = context.conversion_blockers || [];
        const dialog = new frappe.ui.Dialog({
            title: `جاهزية التحويل ${context.online_order}`,
            size: "large",
            fields: [
                {
                    fieldname: "conversion_summary",
                    fieldtype: "HTML",
                    options: blockers.length
                        ? `<div class="alert alert-warning"><b>عوائق التحويل:</b>${this.blocker_list(blockers, "")}</div>`
                        : `<div class="alert alert-success">الطلب جاهز لإنشاء مسودة فاتورة مبيعات.</div>`,
                },
                {
                    fieldname: "notes",
                    label: __("Conversion Readiness Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Verify Conversion Readiness"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.verify_conversion_readiness",
                    { online_order: context.online_order, notes: values.notes || "" }
                );
                dialog.hide();
                const ready = result.conversion_readiness_status === "Ready";
                frappe.show_alert({
                    message: ready ? __("Sales Invoice conversion readiness is Ready.") : __("Conversion readiness is Blocked."),
                    indicator: ready ? "green" : "orange",
                });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    async create_sales_invoice_draft(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_sales_invoice_draft_context",
            { online_order: orderName }
        );
        const blockers = context.creation_blockers || [];
        if (!Number(context.can_create_draft || 0) || blockers.length) {
            frappe.msgprint({
                title: __("Sales Invoice Draft Creation Blocked"),
                indicator: "orange",
                message: this.blocker_list(blockers.length ? blockers : ["Verify conversion readiness first."], ""),
            });
            return;
        }
        const dialog = new frappe.ui.Dialog({
            title: `إنشاء مسودة فاتورة ${context.online_order}`,
            size: "large",
            fields: [
                {
                    fieldname: "draft_summary",
                    fieldtype: "HTML",
                    options: `<div class="alert alert-success">سيتم إنشاء <b>Draft Sales Invoice</b> بقيمة <b>${this.escape(this.money(context.grand_total, context.currency))}</b>. يمكنك مراجعة إعداد تحديث المخزون في المسودة قبل اعتمادها.</div>`,
                },
                {
                    fieldname: "notes",
                    label: __("Draft Creation Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Create Controlled Draft"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.create_controlled_sales_invoice_draft",
                    { online_order: context.online_order, notes: values.notes || "" }
                );
                dialog.hide();
                frappe.show_alert({
                    message: result.created
                        ? __("Sales Invoice Draft {0} created and post-conversion integrity verified automatically.", [result.sales_invoice])
                        : __("Existing Sales Invoice Draft {0} reused.", [result.sales_invoice]),
                    indicator: "green",
                });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    async verify_post_conversion_integrity(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_sales_invoice_draft_context",
            { online_order: orderName }
        );
        const invoice = context.invoice || {};
        const blockers = context.integrity_blockers || [];
        const summary = invoice.name
            ? `<div class="coor-dialog-summary">
                <div><b>الفاتورة:</b> ${this.escape(invoice.name)}</div>
                <div><b>Docstatus:</b> ${this.escape(invoice.docstatus)}</div>
                <div><b>Update Stock:</b> ${this.escape(invoice.update_stock)}</div>
                <div><b>الإجمالي:</b> ${this.escape(this.money(invoice.grand_total, invoice.currency))}</div>
                <div><b>GL Entries:</b> ${this.escape(invoice.gl_entry_count)}</div>
                <div><b>Stock Ledger:</b> ${this.escape(invoice.stock_ledger_entry_count)}</div>
            </div>`
            : `<div class="alert alert-warning">لا توجد Sales Invoice Draft مرتبطة.</div>`;
        const dialog = new frappe.ui.Dialog({
            title: `فحص ما بعد التحويل ${context.online_order}`,
            size: "large",
            fields: [
                {
                    fieldname: "integrity_summary",
                    fieldtype: "HTML",
                    options: `${summary}${blockers.length
                        ? `<div class="alert alert-warning"><b>عوائق السلامة:</b>${this.blocker_list(blockers, "")}</div>`
                        : `<div class="alert alert-success">الربط والإجمالي وحالة Draft وUpdate Stock سليمة. لن يتم Submit في هذه الخطوة.</div>`}`,
                },
                {
                    fieldname: "notes",
                    label: __("Post-Conversion Integrity Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Verify Post-Conversion Integrity"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.verify_post_conversion_integrity",
                    { online_order: context.online_order, notes: values.notes || "" }
                );
                dialog.hide();
                const ready = result.post_conversion_integrity_status === "Ready";
                frappe.show_alert({
                    message: ready
                        ? __("Post-conversion integrity is Ready.")
                        : __("Post-conversion integrity is Blocked."),
                    indicator: ready ? "green" : "orange",
                });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    async verify_sales_invoice_submit_readiness(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_sales_invoice_submit_context",
            { online_order: orderName }
        );
        const invoice = context.invoice || {};
        const blockers = context.submit_blockers || [];
        const summary = invoice.name
            ? `<div class="coor-dialog-summary">
                <div><b>الفاتورة:</b> ${this.escape(invoice.name)}</div>
                <div><b>Docstatus:</b> ${this.escape(invoice.docstatus)}</div>
                <div><b>Update Stock:</b> ${this.escape(invoice.update_stock)}</div>
                <div><b>الإجمالي:</b> ${this.escape(this.money(invoice.grand_total, context.currency))}</div>
                <div><b>الوردية النشطة:</b> ${this.escape(context.active_pharmacy_shift || "-")}</div>
                <div><b>جاهزية Submit:</b> ${this.escape(context.submit_readiness_status || "Pending")}</div>
            </div>`
            : `<div class="alert alert-warning">لا توجد Sales Invoice مرتبطة.</div>`;
        const dialog = new frappe.ui.Dialog({
            title: `جاهزية اعتماد الفاتورة ${context.online_order}`,
            size: "large",
            fields: [
                {
                    fieldname: "submit_summary",
                    fieldtype: "HTML",
                    options: `${summary}${blockers.length
                        ? `<div class="alert alert-warning"><b>عوائق الاعتماد:</b>${this.blocker_list(blockers, "")}</div>`
                        : `<div class="alert alert-success">الفاتورة جاهزة للاعتماد. عند الاعتماد تُسجّل القيود المحاسبية. ${this.stock_effect_message(invoice.update_stock)}</div>`}`,
                },
                {
                    fieldname: "notes",
                    label: __("Submit Readiness Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Verify Submit Readiness"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.verify_sales_invoice_submit_readiness",
                    { online_order: context.online_order, notes: values.notes || "" }
                );
                dialog.hide();
                const ready = result.submit_readiness_status === "Ready";
                frappe.show_alert({
                    message: ready
                        ? __("Sales Invoice submit readiness is Ready.")
                        : __("Sales Invoice submit readiness is Blocked."),
                    indicator: ready ? "green" : "orange",
                });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    stock_effect_message(updateStock) {
        if ([1, "1", true].includes(updateStock)) {
            return "تُصرف الأصناف المخزنية عند اعتماد الفاتورة (Update Stock = 1).";
        }
        if ([0, "0", false].includes(updateStock)) {
            return "اعتماد هذه الفاتورة لا يغيّر رصيد المخزون (Update Stock = 0).";
        }
        return "راجع إعداد Update Stock في الفاتورة قبل الاعتماد.";
    }

    async submit_controlled_sales_invoice(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_sales_invoice_submit_context",
            { online_order: orderName }
        );
        const invoice = context.invoice || {};
        const blockers = context.submit_blockers || [];
        if (!Number(context.can_submit || 0) || blockers.length) {
            frappe.msgprint({
                title: __("Controlled Sales Invoice Submit Blocked"),
                indicator: "orange",
                message: this.blocker_list(blockers.length ? blockers : ["Verify submit readiness first."], ""),
            });
            return;
        }
        const dialog = new frappe.ui.Dialog({
            title: `اعتماد الفاتورة ${invoice.name}`,
            size: "large",
            fields: [
                {
                    fieldname: "submit_confirmation",
                    fieldtype: "HTML",
                    options: `<div class="alert alert-warning"><b>إجراء مالي فعلي:</b> سيتم Submit للفاتورة <b>${this.escape(invoice.name)}</b> بقيمة <b>${this.escape(this.money(invoice.grand_total, context.currency))}</b>. عند الاعتماد تُسجّل القيود المحاسبية. ${this.stock_effect_message(invoice.update_stock)} التحصيل له خطوة مستقلة.</div>`,
                },
                {
                    fieldname: "notes",
                    label: __("Controlled Submit Notes"),
                    fieldtype: "Small Text",
                    reqd: 1,
                },
            ],
            primary_action_label: __("Submit Controlled Invoice"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.submit_controlled_sales_invoice",
                    { online_order: context.online_order, notes: values.notes || "" }
                );
                dialog.hide();
                frappe.show_alert({
                    message: result.submitted
                        ? __("Sales Invoice {0} submitted and Online Order synchronized.", [result.sales_invoice])
                        : __("Sales Invoice {0} was already submitted.", [result.sales_invoice]),
                    indicator: "green",
                });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    async sync_controlled_delivery_execution(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_delivery_execution_context",
            { online_order: orderName }
        );
        const invoice = context.invoice || {};
        const collection = context.collection || {};
        const blockers = context.delivery_sync_blockers || [];
        const dialog = new frappe.ui.Dialog({
            title: `مزامنة التوصيل والتحصيل ${context.online_order}`,
            size: "large",
            fields: [
                {
                    fieldname: "delivery_sync_summary",
                    fieldtype: "HTML",
                    options: `<div class="coor-dialog-summary">
                        <div><b>الطلب:</b> ${this.escape(context.status || "-")}</div>
                        <div><b>الفاتورة:</b> ${this.escape(invoice.name || "-")}</div>
                        <div><b>حالة التوصيل:</b> ${this.escape(invoice.custom_delivery_status || "-")}</div>
                        <div><b>حالة التحصيل:</b> ${this.escape(collection.collection_status || context.payment_status || "-")}</div>
                        <div><b>المتبقي:</b> ${this.escape(this.money(collection.outstanding, context.currency))}</div>
                        <div><b>Payment Entry:</b> ${this.escape(collection.payment_entry || "-")}</div>
                        <div><b>الطيار:</b> ${this.escape(invoice.custom_delivery_boy || "-")}</div>
                        <div><b>Delivery Trip:</b> ${this.escape(invoice.custom_delivery_trip || "-")}</div>
                    </div>${blockers.length
                        ? `<div class="alert alert-warning"><b>عوائق المزامنة:</b>${this.blocker_list(blockers, "")}</div>`
                        : `<div class="alert alert-success">سيتم تحديث Online Order من حالة Sales Invoice وDelivery Management فقط، بدون إنشاء Payment Entry أوGL أوStock Ledger.</div>`}`,
                },
                {
                    fieldname: "notes",
                    label: __("Delivery Synchronization Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Sync Delivery & Collection"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.sync_controlled_delivery_execution",
                    { online_order: context.online_order, notes: values.notes || "" }
                );
                dialog.hide();
                frappe.show_alert({
                    message: result.idempotent_replay
                        ? __("Delivery and collection were already synchronized.")
                        : __("Delivery and collection synchronized successfully."),
                    indicator: "green",
                });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    async verify_delivery_completion_readiness(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_delivery_execution_context",
            { online_order: orderName }
        );
        const invoice = context.invoice || {};
        const collection = context.collection || {};
        const blockers = context.delivery_completion_blockers || [];
        const dialog = new frappe.ui.Dialog({
            title: `جاهزية إكمال التوصيل ${context.online_order}`,
            size: "large",
            fields: [
                {
                    fieldname: "completion_summary",
                    fieldtype: "HTML",
                    options: `<div class="coor-dialog-summary">
                        <div><b>حالة الطلب:</b> ${this.escape(context.status || "-")}</div>
                        <div><b>حالة الفاتورة:</b> ${this.escape(invoice.custom_delivery_status || "-")}</div>
                        <div><b>حالة الدفع:</b> ${this.escape(context.payment_status || "-")}</div>
                        <div><b>حالة التحصيل:</b> ${this.escape(collection.collection_status || "-")}</div>
                        <div><b>المتبقي:</b> ${this.escape(this.money(collection.outstanding, context.currency))}</div>
                        <div><b>جاهزية التحصيل:</b> ${Number(collection.collection_ready || 0) ? "Ready" : "Not Ready"}</div>
                    </div>${blockers.length
                        ? `<div class="alert alert-warning"><b>عوائق الإكمال:</b>${this.blocker_list(blockers, "")}</div>`
                        : `<div class="alert alert-success">التسليم والتحصيل مكتملان، ويمكن إغلاق Online Order دون إنشاء مستند مالي أو حركة مخزون جديدة.</div>`}`,
                },
                {
                    fieldname: "notes",
                    label: __("Delivery Completion Readiness Notes"),
                    fieldtype: "Small Text",
                },
            ],
            primary_action_label: __("Verify Delivery Completion Readiness"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.verify_delivery_completion_readiness",
                    { online_order: context.online_order, notes: values.notes || "" }
                );
                dialog.hide();
                const ready = result.delivery_completion_readiness_status === "Ready";
                frappe.show_alert({
                    message: ready
                        ? __("Delivery completion readiness is Ready.")
                        : __("Delivery completion readiness is Blocked."),
                    indicator: ready ? "green" : "orange",
                });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    async complete_controlled_home_delivery(orderName) {
        const context = await this.call(
            "pharma_erp.controlled_online_order_confirmation.get_delivery_execution_context",
            { online_order: orderName }
        );
        const blockers = context.delivery_completion_blockers || [];
        if (!Number(context.can_complete_delivery || 0) || blockers.length) {
            frappe.msgprint({
                title: __("Controlled Delivery Completion Blocked"),
                indicator: "orange",
                message: this.blocker_list(
                    blockers.length ? blockers : ["Verify delivery completion readiness first."],
                    ""
                ),
            });
            return;
        }
        const dialog = new frappe.ui.Dialog({
            title: `إكمال طلب التوصيل ${context.online_order}`,
            size: "large",
            fields: [
                {
                    fieldname: "completion_confirmation",
                    fieldtype: "HTML",
                    options: `<div class="alert alert-warning"><b>إجراء تشغيلي نهائي:</b> سيتم تحويل Online Order إلى <b>Completed</b>. لن يتم إنشاء Payment Entry أوGL Entry أوStock Ledger Entry جديد في هذه الخطوة.</div>`,
                },
                {
                    fieldname: "notes",
                    label: __("Controlled Delivery Completion Notes"),
                    fieldtype: "Small Text",
                    reqd: 1,
                },
            ],
            primary_action_label: __("Complete Controlled Home Delivery"),
            primary_action: async (values) => {
                const result = await this.call(
                    "pharma_erp.controlled_online_order_confirmation.complete_controlled_home_delivery",
                    { online_order: context.online_order, notes: values.notes || "" }
                );
                dialog.hide();
                frappe.show_alert({
                    message: result.idempotent_replay
                        ? __("Online Order was already completed.")
                        : __("Online Order completed successfully."),
                    indicator: "green",
                });
                await this.load_orders();
            },
        });
        dialog.show();
    }

    blocker_list(items, emptyLabel) {
        if (!items || !items.length) {
            return `<div class="text-success">${this.escape(emptyLabel)}</div>`;
        }
        return `<ul class="coor-blockers">${items.map((item) => `<li>${this.escape(item)}</li>`).join("")}</ul>`;
    }

    status_badge(status) {
        const colour = {
            "Placed": "blue",
            "Under Review": "orange",
            "Prescription Review": "purple",
            "Stock Review": "yellow",
            "Partially Available": "orange",
            "Awaiting Customer Decision": "purple",
            "Ready for Payment": "green",
            "Payment Verification": "orange",
            "Confirmed": "green",
            "Preparing": "blue",
            "Ready for Pickup": "green",
            "Ready for Delivery": "green",
            "Out for Delivery": "blue",
            "Delivered": "green",
            "Returned": "orange",
            "Completed": "green",
            "On Hold": "red",
        }[status] || "gray";
        return `<span class="indicator-pill ${colour}">${this.escape(status || "-")}</span>`;
    }

    money(value, currency) {
        return `${Number(value || 0).toFixed(2)} ${currency || "EGP"}`;
    }

    escape(value) {
        return String(value ?? "")
            .replaceAll("&", "&amp;")
            .replaceAll("<", "&lt;")
            .replaceAll(">", "&gt;")
            .replaceAll('"', "&quot;")
            .replaceAll("'", "&#039;");
    }
}
