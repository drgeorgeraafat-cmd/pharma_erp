"use strict";
window.PharmaAppearance = (() => {
	const raw = document.body?.dataset.brand;
	const saved = raw ? JSON.parse(raw) : null;
	const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
	const mix = (a, b, f) =>
		"#" +
		rgb(a)
			.map((x, i) =>
				Math.round(x * (1 - f) + rgb(b)[i] * f)
					.toString(16)
					.padStart(2, "0")
			)
			.join("");
	const light = (color) =>
		rgb(color).reduce((v, x, i) => {
			const c = x / 255;
			return (
				v + [0.2126, 0.7152, 0.0722][i] * (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
			);
		}, 0);
	function foreground(color) {
		return light(color) > 0.18 ? "#000000" : "#ffffff";
	}
	function readable(color) {
		while (light(color) > 0.135) color = mix(color, "#000000", 0.12);
		return color;
	}
	function paint(root, value) {
		const tokens = {
			primary: value.primary,
			accent: value.accent,
			canvas: value.background,
			"on-primary": foreground(value.primary),
			"on-canvas": foreground(value.background),
			"on-accent": foreground(value.accent),
			orange: readable(value.accent),
			rust: readable(value.primary),
			pale: mix(value.accent, "#ffffff", 0.9),
			tint: mix(value.primary, "#ffffff", 0.96),
			"base-size": value.font + "px",
		};
		for (const [key, color] of Object.entries(tokens)) root.style.setProperty("--" + key, color);
		root.dataset.navigation = value.navigation;
	}
	function identity(root, lang, value = saved) {
		const text = value["name_" + lang];
		root.replaceChildren();
		root.title = text;
		const mark = document.createElement(value.logo ? "img" : "span");
		if (value.logo) {
			mark.src = value.logo;
			mark.alt = "";
		} else {
			mark.className = "monogram";
			mark.textContent = Array.from(text)[0] || "";
			mark.setAttribute("aria-hidden", "true");
		}
		const title = document.createElement("bdi");
		title.textContent = text;
		root.append(mark, title);
	}
	if (saved) {
		delete document.body.dataset.brand;
		paint(document.documentElement, saved);
		document.querySelectorAll("[data-identity]").forEach((el) => identity(el, document.documentElement.lang));
	}
	return { saved, identity, paint, name: (lang) => saved["name_" + lang] };
})();
