// The first-run screen of the desktop app: four rows (demo, model, you, first), each todo, done or skipped.
// State and actions live in the server (ymir/onboarding.py, /api/onboarding). Every text is a slot of
// static/strings.json; an empty slot shows its id in brackets until the text is written.
(function () {
  "use strict";
  const INSTALL_URL = "https://code.claude.com/docs/en/setup";   // Anthropic's own install page
  const $ = (s) => document.querySelector(s);
  let T = {}, S = null, lastProbe = 0;

  const t = (id) => T[id] || `[${id}]`;
  function h(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids.flat()) if (k) e.append(k);
    return e;
  }
  async function api(path, body) {
    const r = await fetch("api/onboarding" + path, body === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || r.statusText);
    return d;
  }
  async function act(path, body) {
    try { S = await api(path, body); } catch (e) { S = Object.assign({}, S, { error: e.message }); }
    render();
  }

  const skip = (step) => h("button", { class: "link", type: "button", text: t("onb.skip"), "data-skip": step,
    onclick: () => act("/step", { step, action: "skip" }) });
  const reopen = (step) => h("button", { class: "link", type: "button", text: t("onb.reopen"), "data-reopen": step,
    onclick: () => act("/step", { step, action: "reopen" }) });

  function demoRow(st) {
    return [h("p", { text: t(st === "done" ? "onb.demo.done" : "onb.demo.line") }),
      h("div", { class: "acts" },
        h("button", { class: "cs-btn " + (st === "todo" ? "primary" : "outline"), type: "button", id: "demo-open",
          text: t("onb.demo.button"), onclick: openDemo }),
        st === "todo" ? skip("demo") : null)];
  }

  function modelRow(st, row) {
    const p = S.probe || {};
    // The path holds the user's login name and people post pictures of a first run: it stays behind a fold.
    const fact = (text, path) => h("div", { class: "fact" }, h("span", { text }),
      path ? h("details", {}, h("summary", { text: t("onb.model.details") }), h("span", { text: path })) : null);
    if (p.state === "ready") {
      return [h("p", { text: t("onb.model.ready") }), fact(`${p.version} · ${p.auth || ""}`, p.bin),
        ["api_key", "third_party"].includes(p.auth) ? h("p", { text: t("onb.model.ready_api_cost") }) : null];
    }
    if (p.state === "checking") {
      setTimeout(async () => { S = await api(""); render(); }, 500);     // reads the state again; starts no probe
      return [h("p", { text: t("onb.model.checking") })];
    }
    row.dataset.light = p.state === "error" ? "red" : "amber";
    const again = h("button", { class: "cs-btn outline", type: "button", id: "model-check",
      text: t("onb.model.check_again"), onclick: () => act("/probe", {}) });
    const tail = st === "todo" ? skip("model") : reopen("model");
    if (p.state === "signed_out") {
      const waiting = S.login && S.login.running;
      return [h("p", { text: t(waiting ? "onb.model.signin_waiting" : "onb.model.signed_out") }),
        fact(p.version, p.bin),
        h("div", { class: "acts" },
          h("button", { class: "cs-btn primary", type: "button", id: "model-signin", text: t("onb.model.signin_button"),
            disabled: waiting, onclick: () => act("/login", {}) }),
          S.login && S.login.ended ? h("button", { class: "cs-btn outline", type: "button", id: "model-terminal",
            text: t("onb.model.signin_terminal"), onclick: () => act("/login", { action: "terminal" }) }) : null,
          again, tail)];
    }
    if (p.state === "error") return [h("p", { text: t("onb.model.error") }), fact("", p.bin), h("div", { class: "acts" }, again, tail)];
    return [h("p", { text: t("onb.model.missing") }),
      h("div", { class: "acts" },
        h("a", { class: "cs-btn primary", id: "model-get", href: INSTALL_URL, target: "_blank", rel: "noopener",
          text: t("onb.model.get_button") }), again, tail)];
  }

  function youRow(st) {
    const name = h("input", { class: "cs-in", id: "you-name", type: "text", maxlength: "40", value: S.user || "",
      "aria-label": t("onb.you.name_label"), placeholder: t("onb.you.name_label"), autocomplete: "off" });
    const about = h("textarea", { class: "cs-in", id: "you-about", "aria-label": t("onb.you.about_label") });
    about.value = S.about || "";
    const save = () => name.value.trim() && act("/profile", { name: name.value, about: about.value });
    name.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); });
    const more = h("details", { class: "about" }, h("summary", { text: t("onb.you.about_label") }),
      h("p", { class: "hint", text: t("onb.you.about_hint") }), about);
    if (S.about) more.open = true;
    return [name, more, h("div", { class: "acts" },
      h("button", { class: "cs-btn " + (st === "todo" ? "primary" : "outline"), type: "button", id: "you-save",
        text: t("onb.you.save"), onclick: save }), st === "todo" ? skip("you") : null)];
  }

  function firstRow(st) {
    if (st === "done") return [];
    const locked = S.steps.model.state !== "done";
    return [locked ? h("p", { text: t("onb.first.locked") }) : null,
      h("div", { class: "tries" }, [1, 2, 3].map((n) => h("button", { class: "cs-btn outline sm", type: "button",
        "data-try": n, disabled: locked, text: t(`onb.first.try${n}`), onclick: () => office(t(`onb.first.try${n}`)) }))),
      h("div", { class: "acts" }, st === "todo" ? skip("first") : reopen("first"))];
  }

  function render() {
    if (!S) return;
    const bodies = { demo: demoRow, model: modelRow, you: youRow, first: firstRow };
    const keep = document.activeElement && document.activeElement.id;
    const typed = { name: $("#you-name") && $("#you-name").value, about: $("#you-about") && $("#you-about").value };
    $("#rows").replaceChildren(...Object.keys(bodies).map((step) => {
      const st = S.steps[step].state;
      const row = h("section", { class: "row", id: "row-" + step, "data-state": st },
        h("span", { class: "light", "aria-hidden": true }), h("h2", { text: t(`onb.${step}.title`) }));
      row.append(h("div", { class: "body" }, bodies[step](st, row)));
      return row;
    }));
    if (typed.name != null && $("#you-name")) { $("#you-name").value = typed.name; $("#you-about").value = typed.about; }
    if (keep && document.getElementById(keep)) document.getElementById(keep).focus();
    if (S.error) $("#rows").append(h("p", { class: "fact", id: "wel-error", text: S.error }));
  }

  async function office(prefill) {
    try { if (prefill) sessionStorage.setItem("ymir-prefill", prefill); } catch (e) { /* no storage: no prefill */ }
    try { await api("/step", { step: "office", action: "done" }); } catch (e) { /* the office opens anyway */ }
    location.href = "./";
  }
  async function openDemo() {
    $("#demo-open").disabled = true;
    await act("/demo", { action: "start" });
    if (S.demo && S.demo.url) { $("#demo-frame").src = S.demo.url; $("#demo").hidden = false; $("#wel").hidden = true; }
  }
  async function closeDemo() {
    $("#demo").hidden = true; $("#wel").hidden = false; $("#demo-frame").src = "about:blank";
    await act("/demo", { action: "stop" });
  }

  // A probe when the window gets the focus back (the user installed or signed in elsewhere): only while the model
  // row is not ready, and at most once per 10 s. No timer runs a probe.
  async function onFocus() {
    if (!S || (S.probe && S.probe.state === "ready")) return;
    if (Date.now() - lastProbe < 10000) { S = await api(""); return render(); }
    lastProbe = Date.now();
    act("/probe", {});
  }

  async function boot() {
    try { T = await (await fetch("static/strings.json")).json(); } catch (e) { T = {}; }
    for (const e of document.querySelectorAll("[data-s]")) e.textContent = t(e.dataset.s);
    $("#open-office").addEventListener("click", () => office(""));
    $("#demo-back").addEventListener("click", closeDemo);
    addEventListener("focus", onFocus);
    S = await api("");
    render();
    document.documentElement.dataset.ready = "1";
  }
  boot();
})();
