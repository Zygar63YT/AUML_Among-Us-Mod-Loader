(() => {
"use strict";

/* ---------- small helpers ---------- */
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let S = null;                 // the latest state sent by Python
let view = "mods";
let search = "";
let includePre = false;
let clearCache = false;
let backups = [];
let bundleForm = { repo: "", filter: "steam" };
let started = false;
let bridgeReady = false;   // set when pywebview says its connection to Python is ready
const bootConfig = { tries: 60, delay: 250, fallbackAfter: 8 };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/* ---------- talking to Python ---------- */
async function call(name, ...args) {
  try {
    const r = await window.pywebview.api[name](...args);
    if (r && r.state) { S = r.state; applyChrome(); }
    return r || { ok: false, error: "No response." };
  } catch (e) {
    return { ok: false, error: String(e) };
  }
}

let busyCount = 0;
async function busyWhile(fn) {
  busyCount++;
  $("#busy").hidden = false;
  document.body.classList.add("is-busy");
  try { return await fn(); } finally {
    if (--busyCount === 0) { $("#busy").hidden = true; document.body.classList.remove("is-busy"); }
  }
}

async function act(name, ...args) {   // a call with the progress bar, and an error notice if it fails
  const r = await busyWhile(() => call(name, ...args));
  if (!r.ok && r.error) toast(r.error, "bad");
  return r;
}

function toast(msg, kind = "") {
  const t = document.createElement("div");
  t.className = "toast " + kind;
  t.textContent = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), kind === "bad" ? 9000 : 4500);
}

/* ---------- dialogs ---------- */
function ask({ title, body = "", ok = "OK", cancel = "Cancel", danger = false, fields = null }) {
  return new Promise((resolve) => {
    const d = $("#dlg");
    $("#dlgTitle").textContent = title;
    const fieldHtml = (fields || []).map((f) =>
      `<label class="fld"><span class="m">${esc(f.label)}</span><input class="inp" id="f_${f.id}" value="${esc(f.value || "")}"${f.placeholder ? ` placeholder="${esc(f.placeholder)}"` : ""}></label>`).join("");
    $("#dlgBody").innerHTML = body + fieldHtml;
    const okBtn = $("#dlgOk");
    okBtn.textContent = ok;
    okBtn.className = "btn " + (danger ? "danger" : "pri");
    const cancelBtn = $("#dlgCancel");
    cancelBtn.hidden = cancel === null;
    cancelBtn.textContent = cancel || "";
    d.returnValue = "";
    d.onclose = () => {
      d.onclose = null;
      if (d.returnValue !== "ok") return resolve(fields ? null : false);
      resolve(fields ? Object.fromEntries(fields.map((f) => [f.id, $("#f_" + f.id).value])) : true);
    };
    d.showModal();
    const first = d.querySelector("input");
    if (first) first.focus();
  });
}
const bullets = (items) => `<ul class="dlist">${items.map((i) => `<li>${esc(i)}</li>`).join("")}</ul>`;

/* ---------- background, sidebar ---------- */
let bgKey = "";
function applyChrome() {
  if (!S) return;
  const u = S.ui;
  document.documentElement.style.setProperty("--tint", (u.tint / 100).toFixed(2));
  document.body.classList.toggle("crisp", !!u.crisp);
  document.body.classList.toggle("nobg", !u.bg_enabled || !S.background);
  buildBackground();
  const n = S.mods.filter((m) => m.status === "Update available").length;
  $("#updBadge").textContent = n;
  $("#updBadge").hidden = n === 0;
  $("#profPath").textContent = S.profile.path || "No profile chosen";
  $("#ver").textContent = "v" + S.version;
  document.title = "Among Us Mod Loader v" + S.version;
}

