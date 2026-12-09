// 重建：需求度（0-100）仪表 + 5 项指标说明 + 硬触发提示 + 一键推荐配置 + 手动重建 + 类型拆分建议。
import { apiGet, apiPost } from "../api.js";
import { $, esc, toast, tip, fmtTime, num, state, delegate, fillSelect, confirmDo } from "../ui.js";
import { METRICS, HARD_TRIGGERS, REBUILD_RECOMMEND, SCORE_HINT } from "../meta.js";

let lastType = "";
let proposals = [];
let current = null;
let inSimMin = null;

function template() {
  return '<div class="page-head"><h2>重建需求度' + tip(SCORE_HINT) + "</h2>" +
    '<div class="row tight"><button class="btn" data-act="load-score">计算需求度</button>' +
    '<button class="btn" data-act="recommend">一键填入推荐配置</button></div></div>' +
    '<div class="toolbar"><label class="inline">类型<select id="rebuild-type"></select></label>' +
    '<button class="btn danger" data-act="run-rebuild">手动重建' +
    tip("确定性算法重建章结构（聚类合并/拆分超长条目），重建前后做字符多重集校验，失败自动回滚。") + "</button></div>" +
    '<div class="gauge"><div class="gauge-fill" id="gauge-fill"></div><span id="gauge-text">--</span></div>' +
    '<p class="muted" id="score-note"></p>' +
    '<div id="metrics" class="metrics"></div>' +
    '<div id="triggers" class="triggers"></div>' +
    '<h3>指标含义与权重</h3><div class="legend">' + METRICS.map(function (item) {
      return '<div class="legend-row"><b>' + esc(item.label) + "</b>" + badgeWeight(item.weight) +
        '<span class="muted">' + esc(item.desc) + "</span></div>";
    }).join("") + "</div>" +
    '<h3>硬触发（任一命中即强烈建议重建）</h3><div class="legend">' + HARD_TRIGGERS.map(function (item) {
      return '<div class="legend-row"><b>' + esc(item.label) + "</b>" +
        '<span class="badge">阈值 ' + Number(item.threshold) + "</span>" +
        '<span class="muted">' + esc(item.desc) + "</span></div>";
    }).join("") + "</div>" +
    '<h3>类型拆分建议' + tip("种类是最高层级、只由你手动授予窗口；当一个类型里混进边界明显不同的一类内容时，插件可以提议拆成新指南。提议只是建议，插件绝不自动拆分，必须由你审阅后决定。") + "</h3>" +
    '<div class="row tight"><button class="btn" data-act="gen-proposals">根据当前库生成拆分建议' +
    tip("只看已有内容与库内向量，不写条目、不改类型；生成的是待审提议，采纳前没有任何实际变化。") + "</button></div>" +
    '<p class="muted small">当前生效的凝聚门槛：<b id="split-threshold">—</b>（可在「设置 · 重建」调整；越低越容易提议、边界越不可靠）。默认没有任何指南会被注入；拆分同样不会自动发生。</p><div id="split-proposals"></div><div id="split-drawer"></div>' +
    '<h3>重建历史</h3><div id="rebuild-history"></div>';
}

function badgeWeight(weight) { return '<span class="badge">权重 ' + weight + "</span>"; }

function typeId() {
  return $("rebuild-type").value || (state.types[0] && state.types[0].type_id) || "";
}

function renderMetrics(metrics) {
  const score = Number(metrics.score || 0);
  $("gauge-fill").style.width = Math.max(0, Math.min(100, score)) + "%";
  $("gauge-text").textContent = score.toFixed(1) + " / 100";
  const threshold = Number((state.settings && state.settings.rebuild && state.settings.rebuild.threshold) || 65);
  $("score-note").innerHTML = score >= threshold
    ? '<span class="warn">已超过自动重建阈值 ' + threshold + "，结构该整理了。</span>"
    : "未达自动重建阈值 " + threshold + "（阈值可在「设置 · 重建」调整）。";
  $("metrics").innerHTML = METRICS.map(function (item) {
    const value = Number(metrics[item.key] || 0);
    return '<div class="metric"><span>' + esc(item.label) + tip(item.desc) + "</span>" +
      '<div class="bar"><i style="width:' + Math.round(value * 100) + '%"></i></div>' +
      "<b>" + value.toFixed(3) + "</b></div>";
  }).join("");
  const hits = metrics.hard_triggers || [];
  $("triggers").innerHTML = hits.length
    ? hits.map(function (item) { return '<p class="warn">硬触发：' + esc(item) + "</p>"; }).join("")
    : '<p class="muted">当前没有硬触发。</p>';
}

