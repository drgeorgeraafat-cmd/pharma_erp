function labelFilter(control, prefix) {
    const inputId = prefix + "-" + control.df.fieldname;
    const label = $("<label>")
        .attr("for", inputId)
        .text(control.df.label)
        .css({ display: "block", margin: "0 0 4px", fontSize: "13px", lineHeight: 1.3, fontWeight: 600 });
    const field = $("<div class='shortage-core-filter'>").css({
        display: "flex",
        flexDirection: "column",
        justifyContent: "flex-end",
        flex: "1 1 10.5rem",
        minWidth: "min(100%, 10.5rem)",
        maxWidth: "20rem",
        padding: "0 6px",
        margin: "3px 0",
    });

    control.$input.attr("id", inputId);
    control.$wrapper.before(field);
    control.$wrapper.removeClass("col-md-2").css({ width: "100%", margin: 0, padding: 0 });
    field.append(label, control.$wrapper);
}
