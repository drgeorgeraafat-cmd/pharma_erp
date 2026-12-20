import json

import frappe

no_cache = 1

EMPLOYEE_FIELDS = ["name", "employee_name", "designation", "branch", "company", "status", "user_id"]
USER_FIELDS = ["name", "username", "enabled", "user_type"]


def get_context(context):
	context.no_cache = 1
	if frappe.session.user == "Guest" or not all(
		frappe.has_permission(dt, "read", ignore_share_permissions=True) for dt in ("Employee", "User")
	):
		raise frappe.PermissionError

	views = ("administration", "wizard", "review", "lifecycle")
	view = frappe.form_dict.get("view")
	context.personnel_view = view if view in views else "directory"
	language = frappe.form_dict.get("locale")
	context.directory_language = language if language in ("ar", "en") else (
		"ar" if frappe.local.lang == "ar" else "en"
	)
	if context.personnel_view == "directory":
		context.personnel_json = json.dumps(directory(), ensure_ascii=False)


def directory():
	employees = frappe.get_list(
		"Employee", fields=EMPLOYEE_FIELDS.copy(), order_by="name asc", limit_page_length=0
	)
	links = sorted({e.get("user_id") for e in employees if e.get("user_id")} - set(frappe.STANDARD_USERS))
	users = {}
	for start in range(0, len(links), 100):
		for user in frappe.get_list(
			"User",
			fields=USER_FIELDS.copy(),
			filters={"name": ["in", links[start : start + 100]]},
			limit_page_length=100,
		):
			if user.get("user_type") == "System User":
				users[user["name"]] = user

	rows = []
	for employee in employees:
		# A field withheld by native field permissions is different from an empty link.
		row = {key: employee.get(key) for key in EMPLOYEE_FIELDS if key != "user_id"}
		user = users.get(employee.get("user_id"))
		if user:
			row["account"] = {key: user.get(key) for key in ("name", "username", "enabled")}
		elif "user_id" in employee and not employee["user_id"]:
			row["account"] = None
		rows.append(row)
	return rows
