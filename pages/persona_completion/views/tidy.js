// 整理审阅（视图层）：一次 GET 拉全部待审方案 → 选方案 → 渲染蓝图详情（tidy/blueprint.js）+ 采纳/驳回/回滚动作。
// 折叠只预渲染 60 字摘要；条目全文在展开时从内存 map 注入（不预渲染、不逐条发请求）。
import { apiGet, apiPost } from "../api.js";
import { esc, toast, tip, fmtTime, confirmDo, delegate, goTab } from "../ui.js";
import { renderProposal, entryWarnHtml } from "./tidy/blueprint.js";

// 兼容既有前端契约测试与外部调用：蓝图详情仍在 tidy/blueprint.js，这里透传命名导出。
export { renderProposal };

// 当前页状态：待审方案列表、选中的方案、最近一次动作结果、健康信息。
const store = { items: [], active: "", outcome: null, health: {} };

export function emptyHtml(health) {
  const h = health || {};
  const failure = h.ok === false
    ? '<div class="report" style="border:2px solid var(--danger);border-radius:8px;padding:10px;margin:8px 0">' +
      '<b class="warn">方案未生成（上次整理失败）</b><div class="small">原因：' + esc(h.reason || "未知") +
      " · provider=" + esc(h.provider || "—") + " · model=" + esc(h.model || "—") +
      (h.status_code ? " · HTTP " + esc(h.status_code) : "") + " · 建议：" + esc(h.advice || "见诊断页") +
      "</div></div>"
    : "";
  return failure + '<div class="empty-state"><h3>当前没有待审阅的整理方案</h3>' +
    '<p class="muted small">语义整理方案来自「全量重建」预览：生成后先存为 pending，在审阅页核对蓝图与变更，再决定采纳/驳回。</p>' +
    '<ol><li>到「全量重建」点「生成重建方案（预览）」，进度条走完后回到本页。</li>' +
    "<li>回到本页点「刷新待审方案」，蓝图树与 ops 变更会出现在这里。</li>" +
    "<li>核对章名/节名是否概括内容、合并是否删掉不该删的正文，再采纳。</li></ol></div>";
}

// 降级横幅：只有「真的没走 LLM」才允许出现机械整理；部分批次失败但已出蓝图时必须如实说「仍为 LLM 蓝图、未降级」。
// 用户裁决：机械整理会不准 —— 有 LLM 产出时禁止把它说成机械整理，也不引导用户走机械路径。
const PARTIAL_LABELS = { llm_timeout: "部分批次超时", llm_error: "部分批次调用失败", bad_json: "部分批次格式错误" };

// 本次是否真的走成了 LLM 语义路径：blueprint=LLM 蓝图，semantic=Jev 语义裁决；否则为空。
function llmPath(item) {
  const preview = item.preview || {};
  const report = item.report || {};
  const tidy = report.tidy || {};
  const mode = String(preview.mode || report.semantic || "");
  if (mode === "blueprint" || mode === "semantic") return mode;
  if ((preview.blueprint || []).length) return "blueprint";
  return Number(tidy.blueprint_chapters || 0) + Number(tidy.blueprint_entries || 0) > 0 ? "blueprint" : "";
}

function bannerHtml(head, reason, detail) {
  return '<div class="report" style="border:2px solid var(--warn);border-radius:8px;padding:10px;margin:8px 0">' +
    '<div class="warn"><b>' + head + "</b></div>" +
    (reason ? '<div class="small">原因：' + esc(reason) + "</div>" : "") +
    '<div class="muted small">' + detail + "</div></div>";
}

