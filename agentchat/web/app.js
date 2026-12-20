"use strict";
/* ============================================================ utils */
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const h = (html) => { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; };
const store = {
  get(k, d) { try { const v = localStorage.getItem("agentchat:" + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("agentchat:" + k, JSON.stringify(v)); } catch {} },
};
const uiLanguage = document.documentElement.lang;
const languageDraftKey = () => "agentchat:language-draft:" + location.hash;
const languageMenu = $("#language");
languageMenu.value = uiLanguage;
languageMenu.addEventListener("change", () => {
  const next = languageMenu.value;
  if (next === uiLanguage) return;
  const message = $("#msg");
  if (message) sessionStorage.setItem(languageDraftKey(), message.value);
  document.cookie = "agentchat_locale=" + next + "; Path=/; Max-Age=31536000; SameSite=Strict";
  location.reload();
});
function toast(msg, ms = 2600, action = null) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.toggle("has-action", Boolean(action));
  if (action) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = action.label;
    button.onclick = async () => {
      button.disabled = true;
      try { await action.run(); }
      catch (e) { toast(e.message); }
    };
    t.append(button);
  }
  t.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove("show"), ms);
}
async function api(path, body, signal) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-Agentchat": "1" }, body: JSON.stringify(body) };
  const r = await fetch("/api/" + path, { ...opt, signal });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) {
    const error = new Error(j.error || r.statusText);
    error.code = j.code;
    throw error;
  }
  return j;
}

// In-app replacement for window.confirm(): same look as the other dialogs, centered, no "<host> says" header.
// Destructive actions get a red button and start with focus on Cancel, so a stray Enter never deletes.
function askConfirm({ title, desc = "", okText = "确定", danger = false }) {
  return new Promise(resolve => {
    const dlg = $("#dlg-confirm"), ok = $("#dlg-confirm-ok"), cancel = $("#dlg-confirm-cancel");
    $("#dlg-confirm-title").textContent = title;
    const d = $("#dlg-confirm-desc");
    d.textContent = desc;
    d.style.display = desc ? "" : "none";
    ok.textContent = okText;
    ok.className = "btn " + (danger ? "danger-solid" : "primary");
    const finish = v => { dlg.onclose = null; if (dlg.open) dlg.close(); resolve(v); };
    cancel.onclick = () => finish(false);
    $("#form-confirm").onsubmit = e => { e.preventDefault(); finish(true); };
    dlg.onclose = () => resolve(false);
    dlg.showModal();
    (danger ? cancel : ok).focus();
  });
}

function askInput({ title, desc = "", value = "", multiline = false, maxLen = 0, placeholder = "", okText = "保存" }) {
  return new Promise(resolve => {
    const dlg = $("#dlg-input"), slot = $("#dlg-input-slot");
    $("#dlg-input-title").textContent = title;
    const descEl = $("#dlg-input-desc");
    descEl.textContent = desc;
    descEl.style.display = desc ? "" : "none";
    $("#dlg-input-ok").textContent = okText;
    slot.innerHTML = multiline
      ? `<div class="field"><textarea class="inp" id="dlg-val" rows="6" ${maxLen ? `maxlength="${maxLen}"` : ""} placeholder="${esc(placeholder)}" style="line-height:1.55;resize:vertical">${esc(value)}</textarea>${maxLen ? `<div class="faint" id="dlg-cnt" style="text-align:right;">0 / ${maxLen}</div>` : ""}</div>`
      : `<div class="field"><input class="inp" id="dlg-val" value="${esc(value)}" ${maxLen ? `maxlength="${maxLen}"` : ""} placeholder="${esc(placeholder)}" autocomplete="off"></div>`;
    const inp = $("#dlg-val", slot), cnt = $("#dlg-cnt", slot);
    const upd = () => { if (cnt) cnt.textContent = `${inp.value.length} / ${maxLen}`; };
    if (cnt) { inp.addEventListener("input", upd); upd(); }
    const finish = val => { dlg.onclose = null; if (dlg.open) dlg.close(); resolve(val); };
    $("#dlg-input-cancel").onclick = () => finish(null);
    $("#form-input").onsubmit = e => { e.preventDefault(); finish(inp.value); };
    dlg.onclose = () => resolve(null);
    dlg.showModal();
    inp.focus();
    if (!multiline) inp.select();
  });
}
window.askInput = askInput;

function ago(iso) {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "刚刚";
  if (s < 3600) return Math.floor(s / 60) + " 分钟前";
  if (s < 86400) return Math.floor(s / 3600) + " 小时前";
  if (s < 86400 * 7) return Math.floor(s / 86400) + " 天前";
  return new Date(iso).toLocaleDateString(uiLanguage);
}
const clock = iso => iso ? new Date(iso).toLocaleTimeString(uiLanguage, { hour: "2-digit", minute: "2-digit" }) : "";
const STATUS = {
  new: "未开始", starting: "启动中", running: "运行中", waiting: "等你确认", sleeping: "循环等待中", done: "已完成",
  paused_user: "已暂停", paused_max_rounds: "达到打回上限", paused_error: "出错暂停", paused_rejected: "被打回",
  stopped: "已停止", aborted: "已中止", idle: "就绪",
};
const KIND = { planner: "策划", executor: "执行", reviewer: "审核", generic: "成员", chat: "成员 · 可改代码", chat_ro: "成员 · 只读" };
const CLI_LABEL = { claude: "Claude Code", codex: "Codex", agy: "Antigravity", api: "API / Ollama" };
const LIVE = new Set(["running", "starting", "waiting", "sleeping"]);
const ICON = {
unlist: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/><path d="M9.5 13h5"/></svg>',
  pin: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M12 17v5"/><path d="M9 10.8V4h6v6.8l3 3.2v2H6v-2Z"/></svg>',
  plus: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14"/></svg>',
  chev: '<svg width="16" height="16" class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m6 9 6 6 6-6"/></svg>',
  folder: '<svg width="16" height="16" class="folder-ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>',
  trash: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5"/></svg>',
  archive: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="5" rx="1.5"/><path d="M5 9v9a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9M10 13h4"/></svg>',
  send: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M12 19V5M5 12l7-7 7 7"/></svg>',
  mic: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>',
  stop: '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>',
  pause: '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>',
  play: '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M7 5v14l12-7Z"/></svg>',
  loop: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17 2l4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14M7 22l-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/></svg>',
  target: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/></svg>',
  team: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7M21.5 20a6.5 6.5 0 0 0-4-6"/></svg>',
  step: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M5 4v16M19 12 9 5v14Z"/></svg>',
  menu: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 6h16M4 12h16M4 18h16"/></svg>',
  sidebar: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9 4v16"/></svg>',
  edit: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>',
  chat: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z"/></svg>',
  diff: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M12 3v14M5 10h14M5 20h14"/></svg>',
  trace: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M3 12h4l3-8 4 16 3-8h4"/></svg>',
  log: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
  book: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2Z"/></svg>',
};

