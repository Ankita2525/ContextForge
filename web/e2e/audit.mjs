// Shared DOM audit helpers (copied verbatim from live-smoke.mjs; that file is left unchanged).
// DOM-level accessibility and layout audit of the current page (computed styles, no extra dependency).
// Not a replacement for an assistive-technology review: it checks structure, names, target size,
// inline emphasis and the contrast of EVERY visible text run.
export const auditPage = (page) =>
  page.evaluate(() => {
    const problems = [];
    const parse = (c) => (c.match(/[\d.]+/g) ?? []).map(Number);
    const lin = (v) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    const lum = ([r, g, b]) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
    const bgOf = (el) => {
      for (let e = el; e; e = e.parentElement) {
        const st = getComputedStyle(e);
        if (st.backgroundImage !== "none") return null; // gradients/images: not computable here
        const c = parse(st.backgroundColor);
        if (c.length >= 4 && c[3] > 0.9) return c.slice(0, 3);
        if (c.length === 3) return c;
      }
      return [255, 255, 255];
    };
    const visible = (el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el); return r.width > 0 && r.height > 0 && st.visibility !== "hidden" && st.display !== "none" && +st.opacity > 0; };
    const name = (el) => (el.getAttribute("aria-label") ?? el.textContent ?? "").trim();
    if (!document.documentElement.lang) problems.push("html has no lang");
    const h1 = document.querySelectorAll("h1");
    if (h1.length !== 1) problems.push(`expected one h1, found ${h1.length}`);
    let prev = 0;
    for (const h of document.querySelectorAll("h1,h2,h3,h4")) { const l = +h.tagName[1]; if (prev && l > prev + 1) problems.push(`heading level jumps h${prev} -> h${l}`); prev = l; }
    for (const [sel, what] of [["header", "banner"], ["nav", "navigation"], ["main", "main"], ["footer", "contentinfo"]]) if (!document.querySelector(sel)) problems.push(`missing ${what} landmark`);
    const ids = [...document.querySelectorAll("[id]")].map((e) => e.id);
    const dup = ids.filter((x, i) => ids.indexOf(x) !== i);
    if (dup.length) problems.push(`duplicate ids: ${[...new Set(dup)].join(",")}`);
    for (const el of document.querySelectorAll("input,select,textarea")) {
      if (el.type === "hidden") continue;
      const named = (el.labels && el.labels.length) || el.getAttribute("aria-label") || el.getAttribute("aria-labelledby");
      if (!named) problems.push(`unnamed form control <${el.tagName.toLowerCase()} ${el.type}>`);
    }
    for (const el of document.querySelectorAll("button,a[href],[role=tab]")) {
      if (!visible(el)) continue;
      if (!name(el)) problems.push(`unnamed ${el.tagName.toLowerCase()}`);
      const r = el.getBoundingClientRect();
      const inline = getComputedStyle(el).display === "inline" && el.tagName === "A"; // inline text links are exempt
      if (!inline && (r.width < 24 || r.height < 24)) problems.push(`target smaller than 24px: "${name(el).slice(0, 24)}" ${Math.round(r.width)}x${Math.round(r.height)}`);
    }
    for (const t of document.querySelectorAll("[role=tab]")) if (!t.hasAttribute("aria-selected")) problems.push("tab without aria-selected");
    for (const el of document.querySelectorAll("p b, p strong, p em, p code, li b, li code, td code")) if (visible(el) && getComputedStyle(el).display === "block") problems.push(`inline emphasis renders as block: "${el.textContent.slice(0, 30)}"`);
    let worst = 99, worstText = "";
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const t = n.nodeValue.trim();
      const el = n.parentElement;
      if (!t || !el || !visible(el) || el.closest("script,style,noscript,pre")) continue;
      const st = getComputedStyle(el);
      const bg = bgOf(el);
      if (!bg) continue;
      const fg = parse(st.color);
      const a = fg.length === 4 ? fg[3] : 1;
      const f = fg.slice(0, 3).map((c, i) => c * a + bg[i] * (1 - a));
      const [x, y] = [lum(f), lum(bg)].sort((p, q) => q - p);
      const ratio = (x + 0.05) / (y + 0.05);
      const large = parseFloat(st.fontSize) >= 24 || (parseFloat(st.fontSize) >= 18.66 && +st.fontWeight >= 700);
      const need = large ? 3 : 4.5;
      if (ratio < need && ratio < worst) { worst = ratio; worstText = t.slice(0, 40); }
    }
    if (worst < 99) problems.push(`text contrast ${worst.toFixed(2)}:1 for "${worstText}"`);
    return problems;
  });
export const noOverflow = (page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