export function degradeBanner(item) {
  const report = item.report || {};
  const tidy = report.tidy || {};
  const code = String(tidy.degrade_code || "");
  const reason = String(tidy.degrade_reason || "");
  if (!item.report || (!code && !reason && !report.semantic && !report.degrade_reason)) return "";
  const detail = "provider=" + esc(tidy.provider || "—") + " · model=" + esc(tidy.model || "—") +
    " · 候选 " + esc(tidy.candidates_unique || 0) + " 条 · " + esc(tidy.batches || 0) + " 批";
  const path = llmPath(item);
  if (path) {
    if (!code) return "";  // LLM 语义路径全绿：无需打扰
    const label = PARTIAL_LABELS[code] || "部分批次失败";
    const head = label + "（" + esc(code) + "），已按成功批次出" + (path === "blueprint" ? "蓝图" : "方案") +
      "；本次仍为 LLM 语义" + (path === "blueprint" ? "蓝图" : "裁决") + "，未降级；如需完整结果可重跑。";
    return bannerHtml(head, reason || label, detail);
  }
  // 真正没走 LLM：只有这里允许出现「机械整理」，措辞中性、不给用户推荐机械路径。
  let head;
  if (code === "no_chat_provider") {
    head = "本次没有可用的文本生成 provider，只做了机械整理（结构分节/去重，无 LLM 语义改写）；结果可能不准，配置 provider 后可重跑。";
  } else if (code === "no_candidates") {
    head = "没有可用候选条目，本次未调用 LLM、未产出语义方案；请先确认素材已正常解析。";
  } else if (code) {
    head = "本次 LLM 未产出可用蓝图（" + esc(code) + "），结构整理退化为机械整理（只做分节/去重，语义不可靠）；请处理后重跑。";
  } else {
    head = "本次未产出 LLM 语义方案，结构整理退化为机械整理（只做分节/去重，语义不可靠）；请处理后重跑。";
  }
  return bannerHtml(head, reason || report.degrade_reason || "", detail);
}

function rejectedHtml(list) {
  if (!list || !list.length) return "";
  return '<div class="small" style="margin-top:6px">被拒绝的操作（未落库，原因如下）：' +
    list.map(function (row) {
      const index = row.orig_index == null ? row.index : row.orig_index;
      return "<div>#" + esc(index) + " " + esc(row.kind || "") + "：" + esc(row.reason || "未知原因") + "</div>";
    }).join("") + "</div>";
}

// 纯渲染入口：动作结果条（采纳/驳回/回滚/回滚接口不可用）。
export function renderOutcome(out) {
  if (!out) return "";
  const color = out.kind === "accepted" ? "var(--ok)" : "var(--line)";
  let body = "";
  if (out.kind === "accepted") {
    const result = out.result || {};
    const rollback = result.rollback_key
      ? "可回滚（rollback_key=" + result.rollback_key + "）"
      : "本次没有合并/移动，无需回滚";
    body = '<div class="small"><b>已采纳方案 ' + esc(out.proposal_id) + "</b>：应用 " +
      esc(result.applied || 0) + " 个、拒绝 " + esc((result.rejected || []).length) + " 个；" +
      esc(rollback) + "</div>" + rejectedHtml(result.rejected) +
      (result.rollback_key ? '<button class="btn" data-act="rollback" data-proposal-id="' +
        esc(out.proposal_id) + '">回滚本次采纳</button>' : "");
  } else if (out.kind === "discarded") {
    body = '<div class="small">已驳回方案 ' + esc(out.proposal_id) + "：不会再进入待审列表，库未改动。</div>";
  } else if (out.kind === "rolled-back") {
    body = '<div class="small">回滚完成：恢复 ' + esc(out.restored || 0) + " 处正文/结构。</div>";
  } else if (out.kind === "rollback-unavailable") {
    body = '<div class="warn small">回滚接口不可用：' + esc(out.reason) +
      "（后端可能尚未提供 POST /panel/tidy/rollback；正文快照仍在 entry_revisions 里，可人工恢复）</div>";
  }
  return '<div style="border:1px solid ' + color + ';border-radius:10px;padding:10px;margin:8px 0">' + body + "</div>";
}
function current() {
  return store.items.find(function (item) { return item.proposal_id === store.active; }) || null;
}
function pickerHtml() {
  if (store.items.length < 2) return "";
  return '<div class="row tight"><span class="muted small">待审方案 ' + esc(store.items.length) + ' 个：</span><select id="tidy-pick">' +
    store.items.map(function (item) {
      return '<option value="' + esc(item.proposal_id) + '"' +
        (item.proposal_id === store.active ? " selected" : "") + ">" +
        esc(item.proposal_id + " · " + fmtTime(item.created_at) + " · " + (item.source || "")) +
        "</option>";
    }).join("") + "</select></div>";
}
function renderBody() {
  const box = document.getElementById("tidy-body");
  if (!box) return;
  const item = current();
  box.innerHTML = pickerHtml() + (item ? degradeBanner(item) + renderProposal(item) : emptyHtml(store.health));
}
function render() {
  const outBox = document.getElementById("tidy-outcome");
  if (outBox) outBox.innerHTML = renderOutcome(store.outcome);
  renderBody();
}
function checkedIndices(root) {
  return Array.prototype.slice.call(root.querySelectorAll(".op-ck")).filter(function (node) {
    return node.checked;
  }).map(function (node) { return Number(node.dataset.index); }).filter(function (index) {
    return isFinite(index) && index >= 0;
  }).sort(function (a, b) { return a - b; });
}
// 空库风险提示实时更新：勾选一变就按当前勾选重算（勾上任意条目后提示消失）。
// 返回是否渲染出警告，测试可直接断言；找不到提示容器时静默跳过。
export function updateEntryWarn(root) {
  const box = document.getElementById("tidy-entry-warn");
  if (!box || !root || typeof root.querySelectorAll !== "function") return false;
  const item = current();
  const rows = ((item && item.preview) || {}).rows || [];
  box.innerHTML = entryWarnHtml(rows, checkedIndices(root));
  return !!box.innerHTML;
}
function remapRejected(result, selected) {
  const list = (result.rejected || []).map(function (row) {
    const index = selected && selected[row.index] != null ? selected[row.index] : row.index;
    return { index: row.index, orig_index: index, kind: row.kind, reason: row.reason };
  });
  return Object.assign({}, result, { rejected: list });
}