/* ---------- copy helper + delegated code copy */
async function copyText(text, label = "已复制到剪贴板") {
  try {
    await navigator.clipboard.writeText(text);
    toast(label, 1800);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.append(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast(label, 1800);
  }
}
document.addEventListener("click", e => {
  const b = e.target.closest && e.target.closest(".code-copy");
  if (!b) return;
  const code = b.closest(".code-box")?.querySelector("code");
  if (code) {
    copyText(code.textContent, "代码已复制");
    const old = b.textContent;
    b.textContent = "已复制 ✓";
    setTimeout(() => { b.textContent = old; }, 1400);
  }
});

/* ---------- markdown */
function inline(s) {
  return s
    .replace(/`([^`]+)`/g, (_, c) => "<code>" + c + "</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
}
function md(src) {
  const lines = esc(src || "").split("\n");
  let out = "", i = 0;
  while (i < lines.length) {
    let l = lines[i];
    const fence = l.match(/^\s*```([\w+-]*)/);
    if (fence) {
      const lang = fence[1] || "";
      const buf = []; i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) buf.push(lines[i++]);
      i++;
      out += lang === "diff"
        ? diffHtml(buf.join("\n"), true)
        : `<div class="code-box"><div class="code-head"><span>${lang || "code"}</span><button type="button" class="code-copy">复制</button></div><pre><code>${buf.join("\n")}</code></pre></div>`;
      continue;
    }
    if (/^\s*$/.test(l)) { i++; continue; }
    let m;
    if ((m = l.match(/^(#{1,4})\s+(.*)/))) { out += `<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`; i++; continue; }
    if (/^\s*([-*+]|\d+[.)])\s+/.test(l)) {
      const ordered = /^\s*\d/.test(l); const items = [];
      while (i < lines.length && /^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) {
        let item = lines[i].replace(/^\s*([-*+]|\d+[.)])\s+/, ""); i++;
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^\s*([-*+]|\d+[.)])\s+/.test(lines[i]) && !/^\s*```/.test(lines[i])) item += " " + lines[i++].trim();
        items.push("<li>" + inline(item) + "</li>");
      }
      out += (ordered ? "<ol>" : "<ul>") + items.join("") + (ordered ? "</ol>" : "</ul>"); continue;
    }
    if (/^&gt;\s?/.test(l)) {
      const buf = []; while (i < lines.length && /^&gt;\s?/.test(lines[i])) buf.push(lines[i++].replace(/^&gt;\s?/, ""));
      out += "<blockquote>" + inline(buf.join("<br>")) + "</blockquote>"; continue;
    }
    if (/^\s*\|.*\|\s*$/.test(l)) {
      const rows = []; while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(lines[i++]);
      out += "<table>" + rows.filter(r => !/^\s*\|[\s:|-]+\|\s*$/.test(r)).map((r, k) =>
        "<tr>" + r.trim().slice(1, -1).split("|").map(c => (k ? "<td>" : "<th>") + inline(c.trim()) + (k ? "</td>" : "</th>")).join("") + "</tr>").join("") + "</table>";
      continue;
    }
    const buf = [l]; i++;
    while (i < lines.length && lines[i].trim() && !/^\s*(```|#{1,4}\s|[-*+]\s|\d+[.)]\s|&gt;|\|)/.test(lines[i])) buf.push(lines[i++]);
    out += "<p>" + inline(buf.join("<br>")) + "</p>";
  }
  return out;
}
function diffHtml(text, escaped = false) {
  const t = escaped ? text : esc(text);
  return '<pre class="diff">' + t.split("\n").map(l => {
    let c = "";
    if (/^(diff --git|index |\+\+\+ |--- )/.test(l)) c = "f";
    else if (l.startsWith("@@")) c = "h";
    else if (l.startsWith("+")) c = "a";
    else if (l.startsWith("-")) c = "d";
    return `<div class="${c}">${l || " "}</div>`;
  }).join("") + "</pre>";
}

/* ============================================================ state */
const S = {
  tree: { projects: [] }, info: {}, route: null,
  showArchived: store.get("showArchived", false), closed: store.get("closed", {}),
  sess: null, lastId: 0, tab: "chat", poll: null, records: [],
};

const isChat = () => !!(S.sess && S.sess.settings && S.sess.settings.mode === "chat");
function members() {
  if (isChat()) return S.sess.settings.members.map((m, idx) => ({ ...m, idx, kind: m.can_edit ? "chat" : "chat_ro" }));
  const info = S.route && S.info[S.route.pid];
  return info ? info.agents : [];
}
function agentOf(name) { return members().find(a => a.name === name) || null; }
function avatar(role, lg) {
  const txt = role === "user" ? "你" : role === "harness" ? "H" : (role[0] || "?").toUpperCase();
  return `<span class="av${lg ? " lg" : ""}" style="background:var(--surface-3)">${esc(txt)}</span>`;
}
function cliChip(cli, model) {
  if (!cli) return "";
  const cls = cli === "claude" || cli === "codex" || cli === "agy" ? ` cli-${cli}` : "";
  const label = CLI_LABEL[cli] || cli;
  return `<span class="chip${cls}">${esc(label)}${model ? " · " + esc(model) : ""}</span>`;
}
function proj(pid) { return S.tree.projects.find(p => p.id === pid); }

/* Check if text contains explicit inline @mentions */
function inlineMentionsIn(text, memList) {
  if (!text) return [];
  if (/(?<![a-zA-Z0-9_.])@(all|everyone|\u6240\u6709\u4eba|\u5927\u5bb6)(?![A-Za-z0-9_-])/i.test(text)) return ["all"];
  const found = [];
  for (const m of memList) {
    if (!m.name) continue;
    const re = new RegExp(`(?<![a-zA-Z0-9_.])@${m.name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![A-Za-z0-9_-])`, "i");
    const hit = re.exec(text);
    if (hit) found.push([hit.index, m.name]);
  }
  return found.sort((a, b) => a[0] - b[0]).map(x => x[1]);
}

function defaultStickyTargets(memList) {
  const reg = memList.filter(m => m.name && !m.explicit_only).map(m => m.name);
  return reg.length ? [reg[0]] : (memList[0] ? [memList[0].name] : []);
}

/* ============================================================ member quick-edit modal */
function openMemberDialog({ member, allMembers, modelsByCli, isNew = false, focusModel = false, onSave, onRemove }) {
  const dlg = $("#dlg-member");
  const cur = {
    name: member?.name || "",
    cli: member?.cli || "codex",
    model: member?.model || "",
    can_edit: member?.can_edit ?? true,
    web_search: member?.web_search ?? true,
    explicit_only: member?.explicit_only ?? false,
    api_base: member?.api_base || "",
    api_key_env: member?.api_key_env || "",
  };
  $("#dlg-mem-title").textContent = isNew ? "添加群聊成员" : `配置成员 @${cur.name}`;
  const nm = $("#dm-name"), cli = $("#dm-cli"), msel = $("#dm-model-sel"), minp = $("#dm-model");
  const ed = $("#dm-edit"), web = $("#dm-web"), exp = $("#dm-explicit"), rm = $("#dm-remove");
  const apiBox = $("#dm-api-fields"), apiBase = $("#dm-api-base"), apiKeyEnv = $("#dm-api-key-env");
  nm.value = cur.name;
  cli.value = cur.cli;
  minp.value = cur.model;
  ed.checked = cur.can_edit;
  web.checked = cur.web_search;
  exp.checked = cur.explicit_only;
  apiBase.value = cur.api_base;
  apiKeyEnv.value = cur.api_key_env;
  rm.style.display = !onRemove || isNew || allMembers.length <= 1 ? "none" : "";

  const syncModels = () => {
    const list = modelsByCli[cli.value] || [];
    msel.innerHTML = `<option value="">默认 (CLI 自选)</option>` +
      list.map(x => `<option value="${esc(x)}">${esc(x)}</option>`).join("") +
      `<option value="__custom">右侧输入自定义…</option>`;
    msel.value = list.includes(minp.value) ? minp.value : (minp.value ? "__custom" : "");
    const isApi = cli.value === "api";
    apiBox.style.display = isApi ? "" : "none";
    ed.disabled = isApi;
    if (isApi) ed.checked = false;
  };
  syncModels();
  cli.onchange = () => { minp.value = ""; syncModels(); };
  msel.onchange = () => { if (msel.value !== "__custom") minp.value = msel.value; else minp.focus(); };
  minp.oninput = () => {
    const list = modelsByCli[cli.value] || [];
    msel.value = !minp.value ? "" : (list.includes(minp.value) ? minp.value : "__custom");
  };
  $("#dm-cancel").onclick = () => dlg.close();
  rm.onclick = async () => { dlg.close(); if (onRemove) await onRemove(); };
  $("#form-member").onsubmit = async e => {
    e.preventDefault();
    const nameVal = nm.value.trim();
    if (!/^[A-Za-z][A-Za-z0-9_-]{0,23}$/.test(nameVal)) {
      return toast("成员名需以英文字母开头，仅限字母、数字、_ 或 -");
    }
    const dup = allMembers.some(m => m !== member && m.name.toLowerCase() === nameVal.toLowerCase());
    if (dup) return toast("该成员名已存在");
    const updated = {
      name: nameVal,
      cli: cli.value,
      model: minp.value.trim(),
      can_edit: cli.value === "api" ? false : ed.checked,
      web_search: web.checked,
      explicit_only: exp.checked,
      ...(cli.value === "api" && apiBase.value.trim() ? { api_base: apiBase.value.trim() } : {}),
      ...(cli.value === "api" && apiKeyEnv.value.trim() ? { api_key_env: apiKeyEnv.value.trim() } : {}),
    };
    const save = $("#dm-save");
    save.disabled = true;
    try {
      await onSave(updated);
      dlg.close();
    } catch (e) {
      toast(e.message, 5000);
    } finally {
      save.disabled = false;
    }
  };
  dlg.showModal();
  if (isNew) nm.focus();
  if (focusModel) msel.focus();
}

/* ============================================================ routing */
function parseRoute() {
  const p = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  if (p[0] === "s" && p[1] && p[2]) return { view: "session", pid: p[1], sid: p[2] };
  if (p[0] === "new") return { view: "new", pid: p[1] || null };
  return { view: "new", pid: null };
}
function go(hash) { if (location.hash === hash) render(); else location.hash = hash; }
window.addEventListener("hashchange", render);

/* ============================================================ sidebar */
async function loadTree(force = true) {
  let t;
  try { t = await api("tree"); } catch (e) { toast(e.message); return; }
  const sig = JSON.stringify(t.projects.map(p => [p.id, p.name, p.pinned, p.error, p.sessions.map(s => [s.id, s.title, s.status, s.pinned, s.archived])]));
  S.tree = t;
  if (force || sig !== S.treeSig) renderNav();
  S.treeSig = sig;
}
// Take a project off the list. Nothing on disk changes; Undo adds it back from its config file.
async function removeProject(p) {
  if (!await askConfirm({ title: "从列表移除这个项目？", okText: "移除",
    desc: `「${p.name}」\n` + "只是不再显示在侧栏。磁盘上的文件夹和聊天记录都会保留，以后可以重新添加回来。" })) return;
  try { await api(`projects/${p.id}`, { remove: true }); } catch (e) { return toast(e.message); }
  if (store.get("lastProject") === p.id) store.set("lastProject", null);
  if (S.route?.pid === p.id) { stopPolling(); go("#/new"); }
  await loadTree();
  toast("已从列表移除", 12000, {
    label: "撤销",
    run: async () => {
      try {
        const back = await api("projects", { path: p.config, name: p.name });
        if (p.pinned) await api(`projects/${back.id}`, { pinned: true });
        await loadTree();
        toast("已恢复", 1800);
      } catch (e) { toast(e.message, 5000); }
    },
  });
}

async function deleteChat(projectId, sessionId, button) {
  const title = S.tree?.projects?.find(p => p.id === projectId)?.sessions.find(x => x.id === sessionId)?.title || "";
  if (!await askConfirm({ title: "删除这个会话？", danger: true, okText: "删除",
    desc: (title ? `「${title.slice(0, 40)}${title.length > 40 ? "…" : ""}」\n` : "") + "只删除聊天记录，项目里的代码和文件不受影响。删除后 12 秒内可以撤销。" })) return;
  button.disabled = true;
  const path = "projects/" + encodeURIComponent(projectId) + "/sessions/" + encodeURIComponent(sessionId);
  try {
    await api(path + "/delete", {});
    const current = S.route;
    if (current?.pid === projectId && current.sid === sessionId) {
      stopPolling();
      go("#/new/" + encodeURIComponent(projectId));
    }
    await loadTree();
    toast("会话已删除", 12000, {
      label: "撤销",
      run: async () => {
        await api(path + "/restore-deleted", {});
        await loadTree();
        toast("会话已恢复");
      },
    });
  } catch (e) {
    button.disabled = false;
    toast(e.message, 5000);
  }
}
function deleteChatButton(sessionId, live, attrs) {
  if (sessionId === "_main") return "";
  const label = "删除会话";
  const tooltip = live ? "请先停止会话再删除" : label;
  return '<button type="button" class="icon-btn" ' + attrs + ' aria-label="' + label +
    '" title="' + tooltip + '"' + (live ? ' disabled' : '') + '>' + ICON.trash + '</button>';
}
function sessRow(p, s, showProject) {
  const active = S.route && S.route.view === "session" && S.route.sid === s.id && S.route.pid === p.id;
  const el = h(`<div class="sess${active ? " active" : ""}" title="${esc(s.title)} · ${esc(STATUS[s.status] || s.status)}">
      <span class="dot ${esc(s.status)}" title="${esc(STATUS[s.status] || s.status)}"></span>
      <span class="t">${esc(s.title)}${showProject ? ` <span class="faint">· ${esc(p.name)}</span>` : ""}</span>
      <span class="when">${esc(ago(s.updated))}</span>
      <span class="tools">
        ${deleteChatButton(s.id, LIVE.has(s.status), 'data-a="delete"')}
        <button class="icon-btn ${s.pinned ? "pin-on" : ""}" data-a="pin" title="${s.pinned ? "取消置顶" : "置顶"}">${ICON.pin}</button>
        <button class="icon-btn" data-a="archive" title="${s.archived ? "取消归档" : "归档"}">${ICON.archive}</button>
      </span></div>`);
  el.addEventListener("click", async ev => {
    const a = ev.target.closest("[data-a]");
    if (a) {
      ev.stopPropagation();
      if (a.dataset.a === "delete") return deleteChat(p.id, s.id, a);
      const body = a.dataset.a === "pin" ? { pinned: !s.pinned } : { archived: !s.archived };
      try {
        await api(`projects/${p.id}/sessions/${s.id}/update`, body);
        await loadTree();
        toast(a.dataset.a === "pin" ? (s.pinned ? "已取消置顶" : "已置顶") : (s.archived ? "已取消归档" : "已归档"));
      } catch (e) { toast(e.message); }
      return;
    }
    go(`#/s/${encodeURIComponent(p.id)}/${encodeURIComponent(s.id)}`);
    document.getElementById("app").classList.remove("drawer");
  });
  return el;
}
function renderNav() {
  const nav = $("#nav"); nav.innerHTML = "";
  const q = $("#search").value.trim().toLowerCase();
  const visible = s => (S.showArchived || !s.archived) && (!q || s.title.toLowerCase().includes(q));
  const projects = [...S.tree.projects].sort((a, b) => (b.pinned - a.pinned));
  const pinnedSess = [];
  projects.forEach(p => p.sessions.forEach(s => { if (s.pinned && visible(s)) pinnedSess.push([p, s]); }));
  if (pinnedSess.length) {
    nav.append(h(`<div class="sec-title">置顶会话</div>`));
    pinnedSess.forEach(([p, s]) => nav.append(sessRow(p, s, true)));
  }
  const groups = [["置顶项目", projects.filter(p => p.pinned)], ["工作区项目", projects.filter(p => !p.pinned)]];
  for (const [title, list] of groups) {
    if (!list.length) continue;
    nav.append(h(`<div class="sec-title">${title}</div>`));
    for (const p of list) {
      const sess = p.sessions.filter(visible);
      if (q && !sess.length && !p.name.toLowerCase().includes(q)) continue;
      const closed = S.closed[p.id] && !q;
      const unpinned = sess.filter(s => !s.pinned);
      const el = h(`<div class="proj${closed ? " closed" : ""}">
        <div class="proj-head" title="${esc(p.config)}">${ICON.chev}${ICON.folder}<span class="name">${esc(p.name)}</span>
          ${unpinned.length ? `<span class="cnt">${unpinned.length}</span>` : ""}
          <span class="tools">
            <button class="icon-btn" data-a="new" title="在此项目新建会话">${ICON.plus}</button>
            <button class="icon-btn ${p.pinned ? "pin-on" : ""}" data-a="pin" title="${p.pinned ? "取消固定" : "固定项目"}">${ICON.pin}</button>
            <button class="icon-btn" data-a="remove" title="从列表移除（不删除文件）">${ICON.unlist}</button>
          </span></div>
        <div class="sess-list"></div></div>`);
      const head = el.querySelector(".proj-head");
      head.addEventListener("click", async ev => {
        const a = ev.target.closest("[data-a]");
        if (a && a.dataset.a === "new") { ev.stopPropagation(); go(`#/new/${encodeURIComponent(p.id)}`); return; }
        if (a && a.dataset.a === "pin") {
          ev.stopPropagation();
          try { await api(`projects/${p.id}`, { pinned: !p.pinned }); await loadTree(); toast(p.pinned ? "已取消固定" : "已固定到顶部"); } catch (e) { toast(e.message); }
          return;
        }
        if (a && a.dataset.a === "remove") { ev.stopPropagation(); removeProject(p); return; }
        S.closed[p.id] = !S.closed[p.id]; store.set("closed", S.closed); renderNav();
      });
      const listEl = el.querySelector(".sess-list");
      if (p.error) listEl.append(h(`<div class="empty-nav" style="color:var(--bad)">配置错误: ${esc(p.error)}</div>`));
      else if (!sess.length) listEl.append(h(`<div class="empty-nav">暂无会话</div>`));
      unpinned.forEach(s => listEl.append(sessRow(p, s)));
      nav.append(el);
    }
  }
  if (!S.tree.projects.length) nav.append(h(`<div class="empty-nav" style="padding:12px 10px">还没有项目工作区。<br>点击左下角「添加项目」，选择已有文件夹或新建一个空文件夹。</div>`));
}
$("#search").addEventListener("input", renderNav);
$("#show-archived").addEventListener("click", () => {
  S.showArchived = !S.showArchived;
  store.set("showArchived", S.showArchived);
  $("#show-archived").classList.toggle("pin-on", S.showArchived);
  renderNav();
  toast(S.showArchived ? "已显示归档会话" : "已隐藏归档会话");
});
$("#show-archived").classList.toggle("pin-on", S.showArchived);
$("#new-session").addEventListener("click", () => go(`#/new/${encodeURIComponent((S.route && S.route.pid) || "")}`));
$("#collapse").addEventListener("click", () => { $("#app").classList.toggle("collapsed"); $("#app").classList.remove("drawer"); });
// Theme picker: a small menu above the moon button. "system" = no data-theme (white by day, dark by night).
const THEMES = [["system", "跟随系统"], ["light", "明亮"], ["paper", "纸感"], ["dark", "深色"]];
$("#theme").addEventListener("click", e => {
  e.stopPropagation();
  const old = $("#theme-menu");
  if (old) return old.remove();
  const cur = document.documentElement.dataset.theme || "system";
  const menu = h(`<div id="theme-menu" class="theme-menu" role="menu">${THEMES.map(([id, label]) =>
    `<button type="button" role="menuitemradio" aria-checked="${id === cur}" data-t="${id}"><span class="sw sw-${id}"></span><span>${label}</span>${id === cur ? '<span class="ck">✓</span>' : ""}</button>`).join("")}</div>`);
  const r = $("#theme").getBoundingClientRect();
  menu.style.left = Math.max(8, r.right - 168) + "px";
  menu.style.bottom = (innerHeight - r.top + 6) + "px";
  document.body.append(menu);
  menu.onclick = ev => {
    const b = ev.target.closest("button[data-t]");
    if (!b) return;
    const t = b.dataset.t;
    if (t === "system") delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t;
    store.set("theme", t === "system" ? null : t);
    menu.remove();
  };
  const close = ev => { if (!menu.contains(ev.target) || ev.key === "Escape") { menu.remove(); off(); } };
  const off = () => { removeEventListener("pointerdown", close, true); removeEventListener("keydown", close, true); };
  setTimeout(() => { addEventListener("pointerdown", close, true); addEventListener("keydown", close, true); });
});
if (store.get("theme")) document.documentElement.dataset.theme = store.get("theme");
document.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); $("#app").classList.remove("collapsed"); $("#search").focus(); }
  if (((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "r") || e.key === "F5") { e.preventDefault(); location.reload(); }
  if (e.altKey && !e.ctrlKey && !e.metaKey && e.code === "KeyN") { e.preventDefault(); $("#new-session").click(); }
  if (e.key === "Escape") $("#app").classList.remove("drawer");
});

/* add project dialog */
const projectDialog = $("#dlg-project");
const projectForm = $("#form-project");
const projectPath = projectForm.elements.path;
const projectStatus = $("#project-err");
const browseProject = $("#browse-project");
let projectDialogVersion = 0;

function addProjectDialog() {
  if (projectDialog.open) return;
  projectDialogVersion++;
  projectForm.reset();
  projectStatus.textContent = "";
  projectDialog.showModal();
  projectPath.focus();
}
$("#add-project").addEventListener("click", addProjectDialog);
$("#project-cancel").addEventListener("click", () => projectDialog.close());

browseProject.addEventListener("click", async () => {
  const version = projectDialogVersion;
  const stillOpen = () => projectDialog.open && projectDialogVersion === version;
  browseProject.disabled = true;
  browseProject.textContent = "正在选择…";
  projectStatus.textContent = "";
  try {
    const selected = await api("pick-folder", { start: projectPath.value.trim() });
    if (selected.path && stillOpen()) {
      projectPath.value = selected.path;
      projectPath.focus();
    }
  } catch (e) {
    if (stillOpen()) projectStatus.textContent = "无法打开文件夹选择器。请粘贴项目路径。";
  } finally {
    browseProject.textContent = "浏览…";
    browseProject.disabled = false;
  }
});

