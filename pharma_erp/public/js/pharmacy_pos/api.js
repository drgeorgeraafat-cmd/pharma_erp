window.PharmacyAPI = {
    call(method, args = {}, options = {}) {
        return new Promise((resolve, reject) => {
            frappe.call({
                method,
                args,
                type: options.type || "POST",
                freeze: false,
                callback(r) { resolve(r.message); },
                error(err) {
                    console.error(err);
                    frappe.msgprint({
                        title: __("Error"),
                        message: err.message || __("Server Error"),
                        indicator: "red"
                    });
                    reject(err);
                }
            });
        });
    },

    posScope() {
        const {company, branch} = PharmacyPOS.state.settings;
        return {company, branch};
    },

    operationKey(method) {
        return `pharmacy-pos-operation:${frappe.session.user}:${method}`;
    },

    async recoverSale() {
        const method = "pharma_erp.pharma_erp.page.pharmacy_pos.api.save_invoice";
        const key = this.operationKey(method);
        const marker = sessionStorage.getItem(key);
        if (!marker) return null;
        const operation_id = marker.split(":")[1];
        const result = await this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_pos_submission_result", {operation_id}, {type: "GET"});
        if (result?.name && sessionStorage.getItem(key) === marker) {
            sessionStorage.removeItem(key);
        }
        return result || {unconfirmed: true};
    },

    async post(method, data) {
        if (!window.isSecureContext || !globalThis.crypto?.subtle || !globalThis.crypto?.randomUUID) {
            frappe.throw(__("Pharmacy POS posting requires HTTPS or a secure localhost session. Open the approved secure address, then try again."));
        }
        const settings = PharmacyPOS.state.settings;
        const scoped = {
            ...data,
            company: data.company || settings.company,
            branch: data.branch || settings.branch,
            warehouse: data.warehouse || settings.default_warehouse,
            cash_drawer: settings.cash_drawer,
            expected_shift: settings.open_shift,
        };
        const bytes = new TextEncoder().encode(JSON.stringify(scoped));
        const hash = await crypto.subtle.digest("SHA-256", bytes);
        const fingerprint = Array.from(new Uint8Array(hash), value => value.toString(16).padStart(2, "0")).join("");
        const storageKey = this.operationKey(method);
        const pending = sessionStorage.getItem(storageKey)?.split(":");
        const id = pending?.[0] === fingerprint ? pending[1] : crypto.randomUUID().replaceAll("-", "");
        const marker = `${fingerprint}:${id}`;
        sessionStorage.setItem(storageKey, marker);
        const result = await this.call(method, {data: JSON.stringify({...scoped, operation_id: id})});
        if (result?.success && sessionStorage.getItem(storageKey) === marker) {
            sessionStorage.removeItem(storageKey);
        }
        return result;
    },

    getSettings() {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_settings", {
            cash_drawer: sessionStorage.getItem("pharmacy-pos-cash-drawer") || "",
        });
    },
    searchItems(txt, warehouse = "") { return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.search_items", { txt, warehouse }); },
    getItem(item_code, warehouse = "") { return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_item", { item_code, warehouse }); },
    getReturnItem(item_code, warehouse = "") { return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_return_item", { item_code, warehouse }); },
    searchCustomer(txt = "") { return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.search_customer", { txt }); },
    getCustomerByCode(customer_code) { return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_customer_by_code", { customer_code }); },
    ensureCustomerCode(customer) { return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.ensure_customer_code", { customer }); },
    createPosCustomer(data) { return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.create_pos_customer", { data: JSON.stringify(data) }); },
    addPosCustomerAddress(data) { return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.add_pos_customer_address", { data: JSON.stringify(data) }); },
    searchDeliveryEmployees(txt = "") { return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.search_delivery_employees", { txt }); },
    searchContracts(txt = "") { return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.search_contracts", { txt }); },
    searchBeneficiaries(txt = "", pharmacy_contract = "") {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.search_beneficiaries", { txt, pharmacy_contract });
    },
    getContractDetails(pharmacy_contract) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_contract_details", { pharmacy_contract });
    },
    getBeneficiaryDetails(beneficiary) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_beneficiary_details", { beneficiary });
    },
    getCustomerAddresses(customer) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_customer_addresses", { customer });
    },
    getDeliveryZoneDetails(delivery_zone) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_delivery_zone_details", { delivery_zone });
    },
    getCustomerHistory(customer, limit = 20) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_customer_history", { ...this.posScope(), customer, limit });
    },
    getInvoiceHistoryDetails(invoice, customer) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_invoice_history_details", { ...this.posScope(), invoice, customer });
    },
    getCustomerPurchasedItems(customer, days = 0, limit = 200) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_customer_purchased_items", { ...this.posScope(), customer, days, limit });
    },
    getItemMovement(item_code, warehouse = "", limit = 20, offset = 0) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_item_movement", { item_code, warehouse, limit, offset, pos_branch: PharmacyPOS.state.settings.branch });
    },
    getPaymentModes(company = "") {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_payment_modes", { company });
    },
    getCustomerPaymentContext(customer, company = "") {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_customer_payment_context", { customer, company });
    },
    createCustomerBalance(data) {
        return this.post("pharma_erp.pharma_erp.page.pharmacy_pos.api.create_customer_balance", data);
    },
    getAddOnContext(parent_invoice) {
        return this.call(
            "pharma_erp.pharma_erp.page.pharmacy_pos.api.get_add_on_context",
            { parent_invoice }
        );
    },
    getCustomerReservationContext(sales_order, fulfilment_mode = "") {
        return this.call(
            "pharma_erp.pharma_erp.customer_reservation_service.get_customer_reservation_pos_context",
            { sales_order, fulfilment_mode }
        );
    },
    saveInvoice(data) {
        return this.post("pharma_erp.pharma_erp.page.pharmacy_pos.api.save_invoice", data);
    },
    searchHeldInvoices(limit = 50) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.search_held_invoices", { limit });
    },
    getHeldInvoice(invoice) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_held_invoice", { invoice });
    },
    searchSalesInvoices(txt = "", customer = "", limit = 20) {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.search_sales_invoices", { ...this.posScope(), txt, customer, limit });
    },
    getReturnableInvoice(invoice, return_request = "") {
        return this.call("pharma_erp.pharma_erp.page.pharmacy_pos.api.get_returnable_invoice", { invoice, return_request });
    },
    createSalesReturn(data) {
        return this.post("pharma_erp.pharma_erp.page.pharmacy_pos.api.create_sales_return", data);
    },
    getPosLocationPlan(data) {
        return this.call(
            "pharma_erp.pharma_erp.pos_location_control.get_pos_location_plan",
            { data: JSON.stringify(data || {}) }
        );
    },
    replenishPosLocations(data) {
        return this.call(
            "pharma_erp.pharma_erp.pos_location_control.replenish_pos_locations",
            { data: JSON.stringify(data || {}) }
        );
    }
};