function buildBackground() {
  const u = S.ui, b = S.background;
  const reduced = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const still = u.paused || reduced;
  const key = JSON.stringify([u.bg_enabled, b && b.src, still]);
  if (key === bgKey) return;
  bgKey = key;
  const holder = $("#bg");
  holder.innerHTML = "";
  if (!u.bg_enabled || !b) return;
  if (b.kind === "video") {
    const v = document.createElement("video");
    v.src = b.src; v.muted = true; v.loop = true; v.playsInline = true;
    v.setAttribute("aria-hidden", "true");
    holder.appendChild(v);
    if (still) v.pause(); else v.play().catch(() => {});
  } else if (!still) {   // a GIF can't be paused, so "paused" shows the plain gray instead
    const d = document.createElement("div");
    d.className = "bgimg";
    d.style.backgroundImage = 'url("' + b.src + '")';
    holder.appendChild(d);
  }
}

/* ---------- views (each returns HTML) ---------- */
const head = (title, sub, btns = "") =>
  `<div class="top"><div><h1>${esc(title)}</h1><p class="sub">${esc(sub)}</p></div><div class="btns">${btns}</div></div>`;

function tag(m) {
  const s = m.status;
  if (s === "Update available") return '<span class="tag up">Update available</span>';
  if (s === "Up to date") return '<span class="tag ok">Up to date</span>';
  if (s.startsWith("Error")) return `<span class="tag bad" title="${esc(s)}">Check failed</span>`;
  return `<span class="tag">${esc(s === "Installed version unknown" ? "Version unknown" : s)}</span>`;
}

function setupCard() {
  return `<section class="card"><h2>Choose your modded profile</h2>
    <p class="sub" style="margin:0 0 14px">Pick the copy of Among Us that has BepInEx and your mods in it. You only need to do this once.</p>
    <button class="btn pri" data-act="choose-profile">Choose folder…</button></section>`;
}

function modRow(m) {
  return `<div class="row">
    <input type="checkbox" data-act="toggle" data-name="${esc(m.name)}" ${m.enabled ? "checked" : ""} aria-label="${esc(m.name)} enabled">
    <div class="grow"><div class="name${m.enabled ? "" : " off"}">${esc(m.name)}</div><div class="m">${m.repo ? esc(m.repo) : "Local file"}</div></div>
    <div class="w1">${esc(m.installed || "—")}</div>
    <div class="w2">${tag(m)}</div></div>`;
}

function modRowsHtml() {
  const q = search.trim().toLowerCase();
  const list = S.mods.filter((m) => !q || m.name.toLowerCase().includes(q));
  if (list.length) return list.map(modRow).join("");
  return `<div class="row"><div class="grow m">${S.mods.length ? "No mods match your search." : "No mods found in BepInEx\\plugins."}</div></div>`;
}

function viewMods() {
  const p = S.profile;
  const btns = `<button class="btn" data-act="vanilla">Launch vanilla</button><button class="btn pri" data-act="launch">Launch modded profile</button>`;
  let body;
  if (!p.valid) body = setupCard();
  else if (!p.plugins) body = `<section class="card"><h2>No plugins folder yet</h2><p class="sub" style="margin:0">This profile has no BepInEx\\plugins folder. Launch the modded game once so BepInEx creates it, then come back.</p></section>`;
  else {
    const chips = S.presets.map((x) => `<button class="chip${x.active ? " on" : ""}" aria-pressed="${x.active}" data-act="apply-preset" data-name="${esc(x.name)}">${esc(x.name)}</button>`).join("");
    const on = S.mods.filter((m) => m.enabled).length;
    body = `<div class="chips"><span class="m" style="margin-right:6px">Preset</span>${chips}<button class="chip add" data-act="new-preset">+ Save current as preset</button></div>
      <section class="list">
        <div class="list-head"><div style="font-weight:600">${S.mods.length} mods <span class="m" style="font-size:14px;font-weight:400">· ${on} enabled</span></div>
          <input id="search" class="inp search" type="search" aria-label="Search mods" placeholder="Search mods" value="${esc(search)}"></div>
        <div id="modrows">${modRowsHtml()}</div>
        <div class="list-foot"><span class="m">Changes apply the next time you launch.</span>
          <span><button class="lnk" data-act="open-folder" data-which="plugins">Open plugins folder</button><button class="lnk" data-act="go-updates">Check for updates</button></span></div>
      </section>`;
  }
  return head("Mods", "Switch mods on or off.", btns) + body;
}

