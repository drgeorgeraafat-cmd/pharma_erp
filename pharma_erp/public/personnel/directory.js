"use strict";
const paths = {
	people: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M13 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M17 3a4 4 0 0 1 0 8 M18 15q4 1 4 6",
	user: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M13 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M16 10l2 2 4-5",
	shield: "M12 2l9 4v6q0 6-9 10-9-4-9-10V6z M8 12l3 3 5-6",
	exit: "M11 3H4v18h7 M10 12h12m-5-5 5 5-5 5",
	clock: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 6v6l4 2",
	globe: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M2 12h20 M12 2q-8 10 0 20 8-10 0-20",
	plus: "M12 5v14M5 12h14",
	next: "M9 6l6 6-6 6",
	prev: "M15 6l-6 6 6 6",
	search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6",
};
const icon = (k) =>
	`<svg aria-hidden="true" class="${["next", "prev"].includes(k) ? "arrow" : ""}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[k]}"/></svg>`;
const t = (s) => s.split("|")[+ar] ?? s.split("|")[0];
const esc = (s) =>
	String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const btn = (act, html, cls = "", extra = "") =>
	`<button class="${cls}" data-act="${act}" ${extra}>${html}</button>`;
const title = (heading, sub, action = "") =>
	`<div class="title"><div><h1>${t(heading)}</h1><p>${t(sub)}</p></div>${action}</div>`;
const fields = (list) =>
	`<div class="fields">${list.map(([l, v]) => `<div><small>${t(l)}</small>${v}</div>`).join("")}</div>`;
const panel = (name, html) => `<section class="panel box"><h2>${t(name)}</h2>${html}</section>`;
const data = JSON.parse(document.body.dataset.directory || "[]");
document.body.removeAttribute("data-directory");
let ar = document.body.lang === "ar",
	query = "",
	offset = 0,
	filters = {},
	selected = null;
document.body.removeAttribute("lang");
const users = () => location.hash === "#users";
const home = document.body.dataset.view === "administration";
const labels = {
	administration: "System Administration|إدارة النظام",
	wizard: "New employee preview|معاينة موظف جديد",
	review: "Offboarding preview|معاينة إنهاء الخدمة",
	lifecycle: "Account preview|معاينة الحساب",
	readiness: "Workplace readiness|جاهزية موقع العمل",
	profile: "Approved profile|الملف المعتمد",
	employees: "Employees|الموظفون",
	users: "Users|المستخدمون",
	details: "Employee details|تفاصيل الموظف",
	branch: "Branch|الفرع",
	designation: "Job|الوظيفة",
	status: "Employment|حالة التوظيف",
	account: "Account|حالة الحساب",
};
const unknown = "Unavailable|غير متاح";
const states = new Map(
	Object.entries({
		Active: ["Active|على رأس العمل", "green"],
		Inactive: ["Inactive|غير نشط", "purple"],
		Suspended: ["Suspended|موقوف", "orange"],
		Left: ["Left|ترك العمل", "red"],
		enabled: ["Enabled|مفعّل", "blue"],
		disabled: ["Disabled|معطّل", "red"],
		unlinked: ["Unlinked|غير مرتبط", ""],
	}),
);
function account(r) {
	if (r.account === null) return "unlinked";
	return r.account?.enabled === 1 ? "enabled" : r.account?.enabled === 0 ? "disabled" : "";
}
const value = (v) => (v ? "<bdi>" + esc(v) + "</bdi>" : t(unknown));
const stateText = (k) => (states.has(k) ? t(states.get(k)[0]) : esc(k || t(unknown)));
const pill = (k) => `<span class="pill ${states.get(k)?.[1] || ""}">${stateText(k)}</span>`;
const avatar = (r) =>
	`<span aria-hidden="true" class="avatar ${["orange", "blue", "purple", "green", "red"][r.i % 5]}">${esc(
		(r.employee_name || r.name)
			.trim()
			.split(/\s+/)
			.slice(0, 2)
			.map((s) => Array.from(s)[0])
			.join(""),
	)}</span>`;
