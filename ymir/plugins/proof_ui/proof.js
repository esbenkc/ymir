// The proof plugin's part of the page: a mark at each claim of an agent reply (read, ran, checked, counted,
// released), the tool calls behind it on a click, and the second check. It talks to /api/x/proof/ only.
// Every word a person reads comes from strings.json next to this file; a slot with no text shows as [its id].
(function () {
  "use strict";
  const API = "api/x/proof/";
  const BASE = "static/plugins/proof/";
  let S = {};
  const TONE = { covered: "ok", covered_earlier: "ok", contradicted: "bad", not_in_trace: "bad", cannot_tell: "warn", no_trace: "none", not_judged: "none", numbers_missing: "warn", numbers_seen: "none" };
  const CHECK_F = { PASS: "1", FAIL: "0", UNSURE: "0.5" };
  const CHECK_TONE = { PASS: "ok", FAIL: "bad", UNSURE: "warn" };

  const t = (id, vars) => {
    let s = S[id] || `[${id}]`;
    for (const k of Object.keys(vars || {})) s = s.split(`{${k}}`).join(String(vars[k]));
    return s;
  };
  const el = (tag, attrs, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids.flat()) if (k != null && k !== false) e.append(k);
    return e;
  };
  const get = async (path, params) => {
    const r = await fetch(API + path + "?" + new URLSearchParams(params || {}).toString(), { credentials: "same-origin" });
    if (!r.ok) throw new Error(String(r.status));
    return r.json();
  };
  const post = async (path, body) => {
    const r = await fetch(API + path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    let data = {};
    try { data = await r.json(); } catch (e) { /* not JSON */ }
    return { status: r.status, data };
  };

  // The numbers of a claim's state, as data next to the words: "26/50", "1180 \u2260 1204".
  function figures(c) {
    const d = c.detail || {};
    if (d.said != null && d.opened != null) return `${d.opened}/${d.said}`;
    if (d.said != null && d.trace != null) return `${d.trace} \u2260 ${d.said}`;
    if (d.missing && d.missing.length) return d.missing.join(", ");
    return "";
  }

  // The shared mark element (the look is in mk.css, one file for all plugins). f = a fraction from 0 to 1:
  // the part of the claim that the trace covers.
  function mk(kind, tone, f, label, state, extra) {
    return el("span", Object.assign({ class: `mk ${kind}`, role: "img", "aria-label": label, "data-t": tone, "data-state": state, style: `--f:${f}` }, extra || {}),
      el("i", { class: "g" }), el("b", { class: "l", text: label }));
  }

  function mark(msgId, c) {
    const label = t("proof.state." + c.state) + (figures(c) ? " " + figures(c) : "") + ((c.detail || {}).part ? " " + t("proof.part") : "");
    return mk("k-proof", TONE[c.state] || "none", String(c.f), label, c.state, { class: "mk k-proof xp-mark", role: "button", tabindex: "0",
      "data-i": c.i, title: c.text, onclick: (e) => { e.stopPropagation(); open(msgId, c.i, e.currentTarget); } });
  }

  function checkMark(ch) {
    if (!ch) return null;
    const done = ch.state === "done";
    const label = t("proof.check." + (done ? ch.verdict : ch.state)) + (ch.model ? ` \u00b7 ${ch.model}` : "")
      + (ch.same_family ? " \u00b7 " + t("proof.check.same_family") : "");
    return mk("k-check", done ? CHECK_TONE[ch.verdict] || "warn" : "none", done ? CHECK_F[ch.verdict] || "0.5" : "1", label, done ? ch.verdict : ch.state,
      { class: "mk k-check xp-check", title: ch.why || "" });
  }

  // Put a mark right after its sentence when the sentence is found as plain text; else it goes to the row below.
  function place(body, c, chip) {
    const want = c.text.replace(/[`*_]/g, "").slice(0, 28);
    if (!body || want.length < 8) return false;
    const walk = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      const at = n.nodeValue.indexOf(want);
      if (at < 0) continue;
      const rest = n.nodeValue.slice(at);
      const end = rest.search(/[.!?](\s|$)/);
      const cut = at + (end < 0 ? rest.length : end + 1);
      const tail = n.splitText(cut);
      tail.parentNode.insertBefore(chip, tail);
      chip.classList.add("xp-inline");
      return true;
    }
    return false;
  }

  function render(msgId, m) {
    for (const box of document.querySelectorAll(`.msg[data-id="${msgId}"] .m-c`)) {
      if (box.querySelector(".xp-mark, .xp-row")) continue;
      const body = box.querySelector(":scope > .m-b");
      const row = el("div", { class: "xp-row" });
      for (const c of m.claims) { const chip = mark(msgId, c); if (!place(body, c, chip)) row.append(chip); }
      if (m.trace === "changed") row.append(mk("k-proof", "bad", "0", t("proof.state.trace_changed"), "trace_changed"));
      if ((m.important || []).includes("office")) row.append(mk("k-proof", "warn", "0.5", t("proof.state.office"), "office"));
      const ch = checkMark(m.check);
      if (ch) row.append(ch);
      if (body) body.after(row); else box.append(row);
    }
  }

  async function open(msgId, i, chip) {
    const box = chip.closest(".m-c");
    const old = box.querySelector(".xp-panel");
    if (old) { const same = old.dataset.i === String(i); old.remove(); if (same) return; }
    let d;
    try { d = await get("claim", { msg: msgId, i }); } catch (e) { return; }
    const c = d.claim;
    const say = el("div", { class: "xp-say" });
    const again = async () => {
      say.textContent = "\u2026";
      const res = await post("check", { msg: Number(msgId) });
      if (res.status !== 200) { say.textContent = res.status === 403 ? t("proof.window_only") : (res.data.error ? t("proof.error." + res.data.error) : t("proof.failed")); return; }
      say.replaceChildren(checkMark(res.data.check), res.data.check.why ? el("span", { class: "xp-why", text: res.data.check.why }) : "");
    };
    const panel = el("div", { class: "xp-panel", "data-i": i, "data-state": c.state },
      el("div", { class: "xp-h" }, el("span", { class: "xp-q", text: c.text }),
        el("button", { type: "button", class: "cs-btn icon sm", "aria-label": t("proof.close"), text: "\u00d7", onclick: () => panel.remove() })),
      el("div", { class: "xp-s" }, el("span", { class: "cs-badge", "data-tone": TONE[c.state] === "none" ? null : TONE[c.state] === "ok" ? "ok" : TONE[c.state],
        text: t("proof.state." + c.state) }), figures(c) ? el("b", { text: figures(c) }) : null,
        c.state === "covered_earlier" ? el("a", { href: `#m${d.from_turn}`, text: t("proof.earlier", { id: d.from_turn }) }) : null,
        (c.detail || {}).only ? el("span", { text: t("proof.only", { what: c.detail.only.map((x) => t("proof.does." + x)).join(", ") }) }) : null,
        (c.detail || {}).failed_run ? el("span", { text: t("proof.failed_run") }) : null,
        (c.detail || {}).script ? el("span", { text: t("proof.script") }) : null,
        (c.detail || {}).output === "not_in_trace" ? el("span", { text: t("proof.output_not_kept") }) : null,
        (c.detail || {}).mixed_with_print ? el("span", { text: t("proof.mixed_with_print") }) : null,
        (c.detail || {}).names_file === false ? el("span", { text: t("proof.not_this_file") }) : null,
        (c.detail || {}).numbers ? el("span", { text: t("proof.numbers", { all: c.detail.numbers.join(", "), missing: (c.detail.missing || []).join(", "), earlier: (c.detail.earlier || []).join(", ") }) }) : null,
        (c.detail || {}).named ? el("span", { text: t("proof.elsewhere", { where: c.detail.named.join(", "), n: c.detail.opened_elsewhere }) }) : null,
        (c.detail || {}).number_in_output === false && (c.detail || {}).number != null ? el("span", { text: t("proof.number_not_shown", { n: c.detail.number, shown: (c.detail.shown || []).join(", ") }) }) : null,
        d.trace === "changed" ? el("span", { class: "cs-badge", "data-tone": "bad", text: t("proof.state.trace_changed") }) : null),
      el("div", { class: "xp-n", text: t("proof.calls", { shown: d.calls.length, all: d.calls_total }) }),
      el("ol", { class: "xp-calls" }, d.calls.map((x) => el("li", { value: x.i, "data-failed": x.failed ? "1" : "0" },
        el("b", { text: x.tool }), " ", el("span", { class: "xp-does", text: x.does.map((y) => t("proof.does." + y)).join(", ") }), " ",
        el("code", { text: x.paths.length ? x.paths.join(" ") : x.cmd }), x.part ? el("span", { class: "cs-badge", text: t("proof.part") }) : null,
        x.failed ? el("span", { class: "cs-badge", "data-tone": "bad", text: t("proof.call_failed") }) : null))),
      el("div", { class: "xp-f" }, el("button", { type: "button", class: "cs-btn sm outline", text: t("proof.check.ask"), onclick: again }), say,
        d.check ? checkMark(d.check) : null, d.check && d.check.why ? el("span", { class: "xp-why", text: d.check.why }) : null));
    (box.querySelector(".xp-row") || box.querySelector(":scope > .m-b") || box).after(panel);
  }

  const asked = new Set();
  let waiting = null;
  async function scan() {
    const ids = [];
    for (const m of document.querySelectorAll(".msg[data-id]")) if (!asked.has(m.dataset.id)) { asked.add(m.dataset.id); ids.push(m.dataset.id); }
    if (!ids.length) return;
    let d;
    try { d = await get("marks", { ids: ids.join(",") }); } catch (e) { ids.forEach((i) => asked.delete(i)); return; }
    for (const [id, m] of Object.entries(d.marks)) render(id, m);
  }
  async function start() {
    try { S = await (await fetch(BASE + "strings.json", { credentials: "same-origin" })).json(); } catch (e) { S = {}; }
    new MutationObserver(() => { clearTimeout(waiting); waiting = setTimeout(scan, 250); }).observe(document.body, { childList: true, subtree: true });
    setInterval(() => { asked.clear(); scan(); }, 20000);
    scan();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
