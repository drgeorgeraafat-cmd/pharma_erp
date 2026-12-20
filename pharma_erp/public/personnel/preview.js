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
// R2 sample records only. This response never includes the directory projection.
let ar = document.body.lang === "ar",
	page = document.body.dataset.view,
	selected = 4,
	step = 0,
	draft = {},
	checks = {};
document.body.removeAttribute("lang");
const t = (s) => s.split("|")[+ar] ?? s.split("|")[0];
const esc = (s) =>
	String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const jobs = [
	"Pharmacist|صيدلي",
	"Branch manager|مدير فرع",
	"Cashier|أمين صندوق",
	"Delivery driver|مندوب توصيل",
	"Stock clerk|أمين مخزن",
];
const branches = ["Palm Square|ميدان النخيل", "Lake View|البحيرة", "Orchid Park|حديقة الأوركيد"];
const employment = [
	"Active|على رأس العمل",
	"On leave|في إجازة",
	"Offboarding|إنهاء الخدمة",
	"Former|سابق",
];
const accounts = ["Enabled|مفعّل", "Disabled|معطّل", "Unlinked|غير مرتبط"];
const data = [
	["Lina Kareem|لينا كريم", 0, 0, 0, 0],
	["Omar Adel|عمر عادل", 1, 1, 0, 0],
	["Salma Nabil|سلمى نبيل", 2, 2, 1, 0],
	["Youssef Hani|يوسف هاني", 3, 0, 0, 2],
	["Mariam Fares|مريم فارس", 0, 1, 2, 1],
	["Adam Sami|آدم سامي", 4, 2, 0, 0],
	["Dina Tarek|دينا طارق", 0, 2, 0, 0],
	["Ziad Nour|زياد نور", 2, 1, 3, 1],
	["Rana Ali|رنا علي", 1, 0, 0, 0],
	["Malek Rami|مالك رامي", 3, 2, 1, 1],
	["Hala Amr|هالة عمرو", 4, 1, 0, 2],
	["Nader Badr|نادر بدر", 2, 0, 0, 0],
].map(([name, job, branch, emp, acc, readyLabel], i) => ({
	i,
	name,
	job,
	branch,
	emp,
	acc,
	id: "EMP-" + (1041 + i),
	email:
		acc === 2 ? "" : name.split("|")[0].toLowerCase().replace(" ", ".") + "@example.invalid",
}));
const labels = {
	lifecycle: "Account lifecycle|دورة حياة الحساب",
	employees: "Employees|الموظفون",
	users: "Users|المستخدمون",
	review: "Offboarding|إنهاء الخدمة",
	details: "Employee details|تفاصيل الموظف",
	wizard: "New employee|موظف جديد",
};
const job = "Job profile|الملف الوظيفي",
	branch = "Branch|الفرع",
	warehouse = "Warehouse|المخزن",
	emp = "Employment|حالة التوظيف",
	acc = "Account|حالة الحساب",
	company = "Demo Pharmacy Co.|شركة الصيدلية التجريبية";
const pill = (v, a = false) =>
	`<span class="pill ${(a ? ["blue", "red", ""] : ["green", "purple", "orange", ""])[v]}">${t((a ? accounts : employment)[v])}</span>`;
const avatar = (r) =>
	`<span class="avatar ${["orange", "blue", "purple", "green", "red"][r.i % 5]}">${t(r.name)
		.split(" ")
		.map((n) => n[0])
		.join(ar ? " " : "")}</span>`;
const btn = (act, html, cls = "", extra = "") =>
	`<button class="${cls}" data-act="${act}" ${extra}>${html}</button>`;
const option = (val, label, current) =>
	`<option value="${val}" ${String(val) === String(current) ? "selected" : ""}>${t(label)}</option>`;
const select = (key, label, items, current, all = false) =>
	`<select id="${key}" aria-label="${t(label)}">${all ? option("", label, current) : ""}${items.map((v, i) => option(i, v, current)).join("")}</select>`;
