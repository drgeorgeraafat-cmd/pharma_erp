// Copyright (c) 2026, ZeePharaoh and contributors
// For license information, please see license.txt

frappe.ui.form.on("Delivery Zone", {
    refresh(frm) {
        if (frm.is_new() || !frm.doc.__onload?.driver_tariff_administration) {
            return;
        }
        frm.add_custom_button(__("Configure Driver Tariff"), () => {
            if (frm.is_dirty()) {
                frappe.msgprint(__("Save or discard your other Delivery Zone edits first."));
                return;
            }
            const dialog = new frappe.ui.Dialog({
                title: __("Configure Driver Tariff"),
                fields: [
                    {
                        fieldname: "configured",
                        label: __("Driver Rate Configured"),
                        fieldtype: "Check",
                        default: frm.doc.driver_rate_configured || 0,
                    },
                    {
                        fieldname: "rate",
                        label: __("Driver Delivery Rate (EGP)"),
                        fieldtype: "Data",
                        default: frm.doc.driver_rate_configured ? String(frm.doc.driver_delivery_rate) : "",
                        depends_on: "eval:doc.configured",
                        mandatory_depends_on: "eval:doc.configured",
                    },
                    {
                        fieldname: "reason",
                        label: __("Reason"),
                        fieldtype: "Small Text",
                        reqd: 1,
                    },
                ],
                primary_action_label: __("Save Driver Tariff"),
                primary_action(values) {
                    return frappe.call({
                        method: "pharma_erp.pharma_erp.driver_delivery_entitlement.configure_tariff",
                        type: "POST",
                        args: {
                            zone: frm.doc.name,
                            expected_revision: frm.doc.driver_rate_revision || "",
                            configured: values.configured ? 1 : 0,
                            rate: values.configured ? values.rate : null,
                            reason: values.reason,
                        },
                        freeze: true,
                    }).then(() => {
                        dialog.hide();
                        return frm.reload_doc();
                    });
                },
            });
            dialog.show();
        });
    },
});