projectForm.addEventListener("submit", async ev => {
  ev.preventDefault();
  const submit = $("#project-ok");
  if (submit.disabled) return;
  const f = new FormData(projectForm);
  const body = { path: f.get("path").trim(), name: f.get("name").trim(),
    test_cmd: f.get("test_cmd"), init_git: f.has("init_git") };
  if (!body.path) {
    projectStatus.textContent = "请填写文件夹绝对路径";
    projectPath.focus();
    return;
  }
  submit.disabled = true;
  projectStatus.textContent = "";
  try {
    const project = await api("projects", body);
    projectDialog.close();
    store.set("lastProject", project.id);
    await loadTree();
    toast("已添加项目 " + project.name);
    go("#/new/" + encodeURIComponent(project.id));
  } catch (e) {
    if (projectDialog.open) projectStatus.textContent = e.message;
    else toast(e.message);
  } finally {
    submit.disabled = false;
  }
});

/* ============================================================ main views */
let sessionRead;
function stopPolling() {
  clearTimeout(S.poll); S.poll = null;
  if (S.es) { try { S.es.close(); } catch {} S.es = null; }
  sessionRead?.abort();
}
async function render() {
  stopPolling();
  S.route = parseRoute();
  renderNav();
  if (S.route.view === "session") return renderSession();
  return renderNew();
}
async function info(pid) {
  if (!S.info[pid]) S.info[pid] = await api(`projects/${pid}/info`);
  return S.info[pid];
}
function menuBtn() {
  return `<button class="icon-btn menu-btn" title="打开菜单" onclick="document.getElementById('app').classList.toggle('drawer')">${ICON.menu}</button>` +
    `<button class="icon-btn expand-btn" title="展开侧栏" onclick="document.getElementById('app').classList.remove('collapsed')">${ICON.sidebar}</button>`;
}

/* Render toggleable sticky responder bar (works in both New Session & Chat Session) */
function renderStickyBar({ bar, memList, targets, setTargets, ta }) {
  if (!bar) return;
  const inlineHits = inlineMentionsIn(ta ? ta.value : "", memList);
  const focusedRecipient = bar.contains(document.activeElement) ? document.activeElement.dataset.recipient : null;
  bar.innerHTML = "";
  bar.append(h(`<span class="dispatch-lbl">${inlineHits.length ? "本条点名：" : "发给："}</span>`));

  const validNames = new Set(memList.filter(m => m.name).map(m => m.name));
  const curTargets = targets.filter(t => validNames.has(t));

  for (const m of memList.filter(x => x.name)) {
    const isOn = inlineHits.length
      ? (inlineHits.includes("all") || inlineHits.includes(m.name))
      : curTargets.includes(m.name);
    const chip = h(`<button type="button" data-recipient="${esc(m.name)}" aria-pressed="${isOn}" class="m-chip${isOn ? " active" : ""}${m.explicit_only ? " explicit" : ""}" title="点击勾选/取消默认回复对象；Alt+点击 或 右键 在正文插入 @${esc(m.name)}">
      
      <span>${esc(m.name)}</span>
      ${isOn ? '<span class="chk">✓</span>' : ""}
    </button>`);
    chip.onclick = e => {
      if (e.altKey) { insertMentionTo(ta, m.name); return; }
      if (inlineHits.length) { toast("正文中已有 @点名，将优先按正文顺序派发", 2000); return; }
      const next = curTargets.includes(m.name) ? curTargets.filter(x => x !== m.name) : [...curTargets, m.name];
      setTargets(next);
    };
    chip.oncontextmenu = e => { e.preventDefault(); insertMentionTo(ta, m.name); };
    bar.append(chip);
  }

  const allNames = [...validNames];
  if (allNames.length > 1) {
    const allSelected = !inlineHits.length && allNames.every(n => curTargets.includes(n));
    const allBtn = h(`<button type="button" data-recipient="@all" aria-pressed="${allSelected || inlineHits.includes("all")}" class="m-chip${allSelected || inlineHits.includes("all") ? " active" : ""}" title="一键勾选当前群聊所有成员，依次回复">全员</button>`);
    allBtn.onclick = () => {
      if (inlineHits.length) return;
      setTargets(allSelected ? defaultStickyTargets(memList) : allNames);
    };
    bar.append(allBtn);
  }

  if (!inlineHits.length && !curTargets.length) {
    bar.append(h('<span class="faint" role="status">仅记录留言</span>'));
  }
  if (focusedRecipient) {
    [...bar.querySelectorAll("[data-recipient]")]
      .find(button => button.dataset.recipient === focusedRecipient)?.focus({ preventScroll: true });
  }
}

/* ---------------- new session */
async function renderNew() {
  const main = $("#main");
  const projects = S.tree.projects.filter(p => !p.error);
  let pid = S.route.pid && proj(S.route.pid) ? S.route.pid : (store.get("lastProject") && proj(store.get("lastProject")) ? store.get("lastProject") : (projects[0] || {}).id);
  main.innerHTML = "";
  main.append(h(`<div class="topbar">${menuBtn()}<span class="title">新会话</span><span class="spacer"></span></div>`));
  const scroll = h(`<div class="scroll"></div>`); main.append(scroll);
  if (!pid) {
    scroll.append(h(`<div class="hero"><img class="logo" src="/logo.svg?v=3" alt=""><h1>选择一个项目工作区</h1>
        <div style="display:flex;justify-content:center"><button class="btn primary" onclick="addProjectDialog()">添加项目</button></div></div>`));
    return;
  }
  let pi;
  try { pi = await info(pid); } catch (e) { scroll.append(h(`<div class="hero"><div class="sub" style="color:var(--bad)">${esc(e.message)}</div></div>`)); return; }
  const draft = store.get("draft:" + pid, {});
  const ov = { agents: {}, steps: [...pi.steps], loop: { enabled: false, max_cycles: 3, interval_min: 0, prompt: "" }, ...(draft.ov || {}) };
  pi.agents.forEach(a => { ov.agents[a.name] = { cli: a.cli, model: a.model || "", ...(ov.agents[a.name] || {}) }; });
  ov.max_rounds = ov.max_rounds || pi.max_rounds;
  const open = draft.open || {};
  let mode = draft.mode || "chat";
  const mems = (draft.members && draft.members.length ? draft.members : pi.chat_members || []).map(m => ({ ...m }));
  if (!draft.claudeReady && mems.length === 2 && mems.some(m => m.name.toLowerCase() === "gpt" && m.cli === "codex") && mems.some(m => m.name.toLowerCase() === "gemini" && m.cli === "agy")) {
    const c = pi.chat_members.find(m => m.name.toLowerCase() === "claude"); if (c) mems.push({ ...c });
  }
  if (!draft.claudeRegular) {
    mems.forEach(m => { if (m.name.toLowerCase() === "claude" && m.explicit_only) m.explicit_only = false; });
  }
  if (!draft.defaultsV2) {
    mems.forEach(m => { m.web_search = true; m.can_edit = true; });
  }
  let cdef = draft.cdef === "all" ? "all" : "none";
  let targets = Array.isArray(draft.targets) ? draft.targets : defaultStickyTargets(mems);
  if (!draft.capsV1) {
    const capMap = { claude: "Claude", gemini: "Gemini", gpt: "GPT" };
    mems.forEach(m => { if (capMap[m.name]) m.name = capMap[m.name]; });
    targets = targets.map(t => capMap[t] || t);
  }
  const chat = mode === "chat";
  const memLabel = () => ICON.team + "成员设置";

  const curProj = proj(pid);
  const busySess = (curProj ? curProj.sessions : []).find(s => LIVE.has(s.status));

  const hero = h(`<div class="hero new-session">
    <div class="seg" id="mode-seg" role="group" aria-label="会话模式">
      <button type="button" data-m="chat" aria-pressed="${chat}"${chat ? ' class="on"' : ""}>群聊</button>
      <button type="button" data-m="flow" aria-pressed="${!chat}"${chat ? "" : ' class="on"'}>协作流程</button>
    </div>
    <div id="busy-slot"></div>
    <div class="composer">
      <div class="mpop" id="gpop" hidden></div>
      ${chat ? `<div class="dispatch-bar" id="hero-dispatch"></div>` : ""}
      <textarea id="goal" rows="3" aria-label="${chat ? "消息" : "任务目标"}" placeholder="${chat ? "输入消息…" : "描述任务目标…"}">${esc(draft.goal || "")}</textarea>
      <div class="opts">
        <label class="opt proj" title="${esc(pi.workspace)}">${ICON.folder}
          <select id="proj-sel" aria-label="项目">${projects.map(p => `<option value="${esc(p.id)}"${p.id === pid ? " selected" : ""}>${esc(p.name)}</option>`).join("")}
            <option disabled>──────────</option><option value="__open">添加项目…</option><option value="__remove">从列表移除「${esc(curProj.name)}」</option></select></label>
        ${chat ? `<button class="opt${open.members ? " on" : ""}" data-p="members">${memLabel()}</button>` : `
        <button class="opt${open.crit ? " on" : ""}" data-p="crit">${ICON.target}完成标准</button>
        <button class="opt${open.team ? " on" : ""}" data-p="team">${ICON.team}团队 · ${ov.steps.length} 人</button>
        <button class="opt${ov.loop.enabled ? " on" : ""}" data-p="loop">${ICON.loop}${ov.loop.enabled ? "循环 × " + ov.loop.max_cycles : "循环"}</button>
        <button class="opt${ov.step_mode ? " on" : ""}" data-p="step">${ICON.step}${ov.step_mode ? "逐轮确认" : "自动推进"}</button>`}
        <span style="flex:1"></span>
        <span class="mic-slot"></span>
        <button class="send" id="start" type="button" title="${chat ? "发送 · Enter" : "启动流程 · Ctrl+Enter"}" aria-label="${chat ? "发送" : "启动流程"}">${ICON.send}</button>
      </div>
    </div>
    <div id="panels"></div>
  </div>`);
  scroll.append(hero);

  if (busySess) {
    const bb = h(`<div class="busy-banner">
      <span>当前项目有会话「<b>${esc(busySess.title)}</b>」正在运行</span>
      <span style="flex:1"></span>
      <button class="btn sm" type="button" id="goto-busy">进入查看</button>
      <button class="btn sm danger" type="button" id="stop-busy">停止该会话</button>
    </div>`);
    bb.querySelector("#goto-busy").onclick = () => go(`#/s/${encodeURIComponent(pid)}/${encodeURIComponent(busySess.id)}`);
    bb.querySelector("#stop-busy").onclick = async () => {
      await api(`projects/${pid}/sessions/${busySess.id}/stop`, {});
      toast("已停止旧会话");
      await loadTree();
      render();
    };
    $("#busy-slot", hero).append(bb);
  }

  const goal = $("#goal", hero), panels = $("#panels", hero);
  const saveDraft = () => store.set("draft:" + pid, { claudeReady: true, claudeRegular: true, defaultsV2: true, capsV1: true, goal: goal.value, crit: ($("#crit", hero) || {}).value ?? draft.crit, ov, open, mode, members: mems, cdef, targets });

  const syncHeroDispatch = () => renderStickyBar({
    bar: $("#hero-dispatch", hero),
    memList: mems,
    targets,
    setTargets: next => { targets = next; saveDraft(); syncHeroDispatch(); },
    ta: goal,
  });
  syncHeroDispatch();

  goal.addEventListener("input", () => { saveDraft(); syncHeroDispatch(); });
  autoGrow(goal);
  addMic(goal, $(".mic-slot", hero));
  const gpop = chat ? mentionPop(goal, $("#gpop", hero), () => mems.filter(m => m.name).map(m => ({ ...m, kind: m.can_edit ? "chat" : "chat_ro" }))) : null;
  hero.querySelectorAll("#mode-seg button").forEach(b => b.onclick = () => { if (b.dataset.m === mode) return; mode = b.dataset.m; saveDraft(); render(); });

  const modelSelect = cur => {
    const models = [...(pi.models[cur.cli] || [])];
    if (cur.model && !models.includes(cur.model)) models.unshift(cur.model);
    return `<option value=""${cur.model ? "" : " selected"}>默认 (CLI 自选)</option>` +
      models.map(m => `<option value="${esc(m)}"${m === cur.model ? " selected" : ""}>${esc(m)}</option>`).join("") +
      `<option value="__custom">自定义模型名…</option>`;
  };
  const onModel = async (cur, e) => {
    if (e.target.value === "__custom") {
      const v = await askInput({
        title: `自定义 ${CLI_LABEL[cur.cli] || cur.cli} 模型`,
        desc: "输入 CLI 支持的模型标识（留空恢复默认）",
        value: cur.model || "",
        placeholder: "例如 sonnet / o3 / gemini-2.5-pro",
      });
      if (v !== null) cur.model = v.trim();
      saveDraft(); renderPanels(); return;
    }
    cur.model = e.target.value; saveDraft();
  };
  function membersPanel() {
    const p = h(`<div class="panel"><h4>${ICON.team}群聊成员</h4><div class="team"></div>
      <div style="margin-top:10px"><button class="btn sm" id="add-mem">${ICON.plus}添加成员</button></div></div>`);
    const team = p.querySelector(".team");
    mems.forEach((m, i) => {
      const card = h(`<div class="agent-card">
        <div class="top">${avatar(m.name || "?", false, m.cli)}<input class="inp mono" data-k="name" value="${esc(m.name)}" placeholder="名字 (@ 用)" style="flex:1;min-width:0;padding:4px 8px">
          <button class="icon-btn" data-k="rm" title="移除成员">×</button></div>
        <div class="field">后端 CLI<select data-k="cli"><option value="claude"${m.cli === "claude" ? " selected" : ""}>Claude Code</option><option value="codex"${m.cli === "codex" ? " selected" : ""}>Codex</option><option value="agy"${m.cli === "agy" ? " selected" : ""}>Antigravity</option><option value="api"${m.cli === "api" ? " selected" : ""}>API / Ollama (BYOK)</option></select></div>
        <div class="field">模型<select data-k="model" aria-label="${esc(m.name)} 模型">${modelSelect(m)}</select></div>
        <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;padding-top:2px">
          <label class="toggle-row" style="gap:7px"><span class="switch"><input type="checkbox" data-k="web" ${m.web_search ? "checked" : ""}><span></span></span><span class="txt" style="flex:none;font-size:12.5px">联网搜索</span></label>
          <label class="toggle-row" style="gap:7px"><span class="switch"><input type="checkbox" data-k="edit" ${m.can_edit ? "checked" : ""}><span></span></span><span class="txt" style="flex:none;font-size:12.5px">允许改文件</span></label>
        </div>
      </div>`);
      if (m.explicit_only) card.append(h('<small class="faint" style="">默认不勾选，选择「全员」时会包含此成员</small>'));
      const nm = card.querySelector("[data-k=name]");
      nm.addEventListener("input", () => {
        const prev = m.name;
        m.name = nm.value.trim();
        if (prev && m.name && targets.includes(prev)) targets = targets.map(x => x === prev ? m.name : x);
        nm.style.borderColor = /^[A-Za-z][A-Za-z0-9_-]{0,23}$/.test(m.name) ? "" : "var(--bad)";
        saveDraft(); syncHeroDispatch();
      });
      nm.addEventListener("change", () => renderPanels());
      card.querySelector("[data-k=rm]").onclick = () => { if (mems.length <= 1) return toast("至少要保留一位成员"); mems.splice(i, 1); saveDraft(); renderPanels(); renderOpts(); syncHeroDispatch(); };
      card.querySelector("[data-k=cli]").onchange = e => { m.cli = e.target.value; m.model = ""; saveDraft(); renderPanels(); syncHeroDispatch(); };
      card.querySelector("[data-k=model]").onchange = e => onModel(m, e);
      card.querySelector("[data-k=edit]").onchange = e => { m.can_edit = e.target.checked; saveDraft(); renderPanels(); syncHeroDispatch(); };
      card.querySelector("[data-k=web]").onchange = e => { m.web_search = e.target.checked; saveDraft(); };
      team.append(card);
    });
    p.querySelector("#add-mem").onclick = () => {
      const taken = new Set(mems.map(m => m.name.toLowerCase()));
      let n = 2, base = "GPT"; while (taken.has((base + n).toLowerCase())) n++;
      mems.push({ name: base + n, cli: base === "GPT" ? "codex" : "claude", model: "", web_search: true, can_edit: true });
      saveDraft(); renderPanels(); renderOpts(); syncHeroDispatch();
    };
    return p;
  }

  function renderPanels() {
    panels.innerHTML = "";
    if (chat) { if (open.members) panels.append(membersPanel()); return; }
    if (open.crit) {
      const p = h(`<div class="panel"><h4>${ICON.target}完成标准 <span class="faint" style="font-weight:400;">策划与审核均以此作为验收依据</span></h4>
        <textarea id="crit" class="inp" rows="3" placeholder="例如：python -m unittest -q 全部通过；不改动现有 word_count 的行为">${esc(draft.crit || "")}</textarea></div>`);
      p.querySelector("textarea").addEventListener("input", e => { draft.crit = e.target.value; saveDraft(); });
      panels.append(p);
    }
    if (open.team) {
      const p = h(`<div class="panel"><h4>${ICON.team}团队与流程 <span class="faint" style="font-weight:400;">按顺序发言；审核打回后回到执行方修复</span></h4><div class="team"></div>
        <div class="grid2" style="margin-top:12px">
          <div class="field">最多打回轮数<input type="number" min="1" max="20" id="rounds" value="${ov.max_rounds}"></div>
          <label class="toggle-row" style="align-self:end"><span class="switch"><input type="checkbox" id="indep" ${ov.reviewer_independent_pass === false ? "" : "checked"}><span></span></span><span class="txt">审核先做独立盲审<small>先只看目标 + diff，再核对群聊自述</small></span></label>
        </div></div>`);
      const team = p.querySelector(".team");
      pi.agents.forEach(a => {
        const on = ov.steps.includes(a.name), cur = ov.agents[a.name];
        const models = [...(pi.models[cur.cli] || [])];
        if (cur.model && !models.includes(cur.model)) models.unshift(cur.model);
        const modelOpts = `<option value=""${cur.model ? "" : " selected"}>默认 (CLI 自选)</option>` +
          models.map(m => `<option value="${esc(m)}"${m === cur.model ? " selected" : ""}>${esc(m)}</option>`).join("") +
          `<option value="__custom">自定义模型名…</option>`;
        const card = h(`<div class="agent-card${on ? "" : " off"}">
          <div class="top">${avatar(a.name, false, cur.cli)}<b>${esc(a.name)}</b><span class="chip">${esc(KIND[a.kind] || a.kind)}</span>
            <label class="switch" title="参与本次会话"><input type="checkbox" ${on ? "checked" : ""}><span></span></label></div>
          <div class="field">后端 CLI<select data-k="cli"><option value="claude"${cur.cli === "claude" ? " selected" : ""}>Claude Code</option><option value="codex"${cur.cli === "codex" ? " selected" : ""}>Codex</option></select></div>
          <div class="field">模型<select data-k="model">${modelOpts}</select></div>
        </div>`);
        card.querySelector(".top input").addEventListener("change", e => {
          if (e.target.checked) ov.steps = pi.steps.filter(s => s === a.name || ov.steps.includes(s));
          else ov.steps = ov.steps.filter(s => s !== a.name);
          if (!ov.steps.length) { e.target.checked = true; ov.steps = [a.name]; toast("至少要保留一位成员"); }
          card.classList.toggle("off", !e.target.checked); saveDraft(); renderOpts();
        });
        card.querySelector("[data-k=cli]").addEventListener("change", e => { cur.cli = e.target.value; cur.model = ""; saveDraft(); renderPanels(); });
        card.querySelector("[data-k=model]").addEventListener("change", e => onModel(cur, e));
        team.append(card);
      });
      p.querySelector("#rounds").addEventListener("input", e => { ov.max_rounds = Math.max(1, +e.target.value || 1); saveDraft(); });
      p.querySelector("#indep").addEventListener("change", e => { ov.reviewer_independent_pass = e.target.checked; saveDraft(); });
      panels.append(p);
    }
    if (open.loop) {
      const L = ov.loop;
      const p = h(`<div class="panel"><h4>${ICON.loop}自动循环推进 <span class="faint" style="font-weight:400;">一轮 策划 → 执行 → 审核 通过后自动开启下一轮</span></h4>
        <label class="toggle-row"><span class="switch"><input type="checkbox" id="lp-on" ${L.enabled ? "checked" : ""}><span></span></span><span class="txt">启用循环<small>策划判断目标已达成时输出 GOAL: DONE 即可提前结束</small></span></label>
        <div class="grid2" style="margin-top:6px">
          <div class="field">最多循环轮数<input type="number" id="lp-n" min="1" max="100" value="${L.max_cycles}"></div>
          <div class="field">轮次间隔（分钟）<input type="number" id="lp-int" min="0" step="1" value="${L.interval_min}"></div>
        </div>
        <div class="field" style="margin-top:10px">每轮开始时的引导提示词（留空使用默认）<textarea id="lp-p" rows="2" placeholder="继续推进目标：回顾进展和完成标准，找出下一处最值得做的改进并完成它。">${esc(L.prompt)}</textarea></div></div>`);
      p.querySelector("#lp-on").addEventListener("change", e => { L.enabled = e.target.checked; saveDraft(); renderOpts(); });
      p.querySelector("#lp-n").addEventListener("input", e => { L.max_cycles = Math.max(1, +e.target.value || 1); saveDraft(); renderOpts(); });
      p.querySelector("#lp-int").addEventListener("input", e => { L.interval_min = Math.max(0, +e.target.value || 0); saveDraft(); });
      p.querySelector("#lp-p").addEventListener("input", e => { L.prompt = e.target.value; saveDraft(); });
      panels.append(p);
    }
  }
  function renderOpts() {
    if (chat) { hero.querySelector('[data-p=members]').innerHTML = memLabel(); return; }
    const t = hero.querySelector('[data-p=team]'); t.innerHTML = ICON.team + "团队 · " + ov.steps.length + " 人";
    const l = hero.querySelector('[data-p=loop]'); l.innerHTML = ICON.loop + (ov.loop.enabled ? "循环 × " + ov.loop.max_cycles : "循环"); l.classList.toggle("on", !!(ov.loop.enabled || open.loop));
  }
  hero.querySelectorAll("[data-p]").forEach(b => b.addEventListener("click", () => {
    const k = b.dataset.p;
    if (k === "step") { ov.step_mode = !ov.step_mode; b.classList.toggle("on", ov.step_mode); b.innerHTML = ICON.step + (ov.step_mode ? "逐轮确认" : "自动推进"); toast(ov.step_mode ? "每位发言前等你点「继续」" : "自动依次发言"); saveDraft(); return; }
    open[k] = !open[k]; b.classList.toggle("on", open[k] || (k === "loop" && ov.loop.enabled)); saveDraft(); renderPanels();
  }));
  $("#proj-sel", hero).addEventListener("change", async e => {
    const v = e.target.value;
    if (v === "__open") { e.target.value = pid; return addProjectDialog(); }
    if (v === "__remove") {
      e.target.value = pid;
      return removeProject(proj(pid));
    }
    store.set("lastProject", v); go(`#/new/${encodeURIComponent(v)}`);
  });
  renderPanels();

  async function start(forceStop = false) {
    const g = goal.value.trim();
    if (!g) { goal.focus(); toast(chat ? "请先输入消息内容" : "请先填写任务目标"); return; }
    if (chat) {
      const bad = mems.find(m => !/^[A-Za-z][A-Za-z0-9_-]{0,23}$/.test(m.name));
      if (bad) { open.members = true; renderPanels(); return toast("成员名字需以英文字母开头（仅限字母、数字、_ -）"); }
      if (new Set(mems.map(m => m.name.toLowerCase())).size !== mems.length) return toast("成员名字不能重复");
    }
    const btn = $("#start", hero); btn.disabled = true;
    try {
      const validTargets = targets.filter(t => mems.some(m => m.name === t));
      const body = chat
        ? { goal: g, targets: validTargets, force_stop: forceStop, overrides: { mode: "chat", members: mems, chat_default: "none" } }
        : { goal: g, criteria: (draft.crit || "").trim(), force_stop: forceStop, overrides: { ...ov } };
      const r = await api(`projects/${pid}/sessions`, body);
      store.set("draft:" + pid, { claudeReady: true, claudeRegular: true, defaultsV2: true, capsV1: true, ov, open, mode, members: mems, cdef: "none", targets: validTargets });
      store.set("targets:" + r.id, validTargets);
      store.set("lastProject", pid);
      await loadTree();
      go(`#/s/${encodeURIComponent(pid)}/${encodeURIComponent(r.id)}`);
    } catch (e) {
      btn.disabled = false;
      if (e.code === "session_active" && await askConfirm({ title: "已有会话在运行", danger: true, okText: "停止并开始",
        desc: e.message + "\n要停止它，开始这个新会话吗？" })) {
        return start(true);
      }
      toast(e.message, 5000);
    }
  }
  $("#start", hero).addEventListener("click", () => start(false));
  goal.addEventListener("keydown", e => {
    if (gpop && gpop.key(e)) return;
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey || (chat && !e.shiftKey && !e.isComposing))) { e.preventDefault(); start(false); }
  });
  goal.focus();
}
function autoGrow(t) { const f = () => { t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 260) + "px"; }; t.addEventListener("input", f); setTimeout(f); }

