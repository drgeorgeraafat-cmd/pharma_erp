function recordedQuantity(quantity, uom, formatQuantity) {
    return quantity == null ? __("Not recorded") : `${formatQuantity(quantity)} ${uom}`;
}

function manualQuantityDialog(title, uom, existing, fields, save) {
    const dialog = new frappe.ui.Dialog({
        title,
        fields: [
            ...fields,
            { fieldname: "include_manual_qty", fieldtype: "Check", label: __("Record a manual quantity"),
                default: existing?.has_manual_qty ? 1 : 0 },
            { fieldname: "manual_qty", fieldtype: "Data", label: __("Manual quantity ({0})", [uom]),
                default: existing?.has_manual_qty ? String(existing.manual_qty) : "" },
        ],
        primary_action_label: __("Save"),
        async primary_action(values) {
            const include = checkbox.prop("checked");
            const entered = input.val().trim();
            const error = manualQuantityError(include, entered);
            if (error) {
                frappe.msgprint(error);
                return;
            }
            const button = dialog.get_primary_btn();
            button.prop("disabled", true);
            try {
                await save({ ...values, include_manual_qty: Number(include), manual_qty: entered }, dialog);
            } finally {
                button.prop("disabled", false);
            }
        },
    });
    const checkbox = dialog.get_field("include_manual_qty").$input;
    const input = dialog.get_field("manual_qty").$input.attr("inputmode", "decimal")
        .prop("disabled", !existing?.has_manual_qty);
    checkbox.on("change", () => input.prop("disabled", !checkbox.prop("checked")));
    dialog.show();
}

function manualQuantityError(include, entered) {
    if (!entered) return include ? __("Enter a quantity.") : "";
    const decimal = /^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$/;
    const qty = Number(entered);
    const nonzero = /[1-9]/.test(entered.split(/[eE]/)[0]);
    if (!decimal.test(entered) || !Number.isFinite(qty) || qty > 999999999999 ||
            (entered.startsWith("-") && nonzero)) {
        return __("Enter a valid non-negative stock quantity.");
    }
    return !include && nonzero ? __("Enable Record a manual quantity or clear the entered quantity.") : "";
}
