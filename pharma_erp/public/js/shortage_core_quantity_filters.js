function quantityFilterFields() {
    const select = (fieldname, label, defaultValue, choices) => ({
        fieldname,
        label: __(label),
        fieldtype: "Select",
        default: defaultValue,
        options: choices.map(([value, label]) => ({ value, label: __(label) })),
    });
    // Data controls keep a blank distinct from a typed zero in Desk and Query Reports.
    return [
        select("stock_type", "Stock Type", "physical", [
            ["physical", "Physical Stock"], ["sellable", "Sellable Stock"],
            ["atp", "Available to Promise (ATP)"],
        ]),
        select("quantity_condition", "Quantity Condition", "all", [
            ["all", "All Quantities"], ["lt", "Less than (<)"], ["lte", "Less than or equal (<=)"],
            ["gt", "Greater than (>)"], ["gte", "Greater than or equal (>=)"], ["eq", "Equal (=)"],
            ["between", "Between (inclusive)"],
        ]),
        { fieldname: "stock_quantity", label: __("Quantity (Box)"), fieldtype: "Data" },
        { fieldname: "quantity_from", label: __("From (Box)"), fieldtype: "Data" },
        { fieldname: "quantity_to", label: __("To (Box)"), fieldtype: "Data" },
    ];
}

function updateQuantityInputs(getControl) {
    const condition = getControl("quantity_condition").get_value();
    const between = condition === "between";
    const inputs = {
        stock_quantity: Boolean(condition && condition !== "all" && !between),
        quantity_from: between,
        quantity_to: between,
    };
    for (const [name, visible] of Object.entries(inputs)) {
        const control = getControl(name);
        control.$input.attr("inputmode", "decimal");
        control.$wrapper.parent().toggle(visible);
    }
}

function missingQuantityMessage(filters) {
    const condition = filters.quantity_condition;
    if (!condition || condition === "all") return "";
    const blank = (value) => !String(value ?? "").trim();
    if (condition === "between") {
        return blank(filters.quantity_from) || blank(filters.quantity_to) ?
            __("Enter both From (Box) and To (Box) to filter by a range.") : "";
    }
    return blank(filters.stock_quantity) ? __("Enter Quantity (Box) to apply this filter.") : "";
}
