(() => {
    const reviewMethod = "pharma_erp.pharma_erp.shortage_purchase_order_events.get_purchase_order_review";
    const updateMethod = "erpnext.controllers.accounts_controller.update_child_qty_rate";
    const hasRequest = (frm) => frm.doc.amended_from || (frm.doc.items || []).some(
        (row) => row.material_request || row.material_request_item || row.supplier_quotation_item
    );
    const references = (frm) => (frm.doc.items || []).map((row) => ({
        material_request: row.material_request,
        material_request_item: row.material_request_item,
        supplier_quotation_item: row.supplier_quotation_item,
    }));
    const referenceKey = (rows) => JSON.stringify(rows.filter((row) => Object.values(row).some(Boolean)));

    function protectDraftQuantityRate(frm) {
        const controller = frm.cscript;
        if (!controller?.qty || frm.doc.docstatus !== 0) return;
        const doc = frm.doc;
        const fields = ["item_code", "uom", "stock_uom", "conversion_factor", "material_request", "material_request_item",
            "supplier_quotation_item", "blanket_order", "is_free_item"];
        const header = ["company", "supplier", "currency", "conversion_rate"];
        const basis = header.map(field => doc[field]);
        const items = new Map((doc.items || []).filter(row => !row.__islocal).map(row => [row.name, fields.map(field => row[field])]));
        const nativeQty = controller.qty.nativeQuantityChange || controller.qty;
        controller.qty = function (current, cdt, cdn) {
            const row = frappe.get_doc(cdt, cdn);
            const original = items.get(cdn);
            if (current === doc && original && !doc.is_subcontracted && !doc.is_internal_supplier &&
                !row.supplier_quotation_item && !row.blanket_order && !row.is_free_item &&
                header.every((field, index) => doc[field] === basis[index]) &&
                fields.every((field, index) => row[field] === original[index])) {
                this.conversion_factor(current, cdt, cdn, true);
                return this.calculate_taxes_and_totals();
            }
            return nativeQty.call(this, current, cdt, cdn);
        };
        controller.qty.nativeQuantityChange = nativeQty;
    }

    function showConflict(review, reason) {
        const dialog = new frappe.ui.Dialog({
            title: reason === "order" ? __("Purchase Order Has Changed") : __("Purchase Request Has Changed"),
            fields: [{ fieldtype: "HTML", options: reason === "contention" ?
                __("Another purchase update is in progress. Refresh and review before confirming again.") :
                __("Your changes were not saved. Refresh and review before confirming again.") }],
            primary_action_label: __("Refresh & Review"),
            primary_action() {
                dialog.hide();
                review();
            },
            secondary_action_label: __("Cancel"),
            secondary_action: () => dialog.hide(),
        });
        dialog.show();
    }

    function showQuantities(lines, existing) {
        if (!lines?.length) return;
        const items = lines.map((line) => {
            const values = [line.item, line.requested, line.allocated, line.remaining, line.uom,
                line.current_order, line.other_orders, line.edit_capacity]
                .map((value) => frappe.utils.escape_html(String(value)));
            return `<li>${__("{0}: Requested {1}, allocated {2}, unallocated {3} {4}", values)}
                ${existing ? `<br>${__("This PO {5}, other POs {6}, maximum total for this PO {7} {4}", values)}` : ""}</li>`;
        });
        frappe.msgprint({ title: __("Purchase Request Review"), message: `<ul>${items.join("")}</ul>` });
    }

    async function capture(frm, summarize = false) {
        if (!hasRequest(frm) && !frm.shortageReview) return null;
        const doc = frm.doc;
        delete doc.shortage_order_review;
        delete doc.shortage_order_review_modified;
        const rows = references(frm);
        const state = {
            doc, modified: doc.modified, key: referenceKey(rows),
        };
        frm.shortageReview = state;
        state.pending = frappe.call({
            method: reviewMethod,
            type: "GET",
            args: { name: frm.is_new() ? undefined : doc.name, amended_from: doc.amended_from, rows },
        }).then(({ message }) => {
            if (frm.shortageReview !== state || frm.doc !== doc) return;
            if (!frm.is_new() && message.modified !== doc.modified) {
                state.failed = true;
                showConflict(() => refreshReview(frm), "order");
                return;
            }
            state.revisions = message.revisions;
            state.lines = message.lines;
            doc.shortage_order_review = message.revisions;
            doc.shortage_order_review_modified = state.modified;
            if (summarize) showQuantities(state.lines, !frm.is_new());
        }).catch(() => { state.failed = true; });
        await state.pending;
        return frm.shortageReview === state && frm.doc === doc && !state.failed ? state : null;
    }

    async function refreshReview(frm) {
        if (frm.is_new()) return capture(frm, true);
        const name = frm.docname;
        if (frm.shortageReviewReloading) return;
        frm.shortageReviewReloading = true;
        frm.shortageReview = null;
        delete frm.doc.shortage_order_review;
        delete frm.doc.shortage_order_review_modified;
        frm.shortageUpdateDialog?.dialog.hide();
        try {
            const loaded = await frm.reload_doc();
            if (loaded && frm.docname === name && frm.doc === loaded) await capture(frm, true);
        } finally {
            frm.shortageReviewReloading = false;
        }
    }

    async function requireReview(frm) {
        if (frm.shortageReviewReloading) return false;
        if (!hasRequest(frm) && !frm.shortageReview) return true;
        let state = frm.shortageReview;
        if (!state) {
            await capture(frm);
            state = frm.shortageReview;
            if (state?.revisions && !Object.keys(state.revisions).length) return true;
            showConflict(() => capture(frm, true));
            return false;
        }
        if (state?.pending) await state.pending;
        if (!state?.revisions || state.failed) {
            showConflict(() => capture(frm, true));
            return false;
        }
        const rows = references(frm);
        if (state.key !== referenceKey(rows)) {
            const oldLinks = JSON.parse(state.key);
            const added = rows.filter((row) => Object.values(row).some(Boolean)).some((row) =>
                !oldLinks.some((old) => JSON.stringify(old) === JSON.stringify(row)));
            if (added) {
                showConflict(() => capture(frm, true));
                return false;
            }
        }
        const present = new Set(rows.map((row) => row.material_request_item));
        frm.doc.shortage_order_review = frm.is_new() && !frm.doc.amended_from ?
            Object.fromEntries(Object.entries(state.revisions).filter(([key]) => present.has(key))) : state.revisions;
        return true;
    }

    function installUpdateItemsReview() {
        const nativeUpdate = erpnext.utils.update_child_items;
        if (nativeUpdate.shortageReview) return;
        const withReview = function (options) {
            const frm = options.frm;
            const review = frm.shortageReview?.revisions;
            if (frm.doctype !== "Purchase Order" || !hasRequest(frm) || (review && !Object.keys(review).length)) {
                return nativeUpdate.call(this, options);
            }
            const reviewDialog = () => {
                const dialog = window.cur_dialog;
                if (!dialog?.fields_dict?.trans_items || typeof dialog.update_items !== "function") return;
                const doc = frm.doc;
                const modified = doc.modified;
                const reviewState = frm.shortageReview;
                frm.shortageUpdateDialog = { dialog, doc, modified };
                dialog.$wrapper?.one("hidden.bs.modal", () => {
                    if (frm.shortageUpdateDialog?.dialog === dialog) frm.shortageUpdateDialog = null;
                });
                let saving = false;
                dialog.update_items = async function () {
                    if (saving) return;
                    saving = true;
                    const button = dialog.get_primary_btn();
                    try {
                        if (!await requireReview(frm)) return;
                        if (frm.doc !== doc || frm.doc.modified !== modified ||
                            (reviewState && frm.shortageReview !== reviewState)) {
                            dialog.hide();
                            showConflict(() => refreshReview(frm), "order");
                            return;
                        }
                        const transItems = dialog.get_values().trans_items.filter((row) => row.item_code);
                        frm.shortageReviewConflict = () => {
                            dialog.hide();
                            refreshReview(frm);
                        };
                        await frappe.call({
                            method: updateMethod,
                            args: {
                                parent_doctype: frm.doctype,
                                parent_doctype_name: frm.doc.name,
                                child_docname: options.child_docname,
                                trans_items: transItems,
                                modified: frm.shortageReview.modified,
                                shortage_order_review: frm.shortageReview.revisions,
                            },
                            btn: button,
                            freeze: true,
                        });
                        dialog.hide();
                        frm.reload_doc();
                    } catch {
                        // Frappe displays the server validation. Keep the draft dialog inputs.
                    } finally {
                        delete frm.shortageReviewConflict;
                        saving = false;
                    }
                };
            };
            $(document).one("frappe.ui.Dialog:shown", reviewDialog);
            return nativeUpdate.call(this, options);
        };
        withReview.shortageReview = true;
        erpnext.utils.update_child_items = withReview;
    }

    for (const exception of ["PurchaseRequestChanged", "TimestampMismatchError"]) {
        const handlers = frappe.request.error_handlers[exception] || [];
        frappe.request.error_handlers[exception] = [...handlers, (response) => {
            const frm = window.cur_frm;
            const route = frappe.get_route()[0];
            if (route === "Form" && frm?.doctype === "Purchase Order" && (hasRequest(frm) || frm.shortageReview)) {
                const reason = exception === "TimestampMismatchError" ? "order" : response.shortage_review_reason;
                showConflict(frm.shortageReviewConflict || (() => refreshReview(frm)), reason);
            } else if (!handlers.length && response._server_messages &&
                       (exception !== "PurchaseRequestChanged" || route !== "purchase-invoice-management")) {
                frappe.msgprint(JSON.parse(response._server_messages));
            }
        }];
    }

    frappe.ui.form.on("Purchase Order", {
        refresh(frm) {
            protectDraftQuantityRate(frm);
            const openUpdate = frm.shortageUpdateDialog;
            if (openUpdate && (openUpdate.doc !== frm.doc || openUpdate.modified !== frm.doc.modified)) {
                openUpdate.dialog.hide();
                frm.shortageUpdateDialog = null;
            }
            if (!frm.shortageReview || frm.shortageReview.doc !== frm.doc ||
                frm.shortageReview.modified !== frm.doc.modified) {
                frm.shortageReview = null;
                if (!frm.shortageReviewReloading && hasRequest(frm) && frm.doc.docstatus < 2) capture(frm);
            }
            if (frm.doc.docstatus < 2 && hasRequest(frm)) {
                frm.add_custom_button(__("Refresh & Review Purchase Request"), () => capture(frm, true), __("Actions"));
            }
            if (frm.doc.docstatus === 1) installUpdateItemsReview();
        },
        async validate(frm) {
            if (!await requireReview(frm)) frappe.validated = false;
        },
        async before_submit(frm) {
            if (!await requireReview(frm)) frappe.validated = false;
        },
        async before_workflow_action(frm) {
            if (!await requireReview(frm)) throw new Error(__("Purchase Request review is required."));
        },
    });
})();