/* ---------------- session view */
async function renderSession() {
  const { pid, sid } = S.route;
  const main = $("#main");
  main.innerHTML = "";
  S.lastId = 0; S.records = []; S.sess = null; S.quote = null;
  const target = S.route;
  try { await info(pid); } catch (e) { if (target !== S.route) return; main.append(h(`<div class="hero"><div class="sub" style="color:var(--bad)">${esc(e.message)}</div></div>`)); return; }
  if (target !== S.route) return;
  main.append(h(`<div class="topbar" id="top"></div>`));
  main.append(h(`<div class="tabs" id="tabs"></div>`));
  main.append(h(`<div class="scroll" id="pane"><div class="col" id="col"></div></div>`));
  main.append(h(`<div class="dock" id="dock"><div class="col"><div id="activity"></div><div id="composer"></div></div></div>`));
  S.tab = "chat";
  await refreshSession(true);
}
function applySessionData(d, first) {
  const changedTeam = JSON.stringify(S.sess?.settings?.members) !== JSON.stringify(d.settings.members);
  const prevStatus = S.sess && S.sess.status;
  S.sess = d;
  const pane = $("#pane");
  const nearBottom = pane && (pane.scrollHeight - pane.scrollTop - pane.clientHeight < 140);
  if (first) {
    renderTop(); renderTabs(); renderComposer();
    if (S.tab === "chat") renderChat(d.records, true);
  } else {
    const fresh = d.records.filter(r => r.id > S.lastId);
    if (fresh.length && S.tab === "chat") appendRecords(fresh);
    else if (fresh.length) S.records.push(...fresh);
    if (prevStatus !== d.status || changedTeam) {
      renderTop(); renderComposer(); loadTree();
      if (S.tab === "team") renderTeam();
      if (S.tab === "chat" && $("#flow")) $("#flow").replaceWith(flowEl());
    } else {
      renderTopMeta();
    }
  }
  if (typeof showMemory === "function") showMemory();
  if (d.records.length) S.lastId = Math.max(S.lastId, ...d.records.map(r => r.id));
  if (S.tab === "chat") {
    renderUnansweredBar();
    renderLiveTurn();
  }
  renderActivity();
  if (pane && S.tab === "chat" && (first || nearBottom) && (d.records.length || LIVE.has(d.status))) {
    pane.scrollTop = pane.scrollHeight;
  }
}
function openSessionStream(pid, sid) {
  if (typeof EventSource === "undefined") {
    S.poll = setTimeout(() => refreshSession(false), LIVE.has(S.sess?.status) ? 650 : 4000);
    return;
  }
  if (S.es) { try { S.es.close(); } catch {} S.es = null; }
  const url = `/api/projects/${encodeURIComponent(pid)}/sessions/${encodeURIComponent(sid)}/stream?since=${S.lastId}`;
  const es = S.es = new EventSource(url);
  es.addEventListener("update", ev => {
    if (!S.route || S.route.view !== "session" || S.route.pid !== pid || S.route.sid !== sid) {
      es.close(); return;
    }
    try { applySessionData(JSON.parse(ev.data), false); } catch {}
  });
  es.onerror = () => {
    if (S.es === es) { es.close(); S.es = null; }
    if (S.route && S.route.view === "session" && S.route.pid === pid && S.route.sid === sid) {
      S.poll = setTimeout(() => refreshSession(false), 1800);
    }
  };
}
async function refreshSession(first) {
  const { pid, sid } = S.route || {};
  if (!S.route || S.route.view !== "session") return;
  sessionRead?.abort();
  const controller = sessionRead = new AbortController();
  let d;
  try { d = await api(`projects/${pid}/sessions/${sid}?since=${S.lastId}`, undefined, controller.signal); }
  catch (e) { if (controller.signal.aborted) return; if (first) $("#col").innerHTML = `<div class="hero"><div class="sub" style="color:var(--bad)">${esc(e.message)}</div></div>`; return; }
  if (controller.signal.aborted || !S.route || S.route.sid !== sid || S.route.pid !== pid) return;
  applySessionData(d, first);
  openSessionStream(pid, sid);
}
function renderTop() {
  const d = S.sess, p = proj(S.route.pid) || { name: "" };
  const live = LIVE.has(d.status);
  const top = $("#top");
  top.innerHTML = `${menuBtn()}
    <div class="title-wrap">
      <span class="title" id="s-title" title="双击或点击铅笔重命名">${esc(d.meta.title)}</span>
      <button class="icon-btn edit-title" id="s-rename" title="重命名会话">${ICON.edit}</button>
    </div>
    ${p.name ? `<span class="crumb">${esc(p.name)}</span>` : ""}
    <span class="pill ${esc(d.status)}" id="s-pill">${esc(STATUS[d.status] || d.status)}</span>
    <span id="s-meta" class="faint" style="white-space:nowrap"></span>
    <span class="spacer"></span>
    ${deleteChatButton(S.route.sid, live, 'id="s-delete"')}
    <button class="icon-btn ${d.meta.pinned ? "pin-on" : ""}" id="s-pin" title="${d.meta.pinned ? "取消置顶" : "置顶会话"}">${ICON.pin}</button>
    <button class="icon-btn" id="s-arch" title="${d.meta.archived ? "取消归档" : "归档会话"}">${ICON.archive}</button>
    ${live && d.status !== "sleeping" ? `<button class="btn sm" id="s-pause" title="当前发言结束后暂停">${ICON.pause}${isChat() ? "本轮后停下" : "暂停"}</button>` : ""}
    ${live ? `<button class="btn sm danger" id="s-stop" title="立即终止（会中断当前发言）">${ICON.stop}停止</button>` : ""}
    ${!live && !isChat() && d.status !== "done" && d.status !== "new" ? `<button class="btn sm primary" id="s-resume">${ICON.play}继续</button>` : ""}`;
  renderTopMeta();
  const act = (a, body = {}) => api(`projects/${S.route.pid}/sessions/${S.route.sid}/${a}`, body);
  const remove = $("#s-delete");
  if (remove) {
    const { pid, sid } = S.route;
    remove.onclick = () => deleteChat(pid, sid, remove);
  }
  $("#s-pin").onclick = async () => { await act("update", { pinned: !d.meta.pinned }); d.meta.pinned = !d.meta.pinned; renderTop(); loadTree(); };
  $("#s-arch").onclick = async () => { await act("update", { archived: !d.meta.archived }); d.meta.archived = !d.meta.archived; renderTop(); loadTree(); toast(d.meta.archived ? "已归档" : "已取消归档"); };
  if ($("#s-pause")) $("#s-pause").onclick = async () => { await act("pause"); toast("当前发言结束后将自动暂停"); };
  if ($("#s-stop")) $("#s-stop").onclick = async () => { if (!await askConfirm({ title: "现在停止？", danger: true, okText: "停止",
    desc: "正在发言的成员会被打断，工作区里可能留下还没提交的改动。" })) return; await act("stop"); toast("已停止运行"); kick(); };
  if ($("#s-resume")) $("#s-resume").onclick = async () => { try { await act("continue", {}); toast("已继续运行"); kick(); } catch (e) { toast(e.message, 4000); } };
  const doRename = async () => {
    const t = await askInput({ title: "重命名会话", value: d.meta.title, maxLen: 80 });
    if (!t || !t.trim() || t.trim() === d.meta.title) return;
    await act("update", { title: t.trim() }); d.meta.title = t.trim(); renderTop(); loadTree();
  };
  $("#s-title").ondblclick = doRename;
  $("#s-rename").onclick = doRename;
}
function renderTopMeta() {
  const d = S.sess, run = d.run || {}, st = d.settings;
  const bits = [];
  if (!isChat() && run.rejections) bits.push(`打回 ${run.rejections}/${st.max_rounds}`);
  if (st.loop && st.loop.enabled) bits.push(`循环 ${run.cycle || 1}/${st.loop.max_cycles}`);
  const el = $("#s-meta"); if (el) el.textContent = bits.join(" · ");
  const pill = $("#s-pill"); if (pill) { pill.className = "pill " + d.status; pill.textContent = STATUS[d.status] || d.status; }
}
function renderTabs() {
  const tabs = $("#tabs");
  const T = [
    ["chat", "对话", ICON.chat],
    ["changes", "改动", ICON.diff],
    ["trace", "Trace 与快照", ICON.trace],
    ["team", "团队详情", ICON.team],
    ["log", "运行日志", ICON.log],
  ];
  tabs.innerHTML = T.map(([k, n, ic]) => `<button class="tab${S.tab === k ? " on" : ""}" data-t="${k}">${ic}${n}</button>`).join("");
  tabs.querySelectorAll(".tab").forEach(b => b.onclick = () => { S.tab = b.dataset.t; renderTabs(); renderTab(); });
}
function renderTab() {
  $("#dock").style.display = S.tab === "chat" ? "" : "none";
  if (S.tab === "chat") { renderChat(S.records, true); $("#pane").scrollTop = $("#pane").scrollHeight; }
  if (S.tab === "changes") renderChanges();
  if (S.tab === "trace") renderTrace();
  if (S.tab === "team") renderTeam();
  if (S.tab === "log") renderLog();
}
function kick() { stopPolling(); refreshSession(false); }

