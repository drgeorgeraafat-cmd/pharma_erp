frappe.ui.form.on("Delivery Settlement", {
    refresh(frm) {
        if (frm.is_new()) return;
        frm.add_custom_button(__("عرض التوريدات"), () => {
            frappe.route_options = { delivery_settlement: frm.doc.name };
            frappe.set_route("List", "Delivery Handover");
        });
        if (frm.doc.docstatus === 0) {
            frm.set_intro(__("يتم اعتماد العهدة من إدارة الوردية."));
        }
    }
});