function presetCard(p) {
  const pills = p.mods.length ? p.mods.map((x) => `<span class="pill">${esc(x.replace(/\.dll$/i, ""))}</span>`).join("") : '<span class="m">No mods enabled</span>';
  return `<section class="card"><div class="card-top"><div><h2>${esc(p.name)}</h2><div class="m">${p.count} mod${p.count === 1 ? "" : "s"}</div></div>${p.active ? '<span class="tag up">Active</span>' : ""}</div>
    <div style="margin:14px 0 6px">${pills}</div>
    <div class="btns" style="margin-top:8px"><button class="btn pri" data-act="apply-launch" data-name="${esc(p.name)}">Apply &amp; launch</button><button class="btn" data-act="apply-preset" data-name="${esc(p.name)}">Apply</button>
    <button class="lnk" data-act="update-preset" data-name="${esc(p.name)}">Update from current</button><button class="lnk del" data-act="delete-preset" data-name="${esc(p.name)}">Delete</button></div></section>`;
}

function viewPresets() {
  const body = S.presets.length ? `<div class="grid">${S.presets.map(presetCard).join("")}</div>`
    : `<section class="card"><h2>No presets yet</h2><p class="sub" style="margin:0">Turn on the mods you want on the Mods screen, then click "+ New preset from current mods".</p></section>`;
  return head("Presets", "Save a set of mods and bring it back with one click.", `<button class="btn pri" data-act="new-preset">+ New preset from current mods</button>`) + body;
}

function updRow(m) {
  const n = esc(m.name);
  let actions = "";
  if (!m.repo) actions = `<button class="lnk" data-act="link" data-name="${n}">Link…</button>`;
  else {
    if (m.status === "Update available" || m.status === "Installed version unknown") actions += `<button class="btn pri" data-act="update-mod" data-name="${n}">Update</button>`;
    if (m.status === "Installed version unknown") actions += `<button class="lnk" data-act="mark" data-name="${n}">Mark current</button>`;
    actions += `<button class="lnk" data-act="link" data-name="${n}">Source…</button>`;
  }
  let ver = m.installed || "—";
  if (m.latest && m.installed && m.latest !== m.installed) ver = `${m.installed} → ${m.latest}`;
  else if (m.latest && !m.installed) ver = `→ ${m.latest}`;
  return `<div class="row"><div class="grow"><div class="name">${n}</div><div class="m">${m.repo ? esc(m.repo) : "Local file"}</div></div>
    <div class="w1">${esc(ver)}</div><div class="w2">${tag(m)}</div><div class="acts">${actions}</div></div>`;
}

function viewUpdates() {
  const btns = `<label class="ck inline"><input type="checkbox" data-opt="includePre" ${includePre ? "checked" : ""}> Include pre-releases</label>
    <button class="btn" data-act="check">Check for updates</button><button class="btn pri" data-act="update-all">Update all available</button>`;
  const rows = S.mods.length ? S.mods.map(updRow).join("") : '<div class="row"><div class="grow m">No mods found in the plugins folder.</div></div>';
  const last = S.bundle.tag ? `Last installed bundle: ${esc(S.bundle.tag)}` : "No bundle installed from here yet.";
  return head("Updates", "Check the GitHub pages your mods came from.", btns) + `<section class="list">${rows}</section>
    <section class="card"><h2>Reinstall a mod bundle</h2>
      <p class="sub" style="margin:0 0 14px">For mods that ship as one full zip (like Town of Us: Mira). Your settings and other mods are kept, and a backup is saved first. ${last}</p>
      <div class="two"><div><label class="m" for="bundleRepo">GitHub repo</label><input id="bundleRepo" class="inp" data-bundle="repo" value="${esc(bundleForm.repo)}" placeholder="owner/repo"></div>
      <div><label class="m" for="bundleFilter">Release file contains</label><input id="bundleFilter" class="inp" data-bundle="filter" value="${esc(bundleForm.filter)}" placeholder="steam"></div></div>
      <label class="ck"><input type="checkbox" data-opt="clearCache" ${clearCache ? "checked" : ""}> Also clear BepInEx cache (rebuilt on next launch)</label>
      <button class="btn pri" data-act="bundle">Download &amp; reinstall…</button></section>`;
}