async function decide(action, selected) {
  const item = current();
  if (!item) { toast("没有待审方案", true); return; }
  const body = { proposal_id: item.proposal_id, action: action };
  if (selected) body.selected = selected;
  try {
    const result = await apiPost("panel/tidy/decide", body);
    store.outcome = action === "accept"
      ? { kind: "accepted", proposal_id: item.proposal_id, result: remapRejected(result || {}, selected) }
      : { kind: "discarded", proposal_id: item.proposal_id };
    render();
    toast(action === "accept" ? "已按方案落库（追加，未清空现有库）" : "已驳回方案");
    refresh().catch(function (err) { toast("刷新待审列表失败：" + err.message, true); });
  } catch (err) {
    toast("操作失败：" + err.message, true);
  }
}

async function acceptSelected(root) {
  const selected = checkedIndices(root);
  if (!selected.length) { toast("没有勾选任何操作：请先勾选，或改用「按方案落库（追加）」", true); return; }
  toast("正在采纳，落库可能需要数十秒…");
  decide("accept", selected);
}
// 落库操作数口径：preview.total 是后端真实 op 总数；preview.rows 被 preview(max_rows=500) 截断过，
// 行数不能当落库数（真机 634 个 op 只下发 500 行，确认框曾据此说「落库 500 个」）。
// 取不到 total 时才回落到可见行数（兼容没有该字段的老方案数据）。
function planTotal(preview, rows) {
  const raw = (preview || {}).total;
  const total = Number(raw);
  return raw != null && isFinite(total) && total >= 0 ? total : (rows || []).length;
}
async function acceptAll() {
  const item = current();
  if (!item) { toast("没有待审方案", true); return; }
  const preview = item.preview || {};
  const rows = preview.rows || [];
  const total = planTotal(preview, rows);
  const checked = rows.filter(function (row) { return !!row.checked; }).length;
  const merges = rows.filter(function (row) { return !!row.merged; }).length;
  const truncated = total > rows.length;
  // 勾选数只能从可见行统计：截断时写明「列表可见的」，避免把 500 行里的 159 当成全量默认勾选数。
  const text = "不会清空现有注入库，只把本方案的 " + total + " 个操作追加/合并进去。" +
    "全部采纳将落库共 " + total + " 个操作" +
    (checked ? "（" + (truncated ? "列表可见的 " : "其中 ") + checked +
      " 个是当前默认勾选的章/节结构项；条目创建/合并/改写也会一并落库）" : "") +
    (merges ? (truncated ? "；列表可见的 " : "；其中 ") + merges +
      " 个合并会删除被合并条目的正文（写入 entry_revisions，可回滚）" : "") +
    (truncated ? "；变更列表只显示前 " + rows.length + " 条，采纳仍按全部 " + total + " 条执行" : "") +
    "。确定继续？";
  if (!(await confirmDo(text))) return;
  toast("正在采纳，落库可能需要数十秒…");
  decide("accept", null);
}
async function askDiscard() {
  if (!current()) { toast("没有待审方案", true); return; }
  if (!(await confirmDo("驳回后该方案不会再出现在待审列表（库不落库、不可恢复）。确定驳回？"))) return;
  decide("discard", null);
}
async function rollback(proposalId) {
  try {
    const result = await apiPost("panel/tidy/rollback", { proposal_id: proposalId });
    store.outcome = { kind: "rolled-back", proposal_id: proposalId, restored: (result || {}).restored || 0 };
    toast("已回滚本次采纳");
  } catch (err) {
    store.outcome = { kind: "rollback-unavailable", proposal_id: proposalId, reason: err.message };
    toast("回滚失败：" + err.message, true);
  }
  render();
}
function toggleAll(root, checked) {
  root.querySelectorAll(".op-ck").forEach(function (node) { node.checked = checked; });
  updateEntryWarn(root);
}

