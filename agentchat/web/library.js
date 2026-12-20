/* Compact Shared Context bar (#memory-box) & Claude History Library modal */
"use strict";

let _ctxExpanded = false;

/* Subscription quota (5-hour window) for the member's CLI. Shared by every member on that CLI,
   because the quota belongs to the account, not to the member. Returns null when unknown. */
function quotaOf(cli, limits) {
  const q = (limits || {})[cli], w = q && q.five_hour;
  if (!w || typeof w.pct !== "number") return null;
  const now = Date.now() / 1000;
  const reset = w.resets_at && w.resets_at <= now;      // window rolled over since the reading
  const left = w.resets_at ? Math.max(0, w.resets_at - now) : null;
  const hm = left == null ? "" : `${Math.floor(left / 3600)}:${String(Math.floor(left % 3600 / 60)).padStart(2, "0")}`;
  const wk = q.weekly && typeof q.weekly.pct === "number" && !(q.weekly.resets_at && q.weekly.resets_at <= now)
    ? Math.round(q.weekly.pct) : null;
  const pct = reset ? 0 : Math.min(100, Math.round(w.pct));
  const level = reset ? "" : (pct >= 95 || w.status === "rejected") ? "bad" : pct >= 80 ? "warn" : "";
  const label = reset ? "5h 已重置" : `5h ${pct}%` + (hm ? ` · ${hm} 后重置` : "") + (wk != null ? ` · 本周 ${wk}%` : "");
  const tip = (reset ? "5h 窗口已重置" : `5h 窗口已用 ${pct}%`) + (wk != null ? ` · 本周已用 ${wk}%` : "") +
    (q.at ? ` · 读数来自 ${ago(new Date(q.at * 1000).toISOString())}` : "");
  return { pct, level, label, tip };
}