function viewBackups() {
  const rows = backups.length ? backups.map((b) => `<div class="row"><div class="w1" style="width:160px">${esc(b.when)}</div>
      <div style="width:110px"><span class="tag${b.kind === "bundle" ? " up" : ""}">${b.kind === "bundle" ? "Bundle" : "Mod update"}</span></div>
      <div class="grow">${esc(b.label)}</div><div class="w1" style="width:80px">${esc(b.size)}</div>
      <button class="btn pri" data-act="restore" data-id="${esc(b.id)}">Restore</button><button class="lnk del" data-act="delete-backup" data-id="${esc(b.id)}">Delete</button></div>`).join("")
    : '<div class="row"><div class="grow m">No backups yet. They appear here after your first update or bundle install.</div></div>';
  return head("Backups", "Every update saves what it replaced. Restore rolls it back.", `<button class="btn" data-act="open-folder" data-which="backups">Open backups folder</button>`)
    + `<section class="list">${rows}</section><p class="sub" style="margin:0">Restoring saves your current files to a new backup first, so you can undo it. Close Among Us before restoring.</p>`;
}

function viewSettings() {
  const u = S.ui;
  const ck = (key, label, on) => `<label class="ck"><input type="checkbox" data-set="${key}" ${on ? "checked" : ""}> ${label}</label>`;
  return head("Settings", "Profile, look and about.") + `
    <section class="card"><h2>Modded profile</h2><p class="sub" style="margin:0 0 12px">The copy of Among Us that has BepInEx and your mods.</p>
      <div class="pathrow"><input class="inp" aria-label="Profile folder" value="${esc(S.profile.path)}" readonly placeholder="No profile chosen"><button class="btn" data-act="choose-profile">Change…</button></div></section>
    <section class="card"><h2>Appearance</h2>
      ${ck("bg_enabled", "Animated background", u.bg_enabled)}${ck("paused", "Pause the animation", u.paused)}${ck("crisp", "Crisp pixel look", u.crisp)}
      <div class="setrow"><label for="tint">Tint strength</label><input id="tint" type="range" min="0" max="100" value="${u.tint}" data-set="tint"><span class="m" id="tintVal">${u.tint}%</span></div>
      <div class="btns" style="margin-top:8px"><button class="btn" data-act="choose-bg">Choose a different image or video…</button>${S.background && S.background.custom ? '<button class="btn" data-act="reset-bg">Use the original background</button>' : ""}</div>
      <p class="m" style="margin:10px 0 0">Video files (.mp4, .webm) play without sound. For a GIF, "Pause" shows the plain gray instead.</p></section>
    <section class="card"><div class="top"><div><h2>About</h2><div class="m">Among Us Mod Loader v${esc(S.version)}</div></div>
      <div class="btns"><button class="btn" data-act="open-folder" data-which="settings">Open settings folder</button><button class="btn" data-act="open-folder" data-which="errorlog">Open error log</button></div></div></section>`;
}

const VIEWS = { mods: viewMods, presets: viewPresets, updates: viewUpdates, backups: viewBackups, settings: viewSettings };