async function refresh() {
  const data = await apiGet("panel/tidy");
  store.items = data.items || [];
  store.health = data.health || {};
  const keep = store.items.some(function (item) { return item.proposal_id === store.active; });
  if (!keep) store.active = store.items.length ? store.items[0].proposal_id : "";
  render();
}

function bind(root) {
  delegate(root, {
    refresh: function () {
      refresh().catch(function (err) { toast("读取待审方案失败：" + err.message, true); });
    },
    "accept-selected": function () { acceptSelected(root); },
    "accept-all": function () { acceptAll(); },
    discard: function () { askDiscard(); },
    rollback: function (node) { rollback(node.dataset.proposalId); },
    "check-all": function () { toggleAll(root, true); },
    "check-none": function () { toggleAll(root, false); },
    "go-full": function () { goTab("full"); },
  }, {
    "tidy-pick": function (node) { store.active = node.value; render(); },
  });
  // 勾选变化 → 重算空库风险提示（章/节结构项默认全勾时提示会立刻出现）。
  root.addEventListener("change", function (event) {
    const node = event.target;
    if (node && node.classList && node.classList.contains("op-ck")) updateEntryWarn(root);
  });
  // 条目全文懒填充：只在 details 真正展开时注入正文，折叠状态不预渲染。
  root.addEventListener("toggle", function (event) {
    const node = event.target;
    if (!node || !node.open) return;
    const summary = node.querySelector("summary[data-eid]");
    const box = node.querySelector("[data-fill]");
    if (!summary || !box || box.dataset.done) return;
    box.textContent = String((entryMapOf()) [summary.dataset.eid] || "（本方案未下发这条正文）");
    box.dataset.done = "1";
  }, true);
}
// 懒填充正文表：与 blueprint.js 同口径，仅从 kind=create 行取原文。
function entryMapOf() {
  const item = current();
  const map = {};
  ((item && item.preview || {}).rows || []).forEach(function (row) {
    if (row.kind !== "create" || !row.entry_ids || !row.entry_ids.length) return;
    map[row.entry_ids[0]] = { title: row.title || "", text: row.text || "" };
  });
  return map;
}

const view = {
  id: "tidy",
  title: "整理审阅",
  desc: "审阅语义整理方案：蓝图树 + 逐条 ops 变更，勾选采纳/驳回，可回滚本次采纳（采纳=追加，不清空现有库）",
  mount: function (root) {
    root.innerHTML = '<div class="page-head"><h2>整理审阅' +
      tip("这一页只审方案、不生成方案：方案来自「全量重建」预览。采纳=追加进现有注入库（不清空、不删除已有条目），合并/移动可回滚；清空重建在「全量重建」页。") +
      '</h2><div class="row tight"><button class="btn" data-act="refresh">刷新待审方案</button>' +
      '<button class="btn" data-act="go-full">去全量重建</button></div></div>' +
      '<p class="muted small">判读顺序：① 诊断区看整理方式与降级原因（部分批次失败≠降级为机械整理，本次仍用 LLM 蓝图）② 蓝图树核对章名/节名是否概括内容、不是素材文件名 ' +
      "③ 变更列表核对合并要删的正文与改写是否新增事实 ④ 勾选后「采纳选中」，或「按方案落库（追加）」（追加、不清空现有库），或驳回。</p>" +
      '<div id="tidy-outcome"></div><div id="tidy-body"></div>';
    bind(root);
  },
  refresh: refresh,
};
export default view;