function showMemory() {
  const box = $("#memory-box"), d = S.sess;
  if (!box || !d) return;
  const entries = Object.entries(d.context || {});
  const hasNote = !!(d.note && d.note.trim());
  const cliOf = name => (d.context[name] || {}).cli || ((d.settings?.members || []).find(m => m.name === name) || {}).cli;
  const quota = Object.fromEntries(entries.map(([name]) => [name, quotaOf(cliOf(name), d.limits)]));
  const anyFail = entries.some(([name, v]) => v.ok === false || quota[name]?.level === "bad");

  const pills = entries.map(([name, v]) => {
    const usage = v.usage || {};
    const cached = usage.cached_input_tokens || usage.cache_read_tokens || usage.cache_read_input_tokens || 0;
    const budget = Math.max(1, v.budget || 80000);
    const pct = Math.min(100, Math.round(((v.sent || 0) / budget) * 100));
    const barColor = v.ok === false ? "var(--bad)" : pct > 85 ? "var(--warn)" : "var(--accent)";
    const parts = [
      v.resumed ? "增量续接" : "重建上下文",
      `${((v.sent || 0) / 1000).toFixed(1)}k / ${Math.round(budget / 1000)}k 字`,
    ];
    if (v.folded) parts.push(`折叠 ${v.folded} 条`);
    if (v.hits) parts.push(`缓存命中 ${v.hits}`);
    if (cached) parts.push(`模型缓存 ${cached.toLocaleString(uiLanguage)} tok`);
    if (v.ok === false) parts.push("上次调用失败");
    const q = quota[name];
    return `<span class="ctx-pill" title="${esc(parts.join(" · "))}">` +
      `<b>${esc(name)}</b>` +
      `<span class="ctx-bar"><i style="width:${pct}%;background:${barColor}"></i></span>` +
      `<span>${esc(parts.join(" · "))}</span>` +
      (q ? `<span class="ctx-quota ${q.level}" title="${esc(q.tip)}">` +
        `<span class="ctx-bar"><i style="width:${q.pct}%"></i></span>${esc(q.label)}</span>` : "") +
      `</span>`;
  }).join("");

  const pinIcon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M12 2a7 7 0 0 0-4 12.75V17a1 1 0 0 0 1 1h6a1 1 0 0 0 1-1v-2.25A7 7 0 0 0 12 2Z"/><path d="M9 21h6"/></svg>';
  const showDetails = _ctxExpanded || anyFail;

  box.innerHTML =
    `<div class="ctx-head">` +
      `<span class="ctx-title">${pinIcon}共享约束</span>` +
      (!hasNote ? `<span class="faint" style="">未设置（可固定任务目标、禁改文件与验收标准）</span>` : "") +
      `<span style="flex:1"></span>` +
      (entries.length ? `<button type="button" class="link-btn" id="toggle-ctx-metrics">${showDetails ? "收起用量 ▴" : `上下文用量 (${entries.length}) ▾`}</button>` : "") +
      `<button type="button" class="link-btn" id="edit-note">${hasNote ? "编辑约束" : "+ 添加约束"}</button>` +
      `<button type="button" class="link-btn" id="rebuild-room" title="让各成员下次发言时从原文重新构建压缩上下文">下轮压缩</button>` +
    `</div>` +
    (hasNote ? `<div class="ctx-note">${esc(d.note)}</div>` : "") +
    (pills && showDetails ? `<div class="ctx-metrics">${pills}</div>` : "");

  const tog = $("#toggle-ctx-metrics", box);
  if (tog) tog.onclick = () => { _ctxExpanded = !_ctxExpanded; showMemory(); };

  $("#rebuild-room", box).onclick = async () => {
    try {
      await api("projects/" + S.route.pid + "/sessions/" + S.route.sid + "/compact", {});
      toast("已安排各成员下轮重建上下文（原始记录完整保留）");
    } catch (e) { toast(e.message); }
  };

  $("#edit-note", box).onclick = async () => {
    const route = S.route;
    const text = await askInput({
      title: "编辑共享固定约束",
      desc: "所有成员每轮都会收到此内容（最多 1,600 字）。保存后将自动重建各成员的上下文。",
      value: d.note || "",
      multiline: true,
      maxLen: 1600,
      placeholder: "例如：\n- 任务目标：优化首屏渲染性能\n- 禁止改动：agentchat/evidence.py\n- 验收标准：单元测试全部通过",
    });
    if (text === null || text === d.note) return;
    try {
      await api("projects/" + route.pid + "/sessions/" + route.sid + "/note", { text });
      toast(text.trim() ? "固定约束已更新" : "已清空固定约束");
      await refreshSession(false);
    } catch (e) { toast(e.message); }
  };
}