function render() {
  if (!S) return;
  $("#main").innerHTML = VIEWS[view]();
  document.querySelectorAll(".nav").forEach((b) => {
    const on = b.dataset.view === view;
    b.classList.toggle("on", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
}

async function show(name) {
  view = name;
  if (name === "backups") { const r = await call("backups_list"); backups = (r && r.items) || []; }
  render();
}

/* ---------- actions ---------- */
function noteResult(r, okMsg) {
  if (!r.ok) return;
  if (r.errors && r.errors.length) toast("Couldn't change some mods (is the game running?): " + r.errors.join("; "), "warn");
  else if (r.missing && r.missing.length) toast("Applied. Not found in the plugins folder: " + r.missing.join(", "), "warn");
  else if (okMsg) toast(okMsg, "ok");
}

const actions = {
  async "retry-boot"() { await boot(); },
  async "choose-profile"() { const r = await act("choose_profile"); if (r.ok && !r.cancelled) toast("Profile set.", "ok"); render(); },
  async launch() { const r = await act("launch_profile"); if (r.ok) toast("Launching Among Us…", "ok"); },
  async vanilla() { const r = await act("launch_vanilla"); if (r.ok) toast("Launching vanilla Among Us through Steam…", "ok"); },
  async "open-folder"(el) { await act("open_folder", el.dataset.which); },
  async "go-updates"() { await show("updates"); },

  async toggle(el) { const r = await call("set_mod", el.dataset.name, el.checked); if (!r.ok) toast(r.error, "bad"); render(); },

  async "apply-preset"(el) { const r = await act("apply_preset", el.dataset.name, false); noteResult(r, `Preset "${el.dataset.name}" applied.`); render(); },
  async "apply-launch"(el) {
    const r = await act("apply_preset", el.dataset.name, true);
    noteResult(r, `Preset "${el.dataset.name}" applied. Launching…`); render();
  },
  async "new-preset"() {
    const f = await ask({ title: "Save preset", body: '<p class="sub" style="margin:0">Saves the mods that are switched on right now.</p>', ok: "Save", fields: [{ id: "name", label: "Preset name", placeholder: "Town of Us only" }] });
    if (!f || !f.name.trim()) return;
    let r = await act("save_preset", f.name, false);
    if (r.exists && await ask({ title: "Replace preset?", body: `<p>A preset named "${esc(f.name.trim())}" already exists. Replace it?</p>`, ok: "Replace" })) r = await act("save_preset", f.name, true);
    if (r.ok) toast("Preset saved.", "ok");
    render();
  },
  async "update-preset"(el) {
    if (!await ask({ title: "Update preset", body: `<p>Replace "${esc(el.dataset.name)}" with the mods switched on now?</p>`, ok: "Update" })) return;
    const r = await act("update_preset", el.dataset.name); if (r.ok) toast("Preset updated.", "ok"); render();
  },
  async "delete-preset"(el) {
    if (!await ask({ title: "Delete preset", body: `<p>Delete "${esc(el.dataset.name)}"? Your mod files aren't touched.</p>`, ok: "Delete", danger: true })) return;
    await act("delete_preset", el.dataset.name); render();
  },

  async check() {
    const r = await act("check_updates", includePre);
    if (r.ok) toast(r.count ? `${r.count} update${r.count === 1 ? "" : "s"} available.` : "Everything is up to date.", "ok");
    render();
  },
  async link(el) {
    const m = S.mods.find((x) => x.name === el.dataset.name) || {};
    const f = await ask({ title: "Update source for " + el.dataset.name, ok: "Save",
      body: '<p class="sub" style="margin:0">Where is this mod released on GitHub?</p>',
      fields: [{ id: "repo", label: "GitHub repo (owner/repo, or paste the web address)", value: m.repo || "" },
               { id: "asset", label: "Release file name (optional, only if the release has several downloads)", value: m.asset || "" }] });
    if (!f || !f.repo.trim()) return;
    await act("set_source", el.dataset.name, f.repo, f.asset); render();
  },
  async mark(el) { const r = await act("mark_up_to_date", [el.dataset.name]); if (!r.ok) return; render(); },
  async "update-mod"(el) { await runUpdates([el.dataset.name]); },
  async "update-all"() {
    const names = S.mods.filter((m) => m.status === "Update available").map((m) => m.name);
    if (!names.length) { toast("No mods with a known older version. Use Check for updates first.", "warn"); return; }
    await runUpdates(names);
  },
  async bundle() {
    const r = await act("bundle_prepare", bundleForm.repo, bundleForm.filter, includePre);
    if (!r.ok) return;
    const s = r.summary;
    const lines = [`Release: ${s.tag} (installed: ${s.installed || "unknown"})`, `File: ${s.file}`, `${s.write} files will be written into your profile.`];
    if (s.stale) lines.push(`${s.stale} leftover file(s) from the previous bundle version will be removed.`);
    else if (s.first) lines.push("This is the first bundle install here, so no old files will be removed.");
    if (s.kept_config) lines.push("Your existing settings in BepInEx\\config are kept.");
    let extra = "";
    if (s.others.length) extra = `<p style="margin:14px 0 0">These mods aren't part of the bundle and will be left alone:</p>${bullets(s.others.concat(s.others_more ? [`…and ${s.others_more} more`] : []))}`;
    const yes = await ask({ title: "Reinstall this bundle?", ok: "Reinstall",
      body: bullets(lines) + extra + '<p class="m" style="margin:14px 0 0">Everything replaced or removed is saved to a backup first. Close Among Us before continuing. Only continue for repos you trust.</p>' });
    if (!yes) { await call("bundle_cancel"); return; }
    const done = await act("bundle_commit", clearCache);
    if (done.ok) toast(`Bundle ${s.tag} installed (${done.written} files). The first launch can take a few minutes.`, "ok");
    render();
  },

  async restore(el) {
    const p = await act("restore_preview", el.dataset.id);
    if (!p.ok) return;
    const yes = await ask({ title: "Restore this backup?", ok: "Restore",
      body: `<p style="margin:0">${esc(p.kind === "mod" ? p.label : "Bundle backup")} from ${esc(p.when)}</p>${bullets(p.lines)}<p class="m" style="margin:12px 0 0">Close Among Us before continuing.</p>` });
    if (!yes) return;
    const r = await act("restore_do", el.dataset.id);
    if (r.ok) toast(r.found === false ? "Restored (that mod wasn't in the plugins folder, so it went to the folder's top level)." : "Restored.", "ok");
    const l = await call("backups_list"); backups = (l && l.items) || []; render();
  },
  async "delete-backup"(el) {
    if (!await ask({ title: "Delete backup", body: "<p>Permanently delete this backup?</p>", ok: "Delete", danger: true })) return;
    await act("backup_delete", el.dataset.id);
    const l = await call("backups_list"); backups = (l && l.items) || []; render();
  },

  async "choose-bg"() { const r = await act("choose_background"); if (r.ok && !r.cancelled) toast("Background changed.", "ok"); render(); },
  async "reset-bg"() { await act("reset_background"); render(); },
};

async function runUpdates(names) {
  const rows = names.map((n) => { const m = S.mods.find((x) => x.name === n) || {}; return `${n}: ${m.installed || "?"} → ${m.latest || "?"} (${m.repo || ""})`; });
  const yes = await ask({ title: names.length === 1 ? "Update this mod?" : "Update these mods?", ok: "Update",
    body: bullets(rows) + '<p class="m" style="margin:14px 0 0">This downloads files from GitHub and replaces the mod .dll files (the old copies are backed up). Close Among Us first, and only continue for repos you trust.</p>' });
  if (!yes) return;
  const r = await act("update_mods", names);
  if (r.ok) {
    const bad = r.results.filter((x) => !x.ok), good = r.results.filter((x) => x.ok);
    if (good.length) toast("Updated: " + good.map((x) => `${x.name} → ${x.tag}`).join(", "), "ok");
    if (bad.length) toast("Not updated: " + bad.map((x) => `${x.name} (${x.error})`).join("; "), "bad");
  }
  render();
}

/* ---------- events ---------- */
async function onClick(e) {
  const nav = e.target.closest("[data-view]");
  if (nav) { await show(nav.dataset.view); return; }
  const el = e.target.closest("[data-act]");
  if (!el || el.type === "checkbox") return;
  const fn = actions[el.dataset.act];
  if (fn) await fn(el);
}

async function onChange(e) {
  const el = e.target;
  if (el.dataset.act === "toggle") { await actions.toggle(el); return; }
  if (el.dataset.opt === "includePre") { includePre = el.checked; return; }
  if (el.dataset.opt === "clearCache") { clearCache = el.checked; return; }
  const key = el.dataset.set;
  if (!key) return;
  const value = key === "tint" ? Number(el.value) : el.checked;
  const r = await call("set_ui", key, value);
  if (!r.ok) toast(r.error, "bad");
  if (key !== "tint") render();
}

function onInput(e) {
  const el = e.target;
  if (el.id === "search") { search = el.value; $("#modrows").innerHTML = modRowsHtml(); }
  else if (el.dataset.bundle) bundleForm[el.dataset.bundle] = el.value;
  else if (el.dataset.set === "tint") {
    document.documentElement.style.setProperty("--tint", (Number(el.value) / 100).toFixed(2));
    $("#tintVal").textContent = el.value + "%";
  }
}

function bridgeInfo() {
  const w = window, pw = w.pywebview;
  return `connection: ${w.chrome && w.chrome.webview ? "yes" : "no"}, pywebview: ${pw ? "yes" : "no"}, functions: ${pw && pw.api ? Object.keys(pw.api).length : 0}, ready signal: ${bridgeReady ? "yes" : "no"}`;
}

// pywebview connects the page to Python a moment AFTER the page loads, so we wait for it and retry
// (a call made too early fails; the old version gave up on the first failure).
async function boot() {
  if (started) return;
  started = true;
  $("#main").innerHTML = '<section class="card"><h2>Starting…</h2><p class="sub" style="margin:0">Connecting to the program.</p></section>';
  let last = "";
  for (let i = 0; i < bootConfig.tries && !S; i++) {
    const api = window.pywebview && window.pywebview.api;
    if ((bridgeReady || i >= bootConfig.fallbackAfter) && api && typeof api.get_state === "function") {
      const r = await call("get_state");
      if (r.ok && S) break;
      last = r.error || "";
    }
    await sleep(bootConfig.delay);
  }
  if (!S) {
    started = false;
    $("#main").innerHTML = `<section class="card"><h2>Couldn't start</h2><p class="sub">${esc(last || "The program didn't answer.")}</p>
      <p class="m" style="margin:0 0 14px">${esc(bridgeInfo())}</p><button class="btn pri" data-act="retry-boot">Try again</button></section>`;
    return;
  }
  if (S.bundle.repo) bundleForm = { repo: S.bundle.repo, filter: S.bundle.filter || "steam" };
  render();
}

if (typeof window !== "undefined" && typeof document !== "undefined" && window.addEventListener && document.addEventListener) {
  document.addEventListener("click", onClick);
  document.addEventListener("change", onChange);
  document.addEventListener("input", onInput);
  window.addEventListener("pywebviewready", () => { bridgeReady = true; boot(); });
  document.addEventListener("DOMContentLoaded", () => {
    const cancel = $("#dlgCancel");
    if (cancel) cancel.addEventListener("click", () => $("#dlg").close("cancel"));
    boot();   // waits for the connection by itself, so it is safe to start early
  });
}

if (typeof module !== "undefined") {
  module.exports = { VIEWS, setState: (s) => { S = s; }, getState: () => S, setBackups: (b) => { backups = b; }, esc, modRowsHtml, tag,
  boot, bootConfig, setReady: (v) => { bridgeReady = v; }, isStarted: () => started, reset: () => { started = false; } };
}
})();