const title = (heading, sub, action = "") =>
	`<div class="title"><div><h1>${t(heading)}</h1><p>${t(sub)}</p></div>${action}</div>`;
const back = () =>
	page === "details" ? btn("review", icon("prev") + t(labels.review), "flat back") : "";
const fields = (list) =>
	`<div class="fields">${list.map(([l, v]) => `<div><small>${t(l)}</small>${v}</div>`).join("")}</div>`;
const panel = (name, html) => `<section class="panel box"><h2>${t(name)}</h2>${html}</section>`;
function summary(r, action) {
	return `<div class="box row summary">${avatar(r)}<div class="grow"><h2>${t(r.name)}</h2><p>${r.id} · ${t(jobs[r.job])}</p></div>${action}</div>`;
}
const storeName = (b, w) => t(branches[b]) + " · " + t(["Main|رئيسي", "Reserve|احتياطي"][w]);
const extra = (j) =>
	j === 3
		? ["Driver record|سجل المندوب", "DRV-"]
		: j === 2
			? ["Cash drawer|درج النقدية", "POS-"]
			: null;
function details(r) {
	const link = extra(r.job);
	return (
		back() +
		title(labels.details, "Fictional employee record|سجل موظف تجريبي") +
		summary(
			r,
			btn("review", t("Review offboarding|مراجعة إنهاء الخدمة") + icon("next"), "primary"),
		) +
		'<div class="grid">' +
		panel(
			"Employment details|بيانات التوظيف",
			fields([
				[emp, pill(r.emp)],
				[job, t(jobs[r.job])],
				["Company|الشركة", t(company)],
				[branch, t(branches[r.branch])],
				[readyLabel, readiness(r)],
				...(needsWarehouse(r.job) ? [[warehouse, storeName(r.branch, 0)]] : []),
				...(link ? [[link[0], link[1] + (30 + r.i)]] : []),
			]),
		) +
		panel(
			"Linked user|المستخدم المرتبط",
			fields([
				[acc, pill(r.acc, true)],
				["User ID|رقم المستخدم", r.email ? "USR-" + (201 + r.i) : "—"],
				[loginLabel, username(r) || "—"],
				[emailLabel, "<bdi>" + (r.email || "—") + "</bdi>"],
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
const loginLabel = "Daily username|اسم المستخدم اليومي",
	emailLabel = "Managed recovery email|البريد المُدار للاسترداد";
const username = (r) => (r.email ? "demo" + (201 + r.i) : "");
const readyLabel = "Workplace readiness|جاهزية موقع العمل";
const needsWarehouse = (j) => [0, 1, 4].includes(j);
const badge = (l, c = "orange") => `<span class="pill ${c}">${t(l)}</span>`;
function readiness(r) {
	if (r.emp === 3) return badge("Historical|سابق", "");
	if (r.emp === 2) return badge("Handover|تسليم");
	if (r.emp === 1) return badge("Review return|مراجعة العودة");
	if (!r.email) return badge("Link pending|بانتظار الربط");
	return badge("Ready|جاهز", "green");
}
const actions = [
	"Review readiness|مراجعة الجاهزية",
	"Invite / setup|دعوة وإعداد",
	"Reset access|استعادة الدخول",
	"Suspend access now|تعليق الدخول فورًا",
	"Terminate employment|إنهاء التوظيف",
	"Reactivate access|إعادة تفعيل الدخول",
	"Rehire employee|إعادة التوظيف",
];
const effects = [
	"Review the profile, workplace and account before any change.|راجع الملف وموقع العمل والحساب قبل أي تغيير.",
	"Check the managed address before setup. No invitation sent.|راجع البريد المُدار قبل الإعداد. لم تُرسل أي دعوة.",
	"Review recovery through managed email. No reset sent.|راجع الاسترداد بالبريد المُدار. لم يُرسل أي طلب.",
	"Immediate suspension can precede settlement. Review sessions and keys separately. Employment stays unchanged.|يمكن تعليق الدخول فورًا قبل التسوية. راجع الجلسات والمفاتيح بشكل منفصل. لا يتغير التوظيف.",
	"Review the end date and handover. Access is a separate decision. Keep transaction history.|راجع تاريخ الانتهاء والتسليم. الدخول قرار مستقل. يُحفظ سجل المعاملات.",
	"Review employment, login and workplace scope before restoring access.|راجع التوظيف والحساب ونطاق العمل قبل إعادة الدخول.",
	"Review the former record and new assignment. Rehire does not restore access automatically.|راجع السجل السابق والتكليف الجديد. العودة لا تفعّل الحساب تلقائيًا.",
];
let userIndex = 0,
	mode = 0;
function lifecycle(r) {
	const warning =
		!r.email && [1, 2, 3, 5].includes(mode)
			? "No linked account|لا يوجد حساب مرتبط"
			: mode === 3 && r.acc === 1
				? "Already disabled|الحساب معطّل بالفعل"
				: mode === 5 && (r.acc !== 1 || r.emp !== 0)
					? "Review status first|راجع الحالة أولًا"
					: mode === 6 && r.emp !== 3
						? "No former status|الموظف ليس سابقًا"
						: "";
	return `<div class="life"><label>${t("Action preview|معاينة الإجراء")}${select("mode", "Action preview|معاينة الإجراء", actions, mode)}</label>
 <p>${t(effects[mode])}</p>${warning ? badge(warning) : ""}<small>${t("Illustration only. No action is performed.|للتوضيح فقط. لا يُنفّذ أي إجراء.")}</small></div>`;
}
function userPreview() {
	const r = data[userIndex],
		users = data.filter((u) => u.email);
	return (
		'<div class="preview">' +
		panel(
			"Account & employment previews|معاينة الحساب والتوظيف",
			`<div class="fields"><label>${t("Linked user|المستخدم المرتبط")}${select(
				"target",
				"Linked user|المستخدم المرتبط",
				users.map((u) => u.name),
				users.indexOf(r),
			)}</label>
 <div>${t(jobs[r.job])} · ${t(branches[r.branch])}<div class="row">${pill(r.emp)}${pill(r.acc, true)}${readiness(r)}</div></div></div>` +
				lifecycle(r),
		) +
		"</div>"
	);
}
const tasks = [
	"Delivery custody and collections|عهد التوصيل والتحصيلات",
	"Open shifts and cash drawers|الورديات المفتوحة وأدراج النقدية",
	"Unfinished drafts|المسودات غير المكتملة",
	"Outstanding settlements|التسويات المعلقة",
	"Responsibility handover and history review|تسليم المسؤوليات ومراجعة السجل",
];
function review(r) {
	const done = (checks[r.i] ??= new Set());
	return (
		title(
			"Employment status & offboarding review|حالة التوظيف ومراجعة إنهاء الخدمة",
			"Preview a handover without changing employment or access.|معاينة التسليم دون تغيير التوظيف أو الدخول.",
		) +
		summary(
			r,
			select(
				"employee",
				"Employee|الموظف",
				data.map((r) => r.name),
				r.i,
			),
		) +
		'<div class="grid">' +
		panel(
			"Access & employment|الدخول والتوظيف",
			fields([
				[emp, pill(r.emp)],
				[acc, pill(r.acc, true)],
				[branch, t(branches[r.branch])],
				[readyLabel, readiness(r)],
			]) +
				lifecycle(r) +
				'<div class="notice">' +
				t(
					"Urgent suspension can proceed while handover remains open. No sessions or keys are changed here.|يمكن تعليق الدخول فورًا قبل إتمام التسليم. لا تتغير الجلسات أو المفاتيح هنا.",
				) +
				"</div><br>" +
				btn("open" + r.i, t(labels.details) + icon("next")),
		) +
		panel(
			"Operational handover|التسليم التشغيلي",
			"<p>" +
				t("Authorized manager · Dalia Samir|المديرة المفوضة · داليا سمير") +
				"</p>" +
				tasks
					.map(
						(l, i) =>
							`<label class="check"><input type="checkbox" value="${i}" ${done.has(i) ? "checked" : ""}><span class="grow">${t(l)}</span><span id="state${i}">${mark(done.has(i))}</span></label>`,
					)
					.join("") +
				`<p aria-live="polite" id="count"><bdi dir="ltr">${done.size} / 5</bdi> ${t("reviewed|تمت مراجعتها")}</p><div class="notice">${t("Marks indicate review only. No reassignment, posting or deletion. History stays intact. Refresh to clear marks.|التحديد للمراجعة فقط. لا نقل للمسؤوليات أو ترحيل أو حذف. يبقى السجل محفوظًا. أعد تحميل الصفحة لمسح العلامات.")}</div>`,
		) +
		"</div>"
	);
}
const mark = (checked) =>
	checked ? badge("Reviewed|تمت المراجعة", "green") : badge("Outstanding|معلّق");
const names = {
	source: "Employee record|سجل الموظف",
	full: "Full name|الاسم الكامل",
	first: "First name|الاسم الأول",
	code: "Employee ID|رقم الموظف",
	gender: "Gender|النوع",
	dob: "Date of birth|تاريخ الميلاد",
	joined: "Joining date|تاريخ التعيين",
	phone: "Operational phone|هاتف العمل",
	emp,
	company: "Company|الشركة",
	job: "Primary approved profile|الملف المعتمد الأساسي",
	branch: "Default branch|الفرع الافتراضي",
	site: "Default workplace|موقع العمل الافتراضي",
	scope: "Authorized workplaces|مواقع العمل المصرّح بها",
	wh: "Default warehouse|المخزن الافتراضي",
	stores: "Authorized warehouses|المخازن المصرّح بها",
	role: "Additional role proposal|دور إضافي مقترح",
	exception: "Individual exception|استثناء فردي",
	account: "Account choice|خيار الحساب",
	login: loginLabel,
	mail: emailLabel,
	existing: "Find existing employee|اختيار موظف موجود",
	linked: "Existing login|حساب موجود",
	setup: "Setup preview|معاينة الإعداد",
};
const none = "None|لا يوجد",
	missing = "Missing|ناقص",
	choose = "Choose a record|اختر سجلًا";
const spare = ["demo501", "demo502"];
const lists = {
	source: ["Start new|بدء سجل جديد", "Find existing|البحث عن سجل موجود"],
	existing: [
		choose,
		...data.map(
			(r) => r.id + " · " + r.name.split("|")[0] + "|" + r.id + " · " + r.name.split("|")[1],
		),
	],
	gender: ["Select gender|اختر النوع", "Female|أنثى", "Male|ذكر"],
	emp: employment,
	company: [company],
	job: jobs,
	branch: branches,
	role: [none, "Stock reviewer|مراجع مخزون", "Cash settlement approver|معتمد التسويات النقدية"],
	exception: [
		none,
		"Extra workplace review|مراجعة موقع إضافي",
		"Settlement exclusion|استثناء من التسويات",
	],
	account: [
		"Create login|إنشاء حساب",
		"Employee only|موظف فقط",
		"Link existing login|ربط حساب موجود",
	],
	linked: [choose, ...spare],
	setup: ["Invite and set up|دعوة وإعداد", "Review recovery reset|مراجعة استعادة الدخول"],
};
function fresh() {
	return {
		source: 0,
		existing: 0,
		full: "Noura Sameh",
		first: "Noura",
		code: "EMP-1053",
		gender: 1,
		dob: "1996-03-12",
		joined: "2026-12-01",
		emp: 0,
		phone: "+1 202 555 0116",
		company: 0,
		job: 0,
		branch: 0,
		site: 0,
		scope: 0,
		wh: 0,
		stores: 0,
		role: 0,
		exception: 0,
		link: 0,
		account: 0,
		linked: 0,
		login: "demo213",
		mail: "noura.sameh@example.invalid",
		setup: 0,
	};
}
function reuse(index) {
	const r = data[index - 1];
	draft = {
		...fresh(),
		source: 1,
		existing: index,
		first: "",
		full: "",
		code: "",
		gender: 0,
		dob: "",
		joined: "",
		phone: "",
		account: 1,
		login: "",
		mail: "",
	};
	if (r)
		Object.assign(draft, {
			full: t(r.name),
			first: t(r.name).split(" ")[0],
			code: r.id,
			emp: r.emp,
			job: r.job,
			branch: r.branch,
		});
}
const required = (k) => !["role", "exception", "full"].includes(k);
function field(k, items = lists[k], label = names[k]) {
	const v = draft[k],
		type = ["dob", "joined"].includes(k) ? "date" : "text";
	const absent =
		required(k) &&
		(items ? ["gender", "existing", "linked", "link"].includes(k) && !v : !v.trim());
	const control = items
		? select(k, label, items, v)
		: `<input id="${k}" type="${type}" autocomplete="off" maxlength="64" value="${esc(v)}" ${k === "code" && draft.source ? "readonly" : ""}>`;
	return `<label><span>${t(label)}${required(k) ? " *" : ""}</span>${control}<small class="error" ${absent ? "" : "hidden"}>${t(missing)}</small></label>`;
}
const form = (html) => '<div class="fields">' + html + "</div>";
const boxNote = (html) => '<div class="notice">' + html + "</div>";
const value = (v) => (v.trim() ? "<bdi>" + esc(v) + "</bdi>" : badge(missing, "red"));
function identity(reviewing) {
	const d = draft,
		r = data[d.existing - 1];
	const keys = ["first", "full", "code", "gender", "dob", "joined", "emp", "phone"];
	const source = d.source
		? r
			? t("Selected employee|الموظف المختار") +
				" · " +
				t(lists.existing[d.existing]) +
				" · " +
				t(accounts[r.acc])
			: t(choose)
		: t(lists.source[0]);
	if (reviewing)
		return fields([
			[names.source, source],
			...keys.map((k) => [
				names[k],
				k === "gender" && !d.gender
					? badge(missing, "red")
					: lists[k]
						? t(lists[k][d[k]])
						: k === "full" && !d.full.trim()
							? "—"
							: value(d[k]),
			]),
		]);
	return (
		form(field("source") + (d.source ? field("existing") : "")) +
		(d.source ? boxNote(source) : "") +
		(d.source && !r ? "" : form(keys.map((k) => field(k)).join("")))
	);
}
function assignment(reviewing) {
	const d = draft,
		b = t(branches[d.branch]),
		special = extra(d.job);
	const sites = [b + " · " + t("Counter|الكاونتر"), b + " · " + t("Operations|التشغيل")];
	const stores = [storeName(d.branch, 0), storeName(d.branch, 1)];
	const options = {
		site: sites,
		scope: [sites[d.site], b + " · " + t("Counter + Operations|الكاونتر والتشغيل")],
		wh: stores,
		stores: [stores[d.wh], b + " · " + t("Main + Reserve|رئيسي واحتياطي")],
	};
	const keys = ["company", "job", "branch", "site", "scope"];
	if (needsWarehouse(d.job)) keys.push("wh", "stores");
	if (special) {
		keys.push("link");
		options.link = [choose, ...[1, 2].map((n) => special[1] + "DEMO-" + (d.branch + 1) + n)];
	}
	keys.push("role", "exception");
	const label = (k) => (k === "link" ? special[0] : names[k]);
	const conflict = d.role === 2 && (d.job === 2 || d.exception === 2);
	const pending = d.role || d.exception || d.scope || (needsWarehouse(d.job) && d.stores);
	const info = [
		special && !d.link
			? badge("Incomplete link|رابط غير مكتمل", "red")
			: badge("Workplace selected|تم تحديد الموقع", "green"),
		conflict ? badge("Settlement conflict|تعارض التسويات", "red") : "",
		pending ? badge("Owner review pending|بانتظار مراجعة المالك") : "",
	].join(" ");
	const body = reviewing
		? fields(
				keys.map((k) => [
					label(k),
					k === "link" && !d.link
						? badge(missing, "red")
						: t((options[k] || lists[k])[d[k]]),
				]),
			)
		: form(keys.map((k) => field(k, options[k] || lists[k], label(k))).join(""));
	return (
		body +
		'<div class="scope">' +
		info +
		"</div><p>" +
		t(
			"Proposed scope only. Additional roles and exceptions do not grant permissions.|نطاق مقترح فقط. لا تمنح الأدوار الإضافية والاستثناءات أي صلاحيات.",
		) +
		"</p>"
	);
}
const sampleMail = (mail) => /^[a-z0-9._+-]+@[a-z0-9.-]+\.invalid$/i.test(mail);
function accountPreview(reviewing) {
	const d = draft,
		r = data[d.existing - 1],
		existing = d.account === 2;
	// Both steps use the selected employee's existing link exclusively.
	if (r?.email)
		return fields([
			[names.account, t("Keep current login|الاحتفاظ بحساب الدخول الحالي")],
			["Employee|الموظف", value(r.id)],
			[loginLabel, value(username(r))],
			[emailLabel, value(r.email)],
		]);
	let html = reviewing
		? fields([[names.account, t(lists.account[d.account])]])
		: form(field("account") + (existing ? field("linked") : ""));
	if (d.account === 1)
		return html + "<p>" + t("No new login or link.|لا إنشاء أو ربط لحساب.") + "</p>";
	const login = existing ? spare[d.linked - 1] || "" : d.login;
	const mail = existing ? (login ? login + "@example.invalid" : "") : d.mail;
	if (existing || reviewing)
		html += fields([
			[loginLabel, value(login)],
			[emailLabel, value(mail)],
		]);
	else html += form(field("login") + field("mail"));
	if (existing)
		html += boxNote(
			login
				? t("Selected link|الربط المختار") + " · " + esc(d.code) + " ↔ " + login
				: t("Select a login to preview the link.|اختر حسابًا لمعاينة الربط."),
		);
	if (!existing)
		html +=
			'<div id="mailHint" class="notice" ' +
			(sampleMail(mail) ? "hidden" : "") +
			">" +
			t("Use a fictional .invalid email address.|استخدم بريدًا وهميًا ينتهي بـ ‎.invalid") +
			"</div>";
	return (
		html +
		(reviewing ? fields([[names.setup, t(lists.setup[d.setup])]]) : form(field("setup"))) +
		"<p>" +
		t(
			"Managed email is for recovery. No invitation, setup or reset is sent.|البريد المُدار للاسترداد. لا تُرسل دعوة أو رسالة إعداد أو استعادة.",
		) +
		"</p>"
	);
}
function wizard() {
	const steps = ["Identity|الهوية", "Assignment|التعيين", "Account|الحساب", "Review|المراجعة"];
	const sections = [identity, assignment, accountPreview];
	const content =
		step === 3
			? sections.map((part, i) => "<h3>" + t(steps[i]) + "</h3>" + part(true)).join("")
			: sections[step](false);
	return (
		'<div class="wizard">' +
		back() +
		title(
			labels.wizard,
			"Fictional values only. * Required · Other fields optional.|بيانات وهمية فقط. * مطلوب · باقي الحقول اختيارية.",
		) +
		'<div class="steps">' +
		steps
			.map(
				(l, i) =>
					`<div class="row ${i <= step ? "active" : ""}"><span class="num">${i + 1}</span>${t(l)}</div>`,
			)
			.join("<i></i>") +
		"</div>" +
		panel(
			[
				"Employee information|بيانات الموظف",
				"Job and location|الوظيفة والموقع",
				"User account preview|معاينة حساب المستخدم",
				"Review employee preview|مراجعة بيانات الموظف",
			][step],
			content +
				boxNote(
					t(
						"Preview only. Nothing is saved, verified or activated.|معاينة فقط. لا يتم حفظ البيانات أو التحقق منها أو تفعيلها.",
					),
				) +
				'<div class="actions">' +
				btn("cancel", t("Cancel|إلغاء"), "flat") +
				(step ? btn("back", t("Back|السابق")) : "") +
				btn(
					step === 3 ? "finish" : "next",
					t(step === 3 ? "Finish preview|إنهاء المعاينة" : "Continue|متابعة") +
						icon("next"),
					"primary",
					step === 0 && draft.source && !draft.existing ? "disabled" : "",
				) +
				"</div>",
		) +
		"</div>"
	);
}

const menu = () =>
	`<a class="destination flat" href="?view=administration&locale=${ar ? "ar" : "en"}">${icon("prev")}${t("System Administration|إدارة النظام")}</a>`;
function render() {
	document.documentElement.lang = ar ? "ar" : "en";
	document.documentElement.dir = ar ? "rtl" : "ltr";
	const preview = t("Fictional preview|معاينة وهمية");
	const locale = ar ? "ar" : "en";
	const label = labels[document.body.dataset.view];
	document.title = [preview, t(label), PharmaAppearance.name(locale)].join(" · ");
	document.querySelector("header").innerHTML =
		`<div class="wrap"><div class="row logo" data-identity></div>

 ${menu()}${btn("lang", icon("globe") + t("العربية|English"))}</div>`;
	PharmaAppearance.identity(document.querySelector("header [data-identity]"), locale);
	const content =
		page === "wizard"
			? wizard()
			: page === "review"
				? review(data[selected])
				: page === "details"
					? details(data[selected])
					: userPreview();
	document.querySelector("main").innerHTML =
		'<div class="notice"><strong>' +
		preview +
		"</strong> · " +
		t(
			"Sample records only. Nothing is saved or changed.|سجلات وهمية فقط. لا يتم حفظ أي تغييرات.",
		) +
		"</div>" +
		content;
}
document.addEventListener("click", (e) => {
	const a = e.target.closest("button")?.dataset.act;
	if (!a) return;
	if (a === "lang") ar = !ar;
	else if (a === "next") step++;
	else if (a === "back") step--;
	else if (a === "review") {
		page = "review";
		mode = 0;
	} else if (a.startsWith("open")) page = "details";
	else if (["cancel", "finish"].includes(a)) {
		draft = {};
		location.replace("?locale=" + (ar ? "ar" : "en") + "#employees");
		return;
	}
	render();
	if (a === "lang") document.querySelector("[data-act=lang]").focus();
	else window.scrollTo(0, 0);
});
document.addEventListener("input", ({ target: x }) => {
	if (page === "wizard" && x.tagName === "INPUT") {
		draft[x.id] = x.value;
		if (x.id === "mail") document.querySelector("#mailHint").hidden = sampleMail(x.value);
		x.nextElementSibling.hidden = !required(x.id) || !!x.value.trim();
	}
});
document.addEventListener("change", ({ target: x }) => {
	const k = x.id,
		v = +x.value;
	if (x.type === "checkbox") {
		const done = checks[selected];
		done[x.checked ? "add" : "delete"](v);
		document.querySelector("#state" + v).innerHTML = mark(x.checked);
		document.querySelector("#count bdi").textContent = done.size + " / 5";
	} else if (x.tagName === "SELECT") {
		if (k === "mode") mode = v;
		else if (k === "target") {
			userIndex = data.filter((r) => r.email)[v].i;
			mode = 0;
		} else if (k === "employee") {
			selected = v;
			mode = 0;
		} else if (page === "wizard") {
			if (k === "source") {
				if (v) reuse(0);
				else draft = fresh();
			} else if (k === "existing") reuse(v);
			else {
				draft[k] = v;
				if (["job", "branch"].includes(k)) draft.link = 0;
			}
		}
		render();
		const control = document.getElementById(k);
		control.focus({ preventScroll: true });
		control.scrollIntoView({ block: "nearest" });
	}
});
if (page === "wizard") draft = fresh();
render();