/* ---------------- Claude History Library Modal */
const libStyle = document.createElement("style");
libStyle.textContent = `
#lib-dlg {
  width: min(1140px, 95vw);
  height: min(86vh, 860px);
  padding: 0;
  overflow: hidden;
}
.lib-shell {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: var(--bg);
}
.lib-top {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  padding: 13px 18px;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
}
.lib-brand {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-weight: 700;
  
  margin-right: 6px;
}
.lib-brand svg { width: 18px; height: 18px; color: var(--muted); }
.lib-search {
  position: relative;
  flex: 1;
  min-width: 180px;
}
.lib-search svg {
  position: absolute;
  left: 10px;
  top: 50%;
  transform: translateY(-50%);
  width: 14px;
  height: 14px;
  color: var(--faint);
  pointer-events: none;
}
.lib-top .inp { width: auto; padding: 6px 10px; }
#lq, .lib-search input.inp { width: 100%; padding-left: 32px; }

.lib-main {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 350px 1fr;
}
.lib-left {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--border);
  background: var(--side);
}
#lrows {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.lib-row {
  display: block;
  width: 100%;
  padding: 10px 12px;
  text-align: left;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  color: inherit;
  cursor: pointer;
  overflow-wrap: anywhere;
  position: relative;
}
.lib-row:hover {
  background: var(--hover);
}
.lib-row[aria-current="true"] {
  background: var(--surface);
  border-color: var(--border);
  box-shadow: var(--shadow-xs);
}
.lib-row[aria-current="true"]::before {
  content: "";
  position: absolute;
  left: 0;
  top: 9px;
  bottom: 9px;
  width: 3px;
  border-radius: 0 4px 4px 0;
  background: var(--accent);
}
.lib-row-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  
  color: var(--faint);
  margin-bottom: 4px;
}
.lib-src {
  padding: 0.5px 6px;
  border-radius: 5px;
  font-weight: 600;
  
  background: var(--surface-2);
  color: var(--muted);
  border: 1px solid var(--border);
}
.lib-row-title {
  
  font-weight: 550;
  color: var(--text);
  line-height: 1.45;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.lib-left-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 8px 12px;
  border-top: 1px solid var(--border);
  background: var(--surface);
  
}

.lib-right {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--bg);
}
#lbody {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin: 0;
  padding: 18px 24px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  
  contain: content;
  overflow-anchor: none;
  scrollbar-gutter: stable;
}
.lib-empty {
  height: 100%;
  display: grid;
  place-items: center;
  text-align: center;
  color: var(--faint);
  padding: 32px;
  
  line-height: 1.7;
}
.lib-turn-h {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 18px 0 6px;
  padding-top: 12px;
  border-top: 1px solid var(--border);
  
  font-weight: 650;
}
.lib-turn-h:first-child { margin-top: 0; padding-top: 0; border-top: 0; }
.lib-turn-h.u { color: var(--text); }
.lib-turn-h.a { color: var(--muted); }
.lib-turn-h time { color: var(--faint); font-weight: 400;   }

.lib-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 10px 18px;
  background: var(--surface);
  border-top: 1px solid var(--border);
}
.lib-pager {
  display: flex;
  gap: 6px;
  align-items: center;
}
#pageDoc { width: 64px; text-align: center; padding: 4px 6px; }
.lib-fork-bar {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}
#lproject { min-width: 170px; max-width: 240px; padding: 5px 10px; }

@media (max-width: 820px) {
  .lib-main { grid-template-columns: 1fr; grid-template-rows: 38% 1fr; }
  .lib-left { border-right: 0; border-bottom: 1px solid var(--border); }
}
`;
document.head.append(libStyle);

const lib = h(`
<dialog id="lib-dlg">
  <div class="lib-shell">
    <div class="lib-top">
      <span class="lib-brand">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2Z"/><path d="M8 7h8M8 11h6"/></svg>
        Claude 历史库
      </span>
      <div class="lib-search">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
        <input class="inp" id="lq" placeholder="全文检索历史会话标题或正文…">
      </div>
      <input type="date" id="lday" class="inp" style="width:148px">
      <select id="lsrc" class="inp"><option value="">全部来源</option></select>
      <button class="btn sm" id="lclear" type="button">全部日期</button>
      <button class="icon-btn" id="lx" type="button" title="关闭 (Esc)">×</button>
    </div>
    <div class="lib-main">
      <aside class="lib-left">
        <div id="lrows"></div>
        <div class="lib-left-foot">
          <span id="ln" class="faint"></span>
          <div style="display:flex;gap:4px">
            <button class="btn sm" id="lprev" type="button">上一页</button>
            <button class="btn sm" id="lnext" type="button">下一页</button>
          </div>
        </div>
      </aside>
      <section class="lib-right">
        <div id="lbody"></div>
        <div class="lib-foot">
          <div class="lib-pager" id="lib-doc-tools" style="display:none">
            <button class="btn sm" id="prevDoc" type="button">← 上一段</button>
            <input id="pageDoc" class="inp" type="number" min="1" aria-label="跳转到段">
            <span id="pageTotal" class="faint" style=""></span>
            <button class="btn sm" id="nextDoc" type="button">下一段 →</button>
            <button class="btn sm" id="endDoc" type="button">末段</button>
          </div>
          <div class="lib-fork-bar">
            <span class="muted" style="">续聊至：</span>
            <select id="lproject" class="inp"></select>
            <button class="btn primary" id="lfork" type="button" disabled>在项目中续聊</button>
          </div>
        </div>
      </section>
    </div>
  </div>
</dialog>`);
document.body.append(lib);