function proposalCard(row, index) {
  const entries = (row.entries || []).map(function (entry) {
    return '<li><span class="mono muted">' + esc(entry.entry_id) + "</span> " + esc(entry.title || "") +
      (entry.chapter_title ? ' <span class="badge">' + esc(entry.chapter_title) + "</span>" : "") + "</li>";
  }).join("");
  return '<div class="prop-card"><div class="prop-head"><b>' + esc(row.suggested_name || "未命名新指南") + "</b>" +
    '<span class="badge">迁移 ' + Number(row.entry_count || 0) + " 条 / 原类型共 " + Number(row.source_entry_count || 0) + " 条</span>" +
    '<span class="badge">来源：' + esc(row.source_type_name || row.source_type_id || "") + "</span>" +
    (row.basis === "vector" ? '<span class="badge">向量聚类</span>' : '<span class="badge">章节启发式</span>') + "</div>" +
    '<p class="muted">' + esc(row.suggested_description || "（暂无边界说明，采纳时可修改）") + "</p>" +
    '<p class="muted small">' + esc(row.rationale || "") + "</p>" +
    '<div class="row tight"><button class="btn primary" data-act="review" data-index="' + index + '">审阅</button></div>' +
    '<details class="rec"><summary>展开条目列表（' + Number(row.entry_count || 0) + " 条）</summary>" +
    '<ul class="prop-list">' + entries + "</ul></details></div>";
}

function renderProposals() {
  const box = $("split-proposals");
  if (!box) return;
  if (!proposals.length) {
    box.innerHTML = '<div class="empty-state"><h3>暂无待审的拆分建议</h3><p class="muted">' +
      "点上方按钮生成一次。库太小时不会提议（默认原类型至少 24 条、每个候选簇至少 5 条，且两簇边界要足够清楚）。</p>" +
      zeroHint() + "</div>";
    return;
  }
  box.innerHTML = proposals.map(proposalCard).join("");
}

function zeroHint() {
  if (inSimMin == null) return "";
  return '<p class="muted">当前门槛 ' + inSimMin.toFixed(2) +
    "：库内没有足够凝聚的独立簇。可到「设置 · 重建」把「拆分提议凝聚门槛」调低（越小越容易提议），" +
    "或接入 embedding 后走向量路径（向量路径另用 0.62 阈值）。</p>";
}

function applyThreshold(value) {
  if (value == null || !isFinite(Number(value))) return;
  inSimMin = Number(value);
  const node = $("split-threshold");
  if (node) node.textContent = inSimMin.toFixed(2);
}

function drawerRow(row, entry) {
  return '<label><input type="checkbox" data-entry="' + esc(entry.entry_id) + '"' +
    (entry.missing ? "" : " checked") + (entry.missing ? " disabled" : "") + " /> " +
    esc(entry.title || entry.entry_id) +
    (entry.chapter_title ? ' <span class="badge">' + esc(entry.chapter_title) + "</span>" : "") +
    (entry.missing ? ' <span class="badge warn">已不存在</span>' : "") + "</label>";
}

function openDrawer(index) {
  const row = proposals[index];
  if (!row) return;
  current = row;
  $("split-drawer").innerHTML = '<div class="drawer"><h3>审阅拆分建议</h3>' +
    '<div class="field"><span class="field-label">新指南名字</span><input id="drawer-name" value="' +
    esc(row.suggested_name || "") + '" /></div>' +
    '<div class="field"><span class="field-label">边界说明（必填）' +
    tip("一句话说明这个种类管什么、不管什么，便于和原类型区分边界。") + "</span>" +
    '<input id="drawer-desc" value="' + esc(row.suggested_description || "") + '" /></div>' +
    '<p class="muted small">勾选要迁移到新类型的条目（默认全选提议集合）。' +
    "「种类」是最高层级；迁移后这些条目的章节会自动归入新类型的「迁移条目」章。</p>" +
    '<p class="muted" id="drawer-count"></p><div class="drawer-list">' +
    (row.entries || []).map(function (entry) { return drawerRow(row, entry); }).join("") + "</div>" +
    '<div class="row tight"><button class="btn primary" data-act="accept">创建新类型并迁移</button>' +
    '<button class="btn" data-act="reject">忽略这条</button>' +
    '<button class="btn" data-act="close-drawer">取消</button></div></div>';
  const drawer = $("split-drawer");
  drawer.querySelectorAll("input[type=checkbox]").forEach(function (node) {
    node.addEventListener("change", updateCount);
  });
  updateCount();
}

function updateCount() {
  const box = $("split-drawer");
  if (!box || !current) return;
  const checked = box.querySelectorAll("input[type=checkbox]:checked").length;
  const total = Number(current.source_entry_count || 0);
  const note = $("drawer-count");
  if (note) note.textContent = "迁移后原类型剩 " + Math.max(0, total - checked) + " 条 / 新类型 " + checked + " 条";
}

async function loadProposals() {
  try {
    const data = await apiGet("panel/proposals");
    proposals = data.items || [];
    applyThreshold(data.in_sim_min);
    current = null;
    $("split-drawer").innerHTML = "";
    renderProposals();
  } catch (err) { toast("读取拆分建议失败：" + err.message, true); }
}