data.forEach((r, i) => (r.i = i));
const rows = () => (users() ? data.filter((r) => r.account) : data);
const filterValue = (r, k) => (k === "account" ? account(r) : r[k] || "");
function select(k, label) {
	const options = [...new Set(rows().map((r) => filterValue(r, k)))].sort();
	return (
		`<select id="${k}" aria-label="${t(labels[k])}"><option value="">${t(label)}</option>` +
		options
			.map(
				(v) =>
					`<option value="=${esc(v)}" ${filters[k] === "=" + v ? "selected" : ""}>${["account", "status"].includes(k) ? stateText(v) : esc(v || t(unknown))}</option>`,
			)
			.join("") +
		"</select>"
	);
}
function destination(key, style = "flat") {
	const directory = ["employees", "users"].includes(key);
	const href = "?locale=" + (ar ? "ar" : "en") + (directory ? "#" + key : "&view=" + key);
	return `<a class="destination ${style}" href="${href}">${t(labels[key])}</a>`;
}
function administration() {
	return (
		title(
			labels.administration,
			"Personnel and linked system accounts|الموظفون وحسابات النظام المرتبطة",
		) +
		'<div class="grid">' +
		panel("Read only|للقراءة فقط", destination("employees") + destination("users")) +
		panel(
			"Fictional previews only|معاينات وهمية فقط",
			destination("wizard") + destination("lifecycle") + destination("review"),
		) +
		'</div><a class="destination flat" href="/app">' +
		t("Back to Desk|العودة إلى المكتب") +
		"</a>"
	);
}
function directory() {
	const stats = users()
		? [
				["shield", "orange", "Linked accounts|الحسابات المرتبطة", rows().length],
				[
					"user",
					"green",
					states.get("enabled")[0],
					rows().filter((r) => account(r) === "enabled").length,
				],
				[
					"exit",
					"red",
					states.get("disabled")[0],
					rows().filter((r) => account(r) === "disabled").length,
				],
				[
					"people",
					"purple",
					"Without account|بلا حساب",
					data.filter((r) => r.account === null).length,
				],
			]
		: [
				["people", "orange", "Total employees|إجمالي الموظفين", data.length],
				...["Active", "Inactive", "Suspended", "Left"].map((k, i) => [
					["user", "clock", "exit", "people"][i],
					states.get(k)[1],
					states.get(k)[0],
					data.filter((r) => r.status === k).length,
				]),
			];
	return (
		title(
			labels[users() ? "users" : "employees"],
			users()
				? "Visible system accounts linked to employees.|حسابات النظام المتاحة المرتبطة بالموظفين."
				: "Browse employee profiles and linked accounts.|تصفح ملفات الموظفين والحسابات المرتبطة.",
			destination(users() ? "lifecycle" : "wizard", "primary"),
		) +
		'<div class="stats">' +
		stats
			.map(
				([k, c, l, v]) =>
					`<div class="box stat"><span class="tile ${c}">${icon(k)}</span><div><small>${t(l)}</small><strong>${v}</strong></div></div>`,
			)
			.join("") +
		"</div>" +
		`<section class="box"><div class="tools"><div class="search">${icon("search")}<input id="search" type="search" aria-label="${t("Search|بحث")}" placeholder="${t("Search by name, ID or email|بحث بالاسم أو الرقم أو البريد")}" value="${esc(query)}"></div>
 ${select("branch", "All branches|كل الفروع")}${select("designation", "All jobs|كل الوظائف")}
 ${select("status", "All employment states|كل حالات التوظيف")}${select("account", "All accounts|كل الحسابات")}
 ${btn("reset", t("Reset|إعادة ضبط"), "flat")}</div><div id="results" aria-live="polite"></div></section>`
	);
}
function results() {
	const visible = rows().filter(
		(r) =>
			Object.entries(filters).every(([k, v]) => !v || v === "=" + filterValue(r, k)) &&
			[r.name, r.employee_name, r.account?.name, r.account?.username]
				.join(" ")
				.toLowerCase()
				.includes(query.trim().toLowerCase()),
	);
	const headers = [
		users() ? "User account|حساب المستخدم" : "Employee|الموظف",
		users() ? labels.profile : labels.designation,
		labels.branch,
		...(users() ? [labels.account, labels.status] : [labels.status, labels.account]),
		labels.readiness,
	];
	const size = 6,
		n = Math.ceil(visible.length / size);
	const pageButton = (i, html, label) =>
		btn(
			"p" + i,
			html,
			i === offset ? "on" : "",
			`aria-label="${label}" ${i < 0 || i >= n ? "disabled" : ""}`,
		);
	document.querySelector("#results").innerHTML = !n
		? `<div class="empty">${t(rows().length ? "No matches. Try another search or reset the filters.|لا توجد نتائج. غيّر البحث أو أعد ضبط الفلاتر." : "No visible records.|لا توجد سجلات متاحة.")}</div>`
		: "<table><thead><tr>" +
			headers.map((l) => "<th>" + t(l) + "</th>").join("") +
			`<th aria-label="${t(labels.details)}"></th></tr></thead><tbody>` +
			visible
				.slice(offset * size, offset * size + size)
				.map((r) => {
					const person =
						avatar(r) +
						"<span>" +
						value(r.employee_name) +
						"<small>" +
						value(r.name) +
						"</small>" +
						(users()
							? "<small>" +
								value(r.account.username) +
								" · " +
								value(r.account.name) +
								"</small><small>" +
								t(labels.designation) +
								" · " +
								value(r.designation) +
								"</small>"
							: "") +
						"</span>";
					const values = [
						users() ? t(unknown) : value(r.designation),
						"<span>" +
							value(r.branch) +
							"<small>" +
							value(r.company) +
							"</small></span>",
						...(users()
							? [pill(account(r)), pill(r.status)]
							: [pill(r.status), pill(account(r))]),
						t(unknown),
					];
					return `<tr><td>${btn("open" + r.i, person, "person flat")}</td>${values.map((v, i) => `<td data-label="${t(headers[i + 1])}">${v}</td>`).join("")}<td>${btn("open" + r.i, icon("next"), "flat chev", 'aria-label="' + t(labels.details) + " " + esc(r.name) + '"')}</td></tr>`;
				})
				.join("") +
			`</tbody></table><footer><span><bdi>${offset * size + 1}–${Math.min(visible.length, (offset + 1) * size)}</bdi> ${t("of|من")} ${visible.length}</span><div class="row">${pageButton(offset - 1, icon("prev"), t("Previous|السابق"))}${Array.from(
				{ length: Math.min(n, 3) },
				(_, j) => {
					const i = Math.max(0, Math.min(n - 3, offset - 1)) + j;
					return pageButton(i, i + 1, i + 1);
				},
			).join("")}${pageButton(offset + 1, icon("next"), t("Next|التالي"))}</div></footer>`;
}
function details(r) {
	return (
		btn("back", icon("prev") + t(labels[users() ? "users" : "employees"]), "flat back") +
		title(labels.details, "Read only|للقراءة فقط", destination("review", "primary")) +
		`<div class="box row summary">${avatar(r)}<div class="grow"><h2>${value(r.employee_name)}</h2><p>${value(r.name)} · ${value(r.designation)}</p></div></div>` +
		'<div class="grid">' +
		panel(
			"Employment details|بيانات التوظيف",
			fields([
				[labels.status, pill(r.status)],
				[labels.designation, value(r.designation)],
				["Company|الشركة", value(r.company)],
				[labels.branch, value(r.branch)],
				[labels.readiness, t(unknown)],
				["Warehouse|المخزن", t(unknown)],
				["Driver record|سجل المندوب", t(unknown)],
				["Cash drawer|درج النقدية", t(unknown)],
			]),
		) +
		panel(
			"Linked user|المستخدم المرتبط",
			fields([
				[labels.account, pill(account(r))],
				["User ID|رقم المستخدم", value(r.account?.name)],
				["Username|اسم المستخدم", value(r.account?.username)],
				[labels.profile, t(unknown)],
			]) +
				"<p>" +
				t(
					"Employment and account statuses are tracked separately.|تُعرض حالة التوظيف وحالة الحساب بشكل مستقل.",
				) +
				"</p>",
		) +
		"</div>"
	);
}
function render() {
	const current = users() ? "users" : "employees",
		page = home ? "administration" : selected ? "details" : current;
	document.documentElement.lang = ar ? "ar" : "en";
	document.documentElement.dir = ar ? "rtl" : "ltr";
	document.title = t(labels[page]) + " · Pharma ERP";
	document.querySelector("header").innerHTML =
		`<div class="wrap"><div class="row logo" dir="ltr"><svg viewBox="0 0 40 40" aria-hidden="true"><rect width="40" height="40" rx="12" fill="#ed610d"/><path d="M20 10v20M10 20h20" stroke="white" stroke-linecap="round" stroke-width="7"/></svg><span><b>Pharma</b> <b>ERP</b></span></div>
 <nav>${home ? "" : ` ${["employees", "users"].map((k, i) => btn(k, icon(["people", "shield", "exit"][i]) + t(labels[k]), current === k ? "on" : "")).join("")}`}</nav>
 <div class="row"><span class="demo">${t("Read only|للقراءة فقط")}</span>${btn("lang", icon("globe") + t("العربية|English"))}</div></div>`;
	const main = document.querySelector("main");
	if (home) {
		main.innerHTML = administration();
		return;
	}
	main.innerHTML =
		'<div class="section-nav">' +
		destination("administration") +
		(selected ? "" : destination("review")) +
		"</div>" +
		(selected ? details(selected) : directory());
	if (!selected) results();
}
function reset() {
	selected = null;
	filters = {};
	query = "";
	offset = 0;
	render();
}
window.addEventListener("hashchange", reset);
document.addEventListener("input", (e) => {
	if (e.target.id === "search") {
		query = e.target.value;
		offset = 0;
		results();
	}
});
document.addEventListener("change", (e) => {
	if (e.target.matches("select")) {
		filters[e.target.id] = e.target.value;
		offset = 0;
		results();
	}
});
document.addEventListener("click", (e) => {
	const action = e.target.closest("button")?.dataset.act;
	if (!action) return;
	if (["employees", "users"].includes(action)) {
		if (location.hash === "#" + action) reset();
		else location.hash = action;
		return;
	}
	if (action === "reset") {
		reset();
		return;
	}
	if (action === "lang") ar = !ar;
	if (action === "back") selected = null;
	if (action.startsWith("open")) selected = data[Number(action.slice(4))];
	if (/^p\d+$/.test(action)) offset = Number(action.slice(1));
	render();
	if (action === "lang") document.querySelector("[data-act=lang]").focus();
	else window.scrollTo(0, 0);
});
render();
