"use strict";
// Conversații: every Claude Code conversation, by recency or by folder; a click opens it in Terminal.
// The token comes in the URL fragment and leaves the address at once; every call carries it in X-Token.
// Titles and folders are written with textContent only: they come from transcripts and are not trusted.

const TOKEN = location.hash.slice(1);
history.replaceState(null, "", location.pathname);

const SHOWN_PER_GROUP = 6;
const MONTHS = ["ian.", "feb.", "mar.", "apr.", "mai", "iun.", "iul.", "aug.", "sept.", "oct.", "nov.", "dec."];
const $ = (id) => document.getElementById(id);

let all = [];             // conversations from the last scan, newest first
let view = "recent";
let selectedFolder = null;
const expanded = new Set(); // folders whose whole list is shown in Recente

async function api(path, body) {
  const init = { method: body === undefined ? "GET" : "POST", headers: { "X-Token": TOKEN } };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch(path, init);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function say(text, isError = false) {
  const s = $("status");
  s.textContent = text;
  s.classList.toggle("error", isError);
}

function when(stamp) {
  const delta = Date.now() / 1000 - stamp;
  if (delta < 60) return "acum";
  if (delta < 3600) return `acum ${Math.floor(delta / 60)} min`;
  if (delta < 86400) return `acum ${Math.floor(delta / 3600)} h`;
  if (delta < 2 * 86400) return "ieri";
  if (delta < 7 * 86400) return `acum ${Math.floor(delta / 86400)} zile`;
  const d = new Date(stamp * 1000);
  const day = `${d.getDate()} ${MONTHS[d.getMonth()]}`;
  return d.getFullYear() === new Date().getFullYear() ? day : `${day} ${d.getFullYear()}`;
}

function matches(c, q) {
  return !q || c.title.toLowerCase().includes(q) || c.folder.toLowerCase().includes(q);
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function row(c) {
  const b = el("button", "row");
  b.type = "button";
  b.append(el("span", "title", c.title));
  if (c.live) {
    b.disabled = true;
    b.title = "Rulează deja într-o fereastră";
    b.append(el("span", "live", "rulează"));
  } else {
    b.title = `Deschide în Terminal (${c.folder})`;
    b.addEventListener("click", () => resume(c));
  }
  b.append(el("span", "when", when(c.modified)));
  return b;
}

function groups(list) {
  const byCwd = new Map();
  for (const c of list) {
    if (!byCwd.has(c.cwd)) byCwd.set(c.cwd, { cwd: c.cwd, folder: c.folder, project: c.project, items: [] });
    byCwd.get(c.cwd).items.push(c);
  }
  return [...byCwd.values()]; // list is newest first, so groups come out by their newest conversation
}

function renderRecent(q) {
  const box = $("recent");
  box.replaceChildren();
  const list = all.filter((c) => matches(c, q));
  if (!list.length) {
    box.append(el("p", "empty", all.length ? "Nicio conversație nu se potrivește." : "Nicio conversație încă."));
    return;
  }
  for (const g of groups(list)) {
    const sec = el("section", "group");
    const head = el("div", "group-head");
    head.append(el("h2", null, g.project), el("p", "path", g.folder === g.project ? "" : g.folder));
    const nb = el("button", null, "Nouă aici");
    nb.type = "button";
    nb.title = `Conversație nouă în ${g.folder}`;
    nb.addEventListener("click", () => startNew(g.cwd, g.folder));
    head.append(nb);
    const rows = el("div", "rows");
    const open = expanded.has(g.cwd) || q;
    const shown = open ? g.items : g.items.slice(0, SHOWN_PER_GROUP);
    rows.append(...shown.map(row));
    if (shown.length < g.items.length) {
      const more = el("button", "more", `Arată toate (${g.items.length})`);
      more.type = "button";
      more.addEventListener("click", () => { expanded.add(g.cwd); render(); });
      rows.append(more);
    }
    sec.append(head, rows);
    box.append(sec);
  }
}

function renderFolders(q) {
  const nav = $("folder-list");
  nav.replaceChildren();
  const folders = groups(all).sort((a, b) => a.folder.localeCompare(b.folder, "ro"));
  const visible = folders.filter((g) => !q || g.folder.toLowerCase().includes(q) || g.items.some((c) => matches(c, q)));
  if (selectedFolder === null && visible.length) selectedFolder = visible[0].cwd;
  for (const g of visible) {
    // a sub-agent's worktree (<project>/.claude/worktrees/agent-…) sits under its project, indented
    const b = el("button", g.folder.includes("/.claude/worktrees/") ? "folder sub" : "folder");
    b.type = "button";
    if (g.cwd === selectedFolder) b.setAttribute("aria-current", "true");
    const name = el("span", "name");
    name.append(el("span", null, g.project), el("span", "count", String(g.items.length)));
    b.append(name, el("span", "path", g.folder === g.project ? "" : g.folder));
    b.addEventListener("click", () => { selectedFolder = g.cwd; render(); });
    nav.append(b);
  }
  if (!visible.length) nav.append(el("p", "empty", "Niciun dosar nu se potrivește."));

  const g = folders.find((x) => x.cwd === selectedFolder);
  const rows = $("folder-convs");
  rows.replaceChildren();
  $("new-here").disabled = !g;
  if (!g) {
    $("folder-name").textContent = "Alege un dosar";
    $("folder-path").textContent = "";
    return;
  }
  $("folder-name").textContent = g.project;
  $("folder-path").textContent = g.folder === g.project ? "" : g.folder;
  const items = g.items.filter((c) => matches(c, q) || g.folder.toLowerCase().includes(q));
  rows.append(...items.map(row));
  if (!items.length) rows.append(el("p", "empty", "Nicio conversație nu se potrivește."));
}

function render() {
  const q = $("q").value.trim().toLowerCase();
  if (view === "recent") renderRecent(q);
  else renderFolders(q);
}

async function load() {
  try {
    all = (await api("/api/conversations")).conversations;
    render();
    say(`${all.length} conversații`);
  } catch (e) {
    say(`Lista nu s-a putut încărca: ${e.message}`, true);
  }
}

async function resume(c) {
  try {
    await api("/api/resume", { id: c.id });
    say(`Deschis în Terminal: ${c.title}`);
    setTimeout(load, 2500); // by then it runs, and shows as such
  } catch (e) {
    say(e.message, true);
    load();
  }
}

async function startNew(cwd, shown) {
  try {
    await api("/api/new", { cwd });
    say(`Conversație nouă în Terminal: ${shown}`);
    setTimeout(load, 2500);
  } catch (e) {
    say(e.message, true);
  }
}

async function otherFolder() {
  try {
    say("Alege dosarul în fereastra care s-a deschis…");
    const { path } = await api("/api/choose-folder", {});
    if (path === null) { say(""); return; }
    await startNew(path, path);
  } catch (e) {
    say(e.message, true);
  }
}

for (const tab of document.querySelectorAll(".tabs button")) {
  tab.addEventListener("click", () => {
    view = tab.dataset.view;
    for (const t of document.querySelectorAll(".tabs button")) t.setAttribute("aria-selected", String(t === tab));
    $("recent").hidden = view !== "recent";
    $("folders").hidden = view !== "folders";
    render();
  });
}
$("q").addEventListener("input", render);
$("reload").addEventListener("click", load);
$("other-folder").addEventListener("click", otherFolder);
$("new-here").addEventListener("click", () => {
  const g = groups(all).find((x) => x.cwd === selectedFolder);
  if (g) startNew(g.cwd, g.folder);
});
window.addEventListener("focus", load); // back in the window: the list may have changed
load();
