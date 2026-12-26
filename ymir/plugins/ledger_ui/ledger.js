// The ledger's part of the page: the change stream (rows, diff, restore, watch list) and a small mark on an agent
// reply whose turn changed a watched file. It talks to /api/x/ledger/ only and touches none of the app's own code.
// Every word a person reads comes from strings.json next to this file; a slot with no text shows as [its id].
(function () {
  "use strict";
  const API = "api/x/ledger/";
  const BASE = "static/plugins/ledger/";
  const SEEN = "ymir-ledger-seen";
  let S = {};
  let filter = {};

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
  const put = (box, ...kids) => box.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));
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
  const size = (n) => n == null ? "" : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} kB` : `${(n / 1048576).toFixed(1)} MB`;

  // What a row is, for the look: its state id (the names of the design brief) and a tone.
  function stateOf(r) {
    if (r.op === "damaged") return ["LEDGER_DAMAGED", "bad"];
    if (r.op === "limit") return ["LIMIT", "warn"];
    if (r.op === "watch_added" || r.op === "watch_removed") return [r.op.toUpperCase(), r.op === "watch_removed" ? "warn" : "ok"];
    if (r.op === "first_look") return ["FIRST_LOOK", "ok"];
    if (r.op === "restored") return ["RESTORED_BY_HUMAN", "ok"];
    if (r.op === "sealed") return ["SEALED", "ok"];
    if (r.op === "unsealed") return ["UNSEALED", "warn"];
    if (r.note.sealed) return ["SEAL_BROKEN", "bad"];          // changed after its seal: louder than a plain change
    if (r.note.trim_loss) return ["TRIM_BY_LESSON", "bad"];    // one long lesson pushed the old memory lines out
    if (r.note.announced) return [r.origin === "human" ? "CHANGED_BY_HUMAN" : "CHANGED_BY_SYSTEM", "ok"];
    // a loss = a file deleted, or lines removed that the system did not trim itself; not counted = it may be one
    const trimmed = r.note.trim_loss ? 0 : (r.note.trimmed || []).length;
    const loss = r.op === "deleted" || (r.removed || 0) - trimmed > 0;
    const unknown = r.op === "changed" && r.removed == null;
    if (r.origin === "outside") return ["CHANGED_OUTSIDE_TURN", loss ? "bad" : "warn"];
    if (r.who.length > 1) return ["TWO_TURNS", loss ? "bad" : "warn"];
    if (r.op === "new") return ["NEW_FILE", "good"];
    if (r.op === "deleted") return ["DELETED", "bad"];
    return ["CHANGED_IN_TURN", loss ? "bad" : unknown ? "warn" : "good"];
  }

  function rowEl(r) {
    const [state, tone] = stateOf(r);
    const counted = r.added != null || r.removed != null;
    const noCopy = ["changed", "deleted", "restored"].includes(r.op) && r.old.sha && !r.old.kept;
    const second = (state === "CHANGED_OUTSIDE_TURN" || state === "TWO_TURNS") && (r.op === "new" || r.op === "deleted")
      ? (r.op === "new" ? "NEW_FILE" : "DELETED") : null;
    const who = r.who.map((w) => el("a", { class: "xl-who", href: w.msg ? `#m${w.msg}` : null, text: w.name,
      title: t("ledger.row.turn", { job: w.job }) }));
    const active = (r.note.active || []).map((a) => a.where ? `${a.who} (${a.where})` : a.who).join(", ");
    const gap = r.since && r.ts - r.since > 90;                 // no look for a while: say between when and when
    const box = el("div", { class: "xl-diff", hidden: true });
    const canDiff = ["new", "changed", "deleted", "restored"].includes(r.op);
    const gone = r.op === "deleted" || r.op === "damaged";
    const kept = gone ? 0 : r.old.lines && r.removed != null ? Math.max(0, 1 - r.removed / r.old.lines) : 1;
    const out = el("div", { class: "xl-row", "data-state": state, "data-tone": tone, "data-id": r.id },
      el("div", { class: "xl-l1" },
        mk(tone === "good" ? "add" : tone, gone ? "0" : kept.toFixed(2), t("ledger.state." + state), state),
        el("span", { class: "xl-name", title: r.path, text: r.name }),
        counted ? el("span", { class: "xl-n" },
          r.added ? el("span", { class: "xl-add", text: `+${r.added}` }) : null,
          r.removed ? el("span", { class: "xl-rem", text: `\u2212${r.removed}` }) : null) : null,
        second ? el("span", { class: "cs-badge", "data-state": second, text: t("ledger.state." + second) }) : null,
        noCopy && !r.old.gone ? el("span", { class: "cs-badge", "data-tone": "warn", "data-state": "HASH_ONLY", text: t("ledger.state.HASH_ONLY") }) : null,
        noCopy && r.old.gone ? el("span", { class: "cs-badge", "data-tone": "bad", "data-state": "COPY_GONE", text: t("ledger.state.COPY_GONE") }) : null,
        (r.note.trimmed || []).length && !r.note.trim_loss ? el("span", { class: "cs-badge", "data-state": "TRIMMED_BY_SYSTEM",
          text: t("ledger.state.TRIMMED_BY_SYSTEM", { n: r.note.trimmed.length }) }) : null,
        r.note.trim_loss ? el("span", { class: "cs-badge", "data-tone": "bad", "data-state": "TRIM_WORDS",
          text: t("ledger.row.trim_loss", { words: r.note.trim_words, lines: r.note.trimmed.length }) }) : null,
        el("time", { class: "xl-t", text: when(r.ts) })),
      el("div", { class: "xl-l2" },
        who.length ? el("span", { class: "xl-by" }, t("ledger.row.ran"), " ", ...who.flatMap((w, i) => i ? [", ", w] : [w])) : null,
        active ? el("span", { class: "xl-by xl-active", text: t("ledger.row.active", { who: active }) }) : null,
        gap ? el("span", { class: "xl-by xl-gap", text: t("ledger.row.gap", { from: when(r.since), to: when(r.ts) }) }) : null,
        r.note.sealed ? el("span", { class: "xl-by", text: t("ledger.row.sealed", { by: r.note.sealed.by.split(/[\\/]/).pop(), since: when(r.note.sealed.since) }) }) : null,
        r.op === "sealed" || r.op === "unsealed" ? el("span", { class: "xl-by", text: t("ledger.row.seal_by", { by: String(r.note.by || "").split(/[\\/]/).pop() }) }) : null,
        r.op === "sealed" ? actBtn("unseal", { path: r.path }, "ledger.row.unseal") : null,
        r.origin === "outside" ? el("span", { class: "xl-by", text: t("ledger.row.nobody") }) : null,
        r.origin === "human" ? el("span", { class: "xl-by", text: t("ledger.row.human") }) : null,
        r.note.same_as ? el("span", { class: "xl-by", text: t("ledger.row.same_as", { path: r.note.same_as }) }) : null,
        r.op === "damaged" ? el("span", { class: "xl-by", text: t("ledger.damaged." + r.note.what, { paths: (r.note.paths || []).join(", ") }) }) : null,
        r.op === "limit" ? el("span", { class: "xl-by", text: t("ledger.limit", { n: r.note.left_out, max: r.note.max_files }) }) : null,
        r.op === "first_look" ? el("span", { class: "xl-by", "data-first": "1", text: t("ledger.row.first_look", { files: r.note.files, size: size(r.note.bytes) || "0",
          seconds: r.note.seconds, looks: r.note.looks }) }) : null,
        r.note.from === "host" ? el("span", { class: "xl-by", "data-from": "host", text: t(r.note.again ? "ledger.row.from_host_again" : "ledger.row.from_host") }) : null,
        r.note.entries ? el("span", { class: "xl-by", "data-entries": r.note.entries, title: (r.note.paths || []).join("\n"),
          text: t("ledger.row.entries", { n: r.note.entries, hash: (r.note.keep_counts || {}).hash || 0, copy: (r.note.keep_counts || {}).copy || 0 }) }) : null,
        r.note.from === "host" && r.note.keep === "hash" || r.op === "first_look" && r.note.keep === "hash"
          ? el("span", { class: "cs-badge", "data-state": "KEEP_HASH", text: t("ledger.watch.keep_hash") }) : null,
        r.old.size != null || r.new.size != null ? el("span", { class: "xl-sz", text: [size(r.old.size), size(r.new.size)].filter(Boolean).join(" \u2192 ") }) : null,
        canDiff ? el("button", { type: "button", class: "cs-btn sm ghost xl-open", text: t("ledger.row.diff"), onclick: () => openDiff(r, box) }) : null,
        canDiff && r.old.sha && r.old.kept ? restoreBtn(r, "old") : null),
      box);
    return out;
  }

  // A button for an action only the window may do; a second click confirms.
  function actBtn(path, body, slot) {
    const b = el("button", { type: "button", class: "cs-btn sm ghost xl-act", text: t(slot) });
    let armed = false;
    b.addEventListener("click", async () => {
      if (!armed) { armed = true; b.textContent = t("ledger.sure"); b.classList.add("danger"); return; }
      b.disabled = true;
      const res = await post(path, body);
      if (res.status === 200) return load();
      b.textContent = res.status === 403 ? t("ledger.window_only") : (res.data.error ? t("ledger.error." + res.data.error) : t("ledger.failed"));
    });
    return b;
  }

  // The shared mark element (the look is in mk.css, one file for all plugins). f = a fraction from 0 to 1.
  function mk(tone, f, label, state, extra) {
    return el("span", Object.assign({ class: "mk k-chg", role: "img", "aria-label": label, "data-t": tone, "data-state": state, style: `--f:${f}` }, extra || {}),
      el("i", { class: "g" }), el("b", { class: "l", text: label }));
  }

  function restoreBtn(r, side) {
    const b = el("button", { type: "button", class: "cs-btn sm outline xl-restore", text: t("ledger.row.restore") });
    let armed = false;
    b.addEventListener("click", async () => {
      if (!armed) { armed = true; b.textContent = t("ledger.row.restore_sure"); b.classList.add("danger"); return; }
      b.disabled = true;
      const res = await post("restore", { id: r.id, side });
      if (res.status === 200 && res.data.ok === false) { await open({ path: r.path }); say(t("ledger.error." + res.data.error)); return; }
      if (res.status === 200) return open({ path: r.path });     // the file's whole history, with the new row on top
      b.textContent = res.status === 403 ? t("ledger.window_only") : (res.data.error ? t("ledger.error." + res.data.error) : t("ledger.failed"));
    });
    return b;
  }

  async function openDiff(r, box) {
    if (!box.hidden) { box.hidden = true; return; }
    box.hidden = false;
    box.replaceChildren(el("div", { class: "xl-wait", text: "\u2026" }));
    let d;
    try { d = await get("diff", { id: r.id }); } catch (e) { box.replaceChildren(el("div", { text: t("ledger.failed") })); return; }
    if (d.kind !== "text") {
      // d.old = where an old version is, in the host's own words (data, not a slot)
      box.replaceChildren(el("div", { class: "xl-none", "data-kind": d.kind, text: t("ledger.diff." + d.kind) }),
        d.old ? el("div", { class: "xl-none xl-old", "data-old": d.old, text: t("ledger.diff.old_says", { text: d.old }) }) : "");
      return;
    }
    const pre = el("pre", { class: "xl-pre" });
    for (const [tag, text] of d.lines) {
      pre.append(el("div", { class: "xl-ln", "data-t": tag }, el("span", { class: "xl-tag", text: tag === "t" ? "\u2212" : tag === " " ? "" : tag === "@" ? "" : tag === "-" ? "\u2212" : tag }),
        el("span", { text }), tag === "t" ? el("span", { class: "cs-badge xl-trim", text: t("ledger.diff.trimmed") }) : null));
    }
    put(box, pre, d.unordered ? el("div", { class: "xl-none", text: t("ledger.diff.unordered") }) : null,
      d.more ? el("div", { class: "xl-none", text: t("ledger.diff.more", { n: d.more }) }) : null);
  }

  // ---------------------------------------------------------------- the panel
  let panel = null;
  function build() {
    if (panel) return panel;
    const list = el("div", { class: "xl-list", id: "xl-list" });
    const head = el("div", { class: "xl-head" },
      el("h2", { text: t("ledger.title") }),
      el("span", { class: "xl-status", id: "xl-status" }),
      el("button", { type: "button", class: "cs-btn sm outline", id: "xl-check", text: t("ledger.check"),
        onclick: async () => { await post("check"); load(); } }),
      el("button", { type: "button", class: "cs-btn icon", "aria-label": t("ledger.close"), title: t("ledger.close"), text: "\u00d7", onclick: close }));
    const filt = el("div", { class: "xl-filter", id: "xl-filter", hidden: true });
    const alert = el("div", { class: "xl-alert", id: "xl-alert", role: "alert", hidden: true });
    const watch = el("details", { class: "xl-watch", id: "xl-watch" }, el("summary", { text: t("ledger.watch.title") }), el("div", { id: "xl-watch-b" }));
    watch.addEventListener("toggle", () => { if (watch.open) loadWatch(); });
    panel = el("div", { class: "modal xl", id: "xl-panel", hidden: true },
      el("div", { class: "modal-p xl-p", role: "dialog", "aria-modal": "true", "aria-label": t("ledger.title") }, head, alert, filt, watch, list,
        el("button", { type: "button", class: "cs-btn sm ghost", id: "xl-more", hidden: true, text: t("ledger.more"), onclick: () => load(true) })));
    panel.addEventListener("click", (e) => { if (e.target === panel) close(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) close(); });
    document.body.append(panel);
    return panel;
  }
  function close() { panel.hidden = true; }
  function open(f) { filter = f || {}; build().hidden = false; return load(); }
  function say(text) { const s = document.getElementById("xl-alert"); s.textContent = text; s.hidden = !text; }

  let oldest = 0;
  async function load(more) {
    const list = document.getElementById("xl-list");
    say("");
    const params = Object.assign({ limit: 50 }, filter, more && oldest ? { before: oldest } : {});
    let d;
    try { d = await get("rows", params); } catch (e) { list.replaceChildren(el("div", { class: "xl-none", text: t("ledger.failed") })); return; }
    if (!more) list.replaceChildren();
    for (const r of d.rows) list.append(rowEl(r));
    if (!d.rows.length && !more) list.append(el("div", { class: "xl-none", text: t("ledger.empty") }));
    oldest = d.rows.length ? d.rows[d.rows.length - 1].id : oldest;
    document.getElementById("xl-more").hidden = !d.more;
    const st = d.status, s = document.getElementById("xl-status");
    put(s,
      el("span", { text: t("ledger.status", { files: st.files, when: st.last_look ? when(st.last_look) : "" }) }),
      st.damaged ? el("span", { class: "cs-badge", "data-tone": "bad", "data-state": "LEDGER_DAMAGED", text: t("ledger.status.damaged", { n: st.damaged }) }) : null,
      (st.failed || []).length ? el("span", { class: "cs-badge", "data-tone": "bad", "data-state": "LOOK_FAILED",
        title: st.failed.map((f) => `${f.hook}: ${f.error}`).join("\n"),
        text: t("ledger.status.failed", { n: st.failed.reduce((a, f) => a + f.n, 0), when: when(st.failed[0].last) }) }) : null);
    const f = document.getElementById("xl-filter");
    f.hidden = !filter.msg && !filter.path;
    f.replaceChildren(el("span", { text: filter.msg ? t("ledger.filter.msg", { id: filter.msg }) : t("ledger.filter.path", { path: filter.path || "" }) }),
      el("button", { type: "button", class: "cs-btn sm ghost", text: t("ledger.filter.all"), onclick: () => open({}) }));
    if (!filter.msg && !filter.path && d.rows.length) { try { localStorage.setItem(SEEN, String(d.rows[0].id)); } catch (e) { /* private mode */ } badge(); }
  }

  let watchTimer = null;
  async function loadWatch(msg) {
    const box = document.getElementById("xl-watch-b");
    const d = await get("watch");
    clearTimeout(watchTimer);
    // while a first look runs its numbers move: read the list again in a few seconds, while it is open and
    // nothing is typed
    if (d.paths.some((p) => p.first)) {
      watchTimer = setTimeout(() => {
        const w = document.getElementById("xl-watch"), i = document.getElementById("xl-path");
        if (w && w.open && document.getElementById("xl-watch-b") === box && !(i && i.value)) loadWatch();
      }, 5000);
    }
    const input = el("input", { class: "cs-in", type: "text", id: "xl-path", placeholder: t("ledger.watch.placeholder"), spellcheck: "false", autocomplete: "off" });
    const seal = el("input", { class: "cs-in xl-seal-in", type: "text", id: "xl-seal", placeholder: t("ledger.watch.seal_placeholder"), spellcheck: "false", autocomplete: "off" });
    const say = el("div", { class: "xl-say", id: "xl-say", text: msg || "" });
    const act = async (path, body) => {
      const res = await post(path, body);
      loadWatch(res.status === 200 ? "" : res.status === 403 ? t("ledger.window_only") : (res.data.error ? t("ledger.error." + res.data.error) : t("ledger.failed")));
      if (res.status === 200) load();
    };
    put(box,
      el("div", { class: "xl-facts", text: t("ledger.watch.caps", { file: d.file_cap_mb, store: d.store_cap_mb, max: d.max_files, every: d.look_every_s,
        skipped: d.skipped_folders.join(", "), trim: d.trim_words }) }),
      ...d.paths.map((p) => el("div", { class: "xl-w", "data-always": p.always ? "1" : "0" },
        el("span", { class: "xl-name", title: p.path, text: p.name }),
        el("span", { class: "xl-sz", text: p.files ? `${p.files} \u00b7 ${size(p.bytes)}` : "" }),
        p.from === "host" ? el("span", { class: "cs-badge", "data-from": "host", text: t("ledger.watch.from_host") }) : null,
        p.keep === "hash" ? el("span", { class: "cs-badge", "data-state": "KEEP_HASH", text: t("ledger.watch.keep_hash") })
          : p.keep_days != null ? el("span", { class: "cs-badge", "data-state": "KEEP_DAYS", text: t("ledger.watch.keep_days", { n: p.keep_days }) }) : null,
        p.first ? el("span", { class: "cs-badge", "data-tone": "warn", "data-state": "FIRST_LOOK_RUNS", "data-done": p.first.done, "data-total": p.first.total,
          text: t("ledger.watch.first_look", { done: p.first.done, total: p.first.total }) }) : null,
        p.note ? el("span", { class: "xl-note", text: p.note }) : null,
        p.no_copy && p.keep !== "hash" ? el("span", { class: "cs-badge", "data-tone": "warn", text: t("ledger.watch.no_copy", { n: p.no_copy }) }) : null,
        p.sealed_by ? el("span", { class: "cs-badge", "data-state": "SEALED", text: t("ledger.watch.sealed_by", { by: p.sealed_by, n: p.sealed }) }) : null,
        p.always ? el("span", { class: "cs-badge", text: t("ledger.watch.always") })
          : p.from === "host" ? null
            : el("button", { type: "button", class: "cs-btn sm ghost", text: t("ledger.watch.remove"), onclick: () => act("unwatch", { path: p.path }) }),
        el("button", { type: "button", class: "cs-btn sm ghost", text: t("ledger.watch.rows"), onclick: () => open({ path: p.path }) }))),
      d.not_followed.length ? el("div", { class: "xl-facts", text: t("ledger.watch.not_followed", { paths: d.not_followed.join(", ") }) }) : null,
      el("form", { class: "xl-add-f", onsubmit: (e) => { e.preventDefault(); if (input.value.trim()) act("watch", { path: input.value.trim(), sealed_by: seal.value.trim() }); } },
        input, seal, el("button", { type: "submit", class: "cs-btn sm primary", text: t("ledger.watch.add") })),
      say);
  }

  // ---------------------------------------------------------------- the entry in the side bar
  let nav = null;
  async function badge() {
    if (!nav) return;
    let d;
    try { d = await get("rows", { limit: 1 }); } catch (e) { return; }
    const newest = d.rows.length ? d.rows[0].id : 0;
    let seen = 0;
    try { seen = Number(localStorage.getItem(SEEN) || 0); } catch (e) { /* private mode */ }
    const b = nav.querySelector(".nav-b");
    b.hidden = newest <= seen && !d.status.damaged;
    b.textContent = d.status.damaged ? "!" : String(Math.min(99, newest - seen));
    nav.dataset.damaged = d.status.damaged ? "1" : "0";
  }
  function entry() {
    const side = document.querySelector(".side-nav");
    if (!side || nav) return;
    nav = el("a", { class: "nav-i xl-nav", href: "#", title: t("ledger.title"), onclick: (e) => { e.preventDefault(); open({}); } },
      el("span", { class: "nav-hash", text: "\u0394" }), el("span", { class: "nav-t", text: t("ledger.nav") }), el("span", { class: "nav-b", hidden: true }));
    side.append(nav);
    badge();
    setInterval(badge, 30000);
  }

  // ---------------------------------------------------------------- the mark on a reply
  const asked = new Set();
  let waiting = null;
  function scan() {
    const ids = [];
    for (const m of document.querySelectorAll(".msg[data-id]")) {
      const id = m.dataset.id;
      if (!asked.has(id)) { asked.add(id); ids.push(id); }
    }
    if (ids.length) mark(ids);
  }
  async function mark(ids) {
    let d;
    try { d = await get("marks", { ids: ids.join(",") }); } catch (e) { ids.forEach((i) => asked.delete(i)); return; }
    for (const [id, m] of Object.entries(d.marks)) {
      for (const msg of document.querySelectorAll(`.msg[data-id="${id}"] .m-c`)) {
        if (msg.querySelector(":scope > .xl-mark")) continue;
        const loss = m.removed > 0 || m.deleted > 0;
        // --f: the part that was kept (1 = nothing removed); a deleted file is the full disc (--f:0)
        const total = (m.removed || 0) + (m.added || 0);
        const label = t("ledger.mark", { n: m.rows }) + (m.added ? ` +${m.added}` : "") + (m.removed ? ` \u2212${m.removed}` : "")
          + (m.sealed ? " " + t("ledger.mark.sealed") : "");
        const chip = mk(loss ? "bad" : m.added ? "add" : "warn", m.deleted ? "0" : total ? (1 - (m.removed || 0) / total).toFixed(2) : "1", label, "MARK",
          { class: "mk k-chg xl-mark", role: "button", tabindex: "0", "data-shared": m.shared ? "1" : "0", "data-sealed": m.sealed ? "1" : "0",
            title: t("ledger.mark.title"), onclick: (e) => { e.stopPropagation(); open({ msg: id }); } });
        const body = msg.querySelector(":scope > .m-b");
        if (body) body.after(chip); else msg.append(chip);
      }
    }
  }
  function watchFeed() {
    new MutationObserver(() => { clearTimeout(waiting); waiting = setTimeout(scan, 250); })
      .observe(document.body, { childList: true, subtree: true });
    setInterval(() => { asked.clear(); scan(); }, 20000);     // a turn that ended since the last look
    scan();
  }

  async function start() {
    try { S = await (await fetch(BASE + "strings.json", { credentials: "same-origin" })).json(); } catch (e) { S = {}; }
    entry();
    watchFeed();
    window.ymirLedger = { open };            // for other plugins and for tests
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