/* transcript */
function renderChat(records, reset) {
  const col = $("#col");
  if (reset) {
    col.innerHTML = "";
    // One compact header: members on top, shared instructions as its footer line (not three stacked cards).
    const head = goalCard();
    head.classList.add("room-head");
    head.append(h('<div class="ctx-card" id="memory-box"></div>'));
    col.append(head);
    if (typeof showMemory === "function") showMemory();
    if (S.sess.archives) {
      const b = h(`<div class="divider"><span><button class="link-btn" id="load-arch">${ICON.archive}查看已归档的 ${S.sess.archives} 段早期记录</button></span></div>`);
      b.querySelector("button").onclick = async () => {
        const r = await api(`projects/${S.route.pid}/sessions/${S.route.sid}/archive`);
        const frag = document.createDocumentFragment();
        frag.append(h(`<div class="divider"><span>以下为归档记录</span></div>`));
        r.records.forEach(x => { const el = recordEl(x); if (el) frag.append(el); });
        frag.append(h(`<div class="divider"><span>归档记录结束</span></div>`));
        b.replaceWith(frag);
      };
      col.append(b);
    }
    col.append(h('<div id="records-list"></div>'));
    col.append(h('<div id="unanswered-slot"></div>'));
    col.append(h('<div id="live-turn"></div>'));
    if (records !== S.records) S.records = [];
  }
  appendRecords(records === S.records ? S.records.slice() : records, records === S.records);
  renderUnansweredBar();
  renderLiveTurn();
}
function appendRecords(recs, noStore) {
  const list = $("#records-list") || $("#col");
  for (const r of recs) {
    if (!noStore) S.records.push(r);
    const el = recordEl(r);
    if (el) list.append(el);
  }
  const fc = $("#flow"); if (fc) fc.replaceWith(flowEl());
}

/* One-click reply dispatch if the last message in an idle group chat hasn't been answered */
function renderUnansweredBar() {
  const slot = $("#unanswered-slot");
  if (!slot) return;
  slot.innerHTML = "";
  const d = S.sess;
  if (!d || !isChat() || LIVE.has(d.status)) return;
  const last = S.records[S.records.length - 1];
  const needsDispatch = (last && last.role === "user") || (S.records.length === 1 && S.records[0].kind === "reference");
  if (!needsDispatch) return;

  const bar = h(`<div class="unanswered-bar"><span>${last && last.role === "user" ? "该消息尚未触发回复 · 点击立即派发：" : "历史记录已导入 · 点击让成员先读完总结，或在下方直接提问："}</span></div>`);
  const mems = members();
  const trigger = async tgts => {
    try {
      if (S.records.length === 1 && S.records[0].kind === "reference") {
        await api(`projects/${S.route.pid}/sessions/${S.route.sid}/message`, {
          text: "请先简要总结上面导入的历史会话要点，并列出接下来可以继续推进的方向。",
          targets: tgts,
        });
      } else {
        await api(`projects/${S.route.pid}/sessions/${S.route.sid}/dispatch`, { targets: tgts });
      }
      toast("已派发回复");
      kick();
    } catch (e) { toast(e.message, 4000); }
  };
  for (const m of mems) {
    const b = h(`<button type="button" class="btn sm">让 @${esc(m.name)} 回复</button>`);
    b.onclick = () => trigger([m.name]);
    bar.append(b);
  }
  if (mems.length > 1) {
    const allB = h(`<button type="button" class="btn sm">全员依次回复</button>`);
    allB.onclick = () => trigger(["all"]);
    bar.append(allB);
  }
  slot.append(bar);
}

/* In-stream live thinking bubble + streaming preview + tool feed + pending queue */
function renderLiveTurn() {
  const slot = $("#live-turn");
  if (!slot || !S.sess) return;
  const d = S.sess, run = d.run || {};
  if (!LIVE.has(d.status) || d.status === "waiting" || d.status === "sleeping") {
    slot.innerHTML = "";
    return;
  }
  const a = run.active;
  const pending = (run.pending || []).filter(Boolean);
  const queueHtml = pending.length
    ? `<div class="live-queue"><span class="faint">队列等待发言：</span>${pending.map(n => `<span class="tag">${avatar(n)}@${esc(n)}</span>`).join('<span class="faint">→</span>')}</div>`
    : "";

  if (!a) {
    slot.innerHTML = `<div class="msg live-msg">${avatar("harness", true)}<div class="body">
      <div class="who"><b>Harness 调度中</b><span class="typing-dots"><i></i><i></i><i></i></span></div>
      <div class="muted" style="">正在采集 Git / 测试证据并准备下一位成员上下文…</div>
      ${queueHtml}
    </div></div>`;
    return;
  }

  const secs = Math.max(0, Math.round(Date.now() / 1000 - a.since));
  const elapsed = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
  const liveLines = (run.live || []).slice(-4);
  const preview = (a.preview || "").trim();

  slot.innerHTML = `<div class="msg live-msg">${avatar(a.agent, true, a.cli)}<div class="body">
    <div class="who">
      <b>${esc(a.agent)}</b>
      ${cliChip(a.cli, a.model)}
      <span class="sub">${a.kind === "reviewer" ? "正在审核" : "正在思考与执行"}</span>
      <span class="typing-dots"><i></i><i></i><i></i></span>
      <span class="sub mono" id="live-elapsed" style="margin-left:auto">${elapsed}</span>
    </div>
    ${preview ? `<div class="md">${md(preview)}</div>` : `<div class="muted" style="margin-top:2px">正在读取上下文并生成回复…</div>`}
    ${liveLines.length ? `<div class="live-feed">${liveLines.map(l => `<div title="${esc(l)}">· ${esc(l)}</div>`).join("")}</div>` : ""}
    ${queueHtml}
  </div></div>`;
}

function goalCard() {
  const m = S.sess.meta;
  if (isChat()) {
    const el = h(`<div class="goal"></div>`);
    el.append(flowEl());
    return el;
  }
  const el = h(`<div class="goal">
    <div class="goal-h">${ICON.target}会话目标</div>
    <div class="goal-text">${esc(m.goal)}</div>
    ${m.criteria ? `<div class="goal-crit">${esc(m.criteria)}</div>` : ""}
  </div>`);
  el.append(flowEl());
  return el;
}

/* Interactive top member bar: 1-click read/write toggle, model/CLI config modal, & +member */
function flowEl() {
  const d = S.sess, run = d.run || {}, steps = d.settings.steps, st = d.settings;
  const live = LIVE.has(d.status);
  const pi = S.info[S.route.pid] || { models: {} };

  if (isChat()) {
    const cur = run.active ? run.active.agent : null;
    const wrap = h(`<div class="flow inline-flow" id="flow"><span class="faint" style="font-weight:600;margin-right:2px">成员：</span></div>`);
    const curMembers = d.settings.members.map(m => ({ ...m }));

    const saveMembers = async (nextList, msg) => {
      await api(`projects/${S.route.pid}/sessions/${S.route.sid}/members`, { members: nextList });
      toast(msg);
      kick();
    };

    curMembers.forEach((a, idx) => {
      const node = h(`<span class="node${cur === a.name ? " cur" : ""}">
        <button type="button" class="node-cfg-btn" ${live ? "disabled" : ""} title="点击切换 @${esc(a.name)} 的模型、CLI 或移除">
          ${avatar(a.name, false, a.cli)}
          <b>${esc(a.name)}</b>
          <span class="faint mono" style="">${esc(CLI_LABEL[a.cli] || a.cli)}${a.model ? " · " + esc(a.model) : ""}</span>
        </button>
        <button type="button" class="perm-toggle${a.can_edit ? " edit" : ""}" ${live ? "disabled" : ""} title="点击一键切换「只读讨论 / 允许修改项目文件」">
          ${a.can_edit ? "✎ 可改代码" : "只读"}
        </button>
      </span>`);

      node.querySelector(".perm-toggle").onclick = async () => {
        const nextEdit = !a.can_edit;
        try {
          await api(`projects/${S.route.pid}/sessions/${S.route.sid}/permissions`, { member: a.name, can_edit: nextEdit });
          toast(`@${a.name} 已切换为「${nextEdit ? "允许改代码" : "只读讨论"}」`);
          kick();
        } catch (e) { toast(e.message, 4000); }
      };

      node.querySelector(".node-cfg-btn").onclick = () => openMemberDialog({
        member: a,
        allMembers: curMembers,
        modelsByCli: pi.models || {},
        isNew: false,
        onSave: async updated => {
          const next = curMembers.slice();
          next[idx] = updated;
          await saveMembers(next, `@${updated.name} 配置已更新`);
        },
        onRemove: async () => {
          const next = curMembers.filter((_, k) => k !== idx);
          try { await saveMembers(next, `已移除 @${a.name}`); }
          catch (e) { toast(e.message, 4000); }
        },
      });
      wrap.append(node);
    });

    const addBtn = h(`<button type="button" class="add-mem-pill" ${live ? "disabled" : ""} title="向当前群聊添加新成员">+ 成员</button>`);
    addBtn.onclick = () => {
      const taken = new Set(curMembers.map(m => m.name.toLowerCase()));
      let n = 2; while (taken.has("gpt" + n)) n++;
      openMemberDialog({
        member: { name: "GPT" + n, cli: "codex", model: "", can_edit: true, web_search: true, explicit_only: false },
        allMembers: curMembers,
        modelsByCli: pi.models || {},
        isNew: true,
        onSave: async created => {
          await saveMembers([...curMembers, created], `已添加成员 @${created.name}`);
        },
      });
    };
    wrap.append(addBtn);
    return wrap;
  }

  const cur = run.active ? run.active.agent : (live ? steps[run.step] : null);
  const nodes = steps.map(s => {
    const a = agentOf(s);
    const ov = ((d.meta.overrides || {}).agents || {})[s] || {};
    const cli = ov.cli || (a && a.cli) || "", model = ov.model ?? (a && a.model) ?? "";
    return `<span class="node${cur === s ? " cur" : ""}">${avatar(s, false, cli)}<b>${esc(s)}</b> <span class="faint mono" style="">${esc(CLI_LABEL[cli] || cli)}${model ? " · " + esc(model) : ""}</span></span>`;
  }).join('<span class="arrow">→</span>');
  const meta = [];
  meta.push(`<span class="tag">最多打回 ${st.max_rounds} 轮</span>`);
  if (st.loop && st.loop.enabled) meta.push(`<span class="tag">${ICON.loop.replace("<svg", '<svg width="12" height="12"')} 循环 ${run.cycle || 1}/${st.loop.max_cycles}${st.loop.interval_min ? " · 间隔 " + st.loop.interval_min + " 分钟" : ""}</span>`);
  if (st.step_mode) meta.push(`<span class="tag">逐轮确认</span>`);
  return h(`<div class="flow" id="flow">${nodes}<span class="meta">${meta.join("")}</span></div>`);
}

