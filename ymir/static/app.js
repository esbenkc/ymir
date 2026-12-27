/* Ymir: a self-hosted office for one person and their agents. Vanilla JS, no build step, nothing from outside.
   #general is the feed of depth-0 posts; a post opens its thread in the pane on the right (a full-screen sheet on a
   phone); a reply in a thread opens its sub-thread in the same pane with a breadcrumb; depth 2 has no thread. A channel
   is a pinned post whose children are the stream. All URLs are relative, so the app also works under a sub-path. */
(function () {
  "use strict";

  const API = "api/";
  const LIMIT = 50;
  const MAX_UPLOAD = 25 * 1024 * 1024;
  const MAX_TEXT = 40000;                    // server.py MAX_TEXT; a longer text is sent as an attached .txt file
  const {                                                            // lib.js: pure logic, shared with tests/test_ui.py
    P, isoMs, secMs, clock, dayKey, dayLabel, fullTime, rel, size, schedText, safeHref, md,
    pasteStats, isBigPaste, pasteLabel, pasteFence,
  } = window.YmirLib;
  const AV_COLORS = ["#2f8a4f", "#8a5bc4", "#2c8a92", "#d4892a", "#4a74c9", "#c2447a", "#7d8a99", "#c4493a"];
  const phone = matchMedia("(max-width: 760px)");


  const S = {
    me: "you", meName: "You", ceoName: "Odin", rev: 0, agents: new Map(), channels: new Map(), unread: {},
    msgs: new Map(), lists: new Map(),                               // lists: "general" | "<parent id>" -> {ids, more, loaded}
    view: { kind: "general" }, pane: null, hl: null, search: { q: "", results: null },
    work: new Map(),                                                   // message id -> author, while status is working
    locked: false, booted: false,
  };
  const $ = (sel, root = document) => root.querySelector(sel);

  // ---- DOM helpers ----

  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k === "html") el.innerHTML = v;                          // only ever md() output, which escapes first
      else if (k === "style" && typeof v === "object") for (const [p, val] of Object.entries(v)) el.style.setProperty(p, val);
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid);
    return el;
  }

  function icon(paths, cls = "ic") {
    const ns = "http://www.w3.org/2000/svg";
    const el = document.createElementNS(ns, "svg");
    el.setAttribute("viewBox", "0 0 24 24");
    el.setAttribute("aria-hidden", "true");
    el.setAttribute("class", cls);
    for (const d of paths) {
      const p = document.createElementNS(ns, "path");
      p.setAttribute("d", d);
      el.append(p);
    }
    return el;
  }

  const btn = (label, onclick, cls = "cs-btn outline", extra = {}) =>
    h("button", { type: "button", class: cls, onclick, ...extra }, ...[].concat(label));

  // A growing compose box must not move the history. Setting height "auto" for a moment made the feed
  // taller, the browser clamped its scroll, and the late scroll event then un-stuck it. Now each feed keeps its
  // distance from the bottom (0 when stuck), and the text box keeps its own scroll.
  function grow(el, max) {
    const feeds = [...document.querySelectorAll(".feed")].filter((b) => b.clientHeight).map((b) =>
      ({ b, d: b._st && b._st.stick ? 0 : b.scrollHeight - b.scrollTop - b.clientHeight }));
    const top = el.scrollTop;
    el.style.height = "auto";
    const want = Math.min(el.scrollHeight + 2, max || 99999);
    el.style.height = `${want}px`;
    el.scrollTop = top;
    for (const { b, d } of feeds) { b._prog = Date.now(); b.scrollTop = b.scrollHeight - b.clientHeight - d; }
  }

  function newKey() {
    const a = new Uint8Array(16);
    crypto.getRandomValues(a);
    return Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // ---- network ----

  async function api(url, { method, body, raw, headers, signal } = {}) {
    const m = method || (body !== undefined || raw !== undefined ? "POST" : "GET");
    const init = { method: m, credentials: "same-origin", cache: "no-store", headers: { ...(headers || {}) }, signal };
    if (raw !== undefined) init.body = raw;
    else if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let r;
    let data = {};
    try {
      r = await fetch(url, init);
    } catch (e) {
      const err = new Error(signal && signal.aborted ? "timeout" : "no connection");
      err.offline = true;
      throw err;
    }
    try { data = await r.json(); } catch (e) { /* empty or HTML */ }
    if (!r.ok) {
      const err = new Error((data && data.error) || `HTTP ${r.status}`);
      err.status = r.status;
      err.data = data || {};
      throw err;
    }
    return data;
  }

  async function kapi(path, opts) {                                     // 401/403: this browser is not signed in
    try {
      return await api(API + path, opts);
    } catch (e) {
      if (e.status === 401 || e.status === 403) locked();
      throw e;
    }
  }

  function locked() {
    if (S.locked) return;
    S.locked = true;
    $("#locked").hidden = false;
  }

  // ---- toast and confirm ----

  const T = { timer: null, tick: null, undo: null };

  function toast(text, { undo = null, ms = 3200 } = {}) {
    clearTimeout(T.timer);
    clearInterval(T.tick);
    T.undo = undo;
    const until = Date.now() + ms;
    const paint = () => { $("#toast-t").textContent = typeof text === "function" ? text(Math.max(0, Math.ceil((until - Date.now()) / 1000))) : text; };
    paint();
    if (typeof text === "function") T.tick = setInterval(paint, 250);
    $("#toast-undo").hidden = !undo;
    const bar = $("#toast-bar");
    bar.hidden = !undo;
    if (undo) {
      bar.style.transition = "none";
      bar.style.transform = "scaleX(1)";
      void bar.offsetWidth;
      bar.style.transition = `transform ${ms}ms linear`;
      bar.style.transform = "scaleX(0)";
    }
    $("#toast").hidden = false;
    T.timer = setTimeout(hideToast, ms);
  }

  function hideToast() {
    clearTimeout(T.timer);
    clearInterval(T.tick);
    T.undo = null;
    $("#toast").hidden = true;
  }

  let askResolve = null;
  function ask({ title, text = "", lines = [], note = "", ok = "OK", alt = "", cancel = "Cancel", danger = false }) {
    if (askResolve) askResolve(false);
    $("#confirm-t").textContent = title;
    const b = $("#confirm-b");
    b.textContent = "";
    if (text) b.append(h("p", { text }));
    if (lines.length) b.append(h("ul", {}, lines.map((l) => h("li", { text: l }))));
    if (note) b.append(h("p", { class: "note", text: note }));
    $("#confirm-ok").textContent = ok;
    $("#confirm-ok").className = `cs-btn ${danger ? "danger" : "primary"}`;
    $("#confirm-no").textContent = cancel;
    $("#confirm-alt").hidden = !alt;
    $("#confirm-alt").textContent = alt;
    $("#confirm").hidden = false;
    setTimeout(() => $("#confirm-ok").focus(), 0);
    return new Promise((res) => { askResolve = res; });
  }

  function closeAsk(v) {
    $("#confirm").hidden = true;
    const r = askResolve;
    askResolve = null;
    if (r) r(v);
  }

  // An agent's title works as a tag (@COO) when it is one word and only that agent has it (store.parse_mentions).
  function titleTag(a) {
    const t = String((a && a.title) || "").trim().toLowerCase();
    if (!t || a.model === "bridge" || !/^[a-z\u00e0-\u00ff][\w\u00e0-\u00ff-]*$/.test(t) || t === S.me || t === S.meName.toLowerCase()) return "";
    for (const b of S.agents.values()) {
      if (b.handle === t || b.name.toLowerCase() === t) return "";
      if (b !== a && b.model !== "bridge" && String(b.title || "").trim().toLowerCase() === t) return "";
    }
    return t;
  }

  function mentionNames() {                                             // who @Name may mean in a message
    const out = [];
    for (const a of S.agents.values()) out.push([a.name, "agent"]);
    for (const a of S.agents.values()) if (titleTag(a)) out.push([a.title, "agent"]);   // @COO
    out.push([S.meName, "me"]);
    return out;
  }

  // ---- the store on this page: messages, lists, agents, channels ----

  function putMsg(m) {
    if (!m || m.id == null) return;
    const old = S.msgs.get(m.id);
    const merged = { ...(old || {}), ...m };
    if (!m.repliers && old && old.repliers) merged.repliers = old.repliers;
    if (old && old._v) merged._v = old._v;
    S.msgs.set(m.id, merged);
    if (m.status === "working" && !m.deleted) S.work.set(m.id, m.author);
    else S.work.delete(m.id);
    const key = m.parent_id == null ? "general" : String(m.parent_id);
    const L = S.lists.get(key);
    if (L && L.loaded && !L.ids.includes(m.id) && (!L.more || !L.ids.length || m.id > L.ids[0])) {
      L.ids.push(m.id);
      L.ids.sort((a, b) => a - b);
    }
    if (!old && m.parent_id != null) {                                  // a new reply: the parent's "Odin, Pip" line
      const p = S.msgs.get(m.parent_id);
      if (p && m.author_name && m.author !== S.me) {
        const r = (p.repliers || []).slice();
        if (!r.includes(m.author_name) && r.length < 4) r.push(m.author_name);
        p.repliers = r;
      }
    }
  }

  function bump(m) { if (m) m._v = (m._v || 0) + 1; }

  async function loadList(key, { older = false } = {}) {
    let L = S.lists.get(key);
    if (!L) { L = { ids: [], more: false, loaded: false }; S.lists.set(key, L); }
    const before = older && L.ids.length ? `&before=${L.ids[0]}` : "";
    const d = await kapi(`children?parent=${encodeURIComponent(key)}&limit=${LIMIT}${before}`);
    for (const p of d.path || []) putMsg(p);
    if (d.node) putMsg(d.node);
    const ids = new Set(L.ids);
    for (const m of d.messages || []) { putMsg(m); ids.add(m.id); }
    L.ids = [...ids].sort((a, b) => a - b);
    if (older || !L.loaded) L.more = (d.messages || []).length >= LIMIT;
    L.loaded = true;
    return d;
  }

  function pathOf(id) {                                                 // [depth 0, …, id] from what this page has
    const out = [];
    let cur = S.msgs.get(id);
    while (cur) {
      out.unshift(cur);
      cur = cur.parent_id != null ? S.msgs.get(cur.parent_id) : null;
    }
    return out;
  }

  function applyState(d) {
    if (d.cards) cardProviders = d.cards;
    if (d.me) S.me = d.me;
    if (d.user_name) S.meName = d.user_name;
    if (d.ceo) S.ceo = d.ceo;
    if (d.ceo_name) S.ceoName = d.ceo_name;
    if (d.localVoice && !S.localVoice && !NOTCH) {
      S.localVoice = true;
      $(".side-nav").append(h("a", {class:"nav-i", href:"#settings", text:"Settings"}));
      syncSpeech();
    }
    if (d.voice !== undefined) S.voice = !!d.voice;               // optional dictation (YMIR_WHISPER_URL)
    if (d.me_avatar !== undefined) S.meAvatar = d.me_avatar;
    if (Array.isArray(d.agents)) S.agents = new Map(d.agents.filter((a) => a.status !== "retired").map((a) => [a.handle, a]));
    if (Array.isArray(d.channels)) S.channels = new Map(d.channels.filter((c) => c.status !== "dormant").map((c) => [c.msg_id, c]));
    if (Array.isArray(d.channels)) YmirLib.setChannels([...S.channels.values()]);
    if (d.unread) S.unread = d.unread;
    if (Array.isArray(d.focus)) S.focus = d.focus;
    if (Array.isArray(d.recent)) S.recent = d.recent;
  }

  function applyChanges(d) {
    const msgs = d.messages || [];
    for (const a of d.agents || []) {
      if (a.status === "active") S.agents.set(a.handle, { ...(S.agents.get(a.handle) || {}), ...a });
      else S.agents.delete(a.handle);
    }
    for (const c of d.channels || []) {
      if (c.status === "active") S.channels.set(c.msg_id, c);
      else S.channels.delete(c.msg_id);
    }
    if ((d.channels || []).length) YmirLib.setChannels([...S.channels.values()]);
    if (d.unread) S.unread = d.unread;
    if (Array.isArray(d.focus)) { const was = JSON.stringify(S.focus); S.focus = d.focus; if (was !== JSON.stringify(S.focus)) { renderFocus(); if (S.pane) renderPane(); } }
    if (Array.isArray(d.recent)) S.recent = d.recent;
    for (const m of msgs) putMsg(m);
    if (Number.isFinite(d.rev)) S.rev = Math.max(S.rev, d.rev);
    if (msgs.length || (d.agents || []).length || (d.channels || []).length) {
      renderAll();
      if (!d.unread) stateSoon();
    }
  }

  let stateT = null;
  function stateSoon(ms = 800) {
    clearTimeout(stateT);
    stateT = setTimeout(async () => {
      try { applyState(await kapi("state")); renderNav(); renderFocus(); } catch (e) { /* the next poll tries again */ }
    }, ms);
  }

  // Long-poll /api/wait: {reset} = the store is new (reload), {more} = a capped page (ask again at once).
  async function poll() {
    let backoff = 1000;
    for (;;) {
      if (S.locked) return;
      const ctl = new AbortController();
      const timer = setTimeout(() => ctl.abort(), 40000);
      try {
        const d = await kapi(`wait?rev=${S.rev}`, { signal: ctl.signal });
        clearTimeout(timer);
        backoff = 1000;
        if (d.reset) { location.reload(); return; }
        applyChanges(d);
      } catch (e) {
        clearTimeout(timer);
        if (e.status === 401 || e.status === 403) return;
        await sleep(backoff);
        backoff = Math.min(backoff * 2, 30000);
      }
    }
  }

  // ---- read marks: the open stream is read while the page is visible and focused ----

  function readNode() {
    if (S.view.kind === "general") return "general";
    if (S.view.kind === "channel") return `m:${S.view.id}`;
    return null;
  }

  let readT = null;
  function markReadSoon() {
    clearTimeout(readT);
    readT = setTimeout(async () => {
      const node = readNode();
      if (!node || document.visibilityState !== "visible" || !document.hasFocus()) return;
      if (!(S.unread[node] > 0) && !(node === "general" && S.unread.mentions > 0)) return;
      S.unread[node] = 0;
      if (node === "general") S.unread.mentions = 0;
      renderNav();
      try { await kapi("read", { body: { node } }); stateSoon(300); } catch (e) { /* next time */ }
    }, 700);
  }

  // ---- navigation: #general, #c<channel id>, #t<thread node id>, #m<message id>, #s=<query> ----

  function go(hash) {
    if (location.hash === hash) route();
    else location.hash = hash;
  }

  function viewHash() {
    if (S.view.kind === "channel") return `#c${S.view.id}`;
    if (S.view.kind === "search") return `#s=${encodeURIComponent(S.search.q)}`;
    return "#general";
  }

  // Each navigation gets a number. A slow load from an earlier click must never take the pane back from a later one
  // (click thread A, then B: A's answer may come last and must not show A under the hash of B).
  let routeSeq = 0;

  async function route() {
    const seq = ++routeSeq;
    document.body.classList.remove("side-open");
    let hs = location.hash.replace(/^#/, "");
    try { hs = decodeURIComponent(hs); } catch (e) { /* keep it raw */ }
    if (hs !== "settings") SET.on = false;                             // any other place takes the place of Settings
    let m;
    try {
      if (!hs || hs === "general") { setView({ kind: "general" }); setPane(null); }
      else if ((m = /^c(\d+)$/.exec(hs))) { setView({ kind: "channel", id: Number(m[1]) }); setPane(null); }
      else if ((m = /^t(\d+)$/.exec(hs))) await openNode(Number(m[1]), null, seq);
      else if ((m = /^m(\d+)$/.exec(hs))) await locate(Number(m[1]), seq);
      else if (hs === "settings") { setView(S.view); setPane(null); await openSettings(seq); }
      else if ((m = /^s=(.*)$/.exec(hs))) {
        S.search.q = m[1];
        $("#q").value = m[1];
        setView({ kind: "search" });
        setPane(null);
        runSearch();
      } else { setView({ kind: "general" }); setPane(null); }
    } catch (e) {
      if (seq !== routeSeq) return;                                    // the user has moved on: not their problem any more
      if (e.status === 404 || e.status === 400) { toast("That message does not exist."); go("#general"); }
      else if (e.status !== 401) toast(`Error: ${e.message}.`);
    }
  }

  function setView(v) {
    const same = S.view.kind === v.kind && S.view.id === v.id;
    S.view = v;
    if (!same || !S.booted) {
      if (v.kind === "general") loadList("general").then(renderAll, fail);
      if (v.kind === "channel") loadList(String(v.id)).then(renderAll, fail);
      if (phone.matches) { const f = $("#feed"); if (f._st) f._st = null; }
    }
    renderAll();
  }

  function setPane(id) {
    const was = S.pane && S.pane.id;
    S.pane = id == null ? null : { id };
    if (id != null && id !== was) loadList(String(id)).then(() => { renderAll(); if (!phone.matches) PANE.focus(); }, fail);
    renderAll();
  }

  function fail(e) {
    if (e && e.status !== 401) toast(`Could not load: ${e.message}.`);
  }

  // Open the thread of node id (depth 0: its thread; depth 1: its sub-thread), in the stream it belongs to.
  async function openNode(id, hl, seq) {
    // A message that is already on the page (the usual click) opens at once; setPane loads its replies. Only a cold
    // link waits for the server first.
    const have = S.booted ? S.msgs.get(id) : null;
    const hp = have ? pathOf(id) : [];
    const known = have && have.depth < 2 && hp.length === have.depth + 1;
    const d = known ? { node: have, path: hp } : await loadList(String(id));
    if (seq != null && seq !== routeSeq) return;
    const node = d.node || S.msgs.get(id);
    if (!node) throw Object.assign(new Error("not found"), { status: 404 });
    const root = (d.path && d.path[0]) || node;
    // From #general a channel (and its sub-threads) opens in the pane, so you stay in your flow.
    const stay = S.view.kind === "general" && S.channels.has(root.id);
    if (node.depth === 0 && S.channels.has(node.id) && !stay) { setView({ kind: "channel", id: node.id }); setPane(null); return; }
    if (node.depth >= 2) { await openNode(node.parent_id, node.id, seq); return; }
    setView(S.channels.has(root.id) && !stay ? { kind: "channel", id: root.id } : { kind: "general" });
    if (hl != null) S.hl = hl;
    setPane(node.id);
    markOpened(node.id);
  }

  // A deep link #m<id>: the message in its thread, highlighted.
  async function locate(id, seq) {
    const stale = () => seq != null && seq !== routeSeq;
    const d = await loadList(String(id));
    if (stale()) return;
    const m = d.node;
    if (!m) throw Object.assign(new Error("not found"), { status: 404 });
    const root = (d.path || [])[0] || m;
    if (m.depth === 0) {
      if (S.channels.has(m.id)) { setView({ kind: "channel", id: m.id }); setPane(null); return; }
      setView({ kind: "general" });
      await ensureIn("general", m.id);
      if (stale()) return;
      S.hl = m.id;
      setPane(m.id);
      return;
    }
    if (m.depth === 1 && S.channels.has(root.id)) {                    // a post in a channel's stream
      await ensureIn(String(root.id), m.id);
      if (stale()) return;
      S.hl = m.id;
      setView({ kind: "channel", id: root.id });
      setPane(null);
      return;
    }
    await ensureIn(String(m.parent_id), m.id);
    if (stale()) return;
    setView(S.channels.has(root.id) ? { kind: "channel", id: root.id } : { kind: "general" });
    S.hl = m.id;
    setPane(m.parent_id);
  }

  async function ensureIn(key, id) {                                    // load older pages until id is in the list
    let L = S.lists.get(key);
    if (!L || !L.loaded) { await loadList(key); L = S.lists.get(key); }
    for (let i = 0; i < 20 && !L.ids.includes(id) && L.more; i++) await loadList(key, { older: true });
  }

  function openThreadOf(m) {
    if (m.depth === 0 && S.channels.has(m.id) && S.view.kind !== "general") go(`#c${m.id}`);
    else go(`#t${m.id}`);
  }

  function closePane() {
    go(viewHash());
  }

  // ---- rendering: the sidebar ----

  function agentColor(handle) {
    if (handle === S.ceo) return "#5856d6";
    let x = 0;
    for (const c of String(handle)) x = (x * 31 + c.charCodeAt(0)) >>> 0;
    return AV_COLORS[x % AV_COLORS.length];
  }

  function working(handle) {
    const a = S.agents.get(handle);
    if (a && a.working) return true;
    for (const who of S.work.values()) if (who === handle) return true;
    return false;
  }

  function badge(el, n, at) {
    const b = el.querySelector(".nav-b");
    b.hidden = !(n > 0);
    b.textContent = n > 99 ? "99+" : String(n || "");
    b.classList.toggle("at", !!at);
    el.classList.toggle("unread", n > 0);
  }

  function renderNav() {
    const v = S.view;
    const gen = $('[data-nav="general"]');
    gen.classList.toggle("on", v.kind === "general");
    badge(gen, S.unread.general || 0, (S.unread.mentions || 0) > 0);

    const chans = [...S.channels.values()].sort((a, b) => a.name.localeCompare(b.name, "en"));
    $("#nav-ch-h").hidden = !chans.length;
    // Rebuild a list only when what it shows changes. A live agent turn calls this every ~0.6 s; replacing the rows
    // each time lost hover and focus and made the sidebar flicker. Badges update in place below.
    const chBox = $("#nav-channels");
    const chSig = chans.map((c) => `${c.msg_id}:${c.name}:${v.kind === "channel" && v.id === c.msg_id}`).join("|");
    if (chBox.dataset.sig !== chSig) {
    chBox.dataset.sig = chSig;
    chBox.replaceChildren(...chans.map((c) => {
      const el = h("a", { class: `nav-i${v.kind === "channel" && v.id === c.msg_id ? " on" : ""}`, href: `#c${c.msg_id}` },
        h("span", { class: "nav-hash", text: "#" }), h("span", { class: "nav-t", text: c.name }), h("span", { class: "nav-b", hidden: true }));
      // Channels are the CEO agent's to run: quiet unless an agent tagged you there (then count those only).
      const at = S.unread[`at:m:${c.msg_id}`] || 0;
      badge(el, at, at > 0);
      el.classList.toggle("quiet-new", !at && (S.unread[`m:${c.msg_id}`] || 0) > 0);
      const more = h("button", { type: "button", class: "nav-more", title: `Overview of #${c.name}`, "aria-label": `Overview of #${c.name}`,
                                 onpointerenter: () => { chanInfo(c.msg_id).catch(() => {}); },   // prefetch: the click shows it at once
                                 onclick: (e) => { e.preventDefault(); e.stopPropagation(); chanPop(c, e.currentTarget); } },
        icon(["M5 12h.01", "M12 12h.01", "M19 12h.01"]));
      return h("div", { class: "nav-row", "data-ch": String(c.msg_id) }, el, more);
    }));
    }
    for (const c of chans) {
      const el = chBox.querySelector(`.nav-row[data-ch="${c.msg_id}"] .nav-i`);
      if (!el) continue;                                               // same quiet rule as the rebuild above
      const at = S.unread[`at:m:${c.msg_id}`] || 0;
      badge(el, at, at > 0);
      el.classList.toggle("quiet-new", !at && (S.unread[`m:${c.msg_id}`] || 0) > 0);
    }

    const paneRoot = S.pane && S.pane.id != null ? (pathOf(S.pane.id)[0] || {}).id : null;
    const ags = [...S.agents.values()].filter((a) => a.model !== "bridge").sort((a, b) => (a.handle === S.ceo ? -1 : b.handle === S.ceo ? 1 : a.name.localeCompare(b.name, "en")));
    const agBox = $("#nav-agents");
    const agSig = ags.map((a) => [a.handle, a.name, a.title, a.schedule, a.home_msg_id, a.avatar || 0, working(a.handle),
      a.home_msg_id && (paneRoot === a.home_msg_id || (v.kind === "channel" && v.id === a.home_msg_id))].join(":")).join("|");
    if (agBox.dataset.sig !== agSig) agBox.dataset.sig = agSig, agBox.replaceChildren(...ags.map((a) => {
      const busy = working(a.handle);
      const on = a.home_msg_id && (paneRoot === a.home_msg_id || (v.kind === "channel" && v.id === a.home_msg_id));
      return h("button", {
        type: "button", class: `nav-i${on ? " on" : ""}`, title: [a.name, a.title, schedText(a.schedule), busy ? "working now" : ""].filter(Boolean).join(" · "),
        onclick: () => openAgent(a),
      },
        a.avatar ? h("span", { class: `nav-av${busy ? " work" : ""}` }, avImg(a.handle, a.avatar)) : h("span", { class: `nav-dot${busy ? " work" : ""}` }),
        h("span", { class: "nav-t", text: a.name }), a.title ? h("span", { class: "nav-s", text: a.title }) : null);
    }));

    const total = (S.unread.general || 0) + chans.reduce((n, c) => n + (S.unread[`at:m:${c.msg_id}`] || 0), 0);
    document.title = total ? `(${total}) Ymir` : "Ymir";
    $("#burger-dot").hidden = !total;
  }

  function openAgent(a) {
    if (a.home_msg_id) { go(S.channels.has(a.home_msg_id) ? `#c${a.home_msg_id}` : `#t${a.home_msg_id}`); return; }
    go("#general");
    setTimeout(() => MAIN.prefill(a.name, { kind: "agent", handle: a.handle }), 0);
  }

  // ---- rendering: messages ----

  // Profile pictures: every agent gets a generated one (initials), and you set yours by clicking your own avatar.
  function avImg(handle, ver) {
    return h("img", { class: "av-img", src: `avatar/${encodeURIComponent(handle)}?v=${ver}`, alt: "", draggable: "false",
      onerror: (e) => { const p = e.target.parentNode; if (p) p.classList.remove("pic"); e.target.remove(); } });
  }
  function agentAv(handle, name, tag) {
    const a = S.agents.get(handle);
    const el = h(tag || "div", { class: "av", "aria-hidden": "true", style: { "--avc": agentColor(handle) }, text: (name || handle || "?").charAt(0).toUpperCase() });
    if (a && a.avatar) el.classList.add("pic"), el.append(avImg(handle, a.avatar));
    return el;
  }
  function meAv(name, tag) {
    const el = h(tag || "div", { class: "av me", "aria-hidden": "true", "data-me": "1", text: (name || S.meName || "Y").charAt(0).toUpperCase() });
    if (S.meAvatar) el.classList.add("pic"), el.append(avImg(S.me, S.meAvatar));
    return el;
  }
  function pickMyAvatar() {
    const inp = h("input", { type: "file", accept: "image/*" });
    inp.onchange = async () => {
      const file = inp.files && inp.files[0];
      if (!file) return;
      try {
        // crop to a centred square and scale to 256 px, so a phone photo fits the 2 MB limit
        const bmp = await createImageBitmap(file);
        const s = Math.min(bmp.width, bmp.height), cv = document.createElement("canvas");
        cv.width = cv.height = 256;
        cv.getContext("2d").drawImage(bmp, (bmp.width - s) / 2, (bmp.height - s) / 2, s, s, 0, 0, 256, 256);
        const blob = await new Promise((ok) => cv.toBlob(ok, "image/png"));
        const d = await kapi("avatar", { raw: blob, headers: { "Content-Type": "image/png" } });
        S.meAvatar = d.me_avatar;
        for (const el of document.querySelectorAll('.av[data-me="1"]')) {
          el.querySelectorAll("img").forEach((x) => x.remove());
          el.classList.add("pic"); el.append(avImg(S.me, S.meAvatar));
        }
        toast("Profile picture updated");
      } catch (e) { toast("Could not save the picture: " + (e.message || e)); }
    };
    inp.click();
  }

  function avatarEl(m) {
    const k = m.author_kind;
    if (k === "human") {
      const el = meAv(m.author_name);
      el.classList.add("pickable", "pf-open"); el.title = "Your profile";
      el.addEventListener("click", (e) => { e.stopPropagation(); openProfile(S.me); });
      return el;
    }
    if (k === "system") {
      return h("div", { class: "av sys", "aria-hidden": "true" }, icon(P.spark, "ic sm"));
    }
    const el = agentAv(m.author, m.author_name || m.author);
    if (S.agents.has(m.author)) {
      el.classList.add("pf-open"); el.title = `${m.author_name || m.author}: profile`;
      el.addEventListener("click", (e) => { e.stopPropagation(); openProfile(m.author); });
    }
    return el;
  }

  // ---- profile card: click a profile picture. A modal (like the image lightbox), so the thread and #general stay put. ----
  const PF = { handle: null, d: null, timer: null, seq: 0 };
  const MODELS = { opus: "Opus", sonnet: "Sonnet", haiku: "Haiku", bridge: "bridge", mock: "mock" };
  function durText(sec) {
    if (sec == null) return "-";
    if (sec < 90) return `${Math.round(sec)} s`;
    if (sec < 3600) return `${(sec / 60).toFixed(1)} min`;
    return `${(sec / 3600).toFixed(1)} h`;
  }
  function closeProfile() {
    $("#profile").hidden = true;
    clearInterval(PF.timer);
    PF.handle = PF.d = PF.timer = null;
    PF.seq++;
  }
  function pfGo(hash) { closeProfile(); go(hash); }
  async function openProfile(handle) {
    closePop();
    PF.handle = handle; PF.d = null;
    const seq = ++PF.seq;
    renderProfile();
    $("#profile").hidden = false;
    const load = async () => {
      try {
        const d = await kapi(`agents/${encodeURIComponent(handle)}/profile`);
        if (seq !== PF.seq) return;
        const sig = JSON.stringify(d);
        if (PF.sig === sig) return;                                    // nothing changed: keep open folds and scroll
        PF.sig = sig; PF.d = d;
        renderProfile();
      } catch (e) {
        if (seq === PF.seq && !PF.d) { PF.d = { err: e.status === 401 ? "Not logged in." : `Error: ${e.message}.` }; renderProfile(); }
      }
    };
    PF.sig = "";
    clearInterval(PF.timer);
    PF.timer = setInterval(() => { if (!document.hidden) load(); }, 6000);
    await load();
  }
  function pfStat(v, label, title) { return h("div", { class: "pf-stat", title: title || "" }, h("b", { text: String(v) }), h("span", { text: label })); }
  function pfRx(rx) {
    const order = ["🎯", "❤️", "👍", "👎"].filter((e) => rx && rx[e]);
    return order.length ? order.map((e) => `${e}${rx[e]}`).join(" ") : "-";
  }
  function renderProfile() {
    const box = $("#profile-p"), d = PF.d, hd = PF.handle;
    if (!hd) return;
    const me = hd === S.me;
    const a = me ? null : (d && d.agent) || S.agents.get(hd) || { handle: hd, name: hd };
    const name = me ? S.meName : a.name;
    const ver = me ? S.meAvatar : (d && d.avatar) || (S.agents.get(hd) || {}).avatar;
    const url = ver ? `avatar/${encodeURIComponent(hd)}?v=${ver}` : "";
    const open = new Set([...box.querySelectorAll("details[open]")].map((x) => x.dataset.k));
    const first = !box.querySelector("details");                        // first render with data: default folds apply
    const top = (box.querySelector(".pf-scroll") || {}).scrollTop || 0;
    const pic = h("button", { type: "button", class: `pf-pic${url ? "" : " none"}`, style: { "--avc": me ? "var(--berry)" : agentColor(hd) },
      title: url ? "View the picture" : "", onclick: () => { if (url) zoom(url); } },
      url ? h("img", { src: url, alt: "" }) : name.charAt(0).toUpperCase());
    const body = [];
    const foot = [];
    if (me) {
      body.push(h("div", { class: "pf-head" }, pic, h("div", { class: "pf-id" },
        h("h2", { class: "pf-name", text: name }), h("span", { class: "pf-sub", text: "You · every agent works for you" }))));
      if (d && d.week) {
        body.push(h("div", { class: "pf-stats" },
          pfStat(d.week.today, "messages, 24 h"), pfStat(d.week.messages, "messages, 7 days"),
          pfStat(d.week.threads, "new threads, 7 days"), pfStat(pfRx(d.reactions), "reactions given", "Your reactions to agent replies, 7 days")));
        if ((d.tagged || []).length) body.push(h("div", {}, h("p", { class: "pf-k", text: "You tag most" }),
          h("div", { class: "pf-chips" }, d.tagged.map((t) => h("button", { type: "button", class: "pf-chip", onclick: () => openProfile(t.handle) }, t.name, h("small", { text: String(t.n) }))))));
      }
      foot.push(h("button", { type: "button", class: "cs-btn outline", onclick: () => { closeProfile(); pickMyAvatar(); } }, "Change picture"));
    } else {
      const busy = d ? (d.working || []).length > 0 : working(hd);
      const status = busy ? "Working now" : a.next_run ? `Idle · next run ${whenText(a.next_run)}` : "Idle";
      body.push(h("div", { class: "pf-head" }, pic, h("div", { class: "pf-id" },
        h("h2", { class: "pf-name", text: name }),
        h("span", { class: "pf-sub", text: [a.title, MODELS[a.model] || a.model, a.schedule ? schedText(a.schedule) : ""].filter(Boolean).join(" · ") }),
        h("span", { class: "pf-status" }, h("i", { class: `pf-dot${busy ? " work" : ""}` }), status))));
      if (d && d.err) body.push(h("p", { class: "pf-muted", text: d.err }));
      else if (!d) body.push(h("p", { class: "pf-muted", text: "Loading…" }));
      else {
        if (d.why) body.push(h("p", { class: "pf-why", text: `"${d.why}"` }));
        const w = d.week;
        const tu = d.tooluse || { tools: [], calls: 0, errors: 0, denied: 0, out: 0, cost: 0, turns: 0 };
        const fold = (k, title, hint, kids, openByDefault) => { const el = h("details", { "data-k": k }, h("summary", {}, title, h("span", { text: hint })), ...kids);
          if (first ? openByDefault : open.has(k)) el.open = true; return el; };
        body.push(h("div", { class: "pf-stats" },
          pfStat(w.turns + (w.failed ? ` · ${w.failed} failed` : ""), "turns, 7 days", `Total work time: ${durText(w.total_s)} · ${w.messages} messages`),
          pfStat(tu.calls.toLocaleString("en-US"), "tool calls", tu.turns ? `${(tu.calls / tu.turns).toFixed(1)} calls per turn` : ""),
          pfStat(durText(w.median_s), "typical turn", "Median of a finished turn"),
          pfStat(pfRx(d.reactions), "your reactions", "Your reactions to its replies, 30 days")));
        if ((d.working || []).length) body.push(h("div", {}, h("p", { class: "pf-k", text: "Working on now" }),
          h("div", { class: "pf-list" }, d.working.map((j) => h("button", { type: "button", class: "pf-row now", onclick: () => j.id && pfGo(`#t${j.id}`) },
            h("span", { class: "t", text: j.title || (j.channel ? `#${j.channel}` : "Scheduled run") }),
            h("span", { class: "s", text: [j.channel ? `#${j.channel}` : "#general", j.status === "queued" ? "queued" : `running for ${durText(Date.now() / 1000 - j.since)}`].join(" · ") }))))));
        // Tool use, 7 days (from the turn traces): one bar per tool, then failures and volume.
        if (tu.tools.length) {
          const rest = tu.tools.slice(8).reduce((s, t) => s + t.n, 0);
          const tok = tu.out >= 1e6 ? `${(tu.out / 1e6).toFixed(1)} M` : tu.out >= 1000 ? `${Math.round(tu.out / 1000)}k` : String(tu.out);
          body.push(h("div", {}, h("p", { class: "pf-k", text: "Tools, 7 days" }), toolBars(tu, 8),
            h("p", { class: "pf-muted pf-meta", title: "From the turn traces. List price is what the turns would cost on the API; a subscription may cover them." }, [
              rest ? `+ ${rest} calls in ${tu.tools.length - 8} others` : "",
              `${tu.errors} failed calls${tu.calls ? ` (${Math.round(100 * tu.errors / tu.calls)} %)` : ""}`,
              `${tu.denied} denied`, `${tok} tokens written`, `list price $${tu.cost.toFixed(2)}`].filter(Boolean).join(" · "))));
        } else body.push(h("p", { class: "pf-muted", text: "No tool calls in the last 7 days." }));
        const ac = d.access;
        if (ac) {
          const lvl = { full: "full access (shell)", scoped: "scoped", read: "read only" }[ac.level] || ac.level;
          const base = ac.level === "full" ? "Shell, files, git and every tool: the same access as your own terminal."
            : ac.level === "scoped" ? "Reads like a read-only agent. Writes only in its own folder and with the tools below."
            : "Reads files and the web. Writes nothing.";
          const short = (t) => t.replace(/^mcp__([^_]+(?:[-_][^_]+)*?)__/, "$1: ").replace(/^Bash\((.*)\)$/, "$1");
          body.push(fold("acc", "Access", lvl, [
            h("p", { text: base }),
            (ac.tool_list || []).length ? h("p", { class: "pf-k", text: `Allowed tools (${ac.tool_list.length})` }) : null,
            (ac.tool_list || []).length ? h("div", { class: "pf-tools" }, ac.tool_list.map((t) => h("code", { text: short(t), title: t }))) : null,
            (ac.can || []).length ? h("p", { class: "pf-k", text: "May do on its own" }) : null,
            (ac.can || []).length ? h("ul", {}, ac.can.map((x) => h("li", { text: x }))) : null,
            (ac.ask_first || []).length ? h("p", { class: "pf-k", text: "Asks first about" }) : null,
            (ac.ask_first || []).length ? h("ul", {}, ac.ask_first.map((x) => h("li", { text: x }))) : null].filter(Boolean), true));
        }
        const act = [];
        if ((d.channels || []).length) act.push(h("div", {}, h("p", { class: "pf-k", text: "Channels" }),
          h("div", { class: "pf-chips" }, d.channels.map((c) => h("button", { type: "button", class: "pf-chip", onclick: () => pfGo(`#t${c.msg_id}`) },
            `#${c.name}`, h("small", { text: c.role === "owner" ? (c.schedule ? schedText(c.schedule) : "owner") : "member" }))))));
        if ((d.recent || []).length) act.push(h("div", {}, h("p", { class: "pf-k", text: "Recent" }),
          h("div", { class: "pf-list" }, d.recent.slice(0, 5).map((m) => h("button", { type: "button", class: "pf-row", onclick: () => pfGo(`#t${m.id}`) },
            h("span", { class: "t", text: m.text }),
            h("span", { class: "s", text: [m.channel ? `#${m.channel}` : "#general", rel(secMs(m.created)), !m.channel && m.title ? `reply to: ${m.title}` : ""].filter(Boolean).join(" · ") }))))));
        if ((d.notes || []).length) body.push(fold("notes", "Your notes to it", `${d.notes.length}`,
          [h("ul", {}, d.notes.map((n) => h("li", { text: `${n.emoji} ${n.note}` })))]));
        if (d.goal || (d.recurring || []).length) body.push(fold("job", "Goal and recurring jobs", (d.recurring || []).length ? `${d.recurring.length} recurring jobs` : "", [
          d.goal ? h("p", { text: d.goal.split(/\n\s*\n/)[0] }) : null,
          (d.recurring || []).length ? h("p", { class: "pf-k", text: "Recurring jobs" }) : null,
          (d.recurring || []).length ? h("ul", {}, d.recurring.map((x) => h("li", { text: x }))) : null].filter(Boolean)));
        if (act.length) body.push(fold("act", "Channels and recent messages", `${(d.channels || []).length} channels · ${w.messages} messages`, act));
      }
      if (a.home_msg_id && S.channels.has(a.home_msg_id)) foot.push(h("button", { type: "button", class: "cs-btn outline", onclick: () => pfGo(`#t${a.home_msg_id}`) }, `Open #${S.channels.get(a.home_msg_id).name}`));
      foot.push(h("button", { type: "button", class: "cs-btn primary", onclick: () => {
        closeProfile();
        const C = S.pane ? PANE : MAIN;
        C.prefill(a.name, { kind: "agent", handle: hd });
      } }, `Message ${name}`));
    }
    box.replaceChildren(h("button", { type: "button", class: "pf-x", "aria-label": "Close", onclick: closeProfile, text: "×" }),
      h("div", { class: "pf-scroll" }, ...body), h("div", { class: "pf-foot" }, ...foot));
    box.querySelector(".pf-scroll").scrollTop = top;
  }

  // Which messages open a thread here: #general posts, a channel's posts, and depth-1 replies in the pane.
  function threadable(m, ctx) {
    if (ctx.head || m.depth >= 2 || ctx.where === "search") return false;
    if (ctx.where === "main") return S.view.kind === "general" ? m.depth === 0 : m.depth === 1;
    return ctx.where === "pane" && m.depth === 1;
  }

  // A running agent turn, streamed from the worker (meta.live): tool steps like omp's rows, the tail of the
  // current thinking, and the reply as far as it is written.
  const LIVE_ROWS = 8;
  function liveEl(live) {
    const dots = () => h("span", { class: "dots", "aria-hidden": "true" }, h("i"), h("i"), h("i"));
    if (!live || (!(live.steps || []).length && !live.reply && !live.think)) {
      return h("div", { class: "m-b work" }, dots(), "working");
    }
    const steps = live.steps || [];
    const shown = steps.slice(-LIVE_ROWS);
    const older = steps.length - shown.length + (live.hidden || 0);
    const rows = h("div", { class: "lv-steps" },
      older > 0 ? h("div", { class: "lv-more", text: `+ ${older} earlier steps` }) : null,
      shown.map((s) => h("div", { class: `lv-step${s.done ? " done" : ""}` },
        h("span", { class: "lv-ic", "aria-hidden": "true", text: s.done ? "✓" : "" }),
        h("span", { class: "lv-l", text: s.label }))));
    const think = live.think && !live.reply ? h("div", { class: "lv-think", text: `thinking … ${live.think}` }) : null;
    const reply = live.reply ? h("div", { class: "m-b md lv-reply", html: md(live.reply) }) : null;
    return h("div", { class: "lv" }, steps.length ? rows : null, think, reply || (think ? null : h("div", { class: "m-b work" }, dots(), "working")));
  }

  // After the turn: how the agent got there, folded away.
  function traceEl(trace) {
    return h("details", { class: "lv-trace" },
      h("summary", { text: `${trace.length} ${trace.length === 1 ? "step" : "steps"}` }),
      h("div", { class: "lv-steps" }, trace.map((l) => h("div", { class: "lv-step done" },
        h("span", { class: "lv-ic", "aria-hidden": "true", text: "✓" }), h("span", { class: "lv-l", text: l })))));
  }

  // The check mark on a follow-up that a running turn took in: jump to the answer that covers it.
  function showAnswer(from, id) {
    const scope = from.closest("#pane, #main") || document;
    const el = scope.querySelector(`.msg[data-id="${id}"]`) || document.querySelector(`.msg[data-id="${id}"]`);
    if (!el) { toast("The answer is in the thread."); return; }
    el.scrollIntoView({ block: "nearest", behavior: "smooth" });
    el.classList.remove("flash");
    void el.offsetWidth;
    el.classList.add("flash");
  }

  let cardProviders = {};
  function threadCard(m) {
    if (m.deleted || m.author_kind !== "agent" || m.depth !== 1) return null;
    const meta = m.meta || {};
    for (const [name, spec] of Object.entries(cardProviders)) {
      if (spec.attachment || spec.view !== "orders" || spec.action !== "reply") continue;
      if (m.author !== spec.author || meta[spec.flag] !== true || meta[spec.resource] !== String(m.id)) continue;
      const url = "cards/" + encodeURIComponent(name) + "/" + m.id;
      const read = () => kapi(url);
      const reply = text => kapi("messages", { body: { text, parent_id: m.id } });
      return ordersView(read, reply);
    }
    return null;
  }

  function ordersView(read, reply) {
    const rows = h("div");
    const box = h("section", { class: "sw-card" }, rows);
    async function refresh() {
      try {
        const d = await read();
        rows.replaceChildren(h("strong", { text: d.room + " · " + d.done + "/" + d.orders.length + " done" }));
        for (const o of d.orders) {
          const done = o.st === "done";
          const mark = h("button", { class: "cs-btn sm", type: "button", text: "Mark done", onclick: async () => {
            mark.disabled = true;
            try {
              putMsg(await reply("done #" + o.src));
              renderAll();
              if (box.isConnected) await refresh();
            } catch (e) { mark.disabled = false; toast("Reply failed: " + e.message); }
          } });
          rows.append(h("details", { class: "sw-ord" },
            h("summary", { text: (done ? "Done" : "Open") + " #" + o.src + " · " + o.q }),
            h("p", { text: o.said }),
            done ? h("small", { text: o.proof.who + " · " + o.proof.t }) : mark));
        }
      } catch (e) { rows.textContent = "Checklist unavailable."; }
    }
    box.append(h("button", { type: "button", class: "cs-btn sm", text: "Refresh", onclick: refresh }));
    refresh();
    return box;
  }

  // Incoming notifications are plain text. Never pass them through the office markdown parser.
  function hookBody(m) {
    const body = h("div", { class: "m-b hook-body" });
    for (const group of m.meta?.slack?.groups || []) {
      const section = h("div", { class: "hook-group" });
      if (/^#[0-9a-f]{6}$/i.test(group.color)) section.style.borderLeftColor = group.color;
      for (const row of group.rows) {
        if (row.kind === "divider") { section.append(h("hr")); continue; }
        const tag = row.kind === "header" ? "strong" : row.kind === "context" ? "small" : "div";
        const el = h(tag, { class: "hook-" + row.kind });
        if (/^https?:\/\//i.test(row.url)) {
          el.append(h("a", { href: row.url, target: "_blank", rel: "noopener noreferrer", text: row.text }));
        } else el.textContent = row.text;
        section.append(el);
      }
      body.append(section);
    }
    if (!body.childElementCount) body.textContent = m.text;
    return body;
  }

  function msgEl(m, ctx) {
    const k = m.author_kind;
    const ag = k === "agent" ? S.agents.get(m.author) : null;
    const meta = m.meta || {};
    const canThread = threadable(m, ctx) && !m.deleted;
    const chan = m.depth === 0 ? S.channels.get(m.id) : null;
    const chanLink = chan && ctx.where === "main" && S.view.kind === "general";
    const cls = ["msg"];
    if (ctx.cont) cls.push("cont");
    if (m.status === "working") cls.push("working");
    if (m.status === "failed") cls.push("failed");
    if (k === "system") cls.push("sys");
    if (m.deleted) cls.push("deleted");
    if (meta.action) cls.push("choice");
    const bodyOpens = (canThread || chanLink) && !m.depth;
    if (bodyOpens) cls.push("clickable");
    const ms = secMs(m.created);
    const time = h("time", { class: "m-t", title: fullTime(ms), text: clock(new Date(ms)) });

    const head = k === "system" ? null : h("div", { class: "m-h" },
      h("span", { class: "m-n", text: m.author_name || m.author }),
      k === "hook" ? h("span", { class: "cs-badge", text: "Webhook" }) : null,
      ag && ag.title ? h("span", { class: "cs-kind", style: { "--kc": agentColor(m.author) }, text: ag.title }) : null,
      chanLink ? h("a", { class: "m-chan", href: `#t${m.id}`, text: `#${chan.name}` }) : null,
      time,
      m.edited && !m.deleted && k === "human" ? h("span", { class: "m-ed", text: "(edited)" }) : null,   // an agent's reply fills its placeholder: not an edit
      meta.answered_in && !m.deleted ? h("button", { type: "button", class: "m-ok", title: "Taken into the agent's reply. Click to see the reply.", "aria-label": "Taken into the agent's reply",
        onclick: (e) => { e.stopPropagation(); showAnswer(e.currentTarget, meta.answered_in); } }, "✓") : null,
      m.status === "failed" ? h("span", { class: "cs-badge", "data-tone": "bad", text: "Failed" }) : null);

    let body;
    if (m.deleted) body = h("div", { class: "m-b", text: "This message was deleted." });
    else if (k === "hook") body = hookBody(m);
    else if (m.status === "working" && !String(m.text || "").trim()) body = liveEl(meta.live);
    else body = h("div", { class: "m-b md", html: md(m.text, mentionNames(m)) });
    if (!m.deleted) for (const b of body.querySelectorAll(".sec")) secMark(b, (meta.secrets || {})[b.dataset.name]);
    const trace = !m.deleted && m.status !== "working" && Array.isArray(meta.trace) && meta.trace.length ? traceEl(meta.trace) : null;

    const content = h("div", { class: "m-c" }, head, body, threadCard(m), trace, rxEl(m),
      k === "system" ? time : null,
      m.deleted ? null : attsEl(m, ctx),
      m.deleted ? null : actsEl(m),
      canThread || chanLink ? repliesEl(m, chanLink ? chan : null) : null,
      canThread && m.depth && !m.reply_count ? h("button", { type: "button", class: "m-rep m-rep0",
        onclick: (e) => { e.stopPropagation(); openThreadOf(m); } }, "Reply") : null);

    const el = h("div", { class: cls.join(" "), "data-id": String(m.id) }, avatarEl(m), content);
    const tools = !ctx.head && !m.deleted ? toolsEl(m, ctx, canThread) : null;
    if (tools) el.append(tools);
    if (bodyOpens) {
      el.addEventListener("click", (e) => {
        if (e.target.closest("a,button,input,textarea,select,summary,details,.att-img,.m-tools,pre,figure.widget,.sw-card")) return;
        if (String(getSelection() || "").trim()) return;
        openThreadOf(m);
      });
    }
    return el;
  }

  // Your reactions on an agent message: your quality signal to the agent (meta.reactions; the agent reads them at
  // the start of its next turns). Active ones show as chips; the rest sit in the hover tools (always faint on touch).
  const RX = [["👍", "Well done"], ["👎", "Not good enough"], ["❤️", "Love it"], ["🎯", "Exactly what I wanted"]];
  const reactable = (m) => m.author_kind === "agent" && !m.deleted && m.status !== "working";
  async function react(m, emoji, note, from) {
    const feed = from && from.closest(".feed-in");
    document.querySelectorAll(".rx-note").forEach((x) => x.remove());
    try {
      const body = note == null ? { emoji } : { emoji, note };
      const got = await kapi(`messages/${m.id}/react`, { method: "POST", body });
      putMsg(got);
      renderAll();
      if (emoji === "👎" && note == null && ((got.meta || {}).reactions || {})[emoji]) rxNote(got, feed);
    } catch (e) { toast(`The reaction was not saved: ${e.message}.`); }
  }
  function rxNote(m, feed) {                                            // one optional line: what was missing
    const el = (feed || document).querySelector(`.msg[data-id="${m.id}"] .m-rx`);
    if (!el || el.querySelector(".rx-note")) return;
    const inp = h("input", { class: "cs-in rx-note", type: "text", maxlength: "400", placeholder: "What was missing? (optional, Enter saves)", "aria-label": "What was missing?" });
    inp.addEventListener("click", (e) => e.stopPropagation());
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); const v = inp.value.trim(); const feed = inp.closest(".feed-in"); inp.remove(); if (v) react(m, "👎", v, feed); else renderAll(); }
      if (e.key === "Escape") { inp.remove(); renderAll(); }
    });
    el.append(inp);
    inp.focus();
  }
  function rxEl(m) {
    if (!reactable(m)) return null;
    const rx = (m.meta || {}).reactions || {};
    return h("div", { class: "m-rx" }, RX.map(([e, label]) => {
      const on = rx[e];
      return h("button", { type: "button", class: `rx${on ? " on" : " off"}`, title: on ? `${label} · click to remove` : label, "aria-label": label, "aria-pressed": on ? "true" : "false",
        onclick: (ev) => { ev.stopPropagation(); react(m, e, null, ev.currentTarget); } },
        h("span", { text: e }), on && on.note ? h("span", { class: "rx-n", text: on.note }) : null);
    }));
  }

  function repliesEl(m, chan) {
    const n = m.reply_count || 0;
    if (!n && !chan) return null;
    const who = (m.repliers || []).slice(0, 4).join(", ");
    const lastMs = secMs(m.last_reply);
    const busy = busyUnder(m.id);
    const open = (e) => { e.stopPropagation(); openThreadOf(m); };
    const row = h("button", { type: "button", class: "m-rep", onclick: open },
      chan ? h("b", { text: `#${chan.name}` }) : null,
      n ? h("b", { text: `${n} ${n === 1 ? "reply" : "replies"}` }) : null,
      h("span", { text: [who, m.last_reply ? rel(lastMs) : ""].filter(Boolean).join(" · "), "data-rel": m.last_reply ? String(lastMs) : null, "data-who": who }),
      busy ? h("span", { class: "work" }, h("span", { class: "dots", "aria-hidden": "true" }, h("i"), h("i"), h("i"))) : null);
    // The newest reply that is not yours, so you see the answer without opening the thread.
    const p = m.preview;
    if (!p || !p.text) return row;
    return h("div", { class: "m-repw" }, row,
      h("button", { type: "button", class: `m-prev${p.working ? " live" : ""}${p.full ? " full" : ""}`, onclick: open },
        h("b", { text: `${p.author}: ` }), p.text));
  }

  function toolsEl(m, ctx, canThread) {
    const mine = m.author === S.me && m.author_kind === "human" && !(m.meta || {}).action;
    const rxs = reactable(m);
    if (!canThread && !mine && !rxs) return null;
    const t = h("div", { class: "m-tools" });
    if (rxs) {
      const rx = (m.meta || {}).reactions || {};
      for (const [e, label] of RX) t.append(h("button", { type: "button", class: `cs-btn icon sm rx-t${rx[e] ? " on" : ""}`, title: label, "aria-label": label,
        onclick: (ev) => { ev.stopPropagation(); react(m, e, null, ev.currentTarget.closest(".msg")); } }, e));
    }
    if (canThread) t.append(btn(icon(P.msg, "ic sm"), (e) => { e.stopPropagation(); openThreadOf(m); }, "cs-btn icon sm", { title: "Reply in thread", "aria-label": "Reply in thread" }));
    if (mine) {
      const det = h("details", { class: "cs-menu", ontoggle: (e) => t.classList.toggle("open", e.currentTarget.open) },
        h("summary", { class: "cs-btn icon sm", title: "More", "aria-label": "More" }, icon(P.more, "ic sm")),
        h("div", { class: "cs-menu-panel" },
          h("button", { type: "button", class: "cs-menu-i", onclick: () => { det.open = false; editMsg(m); } }, icon(P.edit, "ic sm"), "Edit"),
          h("button", { type: "button", class: "cs-menu-i bad", onclick: () => { det.open = false; deleteMsg(m); } }, icon(P.trash, "ic sm"), "Delete")));
      t.append(det);
    }
    return t;
  }

  function editMsg(m) {
    const el = document.querySelector(`.msg[data-id="${m.id}"]`);
    const body = el && el.querySelector(".m-b");
    if (!body) return;
    const ta = h("textarea", { class: "cs-in", rows: "2", "aria-label": "Edit the message" });
    ta.value = m.text || "";
    const done = () => { bump(S.msgs.get(m.id)); renderAll(); };
    const save = async () => {
      const text = ta.value.trim();
      if (!text || text === m.text) return done();
      try { putMsg(await kapi(`messages/${m.id}`, { method: "PATCH", body: { text } })); } catch (e) { toast(`Not edited: ${e.message}.`); }
      done();
    };
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); save(); }
      if (e.key === "Escape") done();
    });
    body.replaceWith(h("div", { class: "m-edit" }, ta,
      h("div", { class: "kc-row" }, btn("Save", save, "cs-btn primary sm"), btn("Cancel", done, "cs-btn ghost sm"),
        h("span", { class: "cs-dim m-edit-n", text: "Enter saves · Esc cancels" }))));
    ta.focus();
    grow(ta);
  }

  async function deleteMsg(m) {
    if (!(await ask({ title: "Delete the message?", text: String(m.text || "").slice(0, 160), ok: "Delete", danger: true }))) return;
    try {
      await kapi(`messages/${m.id}`, { method: "DELETE" });
      putMsg({ ...S.msgs.get(m.id), deleted: 1, text: "", attachments: [], actions: [] });
      bump(S.msgs.get(m.id));
      renderAll();
    } catch (e) { toast(`Not deleted: ${e.message}.`); }
  }

  // Media from this server only (no outside requests): media/<file>, relative to the page.
  const localMedia = (u) => /^(\.\/)?media\/[^/?#]+/.test(String(u || "")) && !String(u).includes("..");

  // Artifacts stay where they are built (Google Docs, static hosts); Ymir only frames them. Agent files from this
  // server (PDF, video, audio) play inline. Anything else is a plain file chip.
  const FRAME_HOSTS = /^(docs\.google\.com|drive\.google\.com|[\w-]+\.pages\.dev|[\w-]+\.netlify\.app|[\w-]+\.vercel\.app|[\w-]+\.github\.io)$/i;
  function viewKind(a) {
    if (!a || a.type !== "file" || !localMedia(a.url)) return "";
    const s = `${a.mime || ""} ${a.name || ""} ${a.url}`;
    if (/application\/pdf|\.pdf\b/i.test(s)) return "pdf";
    if (/video\/|\.(mp4|webm|mov)\b/i.test(s)) return "video";
    if (/audio\/|\.(mp3|m4a|wav|ogg)\b/i.test(s)) return "audio";
    return "";
  }
  function frameUrl(u) {
    let x;
    try { x = new URL(u); } catch (e) { return ""; }
    if (x.protocol !== "https:" || !FRAME_HOSTS.test(x.hostname)) return "";
    const g = /^\/(document|spreadsheets|presentation)\/d\/([\w-]+)/.exec(x.pathname);
    if (x.hostname === "docs.google.com" && g) return `https://docs.google.com/${g[1]}/d/${g[2]}/preview`;
    const f = /^\/file\/d\/([\w-]+)/.exec(x.pathname);
    if (x.hostname === "drive.google.com" && f) return `https://drive.google.com/file/d/${f[1]}/preview`;
    return x.href;
  }
  // Google Docs: /preview is read-only. "Edit" swaps the frame to the real editor (needs your Google login in this browser).
  function editUrl(u) {
    let x;
    try { x = new URL(u); } catch (e) { return ""; }
    const g = /^\/(document|spreadsheets|presentation)\/d\/([\w-]+)/.exec(x.pathname);
    return x.hostname === "docs.google.com" && g ? `https://docs.google.com/${g[1]}/d/${g[2]}/edit?rm=minimal` : "";
  }
  function embedEl(a, open) {
    const kind = viewKind(a);
    const href = kind ? `${a.url}?v=1${a.name ? `&n=${encodeURIComponent(a.name)}` : ""}` : safeHref(a.url);
    if (!href) return null;
    const src = kind ? href : frameUrl(href);
    const host = kind ? (a.size ? size(a.size) : kind.toUpperCase()) : href.replace(/^https?:\/\//, "").split("/")[0];
    const card = h("div", { class: `att-embed${src && (open || kind === "audio") ? "" : " closed"}`, onclick: (e) => e.stopPropagation() });
    let media = null;
    const mount = () => {
      if (media || !src) return;
      if (kind === "video") media = h("video", { src: href, controls: "", preload: "metadata", playsinline: "" });
      else if (kind === "audio") media = h("audio", { src: href, controls: "", preload: "metadata" });
      else media = h("iframe", { src, loading: "lazy", title: a.name || host, referrerpolicy: "no-referrer",
        sandbox: kind ? null : "allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox allow-forms allow-downloads" });
      card.append(media);
    };
    const tog = src ? h("button", { type: "button", text: card.classList.contains("closed") ? "Show" : "Hide", onclick: () => {
      const closed = card.classList.toggle("closed");
      tog.textContent = closed ? "Show" : "Hide";
      if (!closed) mount();
    } }) : null;
    const eu = kind ? "" : editUrl(href);
    const edit = eu && src ? h("button", { type: "button", text: "Edit", onclick: () => {
      if (card.classList.contains("closed")) tog.click();
      const on = card.dataset.edit !== "1";
      card.dataset.edit = on ? "1" : "";
      edit.textContent = on ? "Read" : "Edit";
      if (media) media.src = on ? eu : src;
    } }) : null;
    card.dataset.src = src || "";
    card.dataset.ref = a.url || "";
    card.append(h("div", { class: "ae-bar" },
      h("span", { class: "att-i" }, icon(kind === "pdf" ? P.pdf : kind ? P.doc : P.link, "ic sm")),
      h("b", { text: a.name || a.title || href.replace(/^https?:\/\//, "") }),
      h("span", { class: "ae-host", text: host }), edit, tog,
      h("a", { href: kind ? `${a.url}${a.name ? `?n=${encodeURIComponent(a.name)}` : ""}` : href, target: "_blank", rel: "noopener noreferrer", text: kind ? "Download" : "Open" })));
    if (!card.classList.contains("closed")) mount();
    return card;
  }

  const TIGHT_MAX = 3;
  const ATT_OPEN = new Set();                                           // posts whose "Show N more" you opened
  function attsEl(m, ctx) {
    const atts = Array.isArray(m.attachments) ? m.attachments : [];
    if (!atts.length) return null;
    // #general's stream stays short: thumbnails, closed embeds, and at most TIGHT_MAX things per post with the rest
    // behind one "Show N more". The thread pane shows everything in full.
    const tight = ctx.where === "main" && S.view.kind === "general";
    const box = h("div", { class: tight ? "atts tight" : "atts" });
    for (const a of atts) {
      if (!a || typeof a !== "object") continue;
      if (a.type === "image" && localMedia(a.url)) {
        box.append(h("button", { type: "button", class: "att-img", title: a.name || "Image", "aria-label": `Enlarge ${a.name || "the image"}`,
          onclick: (e) => { e.stopPropagation(); zoom(a.url); } },
          // A small JPEG from the server (?w=), never the original: 256 px for #general's 72 px row, 800 px in a thread.
          // The lightbox and the shelf use the full file (data-full). A failed thumbnail falls back to the original.
          h("img", { src: `${a.url}?w=${tight ? 256 : 800}`, "data-full": a.url, alt: a.name || "Image",
            loading: "lazy", decoding: "async",
            // A gif: the ?w= file is its first frame. Once that preview shows, fetch the animation and swap it in.
            onload: (e) => { const im = e.target; stick(im);
              if (/\.gif$/i.test(a.url) && im.getAttribute("src") !== a.url && !im._anim) {
                const full = im._anim = new Image(); full.onload = () => { if (im.isConnected) im.src = a.url; }; full.src = a.url; } },
            onerror: (e) => { const im = e.target; if (im.getAttribute("src") !== a.url) im.src = a.url; } })));
        continue;
      }
      const nEmb = atts.filter((x) => x && (x.type === "embed" || viewKind(x))).length;
      if (a.type === "embed" || viewKind(a)) {
        const el = embedEl(a, nEmb === 1 && !tight);
        if (el) { box.append(el); continue; }
      }
      const url = localMedia(a.url) ? `${a.url}${a.name ? `?n=${encodeURIComponent(a.name)}` : ""}` : safeHref(a.url);
      if (!url) continue;
      const pdf = /pdf/i.test(a.mime || "") || /\.pdf$/i.test(a.name || "");
      const ext = /^https?:/i.test(url);
      box.append(h("a", { class: "att-file", href: url, target: ext ? "_blank" : null, rel: ext ? "noopener noreferrer" : null },
        h("span", { class: "att-i" }, icon(a.type === "link" ? P.link : a.type === "image" ? P.image : pdf ? P.pdf : P.doc, "ic sm")),
        h("b", { text: a.name || a.title || url.replace(/^https?:\/\//, "") }),
        a.size ? h("small", { text: size(a.size) }) : null));
    }
    const extra = box.childNodes.length - TIGHT_MAX;
    if (tight && extra > 1 && !ATT_OPEN.has(m.id)) {
      box.classList.add("folded");
      box.append(h("button", { type: "button", class: "att-more", text: `Show ${extra} more`, onclick: (e) => {
        e.stopPropagation();
        ATT_OPEN.add(m.id);
        const feed = box.closest(".feed");
        if (feed && feed._st) feed._st.stick = false;
        box.classList.remove("folded");
        e.currentTarget.remove();
      } }));
    }
    return box.childNodes.length ? box : null;
  }

  // Dynamic buttons: a click posts the choice; the chosen one shows ✓ and the others fade.
  // ```widget iframes (lib.js widgetHtml): the host clamps their height, gives them the theme, and turns ymir.send(text)
  // into a confirm chip under the widget. Nothing posts until you tap Send; it goes into the widget's own thread and
  // gives the agent that wrote the widget a turn. A widget that navigates away from its srcdoc is removed.
  function widgetFrames() { return document.querySelectorAll("iframe.wg-f"); }
  function widgetTheme(f) {
    try { f.contentWindow.postMessage({ ymirHost: "theme", dark: document.documentElement.classList.contains("dark") }, "*"); } catch (e) { /* gone */ }
  }
  document.addEventListener("load", (e) => {
    const f = e.target;
    if (!(f instanceof HTMLIFrameElement) || !f.classList.contains("wg-f")) return;
    f._loads = (f._loads || 0) + 1;
    if (f._loads > 1) { f.replaceWith(h("div", { class: "wg-wait", text: "The widget tried to open another page and was closed." })); return; }
    widgetTheme(f);
  }, true);
  new MutationObserver(() => widgetFrames().forEach(widgetTheme)).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
  window.addEventListener("message", (e) => {
    const d = e.data;
    if (!d || typeof d !== "object" || typeof d.ymirWidget !== "string") return;
    const f = [...widgetFrames()].find((x) => x.contentWindow === e.source);
    if (!f) return;
    if (d.ymirWidget === "h") {
      const max = Math.min(520, Math.round(window.innerHeight * 0.6));
      f.style.height = `${Math.max(24, Math.min(max, Number(d.h) || 0))}px`;
      f.toggleAttribute("data-scroll", Number(d.h) > max);
    } else if (d.ymirWidget === "send") {
      const text = String(d.text || "").trim().slice(0, 4000);
      const el = f.closest("[data-id]");
      const m = el && S.msgs.get(Number(el.dataset.id));
      if (text && m) widgetAsk(f, m, text);
    }
  });

  // ```secret boxes (lib.js secretHtml, keybox.py): the value goes in one POST to the server and is then cleared here.
  // It is never put in S, in a draft or in the composer.
  function secMark(box, done) {
    const st = box.querySelector(".sec-s");
    if (!st || !done) return;
    st.textContent = `Saved ✓ ${done.chars} characters, ${clock(new Date(secMs(done.at)))}. Paste a new one to replace it.`;
    box.classList.add("saved");
  }
  async function secSave(box) {
    const inp = box.querySelector(".sec-in"), st = box.querySelector(".sec-s"), b = box.querySelector(".sec-save");
    const el = box.closest(".msg[data-id]");
    const value = inp.value.trim();
    if (!el || !value || b.disabled) { if (!value) st.textContent = "The field is empty."; return; }
    b.disabled = true;
    st.textContent = "Saving…";
    try {
      const r = await kapi(`messages/${el.dataset.id}/secret`, { body: { idx: Number(box.dataset.sec), value } });
      inp.value = "";
      if (r.target) putMsg(r.target);
      if (r.message) putMsg(r.message);
      st.textContent = `Saved ✓ ${r.chars} characters.`;
      renderAll();
    } catch (err) {
      st.textContent = `Not saved: ${err.message}.`;
      b.disabled = false;
    }
  }
  document.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest(".sec-save");
    if (b) { e.stopPropagation(); secSave(b.closest(".sec")); }
  }, true);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.classList && e.target.classList.contains("sec-in")) { e.preventDefault(); e.stopPropagation(); secSave(e.target.closest(".sec")); }
  }, true);

  function widgetAsk(f, m, text) {
    const fig = f.closest("figure.widget");
    if (!fig) return;
    fig.querySelector(".wg-ask")?.remove();
    const ask = h("div", { class: "wg-ask" },
      h("span", { class: "wg-q", text }),
      btn("Send", async (e) => {
        e.stopPropagation();
        e.currentTarget.disabled = true;
        const body = { text, attachments: [], mentions: [], parent_id: m.parent_id != null ? m.parent_id : m.id };
        if (S.agents.has(m.author)) body.mentions.push({ kind: "agent", handle: m.author });
        try { putMsg(await kapi("messages", { body })); ask.remove(); renderAll(); }
        catch (err) { if (err.status !== 401) toast(`Not sent: ${err.message}.`); e.currentTarget.disabled = false; }
      }, "cs-btn primary sm"),
      btn("Cancel", (e) => { e.stopPropagation(); ask.remove(); }, "cs-btn outline sm"));
    fig.append(ask);
  }

  function actsEl(m) {
    const acts = Array.isArray(m.actions) ? m.actions : [];
    if (!acts.length) return null;
    const chosen = ((m.meta || {}).chosen || {}).action_id;
    const box = h("div", { class: `m-acts${chosen ? " chosen" : ""}` });
    for (const a of acts) {
      const picked = chosen && a.id === chosen;
      const style = a.style === "primary" ? "cs-btn primary" : a.style === "danger" ? "cs-btn danger" : "cs-btn outline";
      box.append(btn([picked ? icon(P.check, "ic sm") : null, a.label || a.id], (e) => { e.stopPropagation(); clickAction(m, a, box); },
        `${style}${picked ? " picked" : ""}`, { disabled: chosen ? true : null, "aria-pressed": picked ? "true" : null }));
    }
    return box;
  }

  async function clickAction(m, a, box) {
    const cur = S.msgs.get(m.id) || m;
    if ((cur.meta || {}).chosen) return;
    for (const b of box.querySelectorAll("button")) b.disabled = true;
    try {
      const posted = await kapi(`messages/${m.id}/click`, { body: { action_id: a.id } });
      cur.meta = { ...(cur.meta || {}), chosen: { action_id: a.id, label: a.label } };
      bump(cur);
      putMsg(posted);
      renderAll();
    } catch (e) {
      for (const b of box.querySelectorAll("button")) b.disabled = false;
      if (e.status === 400 || e.status === 409) {
        toast("A choice was already made here.");
        loadList(m.parent_id == null ? "general" : String(m.parent_id)).then(renderAll, () => {});
      } else if (e.status !== 401) toast(`Error: ${e.message}.`);
    }
  }

  // ---- rendering: a stream (keyed: a message is rebuilt only when it changed) ----

  function sameGroup(a, b) {
    return a.author === b.author && a.author_kind === b.author_kind && b.author_kind !== "system" && b.author_kind !== "hook" && !a.reply_count && !b.reply_count &&
      !a.deleted && !b.deleted && secMs(b.created) - secMs(a.created) < 5 * 60000;
  }

  // WebKit has no scroll anchoring, so a message that changed above the view (a new reply count, an agent starting or
  // stopping, an embed loading) moved what you were reading. Each feed keeps its own anchor: the first message in view
  // and its offset, put back after every render and resize. And a thread you had scrolled up in keeps that place when
  // you switch to another thread and back (30 min), instead of the bottom.
  const FEEDMEM = new Map();
  function feedAnchor(box) {
    const top = box.getBoundingClientRect().top;
    for (const e of box.querySelectorAll(".msg[data-id]")) {
      const r = e.getBoundingClientRect();
      if (r.height && r.bottom > top + 1) return { id: e.dataset.id, off: r.top - top };
    }
    return null;
  }
  function feedRestore(box, a) {
    if (!a) return false;
    const e = box.querySelector(`.msg[data-id="${a.id}"]`);
    if (!e || !e.getBoundingClientRect().height) return false;
    const dy = e.getBoundingClientRect().top - box.getBoundingClientRect().top - a.off;
    if (Math.abs(dy) >= 1) { box._prog = Date.now(); box.scrollTop += dy; }
    return true;
  }

  function renderFeed(box, key, ctx) {
    let st = box._st;
    if (!st || st.key !== key) {
      if (st && !st.first && box.clientHeight) {
        const a = !st.stick && feedAnchor(box);
        if (a) FEEDMEM.set(st.key, { ...a, t: Date.now() }); else FEEDMEM.delete(st.key);
      }
      const mem = FEEDMEM.get(key);
      box.textContent = "";
      st = box._st = { key, inner: h("div", { class: "feed-in" }), cache: new Map(), first: true, stick: true, prepend: false,
        mem: mem && Date.now() - mem.t < 30 * 60000 ? mem : null, anc: null };
      box.append(st.inner);
      if (box._ro) box._ro.disconnect();
      // Only the user un-sticks the feed (wheel, touch, keys, scrollbar drag). A scroll event that comes after content
      // grew (embeds, images) would read "far from the bottom" and un-stick it, so a thread opened from a message
      // would not land at the bottom.
      const toBottom = () => { box._prog = Date.now(); box.scrollTop = box.scrollHeight; };
      box._ro = new ResizeObserver(() => { if (box._st !== st || st.first) return; if (st.stick) toBottom(); else if (st.anc) feedRestore(box, st.anc); });
      box._ro.observe(box);
      box._ro.observe(st.inner);
      const intent = () => { box._user = Date.now(); };
      box.onwheel = intent; box.ontouchmove = intent; box.onmousedown = intent; box.onkeydown = intent;
      box.onscroll = () => {
        const d = box.scrollHeight - box.scrollTop - box.clientHeight;
        if (d < 80) { st.stick = true; return; }
        if ((box._user || 0) > (box._prog || 0) && Date.now() - box._user < 1500) st.stick = false;
        else if (st.stick) toBottom();
        if (!st.stick && !st._ancQ) { st._ancQ = true; requestAnimationFrame(() => { st._ancQ = false; if (box._st === st && !st.stick) st.anc = feedAnchor(box); }); }
      };
    }
    const nearBottom = st.stick;
    const prevH = box.scrollHeight;
    const prevTop = box.scrollTop;
    const anc0 = !st.first && !nearBottom && !st.prepend ? feedAnchor(box) || st.anc : null;
    const L = S.lists.get(key);
    const want = [];
    const used = new Set();
    const navSig = `${[...S.agents.values()].map((a) => `${a.handle}:${a.title}`).join(",")}|${[...S.channels.keys()].join(",")}|${S.view.kind}`;
    const cached = (k, sig, make) => {
      used.add(k);
      const c = st.cache.get(k);
      if (c && c.sig === sig) return c.el;
      if (c && c.el.querySelector && c.el.querySelector(".rx-note")) return c.el;   // the user is typing a reaction note: rebuild later
      let el = make();
      if (c) carryState(c.el, el);
      if (c && keepEmbeds(c.el, el)) el = c.el;
      st.cache.set(k, { el, sig });
      return el;
    };
    const sigOf = (m, extra) => `${m.rev}|${m._v || 0}|${m.reply_count}|${(m.repliers || []).join()}|${busyUnder(m.id)}|${extra}|${navSig}`;
    const head = ctx.head != null ? S.msgs.get(ctx.head) : null;
    if (head) want.push(cached(`h:${head.id}`, sigOf(head, "head"), () => h("div", { class: "thead" }, msgEl(head, { where: "pane", head: true }))));
    if (!L || !L.loaded) want.push(cached("loading", "", () => h("div", { class: "loading" }, h("span", { class: "spin" }), "Loading…")));
    else {
      if (L.more) want.push(cached("older", "", () => btn("Show older", () => { st.prepend = true; loadList(key, { older: true }).then(renderAll, fail); }, "cs-btn outline sm older")));
      const live = L.ids.filter((id) => S.msgs.get(id) && !S.msgs.get(id).deleted);
      if (head) want.push(cached(`cnt:${live.length}`, "", () => h("div", { class: "tcount", text: S.channels.has(head.id) ? (live.length ? `${live.length} ${live.length === 1 ? "post" : "posts"}` : "No posts yet") : live.length ? `${live.length} ${live.length === 1 ? "reply" : "replies"}` : "No replies yet" })));
      let prev = null;
      let prevDay = "";
      for (const id of L.ids) {
        const m = S.msgs.get(id);
        if (!m || (m.deleted && !m.reply_count)) continue;
        const d = new Date(secMs(m.created));
        const day = dayKey(d);
        if (!head && day !== prevDay) {
          want.push(cached(`d:${day}`, dayLabel(d), () => h("div", { class: "day", text: dayLabel(d) })));
          prev = null;
        }
        prevDay = day;
        const cont = !!prev && sameGroup(prev, m);
        want.push(cached(`m:${id}`, sigOf(m, `${cont}|${ctx.where}`), () => msgEl(m, { where: ctx.where, cont })));
        prev = m;
      }
      if (head && head.depth >= 1) want.push(cached("tnote", "", () => h("p", { class: "tnote", text: "A sub-thread. Replies here do not go deeper." })));
      if (!L.ids.length && !head) want.push(cached(`empty:${S.view.kind}`, "", () => emptyEl()));
    }
    for (const k of [...st.cache.keys()]) if (!used.has(k)) st.cache.delete(k);
    reconcile(st.inner, want);
    if (L && L.loaded && st.first && st.mem && S.hl == null && st.inner.querySelector(`.msg[data-id="${st.mem.id}"]`)) {
      // Back in a thread you had scrolled up in: the same message at the same place, not the bottom.
      const mem = st.mem; st.mem = null; st.first = false; st.stick = false; st.anc = mem;
      feedRestore(box, mem);
      requestAnimationFrame(() => requestAnimationFrame(() => { if (box._st === st && !st.stick) feedRestore(box, mem); }));
    }
    else if (L && L.loaded && st.first) {
      box._prog = Date.now(); box.scrollTop = box.scrollHeight; st.first = false; st.stick = true;
      // The pane may still be growing (fade-in, images): settle at the bottom again on the next frames.
      requestAnimationFrame(() => requestAnimationFrame(() => { if (st.stick && box._st === st) { box._prog = Date.now(); box.scrollTop = box.scrollHeight; } }));
    }
    else if (st.prepend) { box._prog = Date.now(); box.scrollTop = box.scrollHeight - prevH + prevTop; st.prepend = false; }
    else if (nearBottom) { box._prog = Date.now(); box.scrollTop = box.scrollHeight; }
    else if (anc0) { feedRestore(box, anc0); st.anc = anc0; }
    if (S.hl != null) {
      const el = st.inner.querySelector(`.msg[data-id="${S.hl}"]`);
      if (el) {
        S.hl = null;
        el.classList.remove("hl");
        void el.offsetWidth;
        el.classList.add("hl");
        // The newest message (or one near the end) opens at the bottom and stays stuck there.
        const below = st.inner.getBoundingClientRect().bottom - el.getBoundingClientRect().bottom;
        if (below < box.clientHeight / 2) { box._prog = Date.now(); box.scrollTop = box.scrollHeight; st.stick = true; }
        else { box._prog = Date.now(); el.scrollIntoView({ block: "center" }); st.stick = false; }
      }
    }
  }

  function busyUnder(id) {                                             // an agent works on a reply under message id
    for (const wid of S.work.keys()) { const x = S.msgs.get(wid); if (x && x.parent_id === id) return true; }
    return false;
  }

  // A message re-rendered (new rev, new reply): keep what the user had open in the old element, so a fold, a menu or
  // the channel overview does not snap shut while an agent writes.
  // A message that is rebuilt (new reply count, an agent starts or stops under it) must not reload its open embeds:
  // moving or recreating an iframe reloads it (an embedded doc would refresh all the time). When the old element has
  // the same embeds, it stays in the DOM and only the parts around its .atts box are swapped in.
  function keepEmbeds(from, to) {
    const msgOf = (el) => (el.matches(".msg") ? el : el.querySelector(":scope > .msg"));
    const a = msgOf(from), b = msgOf(to);
    if (!a || !b) return false;
    const ca = a.querySelector(":scope > .m-c"), cb = b.querySelector(":scope > .m-c");
    const xa = ca && ca.querySelector(":scope > .atts"), xb = cb && cb.querySelector(":scope > .atts");
    if (!xa || !xb || !xa.querySelector("iframe,video,audio")) return false;
    const sig = (x) => [...x.children].map((c) => `${c.className.replace(/ ?closed/, "")}|${c.dataset.src || c.textContent}`).join("\n");
    if (sig(xa) !== sig(xb)) return false;
    for (const c of [...ca.childNodes]) if (c !== xa) c.remove();
    let before = true;
    for (const c of [...cb.childNodes]) {
      if (c === xb) { before = false; continue; }
      if (before) ca.insertBefore(c, xa); else ca.append(c);
    }
    for (const c of [...a.childNodes]) if (c !== ca) c.remove();
    let pre = true;
    for (const c of [...b.childNodes]) {
      if (c === cb) { pre = false; continue; }
      if (pre) a.insertBefore(c, ca); else a.append(c);
    }
    a.className = b.className;
    return true;
  }

  function carryState(from, to) {
    if (!from || !to || from === to) return;
    const was = from.querySelectorAll("details");
    if (!was.length) return;
    const now = to.querySelectorAll("details");
    const seen = new Map();
    const key = (d) => d.className || "d";
    const opened = new Map();
    for (const d of was) {
      const k = key(d), i = seen.get(k) || 0;
      seen.set(k, i + 1);
      if (d.open) opened.set(`${k}#${i}`, true);
    }
    seen.clear();
    for (const d of now) {
      const k = key(d), i = seen.get(k) || 0;
      seen.set(k, i + 1);
      if (opened.has(`${k}#${i}`)) d.open = true;
    }
  }

  function reconcile(parent, nodes) {
    let cur = parent.firstChild;
    const want = new Set(nodes);
    for (const n of nodes) {
      // Drop nodes that are going away first, so a rebuilt earlier node never MOVES the ones after it (a move blurs
      // a focused input inside them, e.g. the reaction note or the edit box).
      while (cur && cur !== n && !want.has(cur)) { const nx = cur.nextSibling; parent.removeChild(cur); cur = nx; }
      if (cur === n) { cur = cur.nextSibling; continue; }
      parent.insertBefore(n, cur);
    }
    while (cur) {
      const nx = cur.nextSibling;
      parent.removeChild(cur);
      cur = nx;
    }
  }

  function stick(img) {                                                // an image loaded: stay at the bottom if we were
    const box = img.closest(".feed");
    if (box && box._st && box._st.stick) { box._prog = Date.now(); box.scrollTop = box.scrollHeight; }
  }

  const ceoName = () => (S.agents.get(S.ceo) || {}).name || S.ceoName || "Odin";

  // The first run: an empty #general with a friendly hint and a few things to try. Nothing is configured yet; the
  // CEO agent is ready, and every other agent and channel grows out of what you ask.
  const FIRST_TRIES = [
    "What can you do for me?",
    "Every morning, find the five most interesting AI news stories and summarize them.",
    "Draft a summary of today's threads at the end of each day.",
  ];
  function emptyEl() {
    if (S.view.kind === "channel") return h("div", { class: "empty" }, h("h2", { text: "Nothing here yet" }), h("p", { text: "The agent posts here when it has something useful. You can write here too." }));
    const ceo = ceoName();
    return h("div", { class: "empty first" }, h("h2", { text: "Welcome to your office" }),
      h("p", { text: `Write anything in #general. ${ceo}, your CEO agent, answers in a thread, hands the work to the right agent, or creates a new one. Nothing is configured: the office grows from what you ask.` }),
      h("div", { class: "first-tries" }, FIRST_TRIES.map((t) => h("button", { type: "button", class: "cs-btn outline sm first-try", text: t,
        onclick: () => MAIN.prefillText(t) }))),
      h("p", { class: "first-n", text: `Tag an agent with @Name. ${ceo} is the only agent at the start.` }));
  }

  // ---- rendering: main, pane, all ----

  function renderMain() {
    const v = S.view;
    const title = $("#main-title");
    const sub = $("#main-sub");
    $("#main-menu").hidden = true;
    if (v.kind !== "channel") $("#main-desc").hidden = true;
    $("#main-compose").hidden = !(v.kind === "general" || v.kind === "channel");
    const feed = $("#feed");
    if (v.kind === "general") {
      title.textContent = "#general";
      sub.textContent = `Write to ${ceoName()}. The agents answer in threads.`;
      MAIN.setPlaceholder("Write in #general");
      renderFeed(feed, "general", { where: "main" });
    } else if (v.kind === "channel") {
      const c = S.channels.get(v.id);
      const root = S.msgs.get(v.id);
      const L = S.lists.get(String(v.id));
      if (!c && S.booted && L && L.loaded) { go(`#t${v.id}`); return; }   // demoted meanwhile: it is a thread now
      const ag = c && S.agents.get(c.agent);
      title.textContent = c ? `#${c.name}` : "Channel";
      sub.textContent = [ag ? `${ag.name}${ag.schedule ? `, ${schedText(ag.schedule)}` : ""}` : "", root ? excerpt(root, 140) : ""].filter(Boolean).join(" · ");
      if (c) chanDesc(c, ag);
      MAIN.setPlaceholder(c ? `Write in #${c.name}` : "Write here");
      if (c) fillChannelMenu(c, ag);
      renderFeed(feed, String(v.id), { where: "main" });
    } else if (v.kind === "search") {
      title.textContent = `Search: ${S.search.q}`;
      sub.textContent = "";
      renderSearch(feed);
    }
  }

  // ---- channel overview: the foldable description under the title and the ⋯ popover in the sidebar ----

  const INFO = new Map();                                                // msg_id -> {at, d}

  async function chanInfo(id, fresh = false) {
    const hit = INFO.get(id);
    if (hit && !fresh && Date.now() - hit.at < 30000) return hit.d;
    const d = await kapi(`channels/${id}/info`);
    INFO.set(id, { at: Date.now(), d });
    return d;
  }

  function whenText(sec) {
    if (!sec) return "";
    const d = new Date(sec * 1000);
    const day = dayLabel(d);
    return `${/^(Today|Yesterday)$/.test(day) ? day.toLowerCase() : day} ${clock(d)}`;   // "today 07:00", "Monday, Dec 21 07:00"
  }

  function jobsEl(d) {
    const r = d.recurring || {};
    const a = d.agent;
    const head = [a && a.schedule ? schedText(a.schedule) : "", r.heading].filter(Boolean).join(" · ");
    const items = (r.items || []).length ? r.items : r.text ? [r.text.split("\n")[0]] : [];
    return h("div", { class: "ci-jobs" },
      head ? h("p", { class: "ci-k", text: `Recurring jobs, ${head}` }) : null,
      items.length ? h("ul", null, ...items.map((t) => h("li", { html: md(t), title: "Click for the full text", onclick: (e) => e.currentTarget.classList.toggle("all") }))) : h("p", { class: "ci-n", text: "No recurring jobs in the charter." }));
  }

  function whoEl(label, list) {
    if (!list || !list.length) return null;
    return h("div", { class: "ci-who" }, h("p", { class: "ci-k", text: label }),
      h("div", { class: "ci-chips" }, ...list.slice(0, 12).map((p) => h("span", { class: `ci-chip k-${p.kind || "x"}` },
        p.kind === "agent" && working(p.author || p.handle) ? h("span", { class: "nav-dot work" }) : null,
        h("span", { text: p.name }), h("b", { text: String(p.n) })))));
  }

  function membersEl(list) {
    if (!list || list.length < 2) return null;  // one agent: the line above already says who runs it
    return h("div", { class: "ci-who" }, h("p", { class: "ci-k", text: "Agents in the channel" }),
      h("div", { class: "ci-chips" }, ...list.map((m) => h("span", { class: "ci-chip k-agent" },
        working(m.handle) ? h("span", { class: "nav-dot work" }) : null,
        h("span", { text: m.name }), h("b", { text: m.role === "owner" ? (schedText(m.schedule) || "owner") : "watches" })))));
  }

  // Bars for tool use (profile card and channel overview): one row per tool.
  function toolBars(tu, n) {
    const top = tu.tools.slice(0, n), max = top[0].n;
    return h("div", { class: "pf-bars" }, top.map((t) => h("div", { class: "pf-bar" },
      h("span", { class: "n", text: t.name }), h("i", {}, h("b", { style: { width: `${Math.max(2, Math.round(100 * t.n / max))}%` } })),
      h("span", { class: "v", text: t.n.toLocaleString("en-US") }))));
  }

  // Channel overview: a two-line takeaway, tool use so you can see the agents do the right thing, and the recurring
  // jobs. Not who posts or who is tagged.
  function infoBody(d) {
    const a = d.agent, m = d.messages || {}, tk = d.takeaway || {}, tu = d.tooluse || { tools: [], calls: 0, turns: 0, errors: 0, denied: 0 };
    const busy = (d.working || []).map((x) => (S.agents.get(x) || {}).name || x);
    const take = tk.text ? h("p", { class: "ci-take", title: "Click for the full line", onclick: (e) => e.currentTarget.classList.toggle("all") },
      tk.text, h("span", { class: "ci-n", text: ` · ${ceoName()}, ${tk.at.slice(0, 10)}${tk.at.length > 10 ? " " + tk.at.slice(11) : ""}` })) : null;
    return [
      a ? h("p", { class: "ci-a" }, h("b", { text: a.name }), a.title ? ` · ${a.title}` : "", ` · ${MODELS[a.model] || a.model}`,
        busy.length ? h("span", { class: "ci-busy", text: ` · working now` }) : a.next_run ? h("span", { class: "ci-n", text: ` · next run ${whenText(a.next_run)}` }) : null) : null,
      take,
      h("p", { class: "ci-stats" }, h("span", { text: `${tu.turns} turns` }), h("span", { text: `${tu.calls} tool calls` }),
        h("span", { class: tu.errors + tu.denied ? "ci-warn" : "", text: `${tu.errors} failed · ${tu.denied} denied` }),
        h("span", { text: `${m.week || 0} messages` }), h("span", { class: "ci-n", text: "7 days" })),
      tu.tools.length ? toolBars(tu, 5) : null,
      jobsEl(d),
      membersEl(d.members),
    ];
  }

  function chanDesc(c, ag) {
    const wrap = $("#main-desc");
    const key = `${c.msg_id}:${ag ? ag.schedule : ""}`;
    if (wrap.dataset.key === key && wrap.firstChild) { wrap.hidden = false; return; }
    wrap.dataset.key = key;
    const det = h("details", { class: "ci-desc" }, h("summary", { text: ag ? `${ag.name} runs ${schedText(ag.schedule) || "with no fixed time"} · show recurring jobs` : "Show description" }),
      h("div", { class: "ci-body" }));
    det.addEventListener("toggle", () => {
      if (!det.open) return;
      chanInfo(c.msg_id, true).then((d) => {
        const n = ((d.recurring || {}).items || []).length;
        det.querySelector("summary").textContent = `${ag ? ag.name : "Agent"} · ${n} recurring jobs · ${(d.messages || {}).total || 0} messages`;
        det.querySelector(".ci-body").replaceChildren(...infoBody(d).filter(Boolean));
      }, (e) => { if (e.status !== 401) toast(`Error: ${e.message}.`); });
    });
    wrap.replaceChildren(det);
    wrap.hidden = false;
  }

  function closePop() {
    const p = $("#chan-pop");
    if (p) p.remove();
    document.removeEventListener("pointerdown", popOutside, true);
    document.removeEventListener("keydown", popKey, true);
  }
  function popOutside(e) { const p = $("#chan-pop"); if (p && !p.contains(e.target) && !e.target.closest(".nav-more")) closePop(); }
  function popKey(e) { if (e.key === "Escape") closePop(); }

  async function chanPop(c, btn) {
    const open = $("#chan-pop");
    closePop();
    if (open && open.dataset.id === String(c.msg_id)) return;            // second click closes
    const pop = h("div", { id: "chan-pop", class: "cs-menu-panel chan-pop", role: "dialog", "aria-label": `#${c.name}`, "data-id": String(c.msg_id) },
      h("p", { class: "ci-h" }, h("a", { href: `#c${c.msg_id}`, text: `#${c.name}`, onclick: closePop })),
      h("p", { class: "ci-n", text: "Loading…" }));
    document.body.append(pop);
    const r = btn.getBoundingClientRect();
    const w = Math.min(340, window.innerWidth - 16);
    pop.style.width = `${w}px`;
    pop.style.left = `${Math.max(8, Math.min(r.right + 6, window.innerWidth - w - 8))}px`;
    pop.style.top = `${Math.max(8, Math.min(r.top - 8, window.innerHeight - 420))}px`;
    document.addEventListener("pointerdown", popOutside, true);
    document.addEventListener("keydown", popKey, true);
    const old = INFO.get(c.msg_id);                                      // show what we have at once, then refresh
    if (old) pop.replaceChildren(pop.firstChild, ...infoBody(old.d).filter(Boolean));
    try {
      if (old && Date.now() - old.at < 5000) return;                    // just fetched (hover prefetch)
      const d = await chanInfo(c.msg_id, true);
      if (!pop.isConnected) return;
      if (old && JSON.stringify(old.d) === JSON.stringify(d)) return;   // nothing new: keep folds as they are
      pop.replaceChildren(pop.firstChild, ...infoBody(d).filter(Boolean));
    } catch (e) {
      if (old) return;
      if (pop.isConnected) pop.lastChild.textContent = e.status === 401 ? "Not logged in." : `Error: ${e.message}.`;
    }
  }

  function menuItem(label, run, bad = false) {
    return h("button", { type: "button", class: `cs-menu-i${bad ? " bad" : ""}`, onclick: (e) => { e.currentTarget.closest("details").open = false; run(); } }, label);
  }

  function fillChannelMenu(c, ag) {
    const items = [];
    if (ag && ag.kind !== "permanent" && ag.handle !== S.ceo) items.push(menuItem(`Keep ${ag.name} alive`, () => keepAlive(ag)));
    items.push(menuItem("Stop the recurring run", () => demote(c, ag), true));
    if (ag && ag.schedule) items.push(h("p", { class: "cs-menu-n", text: `${ag.name} runs ${schedText(ag.schedule)} and posts here when it is useful.` }));
    const panel = $("#main-menu-panel");
    const sig = `${c.msg_id}:${ag ? `${ag.handle}:${ag.kind}:${ag.schedule}` : ""}`;
    if (panel.dataset.sig !== sig) { panel.dataset.sig = sig; panel.replaceChildren(...items); }
    $("#main-menu").hidden = false;
  }

  async function keepAlive(ag) {
    try {
      await kapi(`agents/${encodeURIComponent(ag.handle)}/keep_alive`, { body: {} });
      toast(`${ag.name} stays. The 14 days start again.`);
    } catch (e) { if (e.status !== 401) toast(`Error: ${e.message}.`); }
  }

  async function retireAgent(ag) {
    if (!(await ask({ title: `Retire ${ag.name}?`, text: `${ag.name} stops working. The thread stays.`, ok: "Retire", danger: true }))) return;
    try {
      await kapi(`agents/${encodeURIComponent(ag.handle)}/retire`, { body: {} });
      S.agents.delete(ag.handle);
      renderAll();
      toast(`${ag.name} is retired.`);
    } catch (e) { if (e.status !== 401) toast(`Error: ${e.message}.`); }
  }

  async function demote(c, ag) {
    const ok = await ask({ title: `Stop #${c.name}?`, text: "The channel becomes a normal thread in #general again.",
                           note: ag && ag.schedule ? `${ag.name} stops running ${schedText(ag.schedule)}.` : "", ok: "Stop", danger: true });
    if (!ok) return;
    try {
      await kapi(`channels/${c.msg_id}/demote`, { body: {} });
      S.channels.delete(c.msg_id);
      toast(`#${c.name} is a thread again.`);
      go(`#t${c.msg_id}`);
    } catch (e) { if (e.status !== 401) toast(`Error: ${e.message}.`); }
  }

  function excerpt(m, n = 48) {
    const s = String((m && m.text) || "").replace(/^(`{3,})paste\n[\s\S]*?(\n\1`*[ \t]*$|$(?![\s\S]))/gm, "[pasted text]").replace(/[`*_#>]/g, "").replace(/\s+/g, " ").trim();
    return s.length > n ? `${s.slice(0, n - 1)}…` : s || "Thread";
  }

  function renderPane() {
    const on = !!S.pane;
    document.body.classList.toggle("pane-open", on || SET.on);         // Settings stand in the pane's place
    $("#pane").hidden = !on;
    renderSettings();
    if (!on) return;
    const feedBox = $("#pane-feed");
    $("#pane-compose").hidden = false;
    const id = S.pane.id;
    const node = S.msgs.get(id);
    const path = pathOf(id);
    const root = path[0];
    const parts = [];
    const rootCh = root ? S.channels.get(root.id) : null;
    // A thread with a name in the focus row shows that name as the pane's title.
    const fxn = root && !rootCh ? (S.focus || []).find((f) => f.id === root.id) : null;
    const fname = fxn && fxn.name ? fxn.name : "";
    if (node && node.depth === 0 && rootCh) {                         // a channel in the pane (opened from #general)
      parts.push(h("span", { text: `#${rootCh.name}` }), h("span", { class: "sep", text: "·" }),
        h("a", { href: `#c${root.id}`, title: "Open the channel in the main view", text: "Open channel" }));
    } else if (node && node.depth >= 1 && root) {
      const ch = rootCh;
      parts.push(h("a", { href: ch ? (S.view.kind === "general" ? `#t${root.id}` : `#c${root.id}`) : `#t${root.id}`, title: ch ? `#${ch.name}` : excerpt(root, 200), text: ch ? `#${ch.name}` : fname || excerpt(root, 28) }),
        h("span", { class: "sep", text: "›" }), h("span", { text: "Sub-thread" }));
    } else parts.push(fname ? h("span", { class: "crumb-name", title: root ? excerpt(root, 200) : fname, text: fname }) : h("span", { text: "Thread" }));
    const crumbs = $("#crumbs");
    const cSig = `${id}:${S.view.kind}:${rootCh ? rootCh.name : ""}:${node ? node.depth : ""}:${root ? excerpt(root, 200) : ""}:${fname}`;
    if (crumbs.dataset.sig !== cSig) { crumbs.dataset.sig = cSig; crumbs.replaceChildren(...parts); }
    PANE.setPlaceholder(node && node.depth >= 1 ? "Reply in the sub-thread" : rootCh ? `Write in #${rootCh.name}` : "Reply in the thread");
    // An agent's home thread: Keep alive and Retire sit in the pane's menu.
    const ag = root ? [...S.agents.values()].find((a) => a.home_msg_id === root.id && a.kind !== "permanent" && a.handle !== S.ceo) : null;
    // Any #general thread: keep it in the focus row above the composer, or take it out again.
    const fx = root && !rootCh ? (S.focus || []).find((f) => f.id === root.id) : null;
    const canFocus = !!root && !rootCh;
    $("#pane-menu").hidden = !(ag || canFocus);
    const pm = $("#pane-menu-panel");
    const pSig = `${ag ? ag.handle : ""}|${canFocus ? `${root.id}:${fx ? (fx.pinned ? "p" : "a") : "-"}` : ""}`;
    if (pm.dataset.sig !== pSig) {
      pm.dataset.sig = pSig;
      const items = [];
      if (canFocus && !(fx && fx.pinned)) items.push(menuItem("Keep in focus", () => setFocus(root.id, "pin")));
      if (canFocus && fx) items.push(menuItem("Remove from focus", () => setFocus(root.id, "hide")));
      if (ag) items.push(menuItem(`Keep ${ag.name} alive`, () => keepAlive(ag)), menuItem(`Retire ${ag.name}`, () => retireAgent(ag), true));
      pm.replaceChildren(...items);
    }
    loadShelf(root ? root.id : id);
    renderFeed($("#pane-feed"), String(id), { where: "pane", head: id });
  }

  // ---- the shelf: the thread's files and links as pills at the top of the pane, so you never scroll up to find the
  // documents a thread is about. The server collects them (ymir/shelf.py: attachments and links on every level,
  // one item per thing) and applies the rule: up to 5 all show; above that only the ones you have opened (here or in
  // a message), filled up to 3 with the newest. "+N" opens the full list. x takes a pill away. ----

  const SH = { root: null, sig: "", d: null, all: false, tries: 0, seq: 0, t: 0 };

  function shelfSig(rootId) {
    let mx = 0, rv = 0;
    for (const m of S.msgs.values()) if (m.root_id === rootId || m.id === rootId) { if (m.id > mx) mx = m.id; if ((m.rev || 0) > rv) rv = m.rev; }
    return `${mx}:${rv}`;
  }

  function loadShelf(rootId, force) {
    const sig = shelfSig(rootId);
    if (SH.root !== rootId) { SH.d = null; SH.all = false; SH.tries = 0; SH.root = rootId; SH.sig = ""; drawShelf(); }
    if (!force && SH.sig === sig) return;
    SH.sig = sig;
    clearTimeout(SH.t);
    SH.t = setTimeout(async () => {
      const seq = ++SH.seq;
      try {
        const d = await kapi(`shelf/${rootId}`);
        if (seq !== SH.seq || SH.root !== rootId) return;
        SH.d = d;
        drawShelf();
        if (d.pending && SH.tries < 3) {                               // real page titles arrive a moment later
          SH.tries += 1;
          setTimeout(() => { if (SH.root === rootId) loadShelf(rootId, true); }, 2500);
        }
      } catch (e) { /* the pane works without it */ }
    }, SH.d ? 400 : 0);
  }

  async function shelfMark(mid, body) {
    try {
      const d = await kapi(`shelf/${mid}`, { body });
      if (d && d.root === SH.root) { SH.d = d; drawShelf(); }
    } catch (e) { /* not worth a toast */ }
  }

  function shelfHref(it) {
    if (localMedia(it.url)) return it.kind === "image" ? it.url : `${it.url}?n=${encodeURIComponent(it.name)}`;
    return safeHref(it.url);
  }

  function shelfOpen(e, it) {
    shelfMark(SH.root, { op: "click", key: it.key });
    if (SH.all) { SH.all = false; drawShelf(); }
    if (it.kind === "image" && !(e.metaKey || e.ctrlKey)) { e.preventDefault(); zoom(it.url); }
  }

  const shelfIcon = (it) => (it.kind === "image" ? P.image : it.kind === "link" ? P.link
    : /\.pdf$/i.test(it.name) || /\.pdf$/i.test(it.url) ? P.pdf : P.doc);
  const shelfHost = (it) => (it.kind === "doc" ? "Google Docs"
    : it.kind === "image" ? "image" : localMedia(it.url) ? "file" : String(it.url).replace(/^https?:\/\/(www\.)?/, "").split("/")[0]);

  function drawShelf() {
    const box = $("#pane-shelf");
    if (!box) return;
    const d = SH.d;
    const on = !!(S.pane && d && d.total > 0);
    box.hidden = !on;
    if (!on) { box.dataset.sig = ""; box.textContent = ""; return; }
    const sig = JSON.stringify([d.items.map((i) => [i.key, i.name, i.show, i.hidden, i.n, i.clicks]), SH.all]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    const link = (it, cls, kids) => h("a", { class: cls, href: shelfHref(it), target: it.kind !== "image" ? "_blank" : null,
      rel: "noopener noreferrer", title: `${it.name} · ${shelfHost(it)}${it.n > 1 ? ` · mentioned ${it.n} times` : ""}`, onclick: (e) => shelfOpen(e, it) }, ...kids);
    const pills = d.items.filter((i) => i.show).map((it) => h("span", { class: `sf k-${it.kind}` },
      link(it, "sf-b", [h("span", { class: "sf-i" }, icon(shelfIcon(it), "ic sm")), h("span", { class: "sf-n", text: it.name })]),
      h("button", { class: "sf-x", type: "button", title: "Remove from the shelf", "aria-label": `Remove ${it.name} from the shelf`,
        onclick: () => shelfMark(SH.root, { op: "hide", key: it.key }) }, "×")));
    const rest = d.total - pills.length;
    const more = rest > 0 || SH.all ? h("button", { class: `sf-more${SH.all ? " on" : ""}`, type: "button", "aria-expanded": SH.all ? "true" : "false",
      title: "All files and links in the thread", onclick: () => { SH.all = !SH.all; drawShelf(); } }, SH.all ? "Close" : `+${rest}`) : null;
    const row = h("div", { class: "sf-row" }, ...pills, more);
    let list = null;
    if (SH.all) {
      const its = [...d.items].sort((a, b) => b.last - a.last);
      list = h("div", { class: "sf-all" }, h("p", { class: "sf-h", text: `${d.total} files and links in the thread. What you open stays on top.` }),
        ...its.map((it) => h("div", { class: `sf-li${it.show ? " on" : ""}` },
          link(it, "sf-lb", [h("span", { class: "sf-i" }, icon(shelfIcon(it), "ic sm")), h("span", { class: "sf-n", text: it.name }),
            h("small", { text: `${shelfHost(it)}${it.n > 1 ? ` · ${it.n}×` : ""}` })]),
          h("button", { class: "sf-j", type: "button", title: "Show the message it is in", onclick: () => { SH.all = false; drawShelf(); go(`#m${it.last}`); } }, "in thread"))));
    }
    box.replaceChildren(...[row, list].filter(Boolean));
  }

  // A file or link you open inside a message counts too: it becomes a pill on that thread's shelf.
  document.addEventListener("click", (e) => {
    const t = e.target && e.target.closest ? e.target.closest(".msg a[href], .msg .att-img, .msg .ae-bar button") : null;
    if (!t || t.closest(".shelf")) return;
    const el = t.closest(".msg[data-id]");
    const mid = el ? Number(el.dataset.id) : 0;
    let url = "";
    if (t.matches("a[href]")) url = t.getAttribute("href") || "";
    else if (t.matches(".att-img")) { const im = t.querySelector("img"); url = im ? im.getAttribute("data-full") || im.getAttribute("src") || "" : ""; }
    else { const c = t.closest(".att-embed"); url = c ? c.dataset.ref || "" : ""; }
    if (!mid || !url || /^#[mtc]\d+$/.test(url) || /^mailto:/i.test(url)) return;
    shelfMark(mid, { op: "click", url });
  }, true);

  function renderAll() {
    if (S.unpaired) return;
    MAIN.sync();
    PANE.sync();
    renderNav();
    renderPane();                                                     // first: opening it narrows the stream
    renderMain();
    renderFocus();
    markReadSoon();
  }

  // ---- focus threads: the longer tasks stay in view as short names right above the composer ----
  // The server picks them (ymir/focus.py: pinned, or 3+ agent turns, 2+ min of work over 2 turns, or you came back
  // to it, and still warm) and names them. A click opens the thread in the pane; x hides it until you write in it
  // again. A dot = a reply you have not opened yet (kept per browser in localStorage "ymir-focus-seen"); a pulse =
  // an agent works in it now.

  const FSEEN = "ymir-focus-seen";
  let fseen = {};
  try { fseen = JSON.parse(localStorage.getItem(FSEEN) || "{}") || {}; } catch (e) { fseen = {}; }

  function paneRoot() {
    if (!S.pane || S.pane.id == null) return null;
    const p = pathOf(S.pane.id);
    return p[0] ? p[0].id : S.pane.id;
  }

  async function setFocus(id, state) {
    try {
      const d = await kapi(`focus/${id}`, { body: { state } });
      if (Array.isArray(d.focus)) S.focus = d.focus;
      renderAll();
      if (state === "hide") toast("Hidden. It comes back when you write in the thread.", { undo: () => setFocus(id, "") });
    } catch (e) { if (e.status !== 401) toast(`Error: ${e.message}.`); }
  }

  // Every browser tells the server which thread you opened (ymir/recent.py); Cmd+K lists them first.
  let openedLast = null;

  function markOpened(id) {
    if (id === openedLast || document.visibilityState !== "visible") return;
    openedLast = id;
    kapi(`opened/${id}`, { body: {} }).then((d) => { if (Array.isArray(d.recent)) S.recent = d.recent; }, () => { openedLast = null; });
  }

  // Two pages of one office can be open on this Mac (the window and the notch) and share the seen marks: take what
  // the other page stored when it is newer than what this page holds.
  function fseenMerge() {
    let d = null;
    try { d = JSON.parse(localStorage.getItem(FSEEN) || "{}"); } catch (e) { return; }
    for (const k in d || {}) if (typeof d[k] === "number" && d[k] > (fseen[k] || 0)) fseen[k] = d[k];
  }

  function renderFocus() {
    const box = $("#focus");
    if (!box) return;
    const list = S.focus || [];
    const open = paneRoot();
    // The open thread counts as seen while the page is visible; where the notch is shown, only while the page also
    // has the keyboard (lib.js seenNow).
    const seenNow = YmirLib.seenNow({ hidden: document.hidden, focused: document.hasFocus(), notchShown, notchPage: NOTCH, notchMode: notchMode() });
    fseenMerge();
    let dirty = false;
    for (const f of list) {                                           // new in this browser: it starts as seen
      if (fseen[f.id] == null || (f.id === open && seenNow && fseen[f.id] !== f.last)) { fseen[f.id] = f.last; dirty = true; }
    }
    if (dirty) {
      const keep = {};
      for (const f of list) if (fseen[f.id] != null) keep[f.id] = fseen[f.id];
      fseen = keep;
      try { localStorage.setItem(FSEEN, JSON.stringify(fseen)); } catch (e) { /* private mode */ }
    }
    notchSync(list, open);
    const show = list.length > 0 && (S.view.kind === "general" || S.view.kind === "channel");
    box.hidden = !show;
    if (!show) { box.dataset.sig = ""; return; }
    const st = (f) => (f.working ? "w" : (!f.mine && (fseen[f.id] || 0) < f.last && f.id !== open ? "n" : ""));
    const fol = (f) => (f.follow && f.follow.n ? ` · follows ${f.follow.n} ${f.follow.n === 1 ? "source" : "sources"} (${(f.follow.what || []).join(", ")})${f.follow.waiting ? ", news on the way" : ""}${f.follow.next ? `, next check ${new Date(f.follow.next * 1000).toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit" })}` : ""}` : "");
    const sig = list.map((f) => `${f.id}:${f.name}:${f.was || ""}:${st(f)}:${f.pinned ? 1 : 0}:${f.id === open ? 1 : 0}:${fol(f)}`).join("|");
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.replaceChildren(...list.map((f) => {
      const s = st(f);
      const tip = `${f.name}${f.was ? ` (was: ${f.was})` : ""}${s === "w" ? " · an agent is working" : s === "n" ? " · new reply" : ""}${f.pinned ? " · pinned" : ""}${fol(f)}`;
      return h("span", { class: `fx${f.id === open ? " on" : ""}${s ? ` ${s}` : ""}${f.pinned ? " pin" : ""}${fol(f) ? " fo" : ""}` },
        h("button", { class: "fx-b", type: "button", title: tip, onclick: () => (f.id === open ? closePane() : go(`#t${f.id}`)) },
          h("span", { class: "fx-d", "aria-hidden": "true" }), h("span", { class: "fx-n", text: f.name })),
        h("button", { class: "fx-x", type: "button", title: "Hide from focus", "aria-label": `Hide ${f.name} from focus`, onclick: (e) => { e.stopPropagation(); setFocus(f.id, "hide"); } }, "×"));
    }));
  }

  // ---- the notch on a Mac (ymir/notch.py): the office as a narrow island at the top of the screen (?notch=1) ----
  // The app owns the window and the black shape, and says which of four states shows (html[data-notch]):
  //   pill   the closed notch. Left ear: the faces of the agents that work now. Right ear: how many focus threads
  //          hold a reply you have not opened, else a dim dot.
  //   peek   a new reply shows under the notch for 8 s: the agent's face, who and where, and its first words.
  //   strip  the focus row and the input line.          full   the whole column (#general or one thread).
  // The page tells the app: {h} the strip's height, {open} a click on the closed notch, {peek} a new reply, {pane}
  // a thread opened or closed, {full} show the column, and {ready, h} as the answer to a mode change.
  // In a browser tab (no app) ?notch=pill|peek|strip|full shows one state, for work on the look.

  const NOTCH = document.documentElement.classList.contains("notch");
  const notchMode = () => document.documentElement.dataset.notch || "";
  // Is the notch of the Mac app shown? The big window asks the app (desktop/notch) at its start, once a minute, and
  // when Settings change it. A browser and the Windows app get no such answer: false, and nothing else is asked.
  let notchShown = NOTCH;
  async function notchWatch() {
    if (NOTCH) return;
    let d = null;
    try { d = await api("desktop/notch"); } catch (e) { d = null; }
    notchShown = !!(d && d.available && d.on);
    if (d && d.available && !notchWatch.t) notchWatch.t = setInterval(notchWatch, 60000);
  }
  const notchApp = () => { try { return !!window.webkit.messageHandlers.ymirNotch; } catch (e) { return false; } };
  function tellNotch(msg) {
    try { window.webkit.messageHandlers.ymirNotch.postMessage(msg); } catch (e) { /* a browser tab */ }
  }
  let notchH = 0, notchSig = null, notchPane = null, notchPeekId = null, notchPeekAt = 0, notchKey = false, notchPeekT = 0;
  let NT = {};                                                         // the notch's words (static/strings.json)
  const nt = (id) => NT[id] || `[${id}]`;
  const notchPeeked = new Set();
  const notchFetched = new Map();
  const notchFresh = (f, open) => !f.working && !f.mine && (fseen[f.id] || 0) < f.last && f.id !== open;

  function notchMeasure() {
    if (!NOTCH || notchMode() !== "strip") { notchH = 0; return 0; }
    const row = document.querySelector(".barrow"), comp = $("#main-compose");
    if (!comp) return 0;
    const ac = comp.querySelector(".ac:not([hidden])");
    const hh = Math.ceil((row ? row.offsetHeight : 0) + comp.offsetHeight + (ac ? ac.offsetHeight + 8 : 0));
    if (hh > 20 && hh !== notchH) { notchH = hh; tellNotch({ h: hh }); }
    return hh;
  }

  // The closed notch and the peek. Called on every change of the focus threads.
  function notchSync(list, open) {
    if (!NOTCH) return;
    const paneOpen = !!(S.pane && S.pane.id != null);
    if (paneOpen !== notchPane) { notchPane = paneOpen; tellNotch({ pane: paneOpen }); }
    const p = notchPill();
    const fresh = list.filter((f) => notchFresh(f, open));
    // The agents that work now, by the office's own rule (working(): the server's list, or a message that says so).
    // The server's list also holds an agent whose work started before this page was loaded.
    const wk = [...S.agents.keys()].filter((a) => working(a)).slice(0, 3);
    p.className = `notchpill${wk.length ? " w" : ""}${fresh.length ? " n" : ""}`;
    const L = p.querySelector(".ear.l");
    if (L.dataset.sig !== wk.join(",")) {
      L.dataset.sig = wk.join(",");
      L.replaceChildren(...wk.map((a) => { const e = agentAv(a, (S.agents.get(a) || {}).name || a); e.classList.add("ear-av"); return e; }));
    }
    p.querySelector(".ear.r b").textContent = fresh.length ? String(fresh.length) : "";
    const sig = fresh.map((f) => `${f.id}:${f.last}`).join("|");
    // A new reply: the card comes a moment later. The big window may show this very thread, and then it marks the
    // reply as seen (the two pages share the seen marks): no card for a reply you saw arrive.
    if (notchSig !== null && sig && sig !== notchSig) { clearTimeout(notchPeekT); notchPeekT = setTimeout(notchPeek, 400); }
    notchSig = sig;
    // Up to 3 threads you last opened in the big window and that are not in the row already.
    const inRow = new Set(list.map((f) => f.id));
    const rc = (S.recent || []).filter((r) => !inRow.has(r.root)).slice(0, 3);
    const box = $("#notch-recent");
    const rsig = rc.map((r) => `${r.id}:${r.name}:${r.working ? 1 : 0}:${r.root === open ? 1 : 0}`).join("|");
    if (box && box.dataset.sig !== rsig) {
      box.dataset.sig = rsig;
      box.replaceChildren(...rc.map((r) => h("span", { class: `fx rc${r.root === open ? " on" : ""}${r.working ? " w" : ""}` },
        h("button", { class: "fx-b", type: "button", onclick: () => (r.root === open ? closePane() : go(`#t${r.id}`)) },
          h("span", { class: "fx-d", "aria-hidden": "true" }), h("span", { class: "fx-n", text: r.name })))));
    }
    // The threads in the row are fetched ahead, so a key or a click opens them from memory, not from the network.
    let n = 0;
    for (const f of list.slice(0, 6)) {
      if (notchFetched.get(f.id) === f.last) continue;
      notchFetched.set(f.id, f.last);
      setTimeout(() => loadList(String(f.id)).then(() => { if (S.pane && S.pane.id === f.id) renderAll(); }, () => notchFetched.delete(f.id)), 150 * n++);
    }
  }

  function notchPill() {
    let p = $("#notchpill");
    if (!p) {
      p = h("button", { id: "notchpill", class: "notchpill", type: "button", "aria-label": nt("notch.open.aria"), onclick: () => tellNotch({ open: true }) },
        h("span", { class: "ear l" }), h("span", { class: "ear r" }, h("b"), h("i")), h("span", { class: "pk" }));
      document.body.append(p);
    }
    return p;
  }

  // The card under the notch: a face, a bold name with the place after it, and one line (two for the first-time card).
  function notchCard(face, name, place, line, two) {
    face.classList.add("pk-av");
    notchPill().querySelector(".pk").replaceChildren(face, h("span", { class: `pk-t${two ? " two" : ""}` },
      h("span", { class: "pk-h" }, h("b", { text: name }), place ? h("span", { text: ` · ${place}` }) : null,
        notchKey && !two ? h("kbd", { text: "⌥Space" }) : null),
      // A word with a hyphen (a key name such as Cmd-comma) stays on one line.
      h("span", { class: "pk-s" }, two ? line.split(" ").flatMap((w, i) => [i ? " " : null, w.includes("-") ? h("span", { class: "nb", text: w }) : w]) : line)));
  }

  function notchPeek() {
    fseenMerge();
    const open = paneRoot();
    const top = (S.focus || []).filter((f) => notchFresh(f, open)).sort((a, b) => b.last - a.last)[0];
    if (!top || notchPeeked.has(`${top.id}:${top.last}`)) { renderFocus(); return; }
    notchPeeked.add(`${top.id}:${top.last}`);
    notchPeekId = top.id; notchPeekAt = Date.now();
    notchCard(top.who && S.agents.has(top.who) ? agentAv(top.who, top.who_name || top.who) : h("span"),
      top.who_name || nt("notch.peek.who_fallback"), top.name, top.snip || nt("notch.peek.fallback"), false);
    tellNotch({ peek: top.id });
  }

  // A message sent from the input line of the strip: show its text for a moment in the empty field, as the sign
  // that it went out. It never changes the height; typing hides it; a click opens the thread.
  function notchSent(c, m, text, nAtt) {
    const cb = c.ta.closest(".cbox");
    if (!cb) return;
    cb.querySelectorAll(".notchsent").forEach((x) => x.remove());
    const files = nt("notch.sent.files").split("\n");
    const one = (text || "").replace(/\s+/g, " ").trim() || (files[nAtt === 1 ? 0 : 1] || files[0]).replace("{n}", String(nAtt));
    const el = h("button", { class: "notchsent", type: "button", "aria-label": nt("notch.sent.open.aria"),
      onclick: () => { el.remove(); if (m && m.id != null) { tellNotch({ pane: true }); go(`#t${m.id}`); } } },
      h("span", { class: "ns-ok", text: `✓ ${nt("notch.sent.mark")}` }), h("span", { class: "ns-t", text: one }));
    cb.classList.add("sent");
    cb.append(el);
    const gone = () => { el.classList.add("out"); cb.classList.remove("sent");
      setTimeout(() => el.remove(), 260); c.ta.removeEventListener("input", gone); };
    c.ta.addEventListener("input", gone);
    setTimeout(gone, 1400);
  }

  if (NOTCH) {
    window.ymirNotch = {
      // The app says how tall and wide the notch is (points of black at the top) and whether Option-Space is on.
      island(top, width, key) {
        const st = document.documentElement.style;
        st.setProperty("--notch-top", `${Math.max(0, top || 0)}px`);
        st.setProperty("--notch-w", `${Math.max(0, width || 0)}px`);
        notchKey = !!key;
      },
      // A fold to the strip or to the closed notch also closes the open thread (notchPane = false first, so the
      // page does not also send {pane: false}). Two frames later the page has drawn the state: say so.
      mode(m, gen) {
        if (m !== "full" && S.pane && S.pane.id != null) { notchPane = false; closePane(); }
        document.documentElement.dataset.notch = m;
        notchH = 0;
        requestAnimationFrame(() => requestAnimationFrame(() => {
          const hh = notchMeasure();
          if (gen) tellNotch({ ready: gen, h: hh });
          if (m === "full") renderFocus();
        }));
      },
      focus() {
        const t = document.querySelector(`${document.body.classList.contains("pane-open") ? "#pane-compose" : "#main-compose"} textarea`);
        if (t) t.focus();
      },
      // Esc closes the top-most thing: a dialog or a menu of the page ("page"), else the whole island ("close").
      esc() {
        const menu = document.querySelector("details.cs-menu[open]");
        if (menu) { menu.open = false; return "page"; }
        const over = !$("#lightbox").hidden || !$("#confirm").hidden || !$("#cmdk").hidden || !$("#profile").hidden ||
          document.querySelector(".ac:not([hidden])");
        if (over) {
          (document.activeElement || document.body).dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
          return "page";
        }
        return "close";
      },
      general() {
        notchPane = false;
        if (S.pane) closePane();
        if (S.view.kind !== "general") go("#general");
        tellNotch({ full: true });
        return true;
      },
      back() { if (S.pane) { closePane(); return true; } return false; },
      // Cmd-1 = #general in the column, Cmd-2..9 = the threads of the row. The key of the view you are in toggles
      // it: the app folds the island on "close" and goes to the input line on "strip".
      num(n) {
        // The names on the row as they are numbered: #general, the focus threads (when their row shows), the recent ones.
        const b = [...document.querySelectorAll(".barrow > .fx.gen > .fx-b, .barrow .focus:not([hidden]) .fx > .fx-b, #notch-recent .fx > .fx-b")][n - 1];
        if (!b) return false;
        if (b.closest(".fx.gen")) {
          if (notchMode() === "full" && !S.pane && S.view.kind === "general") return "close";
          window.ymirNotch.general();
          return "general";
        }
        if (b.closest(".fx.on") && S.pane) { notchPane = false; closePane(); return "strip"; }
        tellNotch({ pane: true });
        b.click();
        return true;
      },
      // Option-Space while a reply peeks (and 12 s after): open that reply's thread in the column.
      peekOpen() {
        if (notchPeekId == null || Date.now() - notchPeekAt > 12000) return false;
        const id = notchPeekId;
        notchPeekId = null;
        tellNotch({ pane: true });
        if (paneRoot() !== id) go(`#t${id}`);
        return true;
      },
      // The first start with the notch on by itself: one card that says where the switch is. The app asks for it.
      first() {
        if (!NT["notch.first.head"]) return false;
        notchPeekId = null;
        notchCard(h("img", { src: "static/icon.svg", alt: "" }), nt("notch.first.head"), "", nt("notch.first.line"), true);
        tellNotch({ peek: "first", first: true });
        return true;
      },
      // Option-Shift-Space: the newest thread with a reply you have not opened, else the newest focus thread.
      latest() {
        const list = (S.focus || []).filter((f) => f.id !== paneRoot());
        const f = list.filter((x) => notchFresh(x, null)).sort((a, b) => b.last - a.last)[0] || list.slice().sort((a, b) => b.last - a.last)[0];
        if (f) { tellNotch({ pane: true }); go(`#t${f.id}`); }
        return !!f;
      },
    };
    // #general is the first name in the row (Cmd-1); the focus threads follow, then the recent ones.
    const row = document.querySelector(".barrow");
    if (row) {
      row.prepend(h("span", { class: "fx gen" },
        h("button", { class: "fx-b", type: "button", onclick: () => window.ymirNotch.general() }, h("span", { class: "fx-n", text: "#general" }))));
      row.append(h("span", { id: "notch-recent", class: "notch-recent" }));
    }
    // No context menu in the notch (the system would add its own items, such as AutoFill, to a text field).
    document.addEventListener("contextmenu", (e) => e.preventDefault(), true);
    fetch("static/strings.json").then((r) => r.json()).then((d) => {
      NT = d || {};
      const p = $("#notchpill");
      if (p) p.setAttribute("aria-label", nt("notch.open.aria"));
    }, () => { /* the ids show */ });
    const forced = new URLSearchParams(location.search).get("notch");
    if (!notchApp()) document.documentElement.dataset.notch = ["pill", "peek", "strip", "full"].includes(forced) ? forced : "full";
    setInterval(notchMeasure, 250);
    setInterval(() => { if (S.booted) renderFocus(); }, 2000);        // the window may have opened a thread: seen marks
    window.addEventListener("storage", (e) => { if (e.key === FSEEN && S.booted) renderFocus(); });
    window.addEventListener("resize", notchMeasure);
  }

  // ---- Settings (the Mac app only): opened from the app menu or with Cmd-comma (#settings), in the place of the
  // thread pane. Today it holds the rows of the notch; the app answers GET and POST desktop/notch (ymir/desktop.py).
  // In a browser and in the Windows app there is no such answer, and the place does not open. A switch acts at
  // once: there is no save button. ----

  const SET = { on: false, d: null, T: {} };
  const st = (id) => SET.T[id] || `[${id}]`;

  async function openSettings(seq) {
    let d = null;
    try { d = await api("desktop/notch"); } catch (e) { d = null; }
    if (seq != null && seq !== routeSeq) return;
    if (!d || !d.available) {
      if (!S.localVoice) { go(viewHash()); return; }
      d = {voiceOnly:true};
    }
    try { SET.T = await (await fetch("static/strings.json")).json(); } catch (e) { /* the ids show */ }
    if (seq != null && seq !== routeSeq) return;
    SET.d = d;
    SET.on = true;
    renderAll();
    // While Settings are open, read the state again every 2 s: the screens can change (a lid opens), and the
    // file can change under the app.
    clearInterval(SET.t);
    SET.t = setInterval(async () => {
      if (!SET.on) { clearInterval(SET.t); return; }
      try { const now = await api("desktop/notch"); if (SET.on && now.available) { SET.d = now; renderSettings(); } } catch (e) { /* next time */ }
    }, 2000);
  }

  async function setNotch(change) {
    try { SET.d = await api("desktop/notch", { body: change }); notchShown = !!SET.d.on; } catch (e) { toast(`Error: ${e.message}.`); }
    renderSettings();
  }

  function renderSettings() {
    let el = $("#settings");
    if (!SET.on || !SET.d) { if (el) el.hidden = true; return; }
    const d = SET.d;
    if (!el) {
      el = h("section", { id: "settings", class: "pane settings" });
      $("#app").append(el);
    }
    el.hidden = false;
    const sig = `${d.has_notch ? 1 : 0}:${d.keys_row ? 1 : 0}`;
    if (el.dataset.sig !== sig) {                                     // built once; after that only the switches move
      el.dataset.sig = sig;
      const row = (key, label, ...help) => h("div", { class: "set-row" },
        h("div", { class: "set-t" }, h("div", { class: "set-l", text: label }), help.map((x) => h("div", { class: "set-h", text: x }))),
        h("button", { class: "set-sw", type: "button", role: "switch", "aria-label": label, "data-set": key,
          onclick: (e) => { const on = e.currentTarget.getAttribute("aria-checked") !== "true"; e.currentTarget.setAttribute("aria-checked", String(on)); setNotch({ [key]: on }); } }));
      el.setAttribute("aria-label", st("set.title"));
      el.replaceChildren(
        h("header", { class: "head pane-head set-head" }, h("h2", { class: "set-title", text: st("set.title") }),
          h("button", { class: "set-x", type: "button", "aria-label": st("set.close.aria"), onclick: closePane }, icon(["M6 6l12 12M18 6L6 18"], "ic"))),
        h("div", { class: "set-body" },
          h("div", { class: "set-gh", text: st("set.group.notch") }),
          h("div", { class: "set-grp" },
            row("on", st("set.notch.label"), d.has_notch ? st("set.notch.help") : st("set.notch.nonotch"), st("set.notch.share_note")),
            h("div", { class: "set-sub" }, row("hover", st("set.hover.label"), st("set.hover.help")),
              d.keys_row ? row("key", st("set.keys.label"), st("set.keys.help")) : null))));
    }
    if (S.localVoice && !el.querySelector(".speech-controls")) {
      const body = el.querySelector(".set-body");
      if (d.voiceOnly) body.replaceChildren();
      const box = h("section", {class:"speech-controls"});
      body.append(box);
      voiceControls(box);
    }
    if (d.voiceOnly) return;
    for (const b of el.querySelectorAll("[data-set]")) b.setAttribute("aria-checked", String(!!d[b.dataset.set]));
    el.querySelector(".set-grp").classList.toggle("off", !d.on);
    for (const b of el.querySelectorAll(".set-sub [data-set]")) b.tabIndex = d.on ? 0 : -1;
  }

  // The app menu's Settings item (Cmd-comma) calls this in the big window.
  window.ymirSettings = { open() { go("#settings"); return true; } };

  // ---- Cmd+K: find a thread. Empty: the threads with the newest activity. Typing: threads by title, focus name,
  // channel name or content (/api/threads), plus the fixed places. Enter opens, Cmd+Enter searches all messages.

  const K = { items: [], idx: 0, seq: 0, t: 0, cache: new Map(), back: null, q: null };
  const PLACES = [{ place: "#general", title: "#general" }];

  function openCmdk() {
    if (!$("#cmdk").hidden) return;
    K.back = document.activeElement;
    K.cache.clear();
    K.q = null;
    K.enter = false;
    $("#cmdk").hidden = false;
    const inp = $("#cmdk-q");
    inp.value = "";
    inp.focus();
    cmdkLoad();
  }

  function closeCmdk(restore = true) {
    if ($("#cmdk").hidden) return;
    $("#cmdk").hidden = true;
    clearTimeout(K.t);
    K.seq++;
    if (restore && K.back && K.back.isConnected && K.back.focus) K.back.focus({ preventScroll: true });
    K.back = null;
  }

  function cmdkLoad() {
    const q = $("#cmdk-q").value.trim();
    if (q === K.q) return;
    K.q = q;
    K.enter = false;
    clearTimeout(K.t);
    const seq = ++K.seq;
    const show = (rows) => {
      const ql = q.toLowerCase();
      const places = ql ? PLACES.filter((p) => p.title.toLowerCase().replace(/^#/, "").startsWith(ql.replace(/^#/, ""))) : [];
      const keep = K.items[K.idx] && (K.items[K.idx].id || K.items[K.idx].place);
      K.items = [...places, ...rows];
      K.idx = Math.max(0, q === K.shown ? K.items.findIndex((x) => (x.id || x.place) === keep) : 0);
      K.shown = q;
      cmdkRender(q);
      if (K.enter) { K.enter = false; cmdkPick(K.items[K.idx]); }
    };
    if (K.cache.has(q)) { show(K.cache.get(q)); return; }
    K.t = setTimeout(async () => {
      try {
        const d = await kapi(`threads?q=${encodeURIComponent(q)}`);
        K.cache.set(q, d.threads || []);
        if (seq === K.seq) show(d.threads || []);
      } catch (e) { if (seq === K.seq && e.status !== 401) { K.items = []; cmdkRender(q, "The search failed."); } }
    }, q ? 90 : 0);
  }

  function markWords(text, q) {                                          // the typed words in the title, marked
    const words = (q.toLowerCase().match(/[\p{L}\p{N}_]+/gu) || []).sort((a, b) => b.length - a.length);
    if (!words.length || !text) return [text || ""];
    const low = text.toLowerCase();
    const out = [];
    let i = 0;
    while (i < text.length) {
      let at = -1, len = 0;
      for (const w of words) { const j = low.indexOf(w, i); if (j >= 0 && (at < 0 || j < at)) { at = j; len = w.length; } }
      if (at < 0) break;
      if (at > i) out.push(text.slice(i, at));
      out.push(h("mark", { text: text.slice(at, at + len) }));
      i = at + len;
    }
    if (i < text.length) out.push(text.slice(i));
    return out;
  }

  function cmdkRender(q, err) {
    const box = $("#cmdk-list");
    if (!K.items.length) {
      box.replaceChildren(h("div", { class: "cmdk-e", text: err || (q ? `No threads with "${q}". ⌘↵ searches all messages.` : "No threads yet.") }));
      return;
    }
    const rows = [];
    let group = "";
    K.items.forEach((it, i) => {
      const g = it.place ? "Go to" : q ? "Threads" : "Recent threads";
      if (g !== group) { rows.push(h("div", { class: "cmdk-g", text: g })); group = g; }
      const sub = it.place ? "" : it.hit ? `${it.hit_author ? `${it.hit_author}: ` : ""}${it.hit}` : it.line;
      const meta = it.place ? "" : [rel(secMs(it.last)), it.replies ? `${it.replies} ${it.replies === 1 ? "reply" : "replies"}` : ""].filter(Boolean).join(" · ");
      rows.push(h("button", { type: "button", class: `cmdk-i${i === K.idx ? " on" : ""}`, role: "option", "aria-selected": String(i === K.idx), tabindex: "-1",
        onmousemove: () => { if (K.idx !== i) { K.idx = i; cmdkMark(); } },
        onmousedown: (e) => e.preventDefault(),
        onclick: () => cmdkPick(it) },
        h("span", { class: "cmdk-t" }, h("b", null, ...markWords(it.title, q)), sub ? h("small", null, ...markWords(sub, q)) : null),
        h("span", { class: "cmdk-m" }, !it.place && hasDraft(it.id) ? h("span", { class: "dr", text: "✎ draft" }) : null, meta)));
    });
    box.replaceChildren(...rows);
    box.scrollTop = 0;
    cmdkMark();
  }

  function cmdkMark() {
    const els = $("#cmdk-list").querySelectorAll(".cmdk-i");
    els.forEach((el, i) => { el.classList.toggle("on", i === K.idx); el.setAttribute("aria-selected", String(i === K.idx)); });
    if (els[K.idx]) els[K.idx].scrollIntoView({ block: "nearest" });
  }

  function cmdkPick(it) {
    if (!it) return;
    closeCmdk(false);
    go(it.place || `#t${it.id}`);
  }

  $("#cmdk-q").addEventListener("input", cmdkLoad);
  $("#cmdk-q").addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    const n = K.items.length;
    if (e.key === "ArrowDown" || e.key === "ArrowUp" || (e.ctrlKey && (e.key === "n" || e.key === "p"))) {
      e.preventDefault();
      if (n) { K.idx = (K.idx + (e.key === "ArrowDown" || e.key === "n" ? 1 : n - 1)) % n; cmdkMark(); }
    } else if (e.key === "Enter") {
      e.preventDefault();
      const q = $("#cmdk-q").value.trim();
      if ((e.metaKey || e.ctrlKey) && q) { closeCmdk(false); go(`#s=${encodeURIComponent(q)}`); }
      else if (q !== K.shown) K.enter = true;                             // the list is not for these words yet: open when it is
      else cmdkPick(K.items[K.idx]);
    } else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeCmdk(); }
  });
  $("#cmdk").addEventListener("mousedown", (e) => { if (e.target === $("#cmdk")) closeCmdk(); });
  const MACLIKE = /Mac|iPhone|iPad/.test(navigator.platform || "");
  document.addEventListener("keydown", (e) => {
    if ((e.key || "").toLowerCase() !== "k" || e.shiftKey || e.altKey) return;
    if (MACLIKE ? !e.metaKey || e.ctrlKey : !e.ctrlKey) return;
    e.preventDefault();
    if ($("#cmdk").hidden) openCmdk(); else closeCmdk();
  }, true);

  // ---- search ----

  async function runSearch() {
    const q = S.search.q.trim();
    S.search.results = null;
    renderAll();
    if (!q) return;
    try {
      const d = await kapi(`search?q=${encodeURIComponent(q)}`);
      if (S.search.q.trim() !== q) return;
      S.search.results = Array.isArray(d) ? d : d.messages || [];
    } catch (e) {
      S.search.results = [];
      if (e.status !== 401) toast(`The search failed: ${e.message}.`);
    }
    renderAll();
  }

  function renderSearch(box) {
    box._st = null;
    const r = S.search.results;
    const inner = h("div", { class: "feed-in srch" });
    if (!r) inner.append(h("div", { class: "loading" }, h("span", { class: "spin" }), "Searching…"));
    else if (!r.length) inner.append(h("div", { class: "empty" }, h("h2", { text: "Nothing found" }), h("p", { text: `No messages with "${S.search.q}".` })));
    else {
      inner.append(h("p", { class: "sr-h", text: `${r.length} ${r.length === 1 ? "message" : "messages"}` }));
      for (const m of r) {
        const el = msgEl(m, { where: "search" });
        el.classList.add("clickable");
        el.addEventListener("click", (e) => { if (!e.target.closest("a,button")) go(`#m${m.id}`); });
        inner.append(el);
      }
    }
    box.replaceChildren(inner);
  }

  // ---- the composer: Enter sends, Shift+Enter is a new line, @ tags agents, paste or drop files ----

  // A draft belongs to the thread it was written in: each composer keeps one draft per place (#general, a channel, a
  // thread), swaps when you move, and brings it back when you return. Text, pasted blocks and uploaded files survive a
  // reload (localStorage "ymir-drafts"); a file still uploading lives in memory only.
  const DKEY = "ymir-drafts";
  const DRAFTS = new Map();
  try {
    for (const [k, d] of Object.entries(JSON.parse(localStorage.getItem(DKEY) || "{}") || {})) {
      if (!d || typeof d.text !== "string") continue;
      DRAFTS.set(k, { text: d.text, mentions: [].concat(d.mentions || []), pastes: [].concat(d.pastes || []).map((t) => ({ text: String(t) })),
        files: [].concat(d.files || []).filter((f) => f && f.att).map((f) => ({ name: f.name, size: f.size, type: f.type || "", state: "ok", att: f.att, preview: f.att.type === "image" && f.att.url ? f.att.url : null })) });
    }
  } catch (e) { /* private mode or a broken value: start empty */ }
  let draftT = 0;
  function saveDrafts() {
    clearTimeout(draftT);
    draftT = setTimeout(() => {
      const out = {};
      let room = 1500000;                                               // localStorage is small: the newest text first
      for (const [k, d] of [...DRAFTS].reverse()) {
        const pastes = d.pastes.map((x) => x.text);
        const n = d.text.length + pastes.reduce((a, t) => a + t.length, 0);
        if (n > room) continue;
        room -= n;
        out[k] = { text: d.text, mentions: d.mentions, pastes, files: d.files.filter((f) => f.state === "ok" && f.att).map((f) => ({ name: f.name, size: f.size, type: f.type, att: f.att })) };
      }
      try { localStorage.setItem(DKEY, JSON.stringify(out)); } catch (e) { /* full or private mode: memory only */ }
    }, 250);
  }
  const hasDraft = (id) => { const d = DRAFTS.get(String(id)); return !!(d && (d.text.trim() || d.pastes.length || d.files.length)); };

  class Composer {
    constructor(host, { parent, zone, escape, feed, home }) {
      this.parent = parent;
      this.home = home == null ? null : home;                           // the draft key when there is no parent (#general)
      this.key = undefined;
      this.escape = escape;
      this.feed = feed;
      this.mentions = [];
      this.files = [];
      this.pastes = [];
      this.acItems = [];
      this.acIdx = 0;
      this.acSeq = 0;
      this.ta = h("textarea", { rows: "1", "aria-label": "Message", enterkeyhint: "send" });
      this.chips = h("div", { class: "chips", hidden: true });
      this.acEl = h("div", { class: "ac", hidden: true, role: "listbox", "aria-label": "Tag" });
      this.file = h("input", { type: "file", class: "c-file", multiple: true, tabindex: "-1", "aria-hidden": "true" });
      this.sendBtn = btn(icon(P.up, "ic"), () => this.send(), "cs-btn c-send", { title: "Send (Enter)", "aria-label": "Send" });
      const attach = btn(icon(P.clip, "ic"), () => this.file.click(), "cs-btn icon sm", { title: "Attach an image or a file", "aria-label": "Attach" });
      this.micBtn = btn(icon(MIC_ICON, "ic"), () => VOICE.toggle(this), "cs-btn icon sm c-mic", { title: "Dictate (⌥M). Start with \"in the <name> thread, …\" to send to a thread", "aria-label": "Dictate" });
      paintMic(this.micBtn);
      this.box = h("div", { class: "cbox" }, this.acEl, this.chips, this.ta,
        h("div", { class: "c-bar" }, attach, this.micBtn, h("span", { class: "c-hint", text: "Enter sends · Shift+Enter new line · @ tags" }), this.sendBtn), this.file);
      host.append(this.box);
      this.ta.addEventListener("input", () => this.onInput());
      this.ta.addEventListener("keydown", (e) => this.onKey(e));
      this.ta.addEventListener("click", () => this.acUpdate());
      this.ta.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== this.ta) this.acClose(); }, 150));
      this.ta.addEventListener("paste", (e) => {
        const files = [...((e.clipboardData && e.clipboardData.files) || [])];
        if (files.length) { e.preventDefault(); this.addFiles(files); return; }
        const txt = (e.clipboardData && e.clipboardData.getData("text/plain")) || "";
        if (isBigPaste(txt)) { e.preventDefault(); this.pastes.push({ text: txt }); this.paint(); }   // a block, not the prompt
      });
      this.file.addEventListener("change", () => { this.addFiles([...this.file.files]); this.file.value = ""; });
      let depth = 0;
      const hasFiles = (e) => [...((e.dataTransfer && e.dataTransfer.types) || [])].includes("Files");
      zone.addEventListener("dragenter", (e) => { if (!hasFiles(e)) return; e.preventDefault(); depth++; this.box.classList.add("drag"); });
      zone.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
      zone.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) this.box.classList.remove("drag"); });
      zone.addEventListener("drop", (e) => {
        if (!hasFiles(e)) return;
        e.preventDefault();
        depth = 0;
        this.box.classList.remove("drag");
        this.addFiles([...e.dataTransfer.files]);
      });
      this.paint();
    }

    setPlaceholder(p) { if (this.ta.placeholder !== p) this.ta.placeholder = p; }

    keyOf() { const p = this.parent(); return p == null ? this.home : String(p); }

    stash() {                                                             // what is in the field now is the draft of this.key
      if (this.key == null) return;
      if (!this.ta.value.trim() && !this.pastes.length && !this.files.length) DRAFTS.delete(this.key);
      else { DRAFTS.delete(this.key); DRAFTS.set(this.key, { text: this.ta.value, mentions: this.mentions, pastes: this.pastes, files: this.files }); }
      saveDrafts();
    }

    // The user moved to another thread: leave this draft where it was written and bring out the one that belongs here.
    sync() {
      const k = this.keyOf();
      if (k === this.key) return;
      if (this.key != null) this.stash();
      this.key = k;
      const d = (k != null && DRAFTS.get(k)) || null;
      this.ta.value = d ? d.text : "";
      this.mentions = d ? d.mentions : [];
      this.pastes = d ? d.pastes : [];
      this.files = d ? d.files : [];
      this.acClose();
      grow(this.ta, window.innerHeight * 0.4);
      this.paint();
    }

    focus() { this.ta.focus({ preventScroll: true }); }

    paint() {
      if (this.key != null) this.stash();
      paintMic(this.micBtn);
      const busy = this.files.some((f) => f.state === "up");
      const has = this.ta.value.trim() || this.pastes.length || this.files.some((f) => f.state === "ok");
      this.sendBtn.classList.toggle("on", !!has && !busy);
      this.chips.hidden = !this.files.length && !this.pastes.length;
      this.chips.replaceChildren(...this.pastes.map((p) => {
        const s = pasteStats(p.text);
        return h("div", { class: "chip paste", title: "Click to put the text in the field and edit it" },
          h("button", { type: "button", class: "chip-open", "aria-label": "Put the text in the field", onclick: () => this.unwrapPaste(p) },
            h("span", { class: "att-i" }, icon(P.doc, "ic")),
            h("span", { class: "chip-t" }, h("b", { text: pasteLabel(s) }), h("small", { text: s.first }))),
          h("button", { type: "button", class: "chip-x", title: "Remove", "aria-label": "Remove pasted text", onclick: () => { this.pastes = this.pastes.filter((x) => x !== p); this.paint(); } }, icon(P.x, "ic xs")));
      }), ...this.files.map((f) => h("div", { class: `chip${f.state === "up" ? " up" : ""}${f.state === "err" ? " err" : ""}`, title: f.name },
        f.preview ? h("img", { src: f.preview, alt: "" }) : h("span", { class: "att-i" }, icon(/pdf/i.test(f.type) ? P.pdf : P.doc, "ic")),
        f.state === "up" ? h("span", { class: "spin" }) : null,
        h("span", { class: "chip-t" }, h("b", { text: f.name }), h("small", { text: f.state === "err" ? f.err : f.state === "up" ? "Uploading…" : size(f.size) })),
        h("button", { type: "button", class: "chip-x", title: "Remove", "aria-label": `Remove ${f.name}`, onclick: () => this.removeFile(f) }, icon(P.x, "ic xs")))));
    }

    unwrapPaste(p) {                                                       // back to plain text in the field, to edit it
      this.pastes = this.pastes.filter((x) => x !== p);
      const v = this.ta.value;
      this.ta.value = (v && !/\n$/.test(v) ? `${v}\n` : v) + p.text;
      this.onInput();
      this.ta.focus();
    }

    removeFile(f) {
      if (f.preview && /^blob:/.test(f.preview)) URL.revokeObjectURL(f.preview);
      this.files = this.files.filter((x) => x !== f);
      this.paint();
    }

    addFiles(list) {
      for (const file of list) {
        const ext = (file.type.split("/")[1] || "bin").replace("jpeg", "jpg").replace(/[^a-z0-9]/gi, "").slice(0, 5);
        const name = file.name && file.name !== "image.png" ? file.name : `${/^image\//.test(file.type) ? "image" : "file"}-${dayKey(new Date())}.${ext}`;
        const f = { file, name, size: file.size, type: file.type || "", state: "up", preview: /^image\//.test(file.type) ? URL.createObjectURL(file) : null };
        this.files.push(f);
        if (file.size > MAX_UPLOAD) { f.state = "err"; f.err = "Too big (max 25 MB)"; continue; }
        f.p = upload(file, name).then((att) => { f.att = att; f.state = "ok"; },
          (e) => { f.state = "err"; f.err = e.status === 413 ? "Too big (max 25 MB)" : "Upload failed"; }).then(() => this.paint());
      }
      this.paint();
      this.ta.focus();
    }

    clear() {
      this.ta.value = "";
      this.mentions = [];
      for (const f of this.files) if (f.preview && /^blob:/.test(f.preview)) URL.revokeObjectURL(f.preview);
      this.files = [];
      this.pastes = [];
      grow(this.ta, window.innerHeight * 0.4);
      this.paint();
    }

    prefillText(text) {                                                   // the first-run hints: put a whole message in the field
      this.ta.value = text;
      this.ta.focus();
      this.ta.setSelectionRange(text.length, text.length);
      this.onInput();
    }

    prefill(label, mention) {
      if (!this.ta.value.includes(`@${label}`)) this.ta.value = `@${label} ${this.ta.value.replace(/^\s+/, "")}`;
      if (!this.mentions.some((x) => x.label === label)) this.mentions.push({ ...mention, label });
      this.ta.focus();
      this.ta.setSelectionRange(this.ta.value.length, this.ta.value.length);
      this.onInput();
      this.acClose();
    }

    async send() {
      if (this.sending) return;
      const key = this.key;                                               // the thread this draft belongs to, also if the user moves on
      const parent = this.parent();
      if (this.files.some((f) => f.state === "up")) {
        toast("Waiting for the upload…");
        await Promise.all(this.files.map((f) => f.p).filter(Boolean));
        if (this.key !== key) return;                                     // the user left while it uploaded: the draft waits there
      }
      let typed = this.ta.value.trim();
      let pastes = [...this.pastes];
      const join = () => [typed, ...pastes.map((p) => pasteFence(p.text))].filter(Boolean).join("\n\n");
      let text = join();
      const atts = this.files.filter((f) => f.state === "ok").map((f) => f.att);
      if (text.length > MAX_TEXT) {                                        // too long for one message: the big parts go along as text files
        this.sending = true;
        this.sendBtn.disabled = true;
        toast("Long text: sending it as an attached file…");
        try {
          const asFile = async (body) => {
            const name = `pasted-text-${dayKey(new Date())}-${Math.random().toString(36).slice(2, 6)}.txt`;
            atts.push(await upload(new File([body], name, { type: "text/plain" }), name));
          };
          while (text.length > MAX_TEXT && pastes.length) {
            const big = pastes.reduce((a, b) => (b.text.length > a.text.length ? b : a));
            await asFile(big.text);
            pastes = pastes.filter((x) => x !== big);
            text = join();
          }
          if (text.length > MAX_TEXT) { await asFile(typed); typed = "See the attached text."; text = join(); }
        } catch (e) {
          toast(e.status === 413 ? "Not sent: the text is over 25 MB." : "Not sent: the text could not be uploaded. Try again.");
          return;
        } finally {
          this.sending = false;
          this.sendBtn.disabled = false;
        }
      }
      if (!text && !atts.length) return;
      const low = text.toLowerCase();
      const mentions = this.mentions.filter((x) => low.includes(`@${x.label}`.toLowerCase()))
        .map((x) => (x.kind === "agent" ? { kind: "agent", handle: x.handle } : { kind: "user" }));
      const body = { text, attachments: atts, mentions };
      if (parent != null) body.parent_id = parent;
      this.sending = true;
      this.sendBtn.disabled = true;
      try {
        const m = await kapi("messages", { body });
        if (NOTCH && this === MAIN && notchMode() === "strip") notchSent(this, m, text, atts.length);
        if (this.key === key) this.clear();
        else if (key != null) { DRAFTS.delete(key); saveDrafts(); }       // sent from a thread the user has already left
        putMsg(m);
        const box = this.feed();
        if (box._st) box._st.stick = true;
        renderAll();
      } catch (e) {
        if (e.status === 400) toast(`Not sent: ${/^HTTP/.test(e.message) ? "replies cannot go that deep" : e.message}.`);
        else if (e.status !== 401) toast(`Not sent: ${e.message}.`);
      } finally {
        this.sending = false;
        this.sendBtn.disabled = false;
      }
    }

    onInput() {
      grow(this.ta, window.innerHeight * 0.4);
      this.paint();
      this.acUpdate();
    }

    onKey(e) {
      if (!this.acEl.hidden && this.acItems.length) {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          const n = this.acItems.length;
          this.acIdx = (this.acIdx + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
          this.acRender();
          return;
        }
        if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") { e.preventDefault(); this.acPick(this.acItems[this.acIdx]); return; }
        if (e.key === "Escape") { e.preventDefault(); this.acClose(); return; }
      }
      if (e.key === "Enter" && !e.shiftKey && !e.altKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); this.send(); return; }
      if (e.key === "Escape" && this.escape && !this.ta.value) this.escape();
    }

    // @ before the caret: the agents and you.
    acUpdate() {
      const pos = this.ta.selectionStart;
      if (pos !== this.ta.selectionEnd) return this.acClose();
      const m = /(^|[\s(])@([^\s@]{0,30}(?: [^\s@]{0,30})?)$/.exec(this.ta.value.slice(0, pos));
      if (!m) return this.acClose();
      const q = m[2];
      const ql = q.toLowerCase();
      this.acAt = pos - q.length - 1;
      const agents = [...S.agents.values()]
        .filter((a) => a.model !== "bridge")
        .filter((a) => !ql || a.name.toLowerCase().startsWith(ql) || a.handle.startsWith(ql) || (ql.length > 1 && a.name.toLowerCase().includes(ql)) || (ql.length > 1 && titleTag(a).startsWith(ql)))
        .sort((a, b) => (a.handle === S.ceo ? -1 : b.handle === S.ceo ? 1 : a.name.localeCompare(b.name, "en")))
        .slice(0, 6).map((a) => ({ kind: "agent", handle: a.handle, label: a.name, sub: a.title || "" }));
      const me = ql && S.meName.toLowerCase().startsWith(ql) ? [{ kind: "user", label: S.meName, sub: "you" }] : [];
      const keep = this.acItems[this.acIdx] && this.acItems[this.acIdx].label;
      this.acItems = [...agents, ...me];
      this.acIdx = Math.max(0, this.acItems.findIndex((x) => x.label === keep));
      this.acRender();
    }

    acRender() {
      if (!this.acItems.length) { this.acEl.hidden = true; return; }
      const rows = [h("div", { class: "ac-h", text: "Agents" })];
      this.acItems.forEach((it, i) => {
        const av = it.kind === "agent" ? agentAv(it.handle, it.label, "span") : meAv(it.label, "span");
        rows.push(h("button", { type: "button", class: `ac-i${i === this.acIdx ? " on" : ""}`, role: "option", "aria-selected": String(i === this.acIdx), tabindex: "-1",
          onmousedown: (e) => { e.preventDefault(); this.acPick(it); } },
          av, h("span", { class: "ac-t" }, h("b", { text: it.label }), it.sub ? h("small", { text: it.sub }) : null)));
      });
      this.acEl.replaceChildren(...rows);
      this.acEl.hidden = false;
      const on = this.acEl.querySelector(".ac-i.on");
      if (on) on.scrollIntoView({ block: "nearest" });
    }

    acPick(it) {
      if (!it) return;
      const v = this.ta.value;
      const end = this.ta.selectionStart;
      const ins = `@${it.label} `;
      this.ta.value = v.slice(0, this.acAt) + ins + v.slice(end);
      const caret = this.acAt + ins.length;
      this.ta.setSelectionRange(caret, caret);
      if (!this.mentions.some((x) => x.label === it.label)) this.mentions.push(it);
      this.acClose();
      this.ta.focus();
      grow(this.ta, window.innerHeight * 0.4);
      this.paint();
    }

    acClose() {
      clearTimeout(this.acT);
      this.acSeq++;
      this.acItems = [];
      this.acEl.hidden = true;
    }
  }

  // =====================================================================================================================
  // Voice (optional, YMIR_WHISPER_URL): ⌥M or the mic records; the server transcribes it with your whisper server
  // (ymir/voice.py). "in the <name> thread, …" at the start opens that thread and puts the text in its field.
  // The text is never sent by itself: Enter sends, so a wrong hearing can be fixed first.
  // =====================================================================================================================
  let speech = {}, speechTimer, speechDialog;
  function paintMic(b) {
    b.hidden = NOTCH || (S.localVoice ? speech.hidden === true : !S.voice);
    if (!S.localVoice) return;
    b.classList.toggle("speech-ring", speech.phase === "downloading");
    b.style.setProperty("--portion", (100 * speech.done / speech.size || 0) + "%");
    const ready = speech.phase === "ready";
    b.title = ready ? "Dictate" : "Voice";
    b.setAttribute("aria-label", b.title);
    b.replaceChildren(icon(ready ? MIC_ICON : [...MIC_ICON, "M3 3L21 21"]));
  }

  function speechSize(bytes) {
    return bytes >= 1e9 ? (bytes / 1e9).toFixed(1) + " GB" : Math.round(bytes / 1e6) + " MB";
  }

  function voiceControls(box, deleting = false) {
    const {phase, size, done, hidden, ram, arch, free, required, chip_ok} = speech;
    const busy = phase === "downloading", ready = phase === "ready";
    const modal = !!box.closest("dialog");
    const close = () => speechDialog.close();
    const toggle = btn(hidden ? "Show microphone" : "Hide microphone", async () => {
      await syncSpeech(hidden ? "show" : "hide");
      if (speech.hidden && modal) close();
    }, "cs-btn ghost");
    const title = ready ? "Ready" : busy ? "Downloading" : phase === "checking" ? "Checking" : "Voice";
    const heading = h("div", {class:"speech-heading"}, icon(MIC_ICON),
      h("strong", {text:title + (size ? " · " + speechSize(size) : "")}));
    if (!modal) {
      box.replaceChildren(heading, h("div", {class:"speech-actions"}, toggle,
        btn(ready ? "Delete model" : "Voice", voiceSetup)));
      return;
    }
    const content = [heading];
    const need = (Math.ceil(required / 1e7) / 100).toFixed(2).replace(/0$/, "") + " GB";
    const text = {
      idle:"Speak instead of typing. Ymir runs on this computer and your audio never leaves it. Keep working while it downloads.",
      space:"Not enough free disk space. The model needs " + need + " free. Free up space, then try again.",
      unsupported:"This computer cannot run the speech model. It needs at least 8 GB of memory. You can hide the microphone instead.",
      error:"The download failed or the file did not pass its check. Nothing was installed. Try again.",
      missing:"Ymir is missing its speech engine. Reinstall Ymir, or hide the microphone."
    }[phase];
    if (text) content.push(h("p", {text}));
    if (["space","unsupported"].includes(phase)) {
      const row = (name, value, low) => h("div", {}, name, h("span", {text:value,class:low ? "short" : ""}));
      content.push(h("div", {class:"speech-spec"},
        row("Disk", speechSize(free) + " / " + need, free < required),
        row("", speechSize(required - speech.reserve) + " + " + speech.reserve / 2**30 + " GiB", false),
        row("Memory", ram / 2**30 + " GB / 8 GB", ram < 8 * 2**30),
        row("Chip", arch || "—", !chip_ok)));
    }
    if (busy || phase === "checking") content.push(
      h("progress", {max:size, value:done, "aria-label":title}),
      h("div", {class:"speech-count"}, speechSize(done) + " of " + speechSize(size), h("span",{text:"Safe to close."})));
    const download = phase === "idle" || phase === "error";
    const dismiss = btn(download || deleting ? "Not now" : "Done", close,
      download || deleting ? "cs-btn outline" : "cs-btn primary", {autofocus:true});
    const cancel = btn("Cancel download", () => syncSpeech("cancel"), "cs-btn ghost", {disabled:speech.cancelling});
    const remove = btn(deleting ? "Delete " + speechSize(size) : "Delete model",
      () => deleting ? syncSpeech("delete") : voiceControls(box, true), "cs-btn danger");
    if (deleting) content.push(h("p",{text:"Delete model?"}));
    content.push(h("div", {class:"speech-actions"}, busy ? cancel : toggle,
      ready && !deleting && remove, dismiss, deleting && remove,
      download && btn(phase === "error" ? "Try again" : "Download model", () => syncSpeech("download"), "cs-btn primary")));
    const focus = box.contains(document.activeElement);
    const label = focus && document.activeElement.textContent;
    box.replaceChildren(...content);
    if (focus) ([...box.querySelectorAll("button")].find(b => !b.disabled && b.textContent === label) || dismiss).focus();
  }

  async function syncSpeech(action) {
    clearTimeout(speechTimer);
    try {
      speech = await kapi("voice/model", action ? {body:{action},headers:{"X-Ymir-Voice":"1"}} : {});
    } catch (e) { toast(e.message); return; }
    for (const c of [MAIN, PANE]) paintMic(c.micBtn);
    for (const box of document.querySelectorAll(".speech-controls")) voiceControls(box);
    if (["downloading","checking"].includes(speech.phase)) speechTimer = setTimeout(syncSpeech, 800);
  }

  function voiceSetup() {
    if (!speechDialog) {
      speechDialog = h("dialog", {class:"speech-dialog","aria-label":"Voice"},
        h("section", {class:"speech-controls"}), btn("×", () => speechDialog.close(), "speech-close", {"aria-label":"Close"}));
      speechDialog.addEventListener("click", e => {
        const r = speechDialog.getBoundingClientRect();
        if (e.target === speechDialog && (e.clientX < r.left || e.clientX > r.right ||
            e.clientY < r.top || e.clientY > r.bottom)) speechDialog.close();
      });
      document.body.append(speechDialog);
    }
    voiceControls(speechDialog.firstChild);
    speechDialog.showModal();
    speechDialog.querySelector("[autofocus]").focus();
    if (speech.phase === "space") syncSpeech();
  }

  async function speechWav(blob) {
    const ctx = new OfflineAudioContext(1, 1, 16000);
    const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
    const samples = decoded.getChannelData(0);
    const buf = new ArrayBuffer(44 + samples.length * 2), v = new DataView(buf);
    const tag = (i,s) => [...s].forEach((c,j) => v.setUint8(i+j,c.charCodeAt(0)));
    tag(0,"RIFF"); v.setUint32(4,buf.byteLength-8,true); tag(8,"WAVEfmt ");
    v.setUint32(16,16,true); v.setUint16(20,1,true); v.setUint16(22,1,true);
    v.setUint32(24,16000,true); v.setUint32(28,32000,true); v.setUint16(32,2,true);
    v.setUint16(34,16,true); tag(36,"data"); v.setUint32(40,buf.byteLength-44,true);
    samples.forEach((x,i) => v.setInt16(44+i*2,Math.max(-1,Math.min(1,x))*32767,true));
    return new Blob([buf], {type:"audio/wav"});
  }

  const MIC_ICON = ["M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z", "M5.5 11a6.5 6.5 0 0 0 13 0", "M12 17.5V21"];
  const VOICE = {
    rec: null, chunks: [], comp: null, busy: false, t0: 0,
    mark(c, state) {
      for (const x of [MAIN, PANE]) { x.micBtn.classList.remove("rec", "work"); x.box.classList.remove("recording"); }
      if (c && state) { c.micBtn.classList.add(state); if (state === "rec") c.box.classList.add("recording"); }
      if (!c) return;
      if (state && c._ph == null) c._ph = c.ta.placeholder;
      c.ta.placeholder = state === "rec" ? "Listening… ⌥M or Enter stops, Esc drops" : state === "work" ? "Writing it down…" : (c._ph || "");
      if (!state) c._ph = null;
    },
    async toggle(c) {
      if (NOTCH || (!S.localVoice && !S.voice)) return;
      if (!this.rec && S.localVoice && speech.phase !== "ready") return voiceSetup();
      if (this.busy) return;
      if (this.rec) { this.stop(); return; }
      this.comp = c;
      let stream;
      // Firefox on Android gives a silent track when it runs its own echo/noise processing: ask for the raw mic there.
      const ffox = /Firefox\//.test(navigator.userAgent);
      try { stream = await navigator.mediaDevices.getUserMedia({ audio: ffox ? { echoCancellation: false, noiseSuppression: false, autoGainControl: false } : { echoCancellation: true, noiseSuppression: true } }); }
      catch (e) { toast("No access to the microphone."); return; }
      const type = ["audio/webm;codecs=opus", "audio/mp4", "audio/webm"].find((t) => window.MediaRecorder && MediaRecorder.isTypeSupported(t)) || "";
      const rec = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
      this.chunks = [];
      this.dropped = false;
      rec.ondataavailable = (e) => { if (e.data && e.data.size) this.chunks.push(e.data); };
      rec.onstop = () => { stream.getTracks().forEach((t) => t.stop()); this.done(rec.mimeType || type); };
      rec.start(250);
      this.rec = rec;
      this.t0 = Date.now();
      this.mark(c, "rec");
    },
    stop(drop) {
      if (!this.rec) return;
      this.dropped = !!drop;
      const r = this.rec;
      this.rec = null;
      try { r.stop(); } catch (e) { /* already stopped */ }
    },
    async done(type) {
      const c = this.comp;
      if (this.dropped || Date.now() - this.t0 < 400) { this.mark(c, null); if (this.dropped) toast("Dictation dropped."); return; }
      this.busy = true;
      this.mark(c, "work");
      try {
        let blob = new Blob(this.chunks, { type: type || "audio/webm" });
        if (S.localVoice) blob = await speechWav(blob);
        // Whisper's raw text comes back first (clean=0) and stands in the field at once; the optional cleanup follows
        // in the background and replaces it only if you have not touched the field since.
        const r = await kapi("voice?clean=0", { raw: blob, headers: { "Content-Type": blob.type || "application/octet-stream" } });
        const text = (r.text || "").trim();
        if (!text) { toast("Heard nothing."); return; }
        let into = c;
        if (r.target && r.target.id != null && r.target.id !== paneRoot()) {
          go(`#t${r.target.id}`);
          into = PANE;
          for (let i = 0; i < 40 && PANE.keyOf() !== String(r.target.id); i++) await new Promise((ok) => setTimeout(ok, 50));
          toast(`→ ${r.target.title}`);
        } else if (r.target) into = PANE;
        const v = into.ta.value;
        into.ta.value = v.trim() ? `${v.replace(/\s+$/, "")} ${text}` : text;
        into.onInput();
        into.focus();
        into.ta.setSelectionRange(into.ta.value.length, into.ta.value.length);
        const before = v.trim() ? `${v.replace(/\s+$/, "")} ` : "", shown = into.ta.value;
        if (!S.localVoice && text.length >= 12) kapi("voice/clean", { body: { text } }).then((cr) => {
          if (!cr || !cr.cleaned || into.ta.value !== shown) return;           // you edited or sent: leave it
          into.ta.value = before + cr.text;
          into.onInput();
          into.ta.setSelectionRange(into.ta.value.length, into.ta.value.length);
        }).catch(() => {});
      } catch (e) {
        toast(e.status === 413 ? "The recording is too long." : `Dictation failed: ${e.message}`);
      } finally {
        this.busy = false;
        this.mark(c, null);
      }
    },
  };
  document.addEventListener("keydown", (e) => {
    if (e.altKey && !e.metaKey && !e.ctrlKey && e.code === "KeyM") {
      if (NOTCH) return;                                               // no dictation in the notch: it never asks for the microphone
      e.preventDefault();
      const c = VOICE.rec ? VOICE.comp : (S.pane && S.pane.id != null ? PANE : MAIN);
      VOICE.toggle(c);
      return;
    }
    if (VOICE.rec && (e.key === "Escape" || e.key === "Enter")) { e.preventDefault(); e.stopPropagation(); VOICE.stop(e.key === "Escape"); }
  }, true);

  async function upload(file, name) {
    return kapi("upload", { raw: file, headers: { "X-Filename": encodeURIComponent(name), "Content-Type": file.type || "application/octet-stream" } });
  }

  function zoom(url) {
    $("#lightbox-img").src = url;
    $("#lightbox-open").href = url;
    $("#lightbox").hidden = false;
  }

  // ---- boot and the global wiring ----

  const MAIN = new Composer($("#main-compose"), {
    parent: () => (S.view.kind === "channel" ? S.view.id : null), zone: $("#main"), feed: () => $("#feed"), home: "general",
  });
  const PANE = new Composer($("#pane-compose"), {
    parent: () => (S.pane ? S.pane.id : null), zone: $("#pane"), escape: () => closePane(), feed: () => $("#pane-feed"),
  });

  $("#burger").addEventListener("click", () => document.body.classList.toggle("side-open"));
  $("#scrim").addEventListener("click", () => document.body.classList.remove("side-open"));
  $("#pane-back").addEventListener("click", closePane);
  $("#pane-close").addEventListener("click", closePane);
  $("#search").addEventListener("submit", (e) => {
    e.preventDefault();
    const q = $("#q").value.trim();
    go(q ? `#s=${encodeURIComponent(q)}` : "#general");
  });
  $("#q").addEventListener("search", () => { if (!$("#q").value.trim() && S.view.kind === "search") go("#general"); });
  $("#lightbox").addEventListener("click", (e) => { if (!e.target.closest("#lightbox-open")) $("#lightbox").hidden = true; });
  $("#profile").addEventListener("click", (e) => { if (e.target === $("#profile")) closeProfile(); });
  $("#confirm-ok").addEventListener("click", () => closeAsk(true));
  $("#confirm-no").addEventListener("click", () => closeAsk(false));
  $("#confirm-alt").addEventListener("click", () => closeAsk("alt"));
  $("#confirm").addEventListener("click", (e) => { if (e.target === $("#confirm")) closeAsk(false); });
  $("#toast-undo").addEventListener("click", () => { const u = T.undo; hideToast(); if (u) u(); });
  document.addEventListener("click", (e) => {                         // one open menu at a time; a click outside closes it
    for (const d of document.querySelectorAll("details.cs-menu[open]")) if (!d.contains(e.target)) d.open = false;
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("#lightbox").hidden) { $("#lightbox").hidden = true; return; }
    if (!$("#confirm").hidden) { closeAsk(false); return; }
    if (!$("#cmdk").hidden) { closeCmdk(); return; }
    if (!$("#profile").hidden) { closeProfile(); return; }
    if (document.body.classList.contains("side-open")) { document.body.classList.remove("side-open"); return; }
    const a = document.activeElement;
    if ((S.pane || SET.on) && !(a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName))) closePane();
  });
  window.addEventListener("hashchange", route);
  // A click on "N replies" must not get lost when the row is rebuilt between mouse down and mouse up (a new reply or a
  // live preview arrived): then the browser sends no click at all. Finish it by hand.
  let repDown = null;
  document.addEventListener("pointerdown", (e) => {
    repDown = null;
    if (e.button !== 0 || !e.isPrimary) return;
    const b = e.target.closest && e.target.closest(".m-rep,.m-prev");
    const row = b && b.closest("[data-id]");
    if (row) repDown = { el: b, id: Number(row.dataset.id), x: e.clientX, y: e.clientY };
  }, true);
  document.addEventListener("pointerup", (e) => {
    const d = repDown;
    repDown = null;
    if (!d || d.el.isConnected || Math.hypot(e.clientX - d.x, e.clientY - d.y) > 10) return;
    const m = S.msgs.get(d.id);
    if (m && !m.deleted) openThreadOf(m);
  }, true);
  document.addEventListener("pointercancel", () => { repDown = null; }, true);
  window.addEventListener("focus", markReadSoon);
  window.addEventListener("focus", () => { if (S.booted) renderFocus(); });     // back in front: the open thread is seen now
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    markReadSoon();
  });

  // "3 min" under posts every 30 s.
  setInterval(() => {
    for (const el of document.querySelectorAll("[data-rel]")) {
      el.textContent = [el.dataset.who, rel(Number(el.dataset.rel))].filter(Boolean).join(" · ");
    }
  }, 30000);

  // Column widths: drag the edge of the sidebar or of the thread pane (or focus it and use the arrow keys); a
  // double-click goes back to the default. Saved per browser in localStorage "ymir-cols", clamped to the window so
  // the stream always keeps MAIN_MIN px. Phones have no handles (drawer + full-screen sheet).
  const colResize = (() => {
    const KEY = "ymir-cols", SIDE = [168, 440], PANE_MIN = 300, MAIN_MIN = 340;
    // Rail: the sidebar fully collapsed to icons (general and agent faces). Dragging the edge below SNAP snaps to it;
    // dragging back out past SNAP opens it at the normal minimum.
    const RAIL = 56, SNAP = (RAIL + SIDE[0]) / 2;
    const railed = () => cols.side > 0 && cols.side <= RAIL;
    const root = document.documentElement;
    let cols = {};
    try { cols = JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch (e) { cols = {}; }
    const clamp = (v, lo, hi) => Math.max(lo, Math.min(Math.max(lo, hi), v));
    const px = (name) => {
      const probe = h("div", { style: `position:fixed;visibility:hidden;width:var(${name})` });
      document.body.append(probe);
      const w = probe.getBoundingClientRect().width;
      probe.remove();
      return w;
    };
    const overlay = () => window.innerWidth < 1100;      // mid-size: the pane lies over the stream
    function limits(which) {
      const vw = window.innerWidth;
      if (which === "side") return [SIDE[0], Math.min(SIDE[1], vw - MAIN_MIN - (overlay() || !document.body.classList.contains("pane-open") ? 0 : px("--pane-w")))];
      return [PANE_MIN, overlay() ? vw - 80 : vw - px("--side-w") - MAIN_MIN];
    }
    function apply() {
      if (window.innerWidth <= 760) return;
      root.classList.toggle("rail", railed());
      for (const which of ["side", "pane"]) {
        const name = `--${which}-w`;
        if (which === "side" && railed()) root.style.setProperty(name, `${RAIL}px`);
        else if (cols[which] > 0) {
          const [lo, hi] = limits(which);
          root.style.setProperty(name, `${Math.round(clamp(cols[which], lo, hi))}px`);
        } else root.style.removeProperty(name);
      }
    }
    function save() { try { localStorage.setItem(KEY, JSON.stringify(cols)); } catch (e) { /* private mode */ } }
    function set(which, w) {
      const [lo, hi] = limits(which);
      cols[which] = which === "side" && w < SNAP ? RAIL : Math.round(clamp(w, lo, hi));
      apply();
    }
    function wire(el, which) {
      if (!el) return;
      let drag = null;
      el.addEventListener("pointerdown", (e) => {
        if (e.button) return;
        e.preventDefault();
        drag = { x: e.clientX, w: px(`--${which}-w`) };
        el.setPointerCapture(e.pointerId);
        el.classList.add("on");
        document.body.classList.add("rz-drag");
      });
      el.addEventListener("pointermove", (e) => {
        if (!drag) return;
        const d = e.clientX - drag.x;
        set(which, drag.w + (which === "side" ? d : -d));
      });
      const end = () => {
        if (!drag) return;
        drag = null;
        el.classList.remove("on");
        document.body.classList.remove("rz-drag");
        save();
      };
      el.addEventListener("pointerup", end);
      el.addEventListener("pointercancel", end);
      el.addEventListener("lostpointercapture", end);
      el.addEventListener("dblclick", () => { delete cols[which]; apply(); save(); });
      el.addEventListener("keydown", (e) => {
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        const d = (e.key === "ArrowRight" ? 1 : -1) * (e.shiftKey ? 48 : 16);
        if (which === "side" && (railed() ? d > 0 : d < 0 && px("--side-w") <= SIDE[0])) { set("side", railed() ? SIDE[0] : RAIL); save(); return; }
        set(which, px(`--${which}-w`) + (which === "side" ? d : -d));
        save();
      });
    }
    wire($("#rz-side"), "side");
    wire($("#rz-pane"), "pane");
    window.addEventListener("resize", apply);
    new MutationObserver(apply).observe(document.body, { attributes: true, attributeFilter: ["class"] });
    apply();
    return { apply };
  })();

  async function boot() {
    for (let i = 0; ; i++) {
      try {
        const d = await kapi("state");
        applyState(d);
        S.rev = Number(d.rev) || 0;
        break;
      } catch (e) {
        if (e.status === 401) return;
        $("#feed").replaceChildren(h("div", { class: "empty" }, h("h2", { text: "Ymir does not answer" }), h("p", { text: "Trying again in a moment." })));
        await sleep(Math.min(30000, 2000 * (i + 1)));
      }
    }
    await route();
    S.booted = true;
    renderAll();
    poll();
    setup();
    notchWatch();
    window.addEventListener("focus", setup);
    updateNotice();
    setInterval(updateNotice, 30 * 60 * 1000);
  }

  // A newer version exists (ymir/update.py): one line on top with the version number and a link to the download.
  // The server decides where the link may go. The first call may come before the check has an answer, so ask once
  // more after 20 s. Off outside the desktop app.
  async function updateNotice(again) {
    let u, T = {};
    try { u = await kapi("update"); } catch (e) { return; }
    if (u.on && !u.newer && !u.checked && !again) setTimeout(() => updateNotice(true), 20000);
    const old = document.getElementById("update-bar");
    if (!u.newer || !u.url) { if (old) old.remove(); return; }
    if (old && old.dataset.v === u.latest) return;
    try { T = await (await fetch("static/strings.json")).json(); } catch (e) { /* ids show */ }
    const t = (id) => T[id] || `[${id}]`;
    const bar = h("div", { id: "update-bar", class: "update-bar" },
      h("span", { text: `${t("app.update.notice")} ${u.latest}` }),
      h("a", { class: "cs-btn outline sm", href: u.url, target: "_blank", rel: "noopener noreferrer", text: t("app.update.button") }));
    bar.dataset.v = u.latest;
    if (old) old.replaceWith(bar); else $("#main").prepend(bar);
  }

  // The desktop app's first run (ymir/onboarding.py, static/welcome.js): a bar while rows of the first-run screen
  // are open, a line above the message box while no model is connected (messages wait), and the suggested first
  // message that the first-run screen handed over. Outside the desktop app the server says show: false.
  async function setup() {
    let o, T = {};
    try { o = await kapi("onboarding"); } catch (e) { return; }
    let pre = null;
    try { pre = sessionStorage.getItem("ymir-prefill"); sessionStorage.removeItem("ymir-prefill"); } catch (e) { /* no storage */ }
    if (pre) MAIN.prefillText(pre);
    if (o.show || o.model_waits) { try { T = await (await fetch("static/strings.json")).json(); } catch (e) { /* ids show */ } }
    const t = (id) => T[id] || `[${id}]`;
    const put = (id, on, make) => {
      const old = document.getElementById(id);
      if (old) old.remove();
      if (on) make();
    };
    put("setup-bar", o.show, () => $("#main").prepend(h("a", { id: "setup-bar", class: "setup-bar", href: "welcome",
      text: t("onb.bar.finish").replace("{n}", String(4 - o.todo)) })));
    put("no-model", o.model_waits, () => $("#main-compose").before(h("div", { id: "no-model", class: "no-model" },
      h("span", { text: t("office.no_model") }),
      h("a", { class: "cs-btn outline sm", href: "welcome", text: t("office.no_model.button") }))));
  }

  boot();
})();
