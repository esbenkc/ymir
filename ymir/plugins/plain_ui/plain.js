// Plain words, the page's part: a button on each agent message that shows a model's rewrite UNDER the original,
// a glossary panel, and a summary button on a thread where two or more agents wrote. It talks to /api/x/plain/
// only and changes none of the app's own code: it watches the page and adds its own elements.
// Every word a person reads comes from strings.json next to this file; a slot with no text shows as [its id].
(function () {
  "use strict";
  const API = "api/x/plain/";
  const BASE = "static/plugins/plain/";
  let S = {};
  const kind = new Map();      // message id -> "agent" | "other"
  const asked = new Map();     // message id -> when the server was last asked about it
  const made = new Map();      // message id -> { res, open }: the rewrites this page has got
  const threads = new Map();   // first message id of the pane -> { root, agents, sig }
  let sum = null;              // the summary on show: { root, res }

  const t = (id) => S[id] || `[${id}]`;
  // A number is never part of a slot: it stands next to the slot's text.
  const num = (n, slot) => [el("span", { class: "plain-n", text: String(n) }), " ", el("span", { text: t(slot) })];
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
  const get = async (path) => {
    const r = await fetch(API + path, { credentials: "same-origin" });
    if (!r.ok) throw new Error(String(r.status));
    return r.json();
  };
  const post = async (path) => {
    try {
      const r = await fetch(API + path, { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: "{}" });
      const data = await r.json();
      return r.ok ? data : { state: "failed" };
    } catch (e) { return { state: "failed" }; }
  };
  const when = (ts) => {
    const d = new Date(ts * 1000), p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  // The mark: one element, a glyph and a label. tone: ok | bad | warn | ag | none. f: a fraction, 0 to 1.
  const mark = (tone, label, f, attrs) => el("span", { class: "mk k-plain", "data-t": tone,
    style: `--f:${f == null ? 1 : f}`, role: "img", "aria-label": label, ...attrs },
    el("i", { class: "g" }), el("b", { class: "l", text: label }));
  // How much of what the code looks for is still in the rewrite: 1 = all of it.
  const keptPart = (res) => res.checked ? Math.max(0, res.checked - (res.dropped || []).length) / res.checked : 1;
  // On every text a model wrote: the mark with its slot, the model's name and the time.
  const byModel = (slot, res, ...more) => el("div", { class: "plain-by" },
    mark("ag", t(slot), 1, { class: "mk k-plain plain-model" }),
    el("span", { class: "plain-model-n", text: res.model }),
    el("time", { class: "plain-t", text: when(res.made_at) }), more);
  const stateEl = (res) => el("div", { class: "plain-state", "data-state": res.state },
    res.state === "cap" ? num(`${res.used}/${res.cap}`, "plain.state.cap") : t("plain.state.failed"));

  // ---------------------------------------------------------------- rewrite, under the original

  function viewEl(res, id) {
    // The way back is in the view itself: the hover tools of a long message can be out of sight.
    const hide = el("button", { type: "button", class: "cs-btn sm ghost plain-hide", text: t("plain.rewrite.hide"),
      onclick: (e) => { e.stopPropagation(); click(id); } });
    if (res.state !== "ok") return el("div", { class: "plain-view", "data-state": res.state }, stateEl(res));
    if (res.same) return el("div", { class: "plain-view", "data-state": "same" }, byModel("plain.rewrite.by_model", res, hide),
      el("div", { class: "plain-same", text: t("plain.rewrite.same") }));
    const lost = res.dropped || [];
    return el("div", { class: "plain-view", "data-state": lost.length ? "dropped" : "ok" },
      byModel("plain.rewrite.by_model", res, hide),
      lost.length ? el("div", { class: "plain-warn", role: "note" },
        mark("bad", t("plain.rewrite.dropped"), keptPart(res), { class: "mk k-plain plain-warn-h" }),
        el("ul", { class: "plain-lost" }, lost.map((x) => el("li", { "data-lost": x,
          text: x === "negation" ? t("plain.dropped.negation") : x })))) : null,
      el("div", { class: "plain-text", text: res.text }));
  }

  function show(msg, id) {
    const st = made.get(id);
    const btn = msg.querySelector(".plain-btn");
    const old = msg.querySelector(":scope > .m-c > .plain-view");
    const open = !!(st && st.open && st.res);
    if (btn) {                                                     // write only what changed: the page is watched
      const label = st && st.busy ? "\u2026" : t(open ? "plain.rewrite.hide" : "plain.rewrite.button");
      const l = btn.querySelector(".l");
      if (l.textContent !== label) l.textContent = label;
      if (btn.getAttribute("aria-label") !== label) btn.setAttribute("aria-label", label);
      const res = st && st.res && st.res.state === "ok" ? st.res : null;
      btn.dataset.t = !res ? "none" : (res.dropped || []).length ? "bad" : "ok";
      btn.style.setProperty("--f", String(res ? keptPart(res) : 1));
      btn.setAttribute("aria-disabled", st && st.busy ? "true" : "false");
      btn.setAttribute("aria-pressed", open ? "true" : "false");
    }
    if (!open) { if (old) old.remove(); return; }
    if (old && old.dataset.for === st.key) return;
    const view = viewEl(st.res, id);
    view.dataset.for = st.key;
    if (old) old.replaceWith(view);
    else {
      const body = msg.querySelector(":scope > .m-c > .m-b");      // the original stays where it is
      if (body) body.after(view); else msg.querySelector(":scope > .m-c").append(view);
    }
  }

  async function click(id) {
    const st = made.get(id) || {};
    made.set(id, st);
    if (st.busy) return;
    if (st.res && st.res.state === "ok") st.open = !st.open;        // one click: the rewrite goes, the original stays
    else {
      st.busy = true; redraw(id);
      st.res = await post(`message/${id}`);                        // one click = one request
      st.key = `${id}:${st.res.made_at || Date.now()}`;
      st.busy = false; st.open = true;
    }
    redraw(id);
    if (st.open) setTimeout(() => {
      // The app's feed goes back to its end when a message grows. A wheel event tells it that the reader moved
      // the feed (the app listens for one), so the message with its rewrite stays in sight.
      const v = document.querySelector(`.msg[data-id="${id}"] > .m-c > .plain-view`);
      if (!v) return;
      const m = v.closest(".msg");
      m.dispatchEvent(new WheelEvent("wheel", { bubbles: true }));
      m.scrollIntoView({ block: "nearest" });
    }, 80);
  }
  const redraw = (id) => { for (const m of document.querySelectorAll(`.msg[data-id="${id}"]`)) show(m, id); };

  function dress(msg, id) {
    if (!msg.querySelector(".plain-btn")) {
      const b = mark("none", "", 1, { class: "mk k-plain plain-btn", role: "button", tabindex: "0", "data-plain": String(id),
        onclick: (e) => { e.stopPropagation(); click(id); },
        onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); click(id); } } });
      const tools = msg.querySelector(":scope > .m-tools");
      const head = msg.querySelector(":scope > .m-c > .m-h");
      const c = msg.querySelector(":scope > .m-c");
      if (tools) tools.append(b);
      else if (head && !msg.classList.contains("cont")) head.append(b);
      else if (c) c.append(b);
      else return;
    }
    show(msg, id);
  }

  // ---------------------------------------------------------------- summary, on the thread's head

  const link = (id, text) => el("a", { class: "plain-link", href: `#m${id}`, text });

  function factsEl(f) {
    const urgent = f.tasks.filter((x) => x.kind === "rejected" || x.kind === "open");
    const rest = f.tasks.filter((x) => !urgent.includes(x));
    const task = (x) => el("li", { class: "plain-task", "data-kind": x.kind, "data-id": x.id },
      el("span", { class: "cs-badge", "data-tone": x.kind === "rejected" ? "bad" : x.kind === "done" ? "good" : "warn",
        text: t("plain.summary.task." + x.kind) }),
      el("span", { class: "plain-task-id", text: x.id }), el("span", { text: x.title }),
      x.who ? el("span", { class: "plain-who", text: x.who }) : null);
    const part = (slot, rows) => rows.length ? el("div", { class: "plain-part", "data-part": slot },
      el("div", { class: "plain-part-h", text: t("plain.summary." + slot) }), el("ul", {}, rows)) : null;
    return el("div", { class: "plain-facts" },
      el("div", { class: "plain-facts-h" }, el("span", { text: t("plain.summary.facts") }),
        el("span", { class: "cs-badge plain-sum-state", "data-state": f.state,
          "data-tone": f.state === "rejected" || f.state === "failed" ? "bad" : f.state === "open" ? "warn" : f.state === "done" ? "good" : null,
          text: t("plain.summary.state." + f.state) })),
      part("tasks", urgent.concat(rest).map(task)),                  // rejected and open rows come first
      part("asks", f.asks.map((a) => el("li", { "data-id": a.id }, link(a.id, `#${a.id}`), " ",
        el("span", { class: "plain-who", text: a.who }), " ", el("span", { text: a.labels.join(" \u00b7 ") })))),
      part("failed", f.failed.map((a) => el("li", { "data-id": a.id }, link(a.id, `#${a.id}`), " ", el("span", { class: "plain-who", text: a.who })))),
      part("working", f.working.map((a) => el("li", { "data-id": a.id }, link(a.id, `#${a.id}`), " ", el("span", { class: "plain-who", text: a.who })))),
      part("per_author", f.authors.map((a) => el("li", { "data-kind": a.kind }, el("span", { class: "plain-who", text: a.name }), " ",
        el("span", { class: "plain-n", text: String(a.count) }),
        a.kind === "human" && a.known < a.count ? el("span", { class: "plain-note" }, num(a.count - a.known, "plain.summary.not_window")) : null))));
  }

  // One element holds the facts and the prose, in this order: the prose is never on the page without the facts.
  function sumEl(res) {
    const f = res.facts;
    return el("div", { class: "plain-sum", id: "plain-sum", "data-state": f.state },
      el("div", { class: "plain-sum-h" }, el("strong", { text: t("plain.summary.title") }),
        el("button", { type: "button", class: "cs-btn icon sm", "aria-label": t("plain.close"), title: t("plain.close"), text: "\u00d7",
          onclick: () => { sum = null; drawSum(); } })),
      factsEl(f),
      res.state === "ok" ? el("div", { class: "plain-prose" }, byModel("plain.summary.by_model", res),
        el("div", { class: "plain-note plain-read" }, num(`${f.read}/${f.messages + (f.linked || 0)}`, "plain.summary.read")),
        el("div", { class: "plain-text", text: res.prose })) : stateEl(res));
  }

  function drawSum() {
    const feed = document.getElementById("pane-feed");
    const old = document.getElementById("plain-sum");
    if (!sum || !sum.res || !feed) { if (old) old.remove(); return; }
    const box = sumEl(sum.res);
    if (old) old.replaceWith(box); else feed.before(box);
  }

  async function paneHead() {
    const pane = document.getElementById("pane"), feed = document.getElementById("pane-feed");
    let btn = document.getElementById("plain-sum-btn");
    const first = pane && !pane.hidden && feed ? feed.querySelector(".msg[data-id]") : null;
    if (!first) { if (btn && !btn.hidden) btn.hidden = true; if (sum) { sum = null; drawSum(); } return; }
    const id = Number(first.dataset.id), sig = feed.querySelectorAll(".msg[data-id]").length;
    let th = threads.get(id);
    if (!th || th.sig !== sig) {
      th = { root: th ? th.root : 0, agents: th ? th.agents : 0, linked: !!(th && th.linked), sig };
      threads.set(id, th);
      try { const r = await get(`marks?thread=${id}`); if (r.thread) Object.assign(th, r.thread); } catch (e) { /* later */ }
    }
    if (sum && sum.root !== th.root) { sum = null; drawSum(); }
    btn = document.getElementById("plain-sum-btn");                 // another look may have made it meanwhile
    if (!btn) {
      const head = pane.querySelector(".pane-head"), menu = document.getElementById("pane-menu");
      if (!head) return;
      btn = el("button", { type: "button", class: "cs-btn sm outline plain-sum-btn", id: "plain-sum-btn", text: t("plain.summary.button") });
      btn.addEventListener("click", async () => {
        const root = Number(btn.dataset.root);
        if (sum && sum.root === root) { sum = null; drawSum(); return; }
        btn.disabled = true;
        const res = await post(`thread/${root}/summary`);
        btn.disabled = false;
        if (!res.facts) return;
        sum = { root, res };
        drawSum();
      });
      if (menu) menu.before(btn); else head.append(btn);
    }
    btn.dataset.root = String(th.root);
    const show = th.agents >= 2 || th.linked;               // several agents here, or a task room behind the thread
    if (btn.hidden !== !show) btn.hidden = !show;
  }

  // ---------------------------------------------------------------- glossary

  let panel = null;
  function wordEl(e) {
    const box = el("div", { class: "plain-g-exp" });
    const fill = (res) => box.replaceChildren(...(res.state === "ok"
      ? [byModel("plain.glossary.by_model", res), el("div", { class: "plain-text", text: res.text })] : [stateEl(res)]));
    if (e.meaning) fill({ state: "ok", ...e.meaning });
    const b = e.meaning ? null : el("button", { type: "button", class: "cs-btn sm ghost plain-g-btn", text: t("plain.glossary.explain") });
    if (b) b.addEventListener("click", async () => {
      b.disabled = true;
      const res = await post(`glossary/${encodeURIComponent(e.word)}/explain`);
      fill(res);
      if (res.state === "ok") b.remove(); else b.disabled = false;
    });
    return el("div", { class: "plain-g-row", "data-word": e.word, "data-kind": e.kind },
      el("div", { class: "plain-g-l1" },
        el("span", { class: "plain-g-word", text: e.word }),
        el("span", { class: "plain-g-count" }, num(e.count, "plain.glossary.count")),
        el("span", { class: "plain-who", text: e.agents.join(", ") })),
      el("div", { class: "plain-g-l2" },
        el("a", { class: "plain-link plain-g-first", href: `#m${e.first_msg}`, onclick: () => { panel.hidden = true; },
          text: t("plain.glossary.first") }),
        el("span", { class: "plain-g-id", text: `#${e.first_msg}` }),
        el("time", { class: "plain-t", text: when(e.first_at) }), b),
      box);
  }

  async function openGlossary() {
    if (!panel) {
      panel = el("div", { class: "modal plain-g", id: "plain-g", hidden: true },
        el("div", { class: "modal-p plain-g-p", role: "dialog", "aria-modal": "true", "aria-label": t("plain.glossary.title") },
          el("div", { class: "plain-g-h" }, el("h2", { text: t("plain.glossary.title") }),
            el("button", { type: "button", class: "cs-btn icon", "aria-label": t("plain.close"), title: t("plain.close"), text: "\u00d7",
              onclick: () => { panel.hidden = true; } })),
          el("p", { class: "plain-note", text: t("plain.glossary.intro") }),
          el("div", { class: "plain-g-list", id: "plain-g-list" })));
      panel.addEventListener("click", (e) => { if (e.target === panel) panel.hidden = true; });
      document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) panel.hidden = true; });
      document.body.append(panel);
    }
    panel.hidden = false;
    const list = document.getElementById("plain-g-list");
    list.replaceChildren(el("div", { class: "plain-note", text: "\u2026" }));
    let d;
    try { d = await get("glossary"); } catch (e) { list.replaceChildren(stateEl({ state: "failed" })); return; }
    list.replaceChildren(...(d.entries.length ? d.entries.map(wordEl) : [el("div", { class: "plain-note", text: t("plain.glossary.empty") })]));
  }

  function sideEntry() {
    const head = document.querySelector("#side .side-head");
    if (!head || document.getElementById("plain-g-open")) return;
    head.append(el("button", { type: "button", class: "cs-btn sm ghost plain-g-open", id: "plain-g-open",
      text: t("plain.glossary.open"), onclick: openGlossary }));
  }

  // ---------------------------------------------------------------- watching the page

  let asking = false;
  async function scan() {
    sideEntry();
    const need = [], now = Date.now();
    for (const m of document.querySelectorAll(".msg[data-id]")) {
      const id = Number(m.dataset.id), k = kind.get(id);
      if (k === "agent") dress(m, id);
      else if (k === undefined && !m.classList.contains("deleted") && now - (asked.get(id) || 0) > 3000) need.push(id);
    }
    paneHead();
    if (!need.length || asking) return;
    asking = true;
    for (const id of need) asked.set(id, now);
    try {
      const r = await get(`marks?ids=${need.slice(0, 400).join(",")}`);
      const pending = new Set(r.pending);
      for (const id of need.slice(0, 400)) if (!pending.has(id)) kind.set(id, r.agent.includes(id) ? "agent" : "other");
    } catch (e) { /* the next look asks again */ }
    asking = false;
    queue();
  }
  let queued = false;
  function queue() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; scan(); });
  }

  async function start() {
    try { S = await (await fetch(BASE + "strings.json", { credentials: "same-origin" })).json(); } catch (e) { S = {}; }
    new MutationObserver(queue).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"] });
    setInterval(queue, 4000);            // a turn that was still running gets its button when it is done
    queue();
  }
  start();
})();
