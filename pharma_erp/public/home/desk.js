"use strict";
$(document).on("app_ready", () => {
	if (!frappe.boot.pharma_home_enabled) return;
	const brand = document.createElement("a");
	const home = document.createElement("a");
	brand.id = "pharma-home-brand";
	home.id = "pharma-home-return";
	home.className = "btn btn-default btn-sm mx-1";
	let original, header, pending;

	function locale() {
		try {
			const saved = sessionStorage.getItem("pharma-home-locale");
			if (saved === "en" || saved === "ar") return saved;
		} catch {
			/* Storage is optional. */
		}
		return frappe.boot.lang === "ar" ? "ar" : "en";
	}

	function restore() {
		if (brand.isConnected) brand.replaceWith(original);
		home.remove();
	}

	function render() {
		const path = location.pathname.replace(/\/$/, "");
		if (!header?.paths.includes(path)) return restore();
		if (!brand.isConnected) {
			original = document.querySelector(".navbar .navbar-brand");
			if (!original) return;
			original.replaceWith(brand, home);
		}
		const lang = locale();
		brand.href = home.href = "/pharma-home?locale=" + lang;
		brand.lang = home.lang = lang;
		brand.dir = home.dir = lang === "ar" ? "rtl" : "ltr";
		home.textContent = lang === "ar" ? "الرئيسية" : "Home";
		PharmaAppearance.paint(brand, header.brand);
		PharmaAppearance.identity(brand, lang, header.brand);
		brand.setAttribute("aria-label", brand.title);
	}

	// Read Home's visible destinations once per Desk load. Always render the current route,
	// including when a router change occurred while the request was in flight.
	async function refresh() {
		pending?.abort();
		const request = new AbortController();
		pending = request;
		try {
			const response = await fetch("/pharma-home?desk_header=1", {
				cache: "no-store",
				signal: request.signal,
				redirect: "error",
			});
			if (!response.ok) throw new Error();
			const doc = new DOMParser().parseFromString(await response.text(), "text/html");
			const data = JSON.parse(doc.querySelector('meta[name="pharma-desk"]').content);
			if (request !== pending) return;
			header = data;
			render();
		} catch {
			if (request !== pending) return;
			header = null;
			restore();
		}
	}

	frappe.router.on("change", () => requestAnimationFrame(render));
	window.addEventListener("storage", (event) => {
		if (event.key === "pharma-appearance-change") refresh();
	});
	window.addEventListener("focus", refresh);
	window.addEventListener("pageshow", (event) => {
		if (event.persisted) refresh();
	});
	refresh();
});