async function generateProposals() {
  try {
    const data = await apiPost("panel/proposals/generate", {});
    applyThreshold(data.in_sim_min);
    const created = Number(data.created || 0);
    toast(created ? "已生成 " + created + " 条拆分建议（待你审阅）"
      : "0 条：当前门槛 " + Number(data.in_sim_min || 0).toFixed(2) +
        " 下没有足够凝聚的独立簇（可到设置里调低门槛，或接入 embedding 后走向量路径）");
    await loadProposals();
  } catch (err) { toast("生成拆分建议失败：" + err.message, true); }
}

function drawerPayload(action) {
  const box = $("split-drawer");
  const ids = Array.prototype.map.call(box.querySelectorAll("input[type=checkbox]:checked"),
    function (node) { return node.dataset.entry; });
  return { proposal_id: current ? current.proposal_id : "", action: action,
    name: ($("drawer-name") || {}).value, description: ($("drawer-desc") || {}).value, entry_ids: ids };
}

async function acceptProposal() {
  if (!current) return;
  try {
    const payload = drawerPayload("accept");
    const data = await apiPost("panel/proposals/decide", payload);
    toast("已创建新类型并迁移 " + Number(data.moved || 0) + " 条条目");
    await loadProposals();
    await loadScore();
  } catch (err) { toast("采纳失败：" + err.message, true); }
}

async function rejectProposal() {
  if (!current) return;
  try {
    await apiPost("panel/proposals/decide", { proposal_id: current.proposal_id, action: "reject" });
    toast("已忽略这条建议（库没有改动）");
    await loadProposals();
  } catch (err) { toast("忽略失败：" + err.message, true); }
}

async function loadScore() {
  const id = typeId();
  if (!id) return toast("还没有类型，先到「类型管理」新建", true);
  lastType = id;
  const data = await apiGet("panel/rebuild/score?type_id=" + encodeURIComponent(id));
  renderMetrics(data.metrics || {});
  loadHistory();
}

async function runRebuild() {
  const id = typeId();
  if (!id) return toast("还没有类型", true);
  if (!(await confirmDo("确认手动重建类型「" + (state.types.find(function (t) { return t.type_id === id; }) || {}).name +
    "」？重建会写库并调整章结构（有前后校验与回滚）。"))) return;
  try {
    const data = await apiPost("panel/rebuild", { type_id: id });
    toast("重建完成");
    lastType = "";
    await loadScore();
    await loadProposals();
    $("triggers").innerHTML += '<details class="rec"><summary>重建结果</summary><pre class="report">' +
      esc(JSON.stringify(data.result, null, 2)) + "</pre></details>";
  } catch (err) { toast("重建失败：" + err.message, true); }
}

async function fillRecommend() {
  try {
    await apiPost("panel/settings", { settings: { rebuild: Object.assign({}, REBUILD_RECOMMEND) } });
    state.settings = Object.assign({}, state.settings, { rebuild: Object.assign({}, REBUILD_RECOMMEND) });
    toast("已写入推荐配置：阈值 " + REBUILD_RECOMMEND.threshold + " / 自动重建关闭 / 最少 " +
      REBUILD_RECOMMEND.min_entries + " 条");
    loadScore();
  } catch (err) { toast("写入推荐配置失败：" + err.message, true); }
}

async function loadHistory() {
  const data = await apiGet("panel/rebuild/history?limit=20");
  const items = data.items || [];
  $("rebuild-history").innerHTML = items.length ? items.map(function (item) {
    return '<details class="rec"><summary><span class="mono muted">' + esc(fmtTime(item.created_at || item.started_at)) +
      '</span> <span class="ellipsis">' + esc((item.reason || "") + " score=" + num(item.score, 1)) +
      "</span></summary><pre class=\"report\">" + esc(JSON.stringify(item, null, 2)) + "</pre></details>";
  }).join("") : '<p class="muted">暂无重建记录。</p>';
}

function bind(root) {
  delegate(root, {
    "load-score": function () { loadScore().catch(function (err) { toast("计算需求度失败：" + err.message, true); }); },
    "run-rebuild": function () { runRebuild(); },
    recommend: function () { fillRecommend(); },
    "gen-proposals": function () { generateProposals(); },
    review: function (node) { openDrawer(Number(node.dataset.index)); },
    accept: function () { acceptProposal(); },
    reject: function () { rejectProposal(); },
    "close-drawer": function () { current = null; $("split-drawer").innerHTML = ""; },
  }, { "rebuild-type": function () { loadScore(); } });
  fillSelect($("rebuild-type"), state.types, "type_id", "name");
}

const view = {
  id: "rebuild",
  title: "重建",
  desc: "查看需求度与指标，手动重建、审阅类型拆分建议",
  mount: function (root) { root.innerHTML = template(); bind(root); },
  refresh: function () {
    const select = $("rebuild-type");
    const currentSelect = select && select.value;
    fillSelect(select, state.types, "type_id", "name");
    if (currentSelect) select.value = currentSelect;
    loadProposals();
    return loadScore().catch(function (err) { toast("读取需求度失败：" + err.message, true); });
  },
};

export default view;
