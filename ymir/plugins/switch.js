// The plugin switch: the person switches each plugin on and off in the app window and sees what runs, what went
// off without the window, and what failed. It talks to /api/plugins only. Every word comes from
// switch.strings.json; a slot with no text shows as [its id].
(function () {
  "use strict";
  const BASE = "static/plugins/";
  let S = {};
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
  const when = (ts) => {
    const d = new Date(ts * 1000), p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const state = async () => (await fetch("api/plugins", { credentials: "same-origin" })).json();

  let panel = null, nav = null;
  function close() { if (panel) panel.hidden = true; }
  async function flip(name, on, say) {
    const r = await fetch("api/plugins", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, on }) });
    if (r.status === 200) { location.reload(); return; }          // the plugin's own page files load with the page
    let d = {};
    try { d = await r.json(); } catch (e) { /* not JSON */ }
    say.textContent = r.status === 403 ? t("plugins.window_only") : (d.error ? t("plugins.error." + d.error) : t("plugins.failed"));
  }
  async function open() {
    if (!panel) {
      panel = el("div", { class: "modal xs", id: "xs-panel", hidden: true }, el("div", { class: "modal-p xs-p", role: "dialog", "aria-modal": "true", "aria-label": t("plugins.title") }));
      panel.addEventListener("click", (e) => { if (e.target === panel) close(); });
      document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) close(); });
      document.body.append(panel);
    }
    const box = panel.firstChild;
    let d;
    try { d = await state(); } catch (e) { return; }
    const say = el("div", { class: "xs-say", role: "alert" });
    box.replaceChildren(
      el("div", { class: "xs-head" }, el("h2", { text: t("plugins.title") }),
        el("button", { type: "button", class: "cs-btn icon", "aria-label": t("plugins.close"), text: "\u00d7", onclick: close })),
      d.env ? el("div", { class: "xs-note", "data-state": "ENV", text: t("plugins.env") }) : "",
      el("div", { class: "xs-list" }, Array.from(new Set(d.shipped.concat(Object.keys(d.broken || {})))).sort().map((name) => {
        const on = d.running.includes(name);
        const bad = (d.broken || {})[name];              // on the list, and its file does not import: it does not run
        const want = on || bad != null || d.listed.includes(name);
        return el("div", { class: "xs-row", "data-name": name, "data-on": on ? "1" : "0", "data-broken": bad != null ? "1" : "0" },
          el("b", { class: "xs-name", text: name }),
          el("span", { class: "xs-about" }, t("plugins.about." + name), bad != null ? el("code", { class: "xs-err", text: bad }) : ""),
          el("span", { class: "cs-badge", "data-tone": bad != null ? "bad" : on ? "good" : null,
            text: bad != null ? t("plugins.not_running") : t(on ? "plugins.on" : "plugins.off_now") }),
          el("button", { type: "button", class: "cs-btn sm " + (want ? "outline" : "primary"), disabled: d.env, text: t(want ? "plugins.switch_off" : "plugins.switch_on"),
            onclick: () => flip(name, !want, say) }));
      })),
      say,
      d.failures.length ? el("div", { class: "xs-sec", "data-sec": "failures" }, el("h3", { text: t("plugins.failures") }),
        d.failures.map((f) => el("div", { class: "xs-line", "data-tone": "bad" }, el("b", { text: f.plugin }), " ", el("code", { text: `${f.hook}: ${f.error}` }),
          " ", el("span", { text: `\u00d7${f.n} \u00b7 ${when(f.last)}` })))) : "",
      d.events.length ? el("div", { class: "xs-sec", "data-sec": "events" }, el("h3", { text: t("plugins.events") }),
        d.events.slice(0, 12).map((e) => el("div", { class: "xs-line", "data-how": e.how, "data-tone": e.how === "app" ? null : "bad" }, el("b", { text: e.plugin }), " ",
          el("span", { text: t("plugins.event." + e.op) }), " ", el("span", { text: t("plugins.how." + e.how) }), " ", el("span", { class: "xs-t", text: when(e.ts) })))) : "");
    panel.hidden = false;
  }
  async function badge() {
    if (!nav) return;
    let d;
    try { d = await state(); } catch (e) { return; }
    const odd = d.failures.length + Object.keys(d.broken || {}).length + d.events.filter((e) => e.how !== "app" && e.op === "off").length;
    const b = nav.querySelector(".nav-b");
    b.hidden = !odd;
    b.textContent = "!";
    nav.dataset.odd = odd ? "1" : "0";
  }
  async function start() {
    try { S = await (await fetch(BASE + "switch.strings.json", { credentials: "same-origin" })).json(); } catch (e) { S = {}; }
    const side = document.querySelector(".side-nav");
    if (!side) return;
    nav = el("a", { class: "nav-i xs-nav", href: "#", title: t("plugins.title"), onclick: (e) => { e.preventDefault(); open(); } },
      el("span", { class: "nav-hash", text: "\u2699" }), el("span", { class: "nav-t", text: t("plugins.nav") }), el("span", { class: "nav-b", hidden: true }));
    side.append(nav);
    badge();
    setInterval(badge, 60000);
    window.ymirPlugins = { open };
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