function actsHtml(acts) {
  return `<ul class="acts">` + acts.map(a => {
    const bad = a.is_error || (a.exit_code != null && a.exit_code !== 0) || a.status === "failed" || a.status === "declined";
    return `<li><span class="${bad ? "err" : "ok"}">${bad ? "✕" : "✓"}</span><b>${esc(a.tool)}</b><span>${esc(a.input)}${a.exit_code != null ? ` <span class="faint">exit ${esc(a.exit_code)}</span>` : ""}</span>${a.result ? `<span class="res">${esc(a.result)}</span>` : ""}</li>`;
  }).join("") + `</ul>`;
}
function recordEl(r) {
  const time = clock(r.ts);
  if (r.kind === "reference") {
    const totalPages = Math.max(1, Math.ceil((r.text || "").length / 12000));
    const kb = Math.max(1, Math.round((r.text || "").length / 1000));
    const panel = h(`<details class="evid" style="margin-left:0"><summary>${ICON.book}<b>已导入历史资料</b><span class="tag">${kb}k 字符 · 共 ${totalPages} 段</span><span class="faint" style="margin-left:auto">点击展开阅读</span></summary>
      <div class="in"><div class="ref-toolbar"><button class="btn sm" type="button">← 上一段</button><span class="muted" style="font-weight:500"></span><button class="btn sm" type="button">下一段 →</button></div><pre class="ref-reader"></pre></div></details>`);
    let pos = 0;
    const [back, next] = panel.querySelectorAll("button"), pre = panel.querySelector("pre"), infoSpan = panel.querySelector(".ref-toolbar span");
    const draw = () => {
      pre.textContent = r.text.slice(pos, pos + 12000);
      pre.scrollTop = 0;
      back.disabled = !pos;
      next.disabled = pos + 12000 >= r.text.length;
      infoSpan.textContent = `第 ${1 + pos / 12000} / ${totalPages} 段`;
    };
    back.onclick = () => { pos -= 12000; draw(); };
    next.onclick = () => { pos += 12000; draw(); };
    panel.ontoggle = () => { if (panel.open) draw(); else pre.textContent = ""; };
    return panel;
  }
  if (r.role === "user") {
    if (r.kind === "loop") return h(`<div class="divider"><span>${ICON.loop.replace("<svg", '<svg width="12" height="12"')} ${esc(r.text)}</span></div>`);
    if (r.kind === "task" && S.records.indexOf(r) <= 0) return h(`<div class="divider"><span>会话开始 · ${esc(new Date(r.ts).toLocaleString(uiLanguage))}</span></div>`);
    const lbl = isChat() ? "你" : r.kind === "task" ? "新任务" : "插话";
    const toList = r.routed ? r.routed : (r.mention_all ? ["all"] : (r.mentions || []));
    const toBadge = isChat() && toList.length ? `<span class="to-tag">→ @${esc(toList.join(", @"))}</span>` : "";
    return withTools(h(`<div class="user-row"><div class="bubble"><div class="lbl"><span>${lbl}</span>${toBadge}<span>· ${esc(time)}</span></div>${quoteHtml(r.quote)}${mentionHl(esc(r.text))}</div></div>`), r, false);
  }
  if (r.role === "harness" && r.kind === "system") return h(`<div class="divider"><span>${esc(r.text)} <span class="faint">${esc(time)}</span></span></div>`);
  if (r.role === "harness" && r.kind === "summary") {
    return h(`<details class="evid"><summary>${avatar("harness")}<b>群聊摘要</b><span class="tag">由 ${esc(r.summarized_by)} 撰写</span><span class="tag">归档 #${esc((r.covers_ids || []).join("–#"))}</span><span class="faint" style="margin-left:auto">${esc(time)}</span></summary><div class="in md">${md(r.text)}</div></details>`);
  }
  if (r.role === "harness" && r.kind === "evidence") return evidenceEl(r);

  // agent message
  const a = agentOf(r.role), m = r.meta || {};
  const cli = m.cli || (a && a.cli);
  const kindLbl = r.kind === "independent_review" ? "独立盲审 · 仅查看目标与 diff" : r.kind === "review" ? "审核结论" : (a ? KIND[a.kind] || a.kind : "");
  const v = r.verdict ? `<span class="verdict ${esc(r.verdict)}">${r.verdict === "PASS" ? "通过" : r.verdict === "REJECT" ? "打回" : esc(r.verdict)}</span>` : "";
  const denials = (m.permission_denials || []);
  const el = h(`<div class="msg">${avatar(r.role, true, cli)}<div class="body">
    <div class="who"><b>${esc(r.role)}</b>${kindLbl ? `<span class="sub">${esc(kindLbl)}</span>` : ""}${cliChip(cli, m.model || (a && a.model))}${v}<span class="sub" style="margin-left:auto">${esc(time)}</span></div>
    <div class="md">${r.ok === false ? `<p style="color:var(--bad)">${esc(r.text)}</p>` : md(r.text)}</div>
    ${denials.length ? `<div class="warnline">⚠ ${denials.length} 次操作被权限沙箱拦截</div>` : ""}
    ${(r.actions || []).length ? `<details class="fold"><summary>工具调用 ${r.actions.length} 次 <span class="faint">· CLI 事件流实录</span></summary><div class="in">${actsHtml(r.actions)}${denials.length ? `<pre class="out">${esc(denials.join("\n"))}</pre>` : ""}</div></details>` : ""}
  </div></div>`);
  return withTools(el, r, !!agentOf(r.role));
}

/* voice input */
const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
let MIC = null;
document.addEventListener("click", e => { if (e.target.closest && e.target.closest(".send")) stopMic(); }, true);
function stopMic() { if (MIC) { try { MIC.rec.stop(); } catch (e) {} } }
function addMic(ta, slot) {
  if (!slot) return;
  const b = h(`<button class="mic" type="button" title="${SpeechRec ? "语音输入（再点一次停止）" : "当前环境可按 Win+H 使用 Windows 系统语音听写"}">${ICON.mic}</button>`);
  slot.replaceWith(b);
  b.addEventListener("mousedown", e => e.preventDefault());
  b.onclick = () => {
    if (!SpeechRec) { toast("原生桌面窗口推荐使用快捷键 Win + H 开启 Windows 系统语音输入。", 4000); ta.focus(); return; }
    if (MIC && MIC.ta === ta) return stopMic();
    stopMic();
    const rec = new SpeechRec();
    rec.lang = uiLanguage === "en" ? "en-US" : "zh-CN"; rec.interimResults = true; rec.continuous = true;
    const start = ta.selectionStart ?? ta.value.length;
    const before = ta.value.slice(0, start), after = ta.value.slice(ta.selectionEnd ?? start);
    let finals = "";
    MIC = { rec, ta };
    rec.onresult = e => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const t = e.results[i][0].transcript;
        if (e.results[i].isFinal) finals += t; else interim += t;
      }
      ta.value = before + finals + interim + after;
      const p = (before + finals + interim).length; ta.setSelectionRange(p, p);
      ta.dispatchEvent(new Event("input"));
    };
    rec.onerror = e => {
      const why = {
        "not-allowed": "麦克风权限被拒绝",
        "service-not-allowed": "当前环境不支持网页语音接口，请按 Win+H 使用 Windows 系统听写",
        "network": "语音识别需要联网", "no-speech": "未检测到语音", "audio-capture": "未检测到麦克风设备",
      }[e.error] || ("语音识别不可用（可按 Win+H 听写）");
      if (e.error !== "aborted") toast(why, 4500);
    };
    rec.onend = () => { if (MIC && MIC.rec === rec) MIC = null; b.classList.remove("on"); };
    try { rec.start(); b.classList.add("on"); ta.focus(); } catch (e) { MIC = null; toast("请按 Win+H 使用 Windows 系统听写", 4000); }
  };
}