const historySources = {
  "Claude Code": "Claude Code",
  "Desktop \u4e91\u7aef": "Desktop 云端",
  "Cowork": "Cowork",
  "\u4e34\u65f6\u5bf9\u8bdd": "临时对话",
  "\u5b50\u4ee3\u7406": "子代理",
  "\u8f93\u5165\u5386\u53f2": "输入历史",
};
const historySourceLabel = source => historySources[source] || source;
for (const [value, label] of Object.entries(historySources)) {
  $("#lsrc").add(new Option(label, value));
}

const reader = $("#lbody"), results = $("#lrows"), tools = $("#lib-doc-tools");
let offset = 0, chosen = "", delay, listing, reading, page = 0, pages = 0;
const cache = new Map();

function formatHistoryBody(raw) {
  const escaped = esc(raw || "");
  return escaped.replace(/^## (\u7528\u6237|Claude)\s+([^\n]*)$/gm, (_, who, ts) => {
    const isUser = who === "\u7528\u6237";
    const niceTs = ts.trim() ? `<time>${ts.trim()}</time>` : "";
    return `<div class="lib-turn-h ${isUser ? "u" : "a"}"><span>${isUser ? "● 用户" : "◆ Claude"}</span>${niceTs}</div>`;
  });
}

function resetDoc() {
  reading?.abort();
  chosen = "";
  $("#lfork").disabled = true;
  tools.style.display = "none";
  reader.innerHTML = `<div class="lib-empty"><div><b style="color:var(--text);display:block;margin-bottom:6px;">从左侧选择一条历史会话预览</b>长对话自动分段加载，可输入段号快速跳转。<br>点击右下角「在项目中续聊」会将文字记录安全导入所选项目，勾选回复对象后即可无缝继续对话。</div></div>`;
}

function selectRow(b) {
  results.querySelector('[aria-current]')?.removeAttribute("aria-current");
  b.setAttribute("aria-current", "true");
}

async function readPage(id, number) {
  reading?.abort();
  const req = reading = new AbortController(), key = id + ":" + number;
  chosen = id;
  $("#lfork").disabled = true;
  tools.style.display = "none";
  reader.innerHTML = `<div class="lib-empty">正在读取内容…</div>`;
  try {
    let doc = cache.get(key);
    if (!doc) doc = await api("library?" + new URLSearchParams({ id, page: number }), undefined, req.signal);
    if (req.signal.aborted || chosen !== id) return;
    if (!Number.isInteger(doc.pages)) throw Error("请重新启动新版 AgentChat 服务");
    cache.delete(key); cache.set(key, doc);
    if (cache.size > 32) cache.delete(cache.keys().next().value);
    page = doc.page; pages = doc.pages;
    reader.innerHTML = formatHistoryBody(doc.body);
    reader.scrollTop = 0;
    tools.style.display = pages > 1 ? "flex" : "none";
    $("#prevDoc").disabled = page === 0;
    $("#nextDoc").disabled = $("#endDoc").disabled = page === pages - 1;
    $("#pageDoc").value = page + 1;
    $("#pageDoc").max = pages;
    $("#pageTotal").textContent = "/ " + pages + " 段";
    $("#lfork").disabled = false;
  } catch (e) {
    if (!req.signal.aborted) reader.innerHTML = `<div class="lib-empty" style="color:var(--bad)">${esc(e.message)}</div>`;
  }
}

