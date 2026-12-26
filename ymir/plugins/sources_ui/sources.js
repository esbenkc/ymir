// The sources plugin's part of the page: one list of every rule the agents keep, each with its source mark and the
// human message beside it, and an action on the human's own messages that makes one a rule. It talks to
// /api/x/sources/ only and touches none of the app's own code.
// Every word a person reads comes from strings.json next to this file; a slot with no text shows as [its id].
(function () {
  "use strict";
  const API = "api/x/sources/";
  const BASE = "static/plugins/sources/";
  let S = {};
  let isWindow = false;
  let agentFilter = "";
  let names = {};

  // A slot with no text yet shows its id, and the values it would carry, so nothing is hidden meanwhile.
  const t = (id, vars) => {
    const keys = Object.keys(vars || {});
    let s = S[id] || `[${[id, ...keys.map((k) => `${k}=${vars[k]}`)].join(" ")}]`;
    for (const k of keys) s = s.split(`{${k}}`).join(String(vars[k]));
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
    const q = new URLSearchParams(params || {}).toString();
    const r = await fetch(API + path + (q ? "?" + q : ""), { credentials: "same-origin" });
    if (!r.ok) throw new Error(String(r.status));
    return r.json();
  };
  const post = async (path, body) => {
    const r = await fetch(API + path, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    let data = {};
    try { data = await r.json(); } catch (e) { /* not JSON */ }
    return { status: r.status, data };
  };
  const when = (ts) => {
    const d = new Date(ts * 1000), p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const nameOf = (handle) => names[handle] || handle;
  async function askWindow() {
    try { isWindow = !!(await (await fetch("api/state", { credentials: "same-origin" })).json()).window; } catch (e) { isWindow = false; }
  }

  // ---------------------------------------------------------------- the mark
  // One element per rule. tone: me = a human, ag = an agent, warn = held, bad = came back, none = no source kept.
  // --f is the part of the rule that is the human's: 1 or 0, never a half.
  const LOOK = {
    HUMAN: ["me", 1, "\u25cf"], AFTER_HUMAN_MESSAGE: ["ag", 0, "\u25cb"], MADE_BY_AGENT: ["ag", 0, "\u25cb"],
    ADDED_OUTSIDE: ["ag", 0, "\u25cb"], FROM_AGENT: ["warn", 0, "\u2016"], NO_SOURCE_OLD: ["none", 0, "\u00b7"],
    CAME_BACK: ["bad", 0, "\u21ba"],
  };
  function markEl(state) {
    const [tone, f, sym] = LOOK[state] || LOOK.MADE_BY_AGENT;
    return el("span", { class: "mk k-src", "data-t": tone, "data-state": state, style: `--f:${f}`, role: "img",
      "aria-label": t("sources.state." + state) },
      el("i", { class: "g", "data-s": sym }), el("b", { class: "l", text: t("sources.state." + state) }));
  }

  function placeText(p) {
    const [kind, agent] = p.split(":");
    return t("sources.place." + kind, { agent: agent ? nameOf(agent) : "" });
  }
  const flag = (id, text, tone) => el("span", { class: "xs-flag", "data-flag": id, "data-tone": tone || null, text });

  function flagsOf(r) {
    const out = [];
    if (r.mark !== r.state) out.push(flag("state", t("sources.state." + r.state)));
    if (r.came_back) out.push(flag("came_back", t("sources.flag.came_back", { n: r.came_back, date: r.came_back_deleted_at ? when(r.came_back_deleted_at) : "" }), "bad"));
    if (r.held) out.push(flag("held", t("sources.flag.held"), "warn"));
    if (r.seen_in.length) out.push(flag("seen_in", t("sources.flag.seen_in", { places: r.seen_in.map(placeText).join(", ") }), "warn"));
    if (r.source && !r.source.window) out.push(flag("not_window", t(r.source.edited ? "sources.flag.edited_outside" : "sources.flag.not_window", { id: r.source.id }), "warn"));
    if (r.source_changed) out.push(flag("source_changed", t("sources.flag.source_changed"), "warn"));
    if (r.state === "MADE_BY_AGENT" && !r.source) {
      const kind = r.trigger.kind || "none";
      const k = kind === "person" ? "human" : ["agent", "hook", "system", "human", "none"].includes(kind) ? kind : "other";
      out.push(flag("trigger", t("sources.trigger." + k, { name: nameOf(r.trigger.author) })));
    }
    if (r.pending) out.push(flag("pending", t("sources.flag.pending." + r.pending), "warn"));
    else if (r.out_at) out.push(flag("out", t("sources.flag.out", { date: when(r.out_at) })));
    if (r.gone_at) out.push(flag("gone", t("sources.flag.gone." + (r.gone_why || "removed"), { date: when(r.gone_at) })));
    if (r.confirmed_at) out.push(flag(r.kind === "made" ? "made" : "confirmed", t(r.kind === "made" ? "sources.flag.made" : "sources.flag.confirmed", { date: when(r.confirmed_at) })));
    if (r.deleted_at) out.push(flag("deleted", t("sources.flag.deleted", { date: when(r.deleted_at) })));
    return out;
  }

  function actBtn(r, act, cls) {
    const b = el("button", { type: "button", class: `cs-btn sm ${cls} xs-act`, "data-act": act, text: t("sources.act." + act),
      disabled: !isWindow, title: isWindow ? null : t("sources.window_only") });
    b.addEventListener("click", async () => {
      b.disabled = true;
      const res = await post(`rules/${r.id}/${act}`);
      if (res.status === 200) return load();
      b.textContent = res.status === 403 ? t("sources.window_only") : t("sources.failed");
    });
    return b;
  }

  function sourceEl(r) {
    const s = r.source;
    if (!s) return el("div", { class: "xs-src none", text: t("sources.source.none") });
    return el("div", { class: "xs-src", "data-window": s.window ? "1" : "0" },
      el("a", { class: "xs-src-h", href: `#m${s.id}`, text: t("sources.source.head", { id: s.id, name: s.author }), onclick: close }),
      el("blockquote", { class: "xs-quote", text: s.copy }),
      r.source_changed ? el("div", { class: "xs-now" },
        el("span", { class: "xs-src-h", text: t(s.deleted ? "sources.source.deleted" : "sources.source.now") }),
        s.deleted ? null : el("blockquote", { class: "xs-quote", text: s.now })) : null);
  }

  function rowEl(r) {
    return el("div", { class: "xs-row", "data-id": r.id, "data-state": r.state, "data-mark": r.mark, "data-deleted": r.deleted_at ? "1" : "0", "data-pending": r.pending || "" },
      el("div", { class: "xs-rule" },
        el("div", { class: "xs-l1" }, markEl(r.mark),
          el("span", { class: "xs-agent", text: r.agent ? nameOf(r.agent) : t("sources.for_all") }),
          el("time", { class: "xs-t", text: when(r.made_at) })),
        el("div", { class: "xs-text", text: r.text }),
        el("div", { class: "xs-flags" }, flagsOf(r)),
        el("div", { class: "xs-acts" },
          r.state !== "HUMAN" ? actBtn(r, "confirm", "outline") : null,
          r.deleted_at ? actBtn(r, "undelete", "ghost") : actBtn(r, "delete", "ghost"))),
      sourceEl(r));
  }

  // ---------------------------------------------------------------- the panel
  let panel = null;
  function build() {
    if (panel) return panel;
    const pick = el("select", { class: "cs-in xs-pick", id: "xs-pick", "aria-label": t("sources.filter.label"),
      onchange: (e) => { agentFilter = e.target.value; load(); } });
    panel = el("div", { class: "modal xs", id: "xs-panel", hidden: true },
      el("div", { class: "modal-p xs-p", role: "dialog", "aria-modal": "true", "aria-label": t("sources.title") },
        el("div", { class: "xs-head" }, el("h2", { text: t("sources.title") }), pick,
          el("button", { type: "button", class: "cs-btn icon", "aria-label": t("sources.close"), title: t("sources.close"), text: "\u00d7", onclick: close })),
        el("div", { class: "xs-note", id: "xs-note", hidden: true }),
        el("div", { class: "xs-facts", text: t("sources.facts") }),
        el("div", { class: "xs-make-box", id: "xs-make-box", hidden: true }),
        el("div", { class: "xs-list", id: "xs-list" })));
    panel.addEventListener("click", (e) => { if (e.target === panel) close(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) close(); });
    document.body.append(panel);
    return panel;
  }
  function close() { if (panel) panel.hidden = true; }
  async function open(agent) {
    if (agent != null) agentFilter = agent;
    build().hidden = false;
    document.getElementById("xs-make-box").hidden = true;
    await load();
  }

  async function load() {
    const list = document.getElementById("xs-list");
    await askWindow();
    let d;
    try { d = await get("rules", agentFilter ? { agent: agentFilter } : {}); } catch (e) { list.replaceChildren(el("div", { class: "xs-none", text: t("sources.failed") })); return; }
    names = Object.fromEntries(d.agents.map((a) => [a.handle, a.name]));
    const pick = document.getElementById("xs-pick");
    pick.replaceChildren(el("option", { value: "", text: t("sources.filter.all") }), ...d.agents.map((a) => el("option", { value: a.handle, text: a.name })));
    pick.value = agentFilter;
    const note = document.getElementById("xs-note");
    note.hidden = isWindow;
    note.textContent = t("sources.window_only");
    list.replaceChildren(...d.rules.map(rowEl));
    if (!d.rules.length) list.append(el("div", { class: "xs-none", text: t("sources.empty") }));
    badge(d.rules);
  }

  // ---------------------------------------------------------------- the entry in the side bar
  let nav = null;
  function badge(rules) {
    if (!nav) return;
    const n = rules.filter((r) => (r.held || (r.came_back && r.deleted_at)) && r.agent).length;
    const b = nav.querySelector(".nav-b");
    b.hidden = !n;
    b.textContent = String(Math.min(99, n));
  }
  async function count() {
    try { badge((await get("rules")).rules); } catch (e) { /* the next look */ }
  }
  function entry() {
    const side = document.querySelector(".side-nav");
    if (!side || nav) return;
    nav = el("a", { class: "nav-i xs-nav", href: "#", title: t("sources.title"), onclick: (e) => { e.preventDefault(); open(""); } },
      el("span", { class: "nav-hash", text: "\u00a7" }), el("span", { class: "nav-t", text: t("sources.nav") }), el("span", { class: "nav-b", hidden: true }));
    side.append(nav);
    count();
    setInterval(count, 30000);
  }

  // ---------------------------------------------------------------- "make this a rule" on the human's own message
  const known = new Map();      // message id -> { ok: can the human make a rule of it, at: when it was asked }
  const FRESH = 2000;           // a message drawn again later is asked again: an edit from outside takes the action off
  let waiting = null;
  function scan() {
    const ask = [];
    for (const menu of document.querySelectorAll(".msg[data-id] .m-tools .cs-menu-panel")) {
      const msg = menu.closest(".msg[data-id]");
      const id = msg && msg.dataset.id;
      if (!id || menu.querySelector(".xs-make")) continue;
      const k = known.get(id);
      if (!k || Date.now() - k.at > FRESH) { ask.push(id); continue; }
      if (!k.ok) continue;
      menu.append(el("button", { type: "button", class: "cs-menu-i xs-make", "data-msg": id, text: t("sources.make"),
        onclick: (e) => { e.stopPropagation(); const d = menu.closest("details"); if (d) d.open = false; makeBox(Number(id), msg); } }));
    }
    if (ask.length) askMake([...new Set(ask)]);
  }
  async function askMake(ids) {
    let d;
    try { d = await get("can_make", { ids: ids.join(",") }); } catch (e) { return; }
    for (const id of ids) known.set(id, { ok: d.ok.includes(Number(id)), at: Date.now() });
    scan();
  }
  async function makeBox(id, msg) {
    await open(null);
    const box = document.getElementById("xs-make-box");
    const body = msg.querySelector(".m-b");
    const pick = el("select", { class: "cs-in", id: "xs-make-for", "aria-label": t("sources.make.for") },
      el("option", { value: "", text: t("sources.for_all") }), ...Object.entries(names).map(([h, n]) => el("option", { value: h, text: n })));
    const say = el("span", { class: "xs-say" });
    const go = el("button", { type: "button", class: "cs-btn sm primary", id: "xs-make-go", text: t("sources.make.do"),
      disabled: !isWindow, title: isWindow ? null : t("sources.window_only") });
    go.addEventListener("click", async () => {
      go.disabled = true;
      const res = await post("make", { msg_id: id, agent: pick.value });
      if (res.status === 200) { box.hidden = true; return load(); }
      go.disabled = false;
      say.textContent = res.status === 403 ? t("sources.window_only") : t("sources.error." + (res.data.error || "failed"));
    });
    box.replaceChildren(
      el("div", { class: "xs-src-h", text: t("sources.make.head", { id }) }),
      el("blockquote", { class: "xs-quote", text: body ? body.innerText : "" }),
      el("div", { class: "xs-acts" }, el("label", { for: "xs-make-for", text: t("sources.make.for") }), pick, go,
        el("button", { type: "button", class: "cs-btn sm ghost", text: t("sources.make.cancel"), onclick: () => { box.hidden = true; } }), say));
    box.hidden = false;
  }
  function watchFeed() {
    new MutationObserver(() => { clearTimeout(waiting); waiting = setTimeout(scan, 200); })
      .observe(document.body, { childList: true, subtree: true });
    // and all of them are asked again every 10 s
    setInterval(() => { known.clear(); for (const b of document.querySelectorAll(".xs-make")) b.remove(); scan(); }, 10000);
    scan();
  }

  async function start() {
    try { S = await (await fetch(BASE + "strings.json", { credentials: "same-origin" })).json(); } catch (e) { S = {}; }
    await askWindow();
    entry();
    watchFeed();
    window.ymirSources = { open };            // for other plugins and for tests
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