/* quote + @ helpers */
function plainExcerpt(text, n = 300) {
  const t = String(text || "").replace(/```[\s\S]*?```/g, "[代码]").replace(/[*_`#>]/g, "").replace(/\n{2,}/g, "\n").trim();
  return t.length > n ? t.slice(0, n) + "…" : t;
}
function quoteHtml(q) {
  if (!q) return "";
  return `<span class="qblock" data-goto="${esc(q.id)}"><b>${esc(q.role === "user" ? "你" : q.role)}</b> #${esc(q.id)}\n${esc(q.excerpt)}</span>`;
}
function mentionHl(escaped) {
  const names = members().map(a => a.name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (!names.length) return escaped;
  return escaped.replace(new RegExp(`@(${names.join("|")}|all|\\u6240\\u6709\\u4eba|\\u5927\\u5bb6)(?![\\w-])`, "gi"), `<span class="mention">@$1</span>`);
}
const HOV_ICON = {
  copy: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="11" height="11" rx="2.5"/><path d="M5 15V6.5A2.5 2.5 0 0 1 7.5 4H15"/></svg>',
  quote: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M9 7H6a2 2 0 0 0-2 2v3h5v-3M9 9v3c0 2.5-1.5 4-4 5"/><path d="M20 7h-3a2 2 0 0 0-2 2v3h5v-3M20 9v3c0 2.5-1.5 4-4 5"/></svg>',
  at: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3.6"/><path d="M15.6 8.5v4.6a2.4 2.4 0 0 0 4.8 0V12a8.4 8.4 0 1 0-3.3 6.7"/></svg>',
};
function withTools(el, r, canMention) {
  el.dataset.rid = r.id;
  // Quiet icon row under the message (never over the header/time); labels live in the tooltips.
  const tools = h(`<div class="hov"><button data-a="c" title="复制全文" aria-label="复制全文">${HOV_ICON.copy}</button><button data-a="q" title="引用消息（先选中文字则只引用选中部分）" aria-label="引用消息">${HOV_ICON.quote}</button>${canMention ? `<button data-a="m" title="在输入框 @ 点名 ${esc(r.role)}" aria-label="@ ${esc(r.role)}">${HOV_ICON.at}</button>` : ""}</div>`);
  tools.addEventListener("mousedown", e => e.preventDefault());
  tools.querySelector('[data-a="c"]').onclick = () => copyText(r.text || "", "消息内容已复制");
  tools.querySelector('[data-a="q"]').onclick = () => {
    const sel = window.getSelection(), s = sel && sel.toString().trim();
    const inside = s && sel.anchorNode && el.contains(sel.anchorNode);
    setQuote({ id: r.id, role: r.role, excerpt: inside ? (s.length > 600 ? s.slice(0, 600) + "…" : s) : plainExcerpt(r.text) });
  };
  const m = tools.querySelector('[data-a="m"]');
  if (m) m.onclick = () => insertMention(r.role);
  el.append(tools);
  el.querySelectorAll(".qblock[data-goto]").forEach(b => b.onclick = () => {
    const t = document.querySelector(`[data-rid="${b.dataset.goto}"]`);
    if (t) { t.scrollIntoView({ block: "center", behavior: "smooth" }); t.classList.remove("flash"); void t.offsetWidth; t.classList.add("flash"); }
    else toast("被引用的早期消息位于归档记录中");
  });
  return el;
}
function setQuote(q) { S.quote = q; renderQuoteChip(); const ta = $("#msg"); if (ta) ta.focus(); }
function renderQuoteChip() {
  const box = $("#qchip"); if (!box) return;
  box.innerHTML = S.quote ? `<div class="qchip">${quoteHtml(S.quote)}<button title="取消引用">×</button></div>` : "";
  if (S.quote) box.querySelector("button").onclick = () => { S.quote = null; renderQuoteChip(); };
}
function insertMentionTo(ta, name) {
  if (!ta) return;
  const pos = ta.selectionStart ?? ta.value.length, before = ta.value.slice(0, pos);
  const pad = before && !/\s$/.test(before) ? " " : "";
  ta.value = before + pad + "@" + name + " " + ta.value.slice(pos);
  const p = (before + pad + "@" + name + " ").length;
  ta.focus(); ta.setSelectionRange(p, p); ta.dispatchEvent(new Event("input"));
}
function insertMention(name) { insertMentionTo($("#msg"), name); }

function diffStatParts(stat) {
  const m = (stat || "").match(/(\d+) files? changed(?:, (\d+) insertions?\(\+\))?(?:, (\d+) deletions?\(-\))?/);
  return m ? { files: +m[1], add: +(m[2] || 0), del: +(m[3] || 0) } : null;
}
function evidenceEl(r) {
  const ev = r.evidence || {}, g = ev.git || {}, t = ev.tests, warns = ev.warnings || [];
  const st = diffStatParts(g.diffstat);
  const tags = [];
  if (g.commits) tags.push(`<span class="tag">${g.commits.split("\n").length} 个提交</span>`);
  if (st) tags.push(`<span class="tag">${st.files} 个文件 <span class="add">+${st.add}</span> <span class="del">−${st.del}</span></span>`);
  else if (g.changed === false) tags.push(`<span class="tag">工作区无改动</span>`);
  if (g.uncommitted_status) tags.push(`<span class="tag warn">含未提交改动</span>`);
  if (g.auto_committed) tags.push(`<span class="tag warn">harness 代提交 ${esc(g.auto_committed)}</span>`);
  if (t) tags.push(`<span class="tag ${t.passed ? "ok" : "bad"}">测试${t.passed ? "通过" : "失败"} · exit ${esc(t.exit_code)}</span>`);
  warns.filter(w => !/\u4ee3\u4e3a\u63d0\u4ea4/.test(w)).forEach(w => tags.push(`<span class="tag bad">⚠ ${esc(w)}</span>`));
  const inner = [];
  if (r.text) inner.push(`<p class="muted" style="margin:4px 0">${esc(r.text)}</p>`);
  if (g.commits) inner.push(`<pre class="out">${esc(g.commits)}</pre>`);
  if (g.diff) inner.push(diffHtml(g.diff));
  if (g.uncommitted_status) inner.push(`<div class="muted" style="margin-top:6px;">未提交状态:</div><pre class="out">${esc(g.uncommitted_status)}</pre>`);
  if (t) inner.push(`<div class="muted" style="margin-top:6px;"><span class="mono">${esc(t.cmd)}</span> · ${esc(t.duration_s)}s · @${esc((t.head || "").slice(0, 9))}</div><pre class="out">${esc(t.output_tail)}</pre>`);
  if (g.violation_remotes_changed) inner.push(`<pre class="out">${esc(JSON.stringify(g.violation_remotes_changed, null, 2))}</pre>`);
  return h(`<details class="evid"><summary>${avatar("harness")}<b>客观证据</b><span class="faint">${r.about ? "· " + esc(r.about) + " 回合" : ""}</span>${tags.join("")}<span class="faint" style="margin-left:auto">${esc(clock(r.ts))}</span></summary><div class="in">${inner.join("") || '<span class="faint">无</span>'}</div></details>`);
}

/* activity bar (dock notification for waiting / sleeping) */
function renderActivity() {
  const d = S.sess, run = d.run || {}, el = $("#activity");
  if (!el) return;
  const elapsedEl = $("#live-elapsed");
  if (elapsedEl && run.active) {
    const secs = Math.max(0, Math.round(Date.now() / 1000 - run.active.since));
    elapsedEl.textContent = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
  }
  if (d.status === "waiting") {
    el.innerHTML = `<div class="activity wait">${ICON.step.replace("<svg", '<svg width="16" height="16"')}<span>下一位发言：<b>${esc(run.waiting)}</b>。可先发送插话补充上下文，就绪后点击继续。</span><span style="flex:1"></span><button class="btn sm primary" id="go-next">${ICON.play}继续</button></div>`;
    $("#go-next").onclick = async () => { await api(`projects/${S.route.pid}/sessions/${S.route.sid}/continue`, {}); toast("继续推进"); kick(); };
    return;
  }
  if (d.status === "sleeping") {
    const left = Math.max(0, Math.round((run.wake_at * 1000 - Date.now()) / 1000));
    el.innerHTML = `<div class="activity">${ICON.loop.replace("<svg", '<svg width="16" height="16"')}<span>循环倒计时 ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} 后开启第 ${(run.cycle || 1) + 1} 轮</span><span style="flex:1"></span><button class="btn sm" id="go-now">立即开始</button></div>`;
    $("#go-now").onclick = async () => { await api(`projects/${S.route.pid}/sessions/${S.route.sid}/continue`, {}); kick(); };
    return;
  }
  /* When in chat tab, the rich live thinking bubble is already shown inside the conversation stream! */
  if (LIVE.has(d.status) && S.tab !== "chat") {
    const a = run.active;
    const secs = a ? Math.round(Date.now() / 1000 - a.since) : 0;
    const live = (run.live || []).slice(-1)[0] || "";
    el.innerHTML = a
      ? `<div class="activity"><span class="spin"></span>${avatar(a.agent, false, a.cli)}<b>${esc(a.agent)}</b><span class="faint">${esc(CLI_LABEL[a.cli] || a.cli)} · ${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}</span><span class="live">${esc(live)}</span></div>`
      : `<div class="activity"><span class="spin"></span><span class="faint">Harness 正在调度…</span></div>`;
    return;
  }
  el.innerHTML = "";
}

/* composer */
function renderComposer() {
  const d = S.sess, el = $("#composer");
  const live = LIVE.has(d.status);
  const chat = isChat();
  const sid = S.route.sid;
  const mems = members();

  // Default recipients = whoever your last message went to, unless you changed the chips after sending it.
  const recs = S.records.length ? S.records : (d.records || []);
  const lastUser = [...recs].reverse().find(r => r.role === "user" && r.kind !== "reference" && r.kind !== "loop");
  const lastTo = lastUser ? (lastUser.routed || (lastUser.mention_all ? ["all"] : lastUser.mentions) || []) : [];
  const valid = new Set(mems.map(m => m.name));
  let sticky = store.get("targets:" + sid, null);
  const changedSince = store.get("targetsAfter:" + sid, null);
  if (lastUser && lastTo.length && changedSince !== lastUser.id) {
    sticky = lastTo.includes("all") ? mems.map(m => m.name) : lastTo;
  } else if (!Array.isArray(sticky)) {
    sticky = d.settings.chat_default === "all" ? mems.map(m => m.name) : defaultStickyTargets(mems);
  }
  sticky = sticky.filter(x => valid.has(x));
  if (!sticky.length) sticky = defaultStickyTargets(mems);
  store.set("targets:" + sid, sticky);

  const ph = chat
    ? (live ? "排队发送…" : "输入消息…")
    : live ? "插话：将在下一位成员发言前送入群聊… 输入 @ 点名" : d.status === "done" ? "继续跟进：团队将从策划重新推进；@某位成员则从他开始…" : d.status === "new" ? "会话尚未开始" : "附带消息继续运行… @某位成员则直接从他开始";
  const hint = chat
    ? ""
    : "Enter 发送 · Shift+Enter 换行 · @ 点名成员 · 悬停消息可复制或引用";
  const draft = $("#msg") ? $("#msg").value : "";
  el.innerHTML = `<div class="composer">
    ${chat ? `<div class="dispatch-bar" id="chat-dispatch"></div>` : ""}
    <div id="qchip"></div>
    <div class="mpop" id="mpop" hidden></div>
    <textarea id="msg" rows="1" placeholder="${esc(ph)}"></textarea>
    <div class="row"><span class="hint">${esc(hint)}</span><span class="mic-slot"></span><button class="send" id="send" disabled title="发送">${ICON.send}</button></div>
  </div>`;
  const ta = $("#msg"), btn = $("#send"), pop = $("#mpop");

  const syncDispatch = () => {
    if (!chat) return;
    renderStickyBar({
      bar: $("#chat-dispatch", el),
      memList: mems,
      targets: sticky,
      setTargets: next => {
      sticky = next; store.set("targets:" + sid, sticky);
      if (lastUser) store.set("targetsAfter:" + sid, lastUser.id);   // a deliberate choice: keep it over the last message's recipients
      syncDispatch();
    },
      ta,
    });
  };

  ta.value = draft;
  btn.disabled = !draft.trim();
  syncDispatch();
  autoGrow(ta);
  renderQuoteChip();
  addMic(ta, $(".mic-slot", el));
  const mp = mentionPop(ta, pop, members);
  ta.addEventListener("input", () => { btn.disabled = !ta.value.trim(); syncDispatch(); });
  const send = async () => {
    stopMic();
    const text = ta.value.trim(); if (!text || btn.disabled) return;
    btn.disabled = true;
    try {
      const payload = { text, quote: S.quote || null };
      if (chat) payload.targets = sticky;
      const r = await api(`projects/${S.route.pid}/sessions/${S.route.sid}/message`, payload);
      ta.value = ""; ta.style.height = "auto"; S.quote = null; renderQuoteChip(); syncDispatch();
      if (chat && !inlineMentionsIn(text, mems).length && !sticky.length && d.settings.chat_default === "none") {
        toast("消息已记录（未勾选回复成员，可在消息下方一键点名补发）", 3200);
      } else {
        toast(chat ? (r.queued ? "已加入队列，当前轮次结束后回复" : "已发送") : r.queued ? "已排队，下一位发言前送达" : "已发送，继续运行");
      }
      kick();
    } catch (e) { toast(e.message, 4000); btn.disabled = false; }
  };
  btn.onclick = send;
  ta.addEventListener("keydown", e => {
    if (mp.key(e)) return;
    if (e.key === "Escape" && S.quote) { S.quote = null; renderQuoteChip(); return; }
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
}

/* "@" popup for a textarea */
function mentionPop(ta, pop, list) {
  let opts = [], sel = 0, at = -1;
  const closePop = () => { pop.hidden = true; at = -1; };
  const pick = name => {
    const end = ta.selectionStart;
    ta.value = ta.value.slice(0, at) + "@" + name + " " + ta.value.slice(end);
    const p = at + name.length + 2; ta.setSelectionRange(p, p); closePop(); ta.dispatchEvent(new Event("input"));
  };
  const update = () => {
    const pos = ta.selectionStart, m = ta.value.slice(0, pos).match(/(^|\s)@([\w-]*)$/);
    if (!m) return closePop();
    at = pos - m[2].length - 1;
    const q = m[2].toLowerCase(), all = list();
    opts = all.filter(a => a.name.toLowerCase().startsWith(q));
    if (all.length > 1 && all[0].kind && all[0].kind.startsWith("chat") && "all".startsWith(q)) opts.push({ name: "all", kind: "all", cli: "当前群聊所有成员依次回复" });
    if (!opts.length) return closePop();
    sel = Math.min(sel, opts.length - 1);
    pop.innerHTML = opts.map((a, i) => `<div class="it${i === sel ? " on" : ""}" data-n="${esc(a.name)}">${a.kind === "all" ? `<span class="av" style="background:var(--accent)">∀</span>` : avatar(a.name, false, a.cli)}<b>@${esc(a.name)}</b><span class="faint">${a.kind === "all" ? "" : esc(KIND[a.kind] || a.kind) + " · "}${esc(CLI_LABEL[a.cli] || a.cli)}${a.model ? " · " + esc(a.model) : ""}</span></div>`).join("");
    pop.querySelectorAll(".it").forEach(it => it.addEventListener("mousedown", e => { e.preventDefault(); pick(it.dataset.n); }));
    pop.hidden = false;
  };
  ta.addEventListener("input", update);
  ta.addEventListener("click", update);
  ta.addEventListener("blur", () => setTimeout(closePop, 100));
  return {
    key(e) {
      if (pop.hidden) return false;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); sel = (sel + (e.key === "ArrowDown" ? 1 : opts.length - 1)) % opts.length; update(); return true; }
      if ((e.key === "Enter" || e.key === "Tab") && !e.isComposing) { e.preventDefault(); pick(opts[sel].name); return true; }
      if (e.key === "Escape") { e.preventDefault(); closePop(); return true; }
      return false;
    },
  };
}

/* other tabs */
async function renderChanges() {
  const col = $("#col"); col.innerHTML = `<div class="faint">加载中…</div>`;
  try {
    const c = await api(`projects/${S.route.pid}/sessions/${S.route.sid}/changes`);
    if (!c.base) { col.innerHTML = `<div class="goal"><div class="faint">本会话尚无代码改动记录。</div></div>`; return; }
    const st = diffStatParts(c.stat);
    col.innerHTML = "";
    col.append(h(`<div class="goal"><div class="goal-h">${ICON.diff}本会话改动汇总 · <span class="mono">${esc(c.base)}..${esc(c.head)}</span></div>
      <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap">${st ? `<span class="tag">${st.files} 个文件 <span class="add">+${st.add}</span> <span class="del">−${st.del}</span></span>` : '<span class="tag">无已提交改动</span>'}
      <span class="tag">${c.commits.length} 个提交</span>${c.status.trim() ? '<span class="tag warn">工作区含未提交改动</span>' : '<span class="tag ok">工作区干净</span>'}</div></div>`));
    if (c.commits.length) col.append(h(`<div class="panel"><h4>提交记录</h4>${c.commits.map(x => `<div class="commit"><span class="sha">${esc(x.sha)}</span><span class="s">${esc(x.subject)}</span><span class="w">${esc(x.author)} · ${esc(x.when)}</span></div>`).join("")}</div>`));
    if (c.stat.trim()) col.append(h(`<pre class="out">${esc(c.stat)}</pre>`));
    if (c.diff.trim()) col.append(h(diffHtml(c.diff)));
    if (c.status.trim()) col.append(h(`<div class="panel"><h4>未提交的改动</h4><pre class="out">${esc(c.status)}</pre>${c.uncommitted ? diffHtml(c.uncommitted) : ""}</div>`));
  } catch (e) { col.innerHTML = `<div style="color:var(--bad)">${esc(e.message)}</div>`; }
}
function renderTeam() {
  const pi = S.info[S.route.pid], d = S.sess, ov = d.meta.overrides || {};
  const col = $("#col"); col.innerHTML = "";
  if (isChat()) {
    col.append(h(`<div class="goal"><div class="goal-h">${ICON.team}群聊环境与会话详情</div><div class="kv" style="margin-top:10px">
      <span class="k">工作目录</span><span class="mono">${esc(pi.workspace)}</span>
      <span class="k">测试命令</span><span class="mono">${esc(pi.test_cmd || "(未设置)")}</span>
      <span class="k">CLI 会话 ID</span><span class="mono" style="">${Object.entries(d.sessions || {}).map(([k, v]) => esc(k) + ": " + esc(v)).join("<br>") || "-"}</span>
    </div></div>`));
    members().forEach(a => {
      const caps = a.cli === "api"
        ? [
            '<span class="tag ok">HTTP API / Ollama</span>',
            a.api_base ? `<span class="tag mono">${esc(a.api_base)}</span>` : '<span class="tag">默认端点</span>',
            '<span class="tag">纯对话</span>',
          ].join("")
        : [
            '<span class="tag ok">读项目 ✓</span>',
            a.can_edit ? '<span class="tag ok">改文件 ✓</span>' : '<span class="tag">仅只读</span>',
            a.can_edit ? `<span class="tag ok">跑命令 ✓${a.cli === "agy" ? " · 沙箱策略" : a.cli === "claude" ? " · 禁高危" : " · 沙箱"}</span>` : '<span class="tag">禁命令</span>',
            a.web_search ? '<span class="tag ok">联网 ✓</span>' : '<span class="tag">离线</span>',
            '<span class="tag">禁 push</span>',
          ].join("");
      col.append(h(`<div class="panel"><h4>${avatar(a.name, false, a.cli)}<b style="color:var(--text)">${esc(a.name)}</b><span class="chip">${esc(KIND[a.kind])}</span>${cliChip(a.cli, a.model)}</h4><div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px">${caps}</div></div>`));
      const panel = col.lastElementChild;
      const switchModel = h('<button type="button" class="btn sm" style="margin-top:10px">切换模型</button>');
      switchModel.setAttribute("aria-label", a.name + " 切换模型");
      switchModel.disabled = LIVE.has(d.status);
      if (switchModel.disabled) switchModel.title = "当前轮次结束后可切换";
      switchModel.onclick = () => {
        const route = S.route;
        const allMembers = S.sess.settings.members;
        const member = allMembers.find(m => m.name === a.name);
        if (!member) return;
        openMemberDialog({
          member, allMembers, modelsByCli: pi.models || {}, focusModel: true,
          onSave: async updated => {
            if (route !== S.route) throw new Error("当前会话已切换");
            const current = S.sess.settings.members;
            if (!current.some(m => m.name === member.name)) throw new Error("该成员已移除");
            const next = current.map(m => m.name === member.name ? updated : m);
            await api("projects/" + route.pid + "/sessions/" + route.sid + "/members", { members: next });
            if (S.route === route) {
              toast("@" + updated.name + " 将在下一轮使用 " + (updated.model || "默认模型"));
              kick();
            }
          },
        });
      };
      panel.append(switchModel);
      const togglesRow = h('<div style="display:flex;align-items:center;gap:20px;flex-wrap:wrap;margin-top:10px;padding-top:10px;border-top:1px solid var(--border)">' +
        '<label class="toggle-row" style="gap:8px;padding:0"><span class="switch"><input type="checkbox" data-k="web"><span></span></span><span class="txt" style="flex:none">联网搜索</span></label>' +
        '<label class="toggle-row" style="gap:8px;padding:0"><span class="switch"><input type="checkbox" data-k="edit"><span></span></span><span class="txt" style="flex:none">允许修改项目文件</span></label>' +
        '</div>');
      const search = togglesRow.querySelector('input[data-k="web"]');
      const toggle = togglesRow.querySelector('input[data-k="edit"]');
      search.checked = Boolean(a.web_search);
      search.disabled = LIVE.has(d.status);
      search.setAttribute("aria-label", a.name + " 联网搜索");
      search.onchange = async () => {
        const route = S.route;
        const enabled = search.checked;
        search.disabled = true;
        try {
          const current = S.sess.settings.members;
          const next = current.map(m => m.name === a.name ? { ...m, web_search: enabled } : m);
          await api("projects/" + route.pid + "/sessions/" + route.sid + "/members", { members: next });
          if (S.route === route) {
            toast("@" + a.name + (enabled ? " 已开启联网搜索" : " 已关闭联网搜索"));
            kick();
          }
        } catch (e) {
          search.checked = Boolean(a.web_search);
          toast(e.message, 5000);
        } finally {
          search.disabled = LIVE.has(S.sess?.status);
        }
      };
      toggle.checked = a.can_edit;
      toggle.disabled = LIVE.has(d.status);
      toggle.setAttribute("aria-label", a.name + " 允许修改项目文件");
      toggle.onchange = async () => {
        const route = S.route, enabled = toggle.checked;
        toggle.disabled = true;
        try {
          await api("projects/" + route.pid + "/sessions/" + route.sid + "/permissions", { member: a.name, can_edit: enabled });
          if (S.route !== route) return;
          toast("@" + a.name + (enabled ? " 已开启文件修改权限" : " 已切换为只读讨论"));
          kick();
        } catch (e) { toggle.checked = a.can_edit; toggle.disabled = false; toast(e.message); }
      };
      const hintLine = h('<div class="faint" style="font-size:11.8px;margin-top:6px"></div>');
      hintLine.textContent = LIVE.has(d.status)
        ? "当前轮次结束后可修改"
        : "仅此会话生效，切换以上开关将重建该成员上下文";
      panel.append(togglesRow, hintLine);
    });
    return;
  }
  col.append(h(`<div class="goal"><div class="goal-h">${ICON.team}项目与协作流配置</div><div class="kv" style="margin-top:10px">
    <span class="k">工作目录</span><span class="mono">${esc(pi.workspace)}</span>
    <span class="k">配置文件</span><span class="mono">${esc(pi.config)}</span>
    <span class="k">测试命令</span><span class="mono">${esc(pi.test_cmd || "(未设置)")}</span>
    <span class="k">流程链</span><span>${esc(d.settings.steps.join(" → "))} · 打回回到 ${esc(pi.on_reject_goto || "-")} · 最多 ${esc(d.settings.max_rounds)} 轮</span>
    <span class="k">CLI 会话 ID</span><span class="mono" style="">${Object.entries(d.sessions || {}).map(([k, v]) => esc(k) + ": " + esc(v)).join("<br>") || "-"}</span>
  </div></div>`));
  pi.agents.forEach(a => {
    const o = (ov.agents || {})[a.name] || {};
    const cli = o.cli || a.cli, model = o.model ?? a.model;
    const changed = cli !== a.cli;
    const perms = changed ? `<span class="faint">本会话改用 ${esc(CLI_LABEL[cli] || cli)}，权限按该 CLI 的 ${esc(KIND[a.kind])} 角色配置</span>`
      : a.cli === "claude"
        ? `<div class="kv"><span class="k">可用工具</span><span class="perm-list">${a.perms.tools.map(t => `<span class="chip">${esc(t)}</span>`).join("") || "无"}</span>
           <span class="k">自动放行</span><span class="perm-list">${a.perms.allow.map(t => `<span class="chip">${esc(t)}</span>`).join("")}</span>
           <span class="k">其余操作</span><span>dontAsk 模式下一律拒绝</span></div>`
        : `<div class="kv"><span class="k">沙箱模式</span><span class="chip">${esc(a.perms.sandbox)}</span><span class="k">联网搜索</span><span>${a.perms.web_search ? "开" : "关"}</span><span class="k">审批策略</span><span>never（被沙箱拒绝的操作直接返回给模型）</span></div>`;
    col.append(h(`<div class="panel"><h4>${avatar(a.name, false, cli)}<b style="color:var(--text)">${esc(a.name)}</b><span class="chip">${esc(KIND[a.kind] || a.kind)}</span>${cliChip(cli, model)}<span class="chip">${esc(a.auth === "api_key" ? "API Key" : "订阅登录")}</span>${d.settings.steps.includes(a.name) ? "" : '<span class="tag">本会话未参与</span>'}</h4>${perms}</div>`));
  });
}
async function renderTrace() {
  const col = $("#col"); col.innerHTML = `<div class="faint">加载中…</div>`;
  const route = S.route;
  try {
    const data = await api(`projects/${route.pid}/sessions/${route.sid}/trace`);
    if (S.route !== route || S.tab !== "trace") return;
    const t = data.trace || {}, ev = data.eval || {}, cps = data.checkpoints || [], wts = data.worktrees || [];
    const live = LIVE.has(S.sess.status);
    col.innerHTML = "";
    const tags = [
      ev.passed != null ? `<span class="tag ${ev.passed ? "ok" : "bad"}">健康检查 ${ev.passed ? "通过" : "异常"}</span>` : "",
      `<span class="tag">回合 ${t.turns || 0}</span>`,
      t.failed_turns ? `<span class="tag bad">失败回合 ${t.failed_turns}</span>` : "",
      `<span class="tag">耗时 ${t.duration_s || 0}s</span>`,
      `<span class="tag">Tokens ${(t.total_tokens || 0).toLocaleString(uiLanguage)}</span>`,
      t.cost_usd != null ? `<span class="tag" title="CLI 按 API 单价折算的参考值。用订阅登录时不会另外扣费。">按 API 价约 $${Number(t.cost_usd) < 0.01 ? "<0.01" : Number(t.cost_usd).toFixed(2)}</span>` : "",
      `<span class="tag">缓存命中 ${t.context_cache_hits || 0}</span>`,
      `<span class="tag">上下文重置 ${t.context_resets || 0}</span>`,
      t.permission_denials ? `<span class="tag warn">权限拒绝 ${t.permission_denials}</span>` : "",
      t.recoveries ? `<span class="tag warn">中断恢复 ${t.recoveries}</span>` : "",
      t.last_test_passed === true ? `<span class="tag ok">测试通过</span>` : t.last_test_passed === false ? `<span class="tag bad">测试失败</span>` : "",
      t.final_verdict ? `<span class="tag ${t.final_verdict === "PASS" ? "ok" : "bad"}">结论 ${esc(t.final_verdict)}</span>` : "",
    ].filter(Boolean).join("");
    col.append(h(`<div class="goal"><div class="goal-h">${ICON.trace}Trace 运行汇总</div><div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap">${tags}</div></div>`));
    const agents = Object.entries(t.per_agent || {});
    if (agents.length) {
      const rows = agents.map(([name, a]) => `<div class="commit"><span class="sha">${esc(name)}</span><span class="s">回合 ${a.turns}${a.failed ? `（失败 ${a.failed}）` : ""} ·${a.duration_s}s · ${(a.total_tokens || 0).toLocaleString(uiLanguage)} tok · 工具 ${a.actions}${a.permission_denials ? ` · 拒绝 ${a.permission_denials}` : ""}</span></div>`).join("");
      col.append(h(`<div class="panel"><h4>分成员指标</h4>${rows}</div>`));
    }
    const cpPanel = h(`<div class="panel"><h4>Git 安全快照${data.last_checkpoint ? ` <span class="faint mono" style="font-weight:400;">最新: ${esc(data.last_checkpoint)}</span>` : ""}</h4></div>`);
    if (!live && !isChat() && data.last_checkpoint && S.sess.status !== "done" && S.sess.status !== "new") {
      const rr = h(`<button class="btn sm danger" style="margin-left:auto">回滚并续跑</button>`);
      rr.onclick = async () => {
        if (!await askConfirm({ title: "回滚到最近的快照，再继续运行？", danger: true, okText: "回滚并续跑",
          desc: "工作区会回到最近一次安全快照时的状态。" })) return;
        try {
          await api(`projects/${route.pid}/sessions/${route.sid}/continue`, { rollback: true });
          toast("已回滚并继续运行");
          S.tab = "chat"; renderTabs(); renderTab(); kick();
        } catch (e) { toast(e.message, 5000); }
      };
      cpPanel.querySelector("h4").append(rr);
    }
    if (!cps.length) {
      cpPanel.append(h(`<div class="faint" style="">暂无快照。执行成员修改代码或启动脏工作区前会自动创建安全快照。</div>`));
    } else {
      cps.forEach(cp => {
        const row = h(`<div class="commit" style="align-items:center"><span class="sha">${esc(cp.commit.slice(0, 8))}</span><span class="s mono" style="">${esc(cp.ref.replace("refs/agentchat/checkpoints/", ""))}<div class="faint" style="margin-top:1px">${esc(cp.subject)}</div></span><button class="btn sm danger" ${live ? "disabled" : ""}>回滚</button></div>`);
        row.querySelector("button").onclick = async () => {
          if (!await askConfirm({ title: `回滚到快照 ${cp.commit.slice(0, 8)}？`, danger: true, okText: "回滚",
            desc: "回滚前会先自动备份当前状态（before-rollback），需要时还能回来。" })) return;
          try {
            await api(`projects/${route.pid}/sessions/${route.sid}/rollback`, { ref: cp.ref });
            toast("已回滚至 " + cp.commit.slice(0, 8));
            renderTrace(); kick();
          } catch (e) { toast(e.message, 5000); }
        };
        cpPanel.append(row);
      });
    }
    col.append(cpPanel);
    if (wts.length > 1) {
      const wtRows = wts.map(w => `<div class="commit"><span class="sha">${esc((w.HEAD || "").slice(0, 8))}</span><span class="s mono" style="">${esc(w.worktree || "")}${w.branch ? ` <span class="faint">(${esc(w.branch.replace("refs/heads/", ""))})</span>` : ""}</span></div>`).join("");
      col.append(h(`<div class="panel"><h4>Git Worktrees</h4>${wtRows}</div>`));
    }
  } catch (e) { col.innerHTML = `<div style="color:var(--bad)">${esc(e.message)}</div>`; }
}
function renderLog() {
  const col = $("#col");
  col.innerHTML = `<div class="panel"><h4>${ICON.log}Harness 后台进程输出 <span class="faint" style="font-weight:400;">最近 3,000 字符</span></h4><pre class="out" style="max-height:68vh;margin:0">${esc(S.sess.log_tail || "(暂无输出)")}</pre></div>`;
}

/* ============================================================ env doctor */
/* status → [tag class, label]. "installed" only means the program exists; the probe asks the CLI if it is signed in. */
const ENV_STATUS = {
  ready: ["ok", "可用"], installed: ["", "检测中…"], needs_login: ["warn", "未登录"],
  unreachable: ["warn", "连不上"], error: ["bad", "出错"], missing: ["", "未安装"],
};
const ENV_HINT = {
  needs_login: "在终端里登录这个 CLI 后点「重新检测」",
  unreachable: "本机没有服务在这个地址上监听;如需本地模型,先启动 Ollama",
};
function renderEnvDialog(env, probing) {
  const body = $("#dlg-env-body");
  body.innerHTML = "";
  const row = (label, cls, tag, detail, copyCmd = "") => {
    const el = h(`<div class="env-row">
      <span class="tag ${cls}">${esc(tag)}</span>
      <b>${esc(label)}</b>
      <span class="faint mono env-detail" title="${esc(detail)}">${esc(detail)}</span>
      ${copyCmd ? `<button type="button" class="btn sm">复制安装命令</button>` : ""}
    </div>`);
    if (copyCmd) el.querySelector("button").onclick = () => copyText(copyCmd, "已复制安装命令");
    body.append(el);
  };
  const okRow = (ok, missingTag = "未安装") => ok ? ["ok", "可用"] : ["bad", missingTag];
  row("Python", ...okRow(env.python.ok, "版本过低"), env.python.version);
  row("Git", ...okRow(env.git.available), env.git.path || "需安装 Git");
  row("PyWebView", ...(env.pywebview.available ? ["ok", "可用"] : ["", "未安装"]),
    env.pywebview.available ? "原生桌面窗口" : 'pip install -e ".[desktop]"', env.pywebview.available ? "" : 'pip install -e ".[desktop]"');
  for (const c of env.clis) {
    const st = c.status === "installed" && !probing ? ["", "已安装"] : (ENV_STATUS[c.status] || ["", c.status]);
    const detail = c.status === "missing" ? c.install_hint : [ENV_HINT[c.status], c.detail, c.path].filter(Boolean).join(" · ");
    row(c.label, st[0], st[1], detail, c.status === "missing" ? c.install_hint : "");
  }
}
async function loadEnv(openModal = false, force = false) {
  let env;
  try { env = await api("env"); } catch (e) { if (openModal) toast(e.message); return; }
  S.env = env;
  const histBtn = $("#history-lib");
  if (histBtn) histBtn.style.display = env.has_history ? "" : "none";
  if (!openModal) return;
  renderEnvDialog(env, true);            // instant: what is installed
  const dlg = $("#dlg-env");
  if (!dlg.open) dlg.showModal();
  const btn = $("#env-refresh");
  btn.disabled = true;
  try { renderEnvDialog(S.env = await api("env?probe=" + (force ? 2 : 1)), false); }   // then: is it actually signed in
  catch (e) { toast(e.message); renderEnvDialog(env, false); }
  finally { btn.disabled = false; }
}
$("#env-btn").onclick = () => loadEnv(true);
$("#env-refresh").onclick = () => loadEnv(true, true);
$("#env-close").onclick = () => $("#dlg-env").close();

/* ============================================================ boot */
(async () => {
  loadEnv(false);
  await loadTree();
  await render();
  const draft = sessionStorage.getItem(languageDraftKey());
  if (draft !== null && $("#msg")) {
    $("#msg").value = draft;
    $("#msg").dispatchEvent(new Event("input", { bubbles: true }));
  }
  sessionStorage.removeItem(languageDraftKey());
  setInterval(() => loadTree(false), 5000);
  setInterval(() => { if (S.sess && S.route && S.route.view === "session" && LIVE.has(S.sess.status)) renderActivity(); }, 1000);
})();
