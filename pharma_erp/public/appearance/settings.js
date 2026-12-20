"use strict";
(() => {
	const one = (s) => document.querySelector(s);
	const form = one("form"),
		editor = one("fieldset"),
		picker = one("#picker"),
		live = one(".live .sample");
	const api = PharmaAppearance,
		lang = document.documentElement.lang;
	const tr = (en, ar) => (lang === "ar" ? ar : en);
	const factory = JSON.parse(document.body.dataset.factory);
	let saved = api.saved,
		revision = document.body.dataset.revision,
		logo = saved.logo,
		busy = false,
		dirty = false,
		sequence = 0;
	const hex = /^#[0-9a-f]{6}$/i;
	const status = (text, error = false) => {
		one("[role=status]").textContent = text;
		one("[role=status]").classList.toggle("error", error);
	};
	const unsaved = () => {
		dirty = true;
		status(tr("Unsaved changes", "تغييرات غير محفوظة"));
	};
	function values() {
		return { ...Object.fromEntries(new FormData(form)), logo };
	}
	function preview() {
		const v = values();
		for (const key of ["primary", "accent", "background"]) {
			if (hex.test(v[key])) one("#" + key).value = v[key];
			else v[key] = saved[key];
		}
		const locale = v.language === "auto" ? lang : v.language;
		const ar = locale === "ar";
		live.dir = ar ? "rtl" : "ltr";
		live.lang = locale;
		api.paint(live, v);
		live.classList.toggle("compact", v.sidebar === "collapsed");
		api.identity(live.querySelector(".sample-head"), locale, v);
		api.identity(one("#logo"), lang, v);
		live.querySelector("strong").textContent = ar ? "الرئيسية" : "Home";
		live.querySelector(".tile").textContent = ar ? "نقطة البيع" : "Pharmacy POS";
		live.querySelector(".inventory").textContent = ar ? "المخزون" : "Inventory";
		one("#remove").disabled = !logo;
		one("#choose").textContent = logo
			? tr("Replace image", "استبدال الصورة")
			: tr("Choose image", "اختيار صورة");
	}
	function load(v) {
		sequence++;
		picker.value = "";
		logo = v.logo;
		for (const [key, value] of Object.entries(v))
			if (key !== "logo") form.querySelector("[name=" + key + "]").value = value;
		preview();
	}
	load(saved);
	if (matchMedia("(min-width:1001px)").matches) one("#future").open = true;
	editor.oninput = (e) => {
		if (e.target === picker) return;
		if (e.target.dataset.for)
			form.querySelector("[name=" + e.target.dataset.for + "]").value = e.target.value.toUpperCase();
		preview();
		unsaved();
	};
	one("#choose").onclick = () => picker.click();
	one("#remove").onclick = () => {
		sequence++;
		picker.value = "";
		logo = "";
		preview();
		unsaved();
	};
	picker.onchange = async () => {
		const file = picker.files[0];
		if (!file) return;
		const id = ++sequence;
		try {
			if (
				!["image/png", "image/jpeg", "image/webp"].includes(file.type) ||
				!file.size ||
				file.size > 2097152
			)
				throw new Error();
			const url = await new Promise((resolve, reject) => {
				const reader = new FileReader();
				reader.onload = () => resolve(reader.result);
				reader.onerror = reject;
				reader.readAsDataURL(file);
			});
			const img = new Image();
			img.src = url;
			await img.decode();
			if (
				img.naturalWidth > 4096 ||
				img.naturalHeight > 4096 ||
				img.naturalWidth * img.naturalHeight > 8000000
			)
				throw new Error();
			if (id !== sequence) return;
			logo = url;
			preview();
			unsaved();
		} catch {
			if (id === sequence)
				status(
					tr(
						"Choose a valid PNG, JPEG or WebP within the size limits.",
						"اختر صورة PNG أو JPEG أو WebP صالحة ضمن الحجم المسموح."
					),
					true
				);
		} finally {
			if (id === sequence) picker.value = "";
		}
	};
	one("#preview").onclick = () => {
		const dialog = one("dialog");
		dialog.querySelector(".sample")?.remove();
		dialog.append(live.cloneNode(true));
		dialog.showModal();
	};
	one("#close").onclick = () => one("dialog").close();
	one("#cancel").onclick = () => {
		load(saved);
		dirty = false;
		status(tr("Changes discarded", "تم إلغاء التغييرات"));
	};
	one("#reset").onclick = () => {
		if (
			!confirm(
				tr(
					"Preview factory defaults and remove the logo? Select Save to apply.",
					"هل تريد معاينة الإعدادات الافتراضية وإزالة الشعار؟ اختر حفظ للتطبيق."
				)
			)
		)
			return;
		load(factory);
		unsaved();
	};
	window.addEventListener("beforeunload", (e) => {
		if (dirty || busy) {
			e.preventDefault();
			e.returnValue = "";
		}
	});
	form.onsubmit = async (e) => {
		e.preventDefault();
		if (busy) return;
		if (picker.files.length) {
			status(tr("Wait for the image preview.", "انتظر معاينة الصورة."));
			return;
		}
		const v = values();
		if (!v.name_en.trim() || !v.name_ar.trim()) {
			status(tr("Enter both display names.", "أدخل الاسمين."), true);
			return;
		}
		if (v.logo === saved.logo) v.logo = "keep";
		busy = true;
		for (const el of [editor, ...document.querySelectorAll("footer button,.preview-wrap button")])
			el.disabled = true;
		status(tr("Saving…", "جارٍ الحفظ…"));
		let result;
		try {
			const res = await fetch("/api/method/pharma_erp.appearance.save_appearance", {
				method: "POST",
				headers: {
					"Content-Type": "application/json",
					"X-Frappe-CSRF-Token": document.body.dataset.formToken,
				},
				body: JSON.stringify({ values: v, revision }),
			});
			const data = await res.json();
			if (!res.ok || !data.message?.revision) {
				status(
					data.exc_type === "TimestampMismatchError"
						? tr(
								"Changed elsewhere. Reload before editing.",
								"تم تغيير الإعدادات. أعد تحميل الصفحة."
						  )
						: tr(
								"Save failed. Check permissions, names and logo.",
								"تعذر الحفظ. تحقق من الصلاحيات والأسماء والشعار."
						  ),
					true
				);
				return;
			}
			result = data.message;
		} catch {
			status(
				tr(
					"Save could not be verified. Reload to check.",
					"تعذر تأكيد الحفظ. أعد تحميل الصفحة للتحقق."
				),
				true
			);
			return;
		} finally {
			busy = false;
			for (const el of [editor, ...document.querySelectorAll("footer button,.preview-wrap button")])
				el.disabled = false;
		}
		saved = result.values;
		try {
			localStorage.setItem("pharma-appearance-change", String(Date.now()));
		} catch { /* Desk also refreshes on focus. */ }
		revision = result.revision;
		dirty = false;
		api.paint(document.documentElement, saved);
		api.identity(one("header [data-identity]"), lang, saved);
		document.title = one("aside h2").textContent + " · " + saved["name_" + lang];
		load(saved);
		one(".warning")?.remove();
		status(tr("Saved for the organization", "تم الحفظ للمؤسسة"));
	};
})();
