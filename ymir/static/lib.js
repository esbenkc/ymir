/* Ymir's pure logic, shared by app.js and the tests (tests/test_ui.py runs it in node): time words, the light
   markdown (escape first, then format), charts, widgets and the key box. No DOM here. */
(function (root) {
  "use strict";
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

  const P = {                                                          // icon paths (24 x 24, stroked)
    check: ["M5 12.5l4.5 4.5L19 7.5"], x: ["M6 6l12 12M18 6L6 18"], msg: ["M4 5h16v11H9l-5 4z"], play: ["M8 5.5v13l10-6.5z"],
    reply: ["M9 14L4 9l5-5", "M4 9h11a5 5 0 0 1 0 10h-3"], mail: ["M4 6h16v12H4z", "M4 7l8 6 8-6"],
    user: ["M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8z", "M4 21a8 8 0 0 1 16 0"], bot: ["M5 9h14v10H5z", "M12 5v4M9 14h.01M15 14h.01"],
    doc: ["M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z", "M14 3v5h5", "M9 13h6M9 17h6"],
    pdf: ["M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z", "M14 3v5h5", "M8.5 16.5h7"],
    image: ["M5 4h14a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z", "M4 16l5-5 4 4 3-3 4 4", "M15.5 8.5h.01"],
    link: ["M10 14a4 4 0 0 0 5.66 0l3-3a4 4 0 0 0-5.66-5.66l-1 1", "M14 10a4 4 0 0 0-5.66 0l-3 3a4 4 0 0 0 5.66 5.66l1-1"],
    send: ["M5 12h13M13 6l6 6-6 6"], open: ["M14 4h6v6", "M20 4l-9 9", "M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"],
    more: ["M5 12h.01M12 12h.01M19 12h.01"], up: ["M12 19V5M6 11l6-6 6 6"], down: ["M6 9l6 6 6-6"],
    clip: ["M20.5 11.5l-8.2 8.2a5 5 0 0 1-7.1-7.1l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4l7.8-7.8"],
    cart: ["M3 4h2.5l2.2 11h10.6L20.5 7H6.4", "M9.5 19.5h.01M17 19.5h.01"], spark: ["M12 3l2.2 6.8L21 12l-6.8 2.2L12 21l-2.2-6.8L3 12l6.8-2.2z"],
    branch: ["M6 3v12", "M6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6z", "M18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6z", "M18 9a9 9 0 0 1-9 9"],
    edit: ["M4 20h4L18.5 9.5a2.1 2.1 0 0 0-3-3L5 17v3z"], trash: ["M4 7h16", "M10 11v6M14 11v6", "M6 7l1 13h10l1-13", "M9 7V4h6v3"],
    inbox: ["M4 13l2.5-8h11l2.5 8v6H4z", "M4 13h5l1 2h4l1-2h5"],
  };

  // ---- time ----

  function isoMs(iso) {                                                 // the server sends microseconds; Safari wants ms
    return Date.parse(String(iso || "").replace(/(\.\d{3})\d+/, "$1"));
  }
  const secMs = (s) => (typeof s === "number" ? (s < 1e12 ? s * 1000 : s) : isoMs(s));
  const pad = (n) => String(n).padStart(2, "0");
  const clock = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const dayKey = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

  function dayDiff(d) {
    const a = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    const n = new Date();
    return Math.round((a - new Date(n.getFullYear(), n.getMonth(), n.getDate())) / 86400000);
  }

  function dayLabel(d) {
    const n = dayDiff(d);
    if (n === 0) return "Today";
    if (n === -1) return "Yesterday";
    const s = `${DAYS[d.getDay()]}, ${MONTHS[d.getMonth()]} ${d.getDate()}`;
    return `${s}${d.getFullYear() !== new Date().getFullYear() ? `, ${d.getFullYear()}` : ""}`;
  }

  function fullTime(ms) {
    const d = new Date(ms);
    return `${MONTHS[d.getMonth()]} ${d.getDate()}, ${d.getFullYear()} ${clock(d)}`;
  }

  function rel(ms) {                                                     // "just now", "3 min", "2 h", "yesterday", "Dec 3"
    if (!Number.isFinite(ms)) return "";
    const s = (Date.now() - ms) / 1000;
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.floor(s / 60)} min`;
    const d = new Date(ms);
    if (dayDiff(d) === 0) return `${Math.floor(s / 3600)} h`;
    if (dayDiff(d) === -1) return "yesterday";
    return `${MONTHS[d.getMonth()]} ${d.getDate()}`;
  }

  function size(n) {
    if (!Number.isFinite(n)) return "";
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  }

  function schedText(s) {
    const m = /^(every|daily|weekdays):(.+)$/.exec(s || "");
    if (!m) return "";
    if (m[1] === "every") {
      const n = Number(m[2]);
      return n === 60 ? "every hour" : n > 60 && n % 60 === 0 ? `every ${n / 60} h` : `every ${n} min`;
    }
    return `${m[1] === "daily" ? "daily" : "weekdays"} ${m[2]}`;
  }

  // ---- light markdown: escape first, then format; links only http(s), mailto and same-origin paths ----

  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ESC[c]);
  const reEsc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

  function safeHref(u) {
    const s = String(u || "").trim();
    if (/^(https?:\/\/|mailto:)/i.test(s)) return s;
    if (/^\/(?!\/)/.test(s) || /^#[mtc]\d+$/.test(s)) return s;
    return "";
  }

  function linkHtml(url, text) {
    const ext = /^(https?:|mailto:)/i.test(url);
    return `<a href="${esc(url)}"${ext ? ' target="_blank" rel="noopener noreferrer"' : ""}>${text}</a>`;
  }

  const CHANS = new Map();                                             // channel name -> its pinned thread id, set by app.js
  function setChannels(list) {
    CHANS.clear();
    for (const c of list || []) if (c && c.name && c.msg_id) CHANS.set(String(c.name).toLowerCase(), Number(c.msg_id));
  }

  function inline(raw, names) {
    const keep = [];
    const put = (html) => `\u0000${keep.push(html) - 1}\u0000`;
    let s = raw.replace(/`([^`\n]+)`/g, (_, c) => put(`<code>${esc(c)}</code>`));
    s = s.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, (all, t, u) => {
      const url = safeHref(u);
      return url ? put(linkHtml(url, esc(t))) : all;
    });
    s = s.replace(/\bhttps?:\/\/[^\s<>"'`]+/g, (u) => {
      const tail = /[.,;:!?)\]]+$/.exec(u);
      const url = tail ? u.slice(0, -tail[0].length) : u;
      return put(linkHtml(url, esc(url.replace(/^https?:\/\//, "")))) + (tail ? tail[0] : "");
    });
    // "#55" opens message or thread 55 and "#lab" opens that channel: a reference you can open.
    s = s.replace(/(^|[\s(\[,;:\/*_])#(\d{1,7})(?![\w#])/g, (all, pre, n, at, whole) => {
      if (/(?:\bPRs?|\bpull|\bissues?|\bcard)\s$/i.test(whole.slice(Math.max(0, at - 8), at + pre.length))) return all;   // a GitHub number, not ours
      return `${pre}${put(`<a class="ref" href="#m${n}">#${n}</a>`)}`;
    });
    s = s.replace(/(^|[\s(\[,;:\/])#([\p{L}][\p{L}0-9_-]{1,30})(?![\w#])/giu, (all, pre, n) => {
      const id = CHANS.get(n.toLowerCase());
      return id ? `${pre}${put(`<a class="ref" href="#t${id}">#${esc(n)}</a>`)}` : all;
    });
    s = esc(s);
    s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^\w*])\*([^*\s][^*\n]*?)\*(?!\w)/g, "$1<em>$2</em>");
    s = s.replace(/(^|[^\w])_([^_\s][^_\n]*?)_(?!\w)/g, "$1<em>$2</em>");
    if (names && names.length) {
      const byLen = names.slice().sort((a, b) => b[0].length - a[0].length);
      const kind = new Map(byLen.map(([n, k]) => [n.toLowerCase(), k]));
      const re = new RegExp(`(^|[^\\w@])@(${byLen.map(([n]) => reEsc(esc(n))).join("|")})(?![\\w\\u00c0-\\u00ff])`, "gi");
      s = s.replace(re, (_, pre, n) => {
        const k = kind.get(n.toLowerCase());
        return `${pre}<span class="mention${k === "me" ? " me" : ""}">@${n}</span>`;
      });
    }
    return s.replace(/\u0000(\d+)\u0000/g, (_, i) => keep[Number(i)]);
  }

  // Inline chart from a ```chart fence (JSON): {"type":"line"|"bar", "title", "unit", "x":[...],
  // "series":[{"name","values":[...]}]}. Minimal SVG in the text colour; "" when the spec is bad (the fence shows as code).
  function chartSvg(src) {
    let s;
    try { s = JSON.parse(src); } catch (e) { return ""; }
    if (!s || typeof s !== "object") return "";
    const series = (Array.isArray(s.series) ? s.series : Array.isArray(s.values) ? [{ values: s.values }] : [])
      .filter((x) => x && Array.isArray(x.values)).slice(0, 4)
      .map((x) => ({ name: String(x.name || ""), values: x.values.slice(0, 200).map((v) => (typeof v === "number" && isFinite(v) ? v : null)) }));
    const n = Math.max(0, ...series.map((x) => x.values.length));
    if (!n) return "";
    const xs = (Array.isArray(s.x) ? s.x : []).slice(0, n).map((v) => String(v));
    const all = series.flatMap((x) => x.values).filter((v) => v !== null);
    if (!all.length) return "";
    const bar = s.type === "bar";
    let lo = Math.min(...all), hi = Math.max(...all);
    if (bar || lo > 0 && lo < hi * 0.5) lo = Math.min(0, lo);
    if (hi === lo) hi = lo + 1;
    const W = 560, H = 160, L = 36, R = 8, T = 10, B = xs.length ? 20 : 6;
    const pw = W - L - R, ph = H - T - B;
    const fmt = (v) => {
      const a = Math.abs(v);
      const t = a >= 1e9 ? `${+(v / 1e9).toFixed(1)}B` : a >= 1e6 ? `${+(v / 1e6).toFixed(1)}M` : a >= 1e4 ? `${+(v / 1e3).toFixed(0)}k`
        : a >= 1000 ? Math.round(v).toLocaleString("en-US") : a >= 100 ? `${Math.round(v)}` : `${+v.toFixed(2)}`;
      return t + (s.unit ? String(s.unit).slice(0, 4) : "");
    };
    const y = (v) => T + ph - ((v - lo) / (hi - lo)) * ph;
    const slot = pw / n;
    const xc = (i) => (bar ? L + slot * (i + 0.5) : L + (n === 1 ? pw / 2 : (pw * i) / (n - 1)));
    const ops = [1, 0.55, 0.32, 0.18];
    let g = `<line class="ch-ax" x1="${L}" x2="${W - R}" y1="${y(lo)}" y2="${y(lo)}"/>`;
    g += `<text class="ch-t" x="${L - 4}" y="${T + 4}" text-anchor="end">${esc(fmt(hi))}</text>`;
    g += `<text class="ch-t" x="${L - 4}" y="${y(lo)}" text-anchor="end">${esc(fmt(lo))}</text>`;
    series.forEach((se, k) => {
      if (bar) {
        const bw = Math.max(1, (slot * 0.7) / series.length);
        se.values.forEach((v, i) => {
          if (v === null) return;
          const x0 = L + slot * i + slot * 0.15 + bw * k;
          g += `<rect class="ch-b" fill-opacity="${ops[k]}" x="${x0.toFixed(1)}" y="${Math.min(y(v), y(lo)).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.abs(y(lo) - y(v)).toFixed(1)}"><title>${esc(`${se.name ? `${se.name} ` : ""}${xs[i] || ""}: ${fmt(v)}`)}</title></rect>`;
        });
      } else {
        let d = "";
        se.values.forEach((v, i) => { if (v !== null) d += `${d && se.values[i - 1] !== null ? "L" : "M"}${xc(i).toFixed(1)} ${y(v).toFixed(1)}`; });
        g += `<path class="ch-l" stroke-opacity="${ops[k]}" d="${d}"/>`;
        const li = se.values.length - 1;
        if (se.values[li] !== null) g += `<circle class="ch-d" fill-opacity="${ops[k]}" cx="${xc(li).toFixed(1)}" cy="${y(se.values[li]).toFixed(1)}" r="2.5"><title>${esc(fmt(se.values[li]))}</title></circle>`;
      }
    });
    if (xs.length) {
      const step = Math.ceil(n / 6);
      xs.forEach((t, i) => {
        if (i % step && i !== n - 1) return;
        g += `<text class="ch-t" x="${xc(i).toFixed(1)}" y="${H - 5}" text-anchor="${!bar && i === 0 ? "start" : !bar && i === n - 1 ? "end" : "middle"}">${esc(t.slice(0, 12))}</text>`;
      });
    }
    const legend = series.length > 1 ? `<div class="ch-lg">${series.map((se, k) => `<span><i style="opacity:${ops[k]}"></i>${esc(se.name)}</span>`).join("")}</div>` : "";
    const title = s.title ? `<div class="ch-h">${esc(String(s.title).slice(0, 120))}</div>` : "";
    return `<figure class="chart">${title}<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(String(s.title || "Chart"))}">${g}</svg>${legend}</figure>`;
  }

  // Inline interactive widget from a ```widget fence (HTML + CSS + JS, max 60 KB): fully interactive, as long as it
  // does not fill the page. It runs in a sandboxed iframe with an opaque origin (allow-scripts only): no Ymir
  // cookies, storage or API, no network (CSP connect-src 'none'), no popups, no top navigation. The shell gives it the
  // theme colours as CSS variables and a tiny bridge: ymir.send(text) asks you to post text in the thread (you confirm
  // in Ymir), ymir.height() re-measures. Height is clamped by the host.
  const WIDGET_MAX = 60000;
  const WIDGET_SHELL = `<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; form-action 'none'; base-uri 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--ink:#1d1d1f;--moss:#6e6e73;--sage:#8e8e93;--line:rgba(60,60,67,.14);--surface:#fff;--faint:rgba(120,120,128,.08);--accent:#007aff;color-scheme:light}
:root.dark{--ink:#f5f5f7;--moss:#aeaeb2;--sage:#8e8e93;--line:rgba(84,84,88,.5);--surface:#1c1c1e;--faint:rgba(120,120,128,.16);--accent:#0a84ff;color-scheme:dark}
html,body{margin:0;background:transparent}
body{font:14px/1.45 -apple-system,BlinkMacSystemFont,"SF Pro Text","Inter",system-ui,sans-serif;color:var(--ink);letter-spacing:-.01em;-webkit-font-smoothing:antialiased;padding:2px}
button,input,select,textarea{font:inherit;color:inherit}
button{border:1px solid var(--line);background:var(--faint);border-radius:8px;padding:5px 10px;cursor:pointer}
button:hover{border-color:var(--sage)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
input,select,textarea{border:1px solid var(--line);background:transparent;border-radius:8px;padding:5px 8px;outline:none}
input:focus,select:focus,textarea:focus{border-color:var(--accent)}
input[type=range]{padding:0;accent-color:var(--accent)}
input[type=checkbox],input[type=radio]{accent-color:var(--accent)}
table{border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{padding:4px 8px;border-bottom:1px solid var(--line);text-align:left}
th{font-weight:500;color:var(--moss)}
.muted{color:var(--moss)}
</style>
<script>
(function(){
  var last=0;
  function height(){var h=Math.ceil(document.documentElement.getBoundingClientRect().height);if(h!==last){last=h;parent.postMessage({ymirWidget:"h",h:h},"*");}}
  window.ymir={
    send:function(text){parent.postMessage({ymirWidget:"send",text:String(text==null?"":text).slice(0,4000)},"*");},
    height:height
  };
  addEventListener("message",function(e){
    if(e.source!==parent||!e.data||e.data.ymirHost!=="theme")return;
    document.documentElement.classList.toggle("dark",!!e.data.dark);
  });
  addEventListener("load",function(){height();if(window.ResizeObserver)new ResizeObserver(height).observe(document.documentElement);});
  addEventListener("DOMContentLoaded",height);
})();
</script></head><body>
`;

  // ```secret fence (keybox.py): a masked field so a key goes from your browser straight to a file on the server and
  // never into the chat. The server reads the spec from the stored message again; this is only the form.
  function secretHtml(src, idx) {
    let d = null;
    try { d = JSON.parse(String(src || "")); } catch (e) { d = null; }
    const ok = d && typeof d === "object" && /^[a-z0-9][a-z0-9-]{0,39}$/.test(String(d.name || ""))
      && /^~\/\.config\/([A-Za-z0-9][A-Za-z0-9._-]{0,63}\/){1,3}[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(String(d.file || "")) && !String(d.file).includes("..")
      && (!d.env || /^[A-Z][A-Z0-9_]{0,63}$/.test(String(d.env)));
    if (!ok) return `<div class="wg-wait">Key box rejected (invalid name or path).</div>`;
    const label = String(d.label || d.name).replace(/\s+/g, " ").slice(0, 80);
    return `<div class="sec" data-sec="${idx}" data-name="${esc(d.name)}"><div class="sec-h"><b>${esc(label)}</b><span class="sec-to">saved to <code>${esc(d.file)}</code>, not in the chat</span></div>`
      + `<div class="sec-r"><input class="sec-in" type="password" placeholder="Paste the key here" autocomplete="new-password" autocapitalize="off" autocorrect="off" spellcheck="false" data-1p-ignore data-lpignore="true" aria-label="${esc(label)}">`
      + `<button type="button" class="cs-btn primary sm sec-save">Save</button></div><div class="sec-s" aria-live="polite"></div></div>`;
  }

  function widgetHtml(src) {
    const s = String(src || "");
    if (!s.trim() || s.length > WIDGET_MAX) return "";
    const doc = WIDGET_SHELL + s + "\n</body></html>";
    return `<figure class="widget"><iframe class="wg-f" sandbox="allow-scripts" referrerpolicy="no-referrer" loading="lazy" title="Widget" srcdoc="${esc(doc)}"></iframe></figure>`;
  }

  // A big pasted text: the composer keeps it as a block instead of filling the prompt, sends it as a ```paste fence
  // after your own words, and the message shows it folded with a word count.
  const PASTE_WORDS = 100, PASTE_LINES = 12, PASTE_CHARS = 800;
  function pasteStats(text) {
    const t = String(text || "").replace(/\r\n?/g, "\n").replace(/\s+$/, "");
    const lines = t ? t.split("\n") : [];
    return { words: (t.match(/\S+/g) || []).length, lines: lines.length, chars: t.length,
      first: (lines.find((x) => x.trim()) || "").trim().replace(/\s+/g, " ").slice(0, 90) };
  }
  function isBigPaste(text) {
    const s = pasteStats(text);
    return s.words >= PASTE_WORDS || s.lines >= PASTE_LINES || s.chars >= PASTE_CHARS;
  }
  function pasteLabel(s) { return `Pasted text · ${s.words} words${s.lines > 1 ? ` · ${s.lines} lines` : ""}`; }
  function pasteFence(text) {
    const t = String(text || "").replace(/\r\n?/g, "\n").replace(/\u0000/g, "").replace(/^\n+|\s+$/g, "");
    let n = 3;
    for (const m of t.matchAll(/^\s*(`{3,})/gm)) n = Math.max(n, m[1].length + 1);
    const f = "`".repeat(n);
    return `${f}paste\n${t}\n${f}`;
  }
  function pasteHtml(text) {
    const s = pasteStats(text);
    return `<details class="paste"><summary><b>${esc(pasteLabel(s))}</b><span>${esc(s.first)}</span></summary><pre>${esc(text)}</pre></details>`;
  }

  const TSEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;   // the |---|---| line under a table header
  function cells(line) {                                              // split a table row on | (not inside `code`, not \|)
    const out = [];
    let cur = "", code = false;
    const t = line.trim();
    for (let j = 0; j < t.length; j++) {
      const ch = t[j];
      if (ch === "\\" && t[j + 1] === "|") { cur += "|"; j++; continue; }
      if (ch === "`") code = !code;
      if (ch === "|" && !code) { out.push(cur.trim()); cur = ""; continue; }
      cur += ch;
    }
    out.push(cur.trim());
    if (t.startsWith("|")) out.shift();
    if (t.endsWith("|") && !t.endsWith("\\|")) out.pop();
    return out;
  }

  function md(src, names) {
    const lines = String(src || "").replace(/\r\n?/g, "\n").replace(/\u0000/g, "").split("\n");
    let html = "";
    let para = [];
    let secN = 0;
    const flush = () => {
      if (para.length) html += `<p>${para.map((l) => inline(l, names)).join("<br>")}</p>`;
      para = [];
    };
    const LI = /^\s*([-*•]|\d+[.)])\s+(.*)$/;
    for (let i = 0; i < lines.length;) {
      const l = lines[i];
      if (/^\s*```/.test(l)) {
        flush();
        const ticks = /^`+/.exec(l.trim())[0].length;                    // a longer fence holds text that has ``` lines itself
        const lang = l.trim().slice(ticks).trim().toLowerCase();
        const shut = (x) => { const m = /^\s*(`{3,})\s*$/.exec(x); return ticks > 3 ? !!m && m[1].length >= ticks : /^\s*```/.test(x); };
        const buf = [];
        i++;
        while (i < lines.length && !shut(lines[i])) buf.push(lines[i++]);
        const closed = i < lines.length;
        i++;
        if (lang === "paste") { html += pasteHtml(buf.join("\n")); continue; }
        if (lang === "secret") { html += closed ? secretHtml(buf.join("\n"), secN++) : `<div class="wg-wait">Building key box…</div>`; continue; }
        if (lang === "widget" && !closed) { html += `<div class="wg-wait">Building widget…</div>`; continue; }  // still streaming
        const svg = lang === "chart" ? chartSvg(buf.join("\n")) : lang === "widget" ? widgetHtml(buf.join("\n")) : "";
        html += svg || `<pre><code>${esc(buf.join("\n"))}</code></pre>`;
        continue;
      }
      const li = LI.exec(l);
      if (li) {
        flush();
        const ordered = /\d/.test(li[1]);
        const items = [];
        while (i < lines.length) {
          const m = LI.exec(lines[i]);
          if (!m || /\d/.test(m[1]) !== ordered) break;
          items.push(m[2]);
          i++;
        }
        const tag = ordered ? "ol" : "ul";
        html += `<${tag}>${items.map((x) => `<li>${inline(x, names)}</li>`).join("")}</${tag}>`;
        continue;
      }
      const hd = /^#{1,4}\s+(.*)$/.exec(l);
      if (hd) { flush(); html += `<h4>${inline(hd[1], names)}</h4>`; i++; continue; }
      if (l.includes("|") && i + 1 < lines.length && TSEP.test(lines[i + 1]) && lines[i + 1].includes("-")) {  // a markdown table
        const head = cells(l);
        const al = cells(lines[i + 1]).map((c) => (/^:-+:$/.test(c) ? "center" : /-:$/.test(c) ? "right" : ""));
        if (head.length === al.length) {
          flush();
          i += 2;
          const rows = [];
          while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(cells(lines[i++]));
          const cell = (tag, c, k) => `<${tag}${al[k] ? ` style="text-align:${al[k]}"` : ""}>${inline(c || "", names)}</${tag}>`;
          html += `<div class="tbl"><table><thead><tr>${head.map((c, k) => cell("th", c, k)).join("")}</tr></thead><tbody>`
            + rows.map((r) => `<tr>${head.map((_, k) => cell("td", r[k], k)).join("")}</tr>`).join("") + `</tbody></table></div>`;
          continue;
        }
      }
      if (/^>\s?/.test(l)) {
        flush();
        const q = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) q.push(lines[i++].replace(/^>\s?/, ""));
        html += `<blockquote>${q.map((x) => inline(x, names)).join("<br>")}</blockquote>`;
        continue;
      }
      if (!l.trim()) { flush(); i++; continue; }
      para.push(l);
      i++;
    }
    flush();
    return html;
  }


  // Does the thread that is open on a page count as seen right now? The rule of every page: while the page is
  // visible. Only where the notch of the Mac app is shown, the page must also have the keyboard: a window half
  // behind another app is visible, but you are not reading it, and the notch then still tells you. In the notch's
  // own page: only while its column shows the thread.
  function seenNow(p) {
    if (p.hidden) return false;
    if (p.notchPage) return !!p.focused && p.notchMode === "full";
    return p.notchShown ? !!p.focused : true;
  }

  const api = {
    chartSvg, widgetHtml, secretHtml, WIDGET_MAX, pasteStats, isBigPaste, pasteLabel, pasteFence,
    P, isoMs, secMs, clock, dayKey, dayLabel, fullTime, rel, size, schedText, esc, safeHref, md, setChannels, seenNow,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.YmirLib = api;
})(typeof window !== "undefined" ? window : globalThis);