$("#prevDoc").onclick = () => readPage(chosen, page - 1);
$("#nextDoc").onclick = () => readPage(chosen, page + 1);
$("#endDoc").onclick = () => readPage(chosen, pages - 1);
$("#pageDoc").onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); e.target.blur(); } };
$("#pageDoc").onchange = e => {
  const n = Math.min(pages, Math.max(1, parseInt(e.target.value) || 1));
  e.target.value = n;
  if (n !== page + 1) readPage(chosen, n - 1);
};

async function lookup() {
  clearTimeout(delay); listing?.abort(); resetDoc();
  const req = listing = new AbortController();
  results.replaceChildren();
  $("#ln").textContent = "检索中…";
  try {
    const d = await api("library?" + new URLSearchParams({ q: $("#lq").value, day: $("#lday").value, source: $("#lsrc").value, offset }), undefined, req.signal);
    if (req.signal.aborted) return;
    $("#ln").textContent = `${d.total} 条 · 第 ${1 + offset / 50} 页`;
    $("#lprev").disabled = !offset;
    $("#lnext").disabled = offset + 50 >= d.total;
    results.scrollTop = 0;
    if (!d.rows.length) {
      results.append(h(`<div class="faint" style="padding:28px 14px;text-align:center;">当前筛选条件下没有记录。<br>可尝试点击上方「全部日期」扩大范围。</div>`));
      return;
    }
    for (const r of d.rows) {
      const dateStr = r.stamp ? new Date(r.stamp).toLocaleDateString("sv-SE") : "";
      const b = h(`<button type="button" class="lib-row">
        <div class="lib-row-meta">
          <span class="lib-src">${esc(historySourceLabel(r.source))}</span>
          <span>${esc(dateStr)}</span>
          <span style="margin-left:auto">${r.n} 条</span>
        </div>
        <div class="lib-row-title">${esc((r.title || "(无标题)").slice(0, 110))}</div>
      </button>`);
      b.onclick = () => { selectRow(b); readPage(r.id, 0); };
      results.append(b);
    }
  } catch (e) {
    if (!req.signal.aborted) {
      $("#ln").textContent = "未就绪";
      reader.innerHTML = `<div class="lib-empty" style="color:var(--bad)">${esc(e.message)}</div>`;
    }
  }
}

lib.onclose = () => { clearTimeout(delay); listing?.abort(); resetDoc(); cache.clear(); };
$("#history-lib").onclick = () => {
  const sel = $("#lproject"); sel.replaceChildren();
  for (const p of S.tree.projects) if (!p.error) sel.add(new Option(p.name, p.id));
  if (S.route?.pid) sel.value = S.route.pid;
  $("#lday").value = "";
  $("#lq").value = ""; $("#lsrc").value = ""; offset = 0;
  lib.showModal();
  lookup();
};
$("#lx").onclick = () => lib.close();
$("#lclear").onclick = () => { $("#lday").value = ""; offset = 0; lookup(); };
$("#lprev").onclick = () => { offset = Math.max(0, offset - 50); lookup(); };
$("#lnext").onclick = () => { offset += 50; lookup(); };
for (const id of ["#lq", "#lday", "#lsrc"]) {
  $(id).oninput = () => { listing?.abort(); reading?.abort(); clearTimeout(delay); offset = 0; delay = setTimeout(lookup, 240); };
}
$("#lfork").onclick = async () => {
  const pid = $("#lproject").value;
  if (!chosen || !pid) return;
  $("#lfork").disabled = true;
  try {
    const r = await api("library/fork", { project: pid, id: chosen });
    lib.close();
    await loadTree();
    toast("已导入历史会话");
    go("#/s/" + encodeURIComponent(pid) + "/" + encodeURIComponent(r.id));
  } catch (e) {
    toast(e.message, 4000);
    $("#lfork").disabled = false;
  }
};

showMemory();
