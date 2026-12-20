"use strict";
(() => {
	const one = (selector) => document.querySelector(selector);
	const drawer = one("#sidebar");
	const open = one("#open");
	const media = matchMedia("(max-width:1080px)");
	const input = one("input");
	const cards = Array.from(document.querySelectorAll(".cards section"));

	function toggle(show) {
		drawer.classList.toggle("open", show);
		open.setAttribute("aria-expanded", String(show));
		one(".shade").hidden = !show;
		one("main").inert = one("header").inert = show;
		if (show) one("#close").focus();
		else if (media.matches) open.focus();
	}
	open.onclick = () => toggle(true);
	one(".shade").onclick = one("#close").onclick = () => toggle(false);
	media.addEventListener("change", () => toggle(false));
	function highlight() {
		for (const link of drawer.querySelectorAll('a[href^="#"]')) {
			if (link.hash === (location.hash || "#top")) link.setAttribute("aria-current", "location");
			else link.removeAttribute("aria-current");
		}
	}
	window.addEventListener("hashchange", highlight);
	highlight();
	function filter() {
		const term = input.value.trim().toLowerCase();
		document.body.classList.toggle("filtering", !!term);
		if (one(".quick")) one(".quick").hidden = !!term;
		for (const card of cards) {
			const match = card.querySelector("h2").textContent.toLowerCase().includes(term);
			for (const a of card.querySelectorAll("a")) {
				a.hidden = !match && !a.textContent.toLowerCase().includes(term);
			}
			card.hidden = !card.querySelector("a:not([hidden])");
		}
		one('main [role="status"]').hidden = cards.some((card) => !card.hidden);
	}
	if (input) input.oninput = filter;
	document.addEventListener("click", (event) => {
		const link = event.target.closest("a");
		if (!link) return;
		if (link.getAttribute("href").startsWith("#")) {
			if (input) {
				input.value = "";
				filter();
			}
			if (drawer.classList.contains("open")) toggle(false);
			if (link.hash !== "#top") one(link.hash).focus({ preventScroll: true });
		}
		if (link.pathname.startsWith("/app/")) {
			try {
				sessionStorage.setItem("pharma-home-locale", document.documentElement.lang);
			} catch {
				/* Desk falls back to its own locale. */
			}
		}
	});
	window.addEventListener("keydown", (event) => {
		if (event.key === "Escape") {
			if (drawer.classList.contains("open")) toggle(false);
			else if (input) {
				input.value = "";
				filter();
			}
		}
		if (
			event.key === "/" &&
			input &&
			event.target !== input &&
			!event.ctrlKey &&
			!event.metaKey &&
			!event.altKey &&
			!drawer.classList.contains("open")
		) {
			event.preventDefault();
			input.focus();
		}
	});
	window.addEventListener("pageshow", (event) => {
		if (event.persisted) location.reload();
	});
})();

(() => {
	const collapse = document.querySelector("#collapse");
	const setCollapsed = (collapsed) => {
		document.body.classList.toggle("collapsed", collapsed);
		collapse.setAttribute("aria-expanded", String(!collapsed));
	};
	for (const a of document.querySelectorAll("nav a")) a.title = a.textContent.trim();
	setCollapsed(PharmaAppearance.saved.sidebar === "collapsed");
	collapse.onclick = () => setCollapsed(!document.body.classList.contains("collapsed"));
	const account = document.querySelector(".account");
	document.addEventListener("click", (e) => {
		if (!account.contains(e.target)) account.open = false;
	});
	document.addEventListener("keydown", (e) => {
		if (e.key === "Escape" && account.open) {
			account.open = false;
			account.querySelector("summary").focus();
		}
	});
	const logout = document.querySelector("#logout");
	logout.onclick = async () => {
		if (
			!confirm(
				document.documentElement.lang === "ar" ? "هل تريد تسجيل الخروج؟" : "Log out of your account?"
			)
		)
			return;
		logout.disabled = true;
		try {
			const res = await fetch("/api/method/logout", {
				method: "POST",
				headers: { "X-Frappe-CSRF-Token": document.body.dataset.formToken },
			});
			if (!res.ok) throw new Error();
			await res.text();
			location.replace("/login");
		} catch {
			account.querySelector("[role=alert]").hidden = false;
			logout.disabled = false;
		}
	};
})();
