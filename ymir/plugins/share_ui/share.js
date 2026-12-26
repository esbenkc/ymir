// The share plugin's part of the page: a small percent icon on each thread row and each channel row (the part of
// the text that people wrote; the designer's one mark element), with the split and the time since the last human message in its hover text.
// It talks to /api/x/share/ only and changes none of the app's own code: it watches the lists the app draws and
// puts its icon on the rows. Every word a person reads comes from strings.json next to this file; a slot with no
// text shows as [its id] followed by its values.
(function () {
  "use strict";
  const API = "api/x/share/";
  const BASE = "static/plugins/share/";
  const GAP_MS = 1500;                      // at most one round of requests in this time
  let S = {};
  const seen = new Map();                   // "t:<message id>" | "c:<channel id>" | "general" -> the server's answer
  let timer = null, busy = false, again = false, last = 0;

  const t = (id, vars) => {
    const vals = vars || {};
    if (!S[id]) return [`[${id}]`, ...Object.values(vals)].join(" ");
    let s = S[id];
    for (const k of Object.keys(vals)) s = s.split(`{${k}}`).join(String(vals[k]));
    return s;
  };
  const get = async (path) => {
    const r = await fetch(API + path, { credentials: "same-origin" });
    if (!r.ok) throw new Error(String(r.status));
    return r.json();
  };
  const when = (ts) => {
    const d = new Date(ts * 1000), p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const ago = (ts) => {
    const min = Math.max(0, Math.floor((Date.now() / 1000 - ts) / 60));
    if (min < 1) return t("share.ago.now");
    if (min < 60) return t("share.ago.min", { n: min });
    if (min < 48 * 60) return t("share.ago.h", { n: Math.floor(min / 60) });
    return t("share.ago.d", { n: Math.floor(min / 1440) });
  };
  const tok = (n) => Math.round(n);

  // The hover text of one icon: one line per fact.
  function tip(v) {
    if (v.state === "NO_MESSAGES") return t("share.tip.none");
    const k = v.tokens, lines = [];
    if (v.state === "PART_NOT_COUNTED") {
      lines.push(t("share.tip.part", { names: v.sources.not_counted.join(", ") }));
      lines.push(t("share.tip.human_part", { tokens: tok(k.human) }));
    } else lines.push(t("share.tip.human", { pct: `${v.percent} %`, tokens: tok(k.human) }));
    lines.push(t("share.tip.agent", { tokens: tok(k.agent) }));
    if (v.chars.unverified) lines.push(t("share.tip.unverified", { tokens: tok(k.unverified) }));
    if (v.chars.other) lines.push(t("share.tip.other", { tokens: tok(k.other) }));
    if (v.older) lines.push(t("share.tip.unmarked", { tokens: tok(v.unmarked_chars / 3.5), pct: `${v.percent_marked} %` }));
    lines.push(v.last_human ? t("share.tip.last_human", { time: when(v.last_human), ago: ago(v.last_human) }) : t("share.tip.no_human"));
    if (v.sources.counted.length) lines.push(t("share.tip.counted", { names: v.sources.counted.join(", ") }));
    return lines.join("\n");
  }

  // Put the mark for answer `v` into `host` (before `before` when given): the one element every mark uses,
  // <span class="mk k-share" data-t="{tone}" style="--f:0..1"><i class="g"></i><b class="l">{label}</b></span>.
  // Tones: me = a number, warn = a part is not counted (no number), none = no messages. Writes to the page only
  // when what the mark shows is new, so the watcher below does not wake itself.
  function draw(host, v, before) {
    let mk = host.querySelector(":scope > .k-share");
    if (!v) { if (mk) mk.remove(); return; }
    const title = tip(v);
    const sig = `${v.state}|${v.percent}|${v.percent_counted}|${v.chars.unverified > 0}|${v.older}|${title}`;
    if (mk && mk.dataset.sig === sig) return;
    if (!mk) {
      mk = document.createElement("span");
      mk.className = "mk k-share";
      host.insertBefore(mk, before && before.parentNode === host ? before : null);
    }
    const [tone, f, label] = v.state === "OK" ? ["me", v.percent / 100, `${v.percent}%`]
      : v.state === "PART_NOT_COUNTED" ? ["warn", (v.percent_counted || 0) / 100, t("share.label.part")]
        : ["none", 0, "\u2013"];
    const g = document.createElement("i"), l = document.createElement("b");
    g.className = "g";
    g.dataset.s = "";
    l.className = "l";
    l.textContent = label;
    mk.replaceChildren(g, l);
    mk.dataset.sig = sig;
    mk.dataset.t = tone;
    mk.dataset.state = v.state;
    mk.style.setProperty("--f", String(f));
    if (v.chars.unverified > 0) mk.dataset.unverified = "1"; else delete mk.dataset.unverified;
    if (v.older) mk.dataset.old = "1"; else delete mk.dataset.old;
    mk.title = title;
    mk.setAttribute("aria-label", title);
    mk.setAttribute("role", "img");
  }

  // The thread rows on the page: the rows of the main list and the first post of the open thread.
  const threadRows = () => [...document.querySelectorAll("#feed .feed-in > .msg[data-id], #pane-feed .thead > .msg[data-id]")];
  const chanRows = () => [...document.querySelectorAll("#nav-channels .nav-row[data-ch]")];

  function paint() {
    for (const row of threadRows()) {
      const host = row.querySelector(":scope > .m-c > .m-h") || row.querySelector(":scope > .m-c");
      if (host) draw(host, seen.get(`t:${row.dataset.id}`));
    }
    for (const row of chanRows()) {
      const a = row.querySelector(":scope > .nav-i");
      if (a) draw(a, seen.get(`c:${row.dataset.ch}`), a.querySelector(":scope > .nav-b"));
    }
    const gen = document.querySelector('[data-nav="general"]');
    if (gen) draw(gen, seen.get("general"), gen.querySelector(":scope > .nav-b"));
  }

  async function refresh() {
    if (busy) { again = true; return; }
    busy = true;
    last = Date.now();
    try {
      const ids = [...new Set(threadRows().map((r) => r.dataset.id))].filter((x) => /^\d+$/.test(x)).slice(0, 500);
      const [th, ch] = await Promise.all([
        ids.length ? get(`threads?ids=${ids.join(",")}`) : { threads: [] },
        get("channels"),
      ]);
      for (const id of ids) seen.delete(`t:${id}`);
      for (const v of th.threads) seen.set(`t:${v.id}`, v);
      for (const k of [...seen.keys()]) if (k.startsWith("c:")) seen.delete(k);
      for (const v of ch.channels) seen.set(`c:${v.id}`, v);
      seen.set("general", ch.general);
      paint();
    } catch (e) { /* the next change of the page asks again */ }
    busy = false;
    if (again) { again = false; soon(); }
  }

  function soon() {
    clearTimeout(timer);
    timer = setTimeout(refresh, Math.max(300, GAP_MS - (Date.now() - last)));
  }

  // The app redraws its rows after each change it gets from the server. A redraw that is not this script's own
  // puts the icons back at once from what is known, then asks the server for the new numbers.
  const own = (n) => n.nodeType === 1 && n.classList.contains("k-share");
  function changed(records) {
    const foreign = records.some((r) => !(r.target.nodeType === 1 && r.target.closest(".k-share"))
      && ![...r.addedNodes, ...r.removedNodes].every(own));
    if (!foreign) return;
    paint();
    soon();
  }

  async function start() {
    try { S = await (await fetch(BASE + "strings.json")).json(); } catch (e) { /* the slot ids show */ }
    const watch = new MutationObserver(changed);
    for (const sel of ["#feed", "#pane-feed", "#nav-channels"]) {
      const box = document.querySelector(sel);
      if (box) watch.observe(box, { childList: true, subtree: true });
    }
    refresh();
    setInterval(() => { if (!document.hidden) refresh(); }, 30000);   // other channels change with no redraw here
    setInterval(paint, 60000);                                         // the "how long ago" text
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
