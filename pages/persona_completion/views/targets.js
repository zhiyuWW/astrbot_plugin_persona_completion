// 注入对象：一行一个窗口（紧凑表格）。搜索与「按允许类型筛选」都只影响列表显示，
// 不改变已勾选集合；批量按钮文案始终写明真正会写库的窗口数，执行前再确认一次。
import { apiGet, apiPost } from "../api.js";
import { $, esc, toast, tip, badge, confirmDo, state, delegate, typeName } from "../ui.js";
import { MODES, modeMeta, windowKind } from "../meta.js";

// 筛选值：__all 全部 / __none 未绑定任何种类 / "*" 允许全部种类 / 具体 type_id
const FILTER_ALL = "__all";
const FILTER_NONE = "__none";

let rows = [];
const picked = new Set();
const drafts = {};
let query = "";
let kindFilter = FILTER_ALL;
let degraded = false;
let degradedReason = "";

function draftOf(item) {
  if (!drafts[item.umo]) {
    const binding = item.binding || null;
    drafts[item.umo] = {
      bound: !!binding,
      mode: String((binding && binding.mode) || "off"),
      // 已配置窗口沿用库里的值（空 = 未授予任何种类、零注入）；未绑定/新窗口一律为空 = 零注入（fail-closed）
      // 「全部种类（*）」只能由用户显式点击行内 chips 或在批量栏显式选择，任何默认值都不得自动写入 *
      allowed_types: Array.isArray(binding && binding.allowed_types) ? binding.allowed_types.slice() : [],
      note: (binding && binding.note) || "",
    };
  }
  return drafts[item.umo];
}

function draftByUmo(umo) {
  const item = rows.find(function (row) { return row.umo === umo; });
  return item ? draftOf(item) : draftOf({ umo: umo });
}

// 筛选按「库中已保存的允许类型」判定（不是编辑中的草稿）：这样切换种类 chips 时行不会突然消失。
function savedTypes(item) {
  const binding = item.binding || null;
  return Array.isArray(binding && binding.allowed_types) ? binding.allowed_types : [];
}

function matchesFilter(item) {
  const text = query.trim().toLowerCase();
  if (text) {
    const haystack = [item.label, item.nick, item.umo].join(" ").toLowerCase();
    if (haystack.indexOf(text) < 0) return false;
  }
  const types = savedTypes(item);
  if (kindFilter === FILTER_ALL) return true;
  if (kindFilter === FILTER_NONE) return types.length === 0;
  if (kindFilter === "*") return types.indexOf("*") >= 0;
  // 具体种类：显式列出该种类，或已授予「全部种类」（* 覆盖所有种类）
  return types.indexOf(kindFilter) >= 0 || types.indexOf("*") >= 0;
}

function visibleRows() {
  return rows.filter(matchesFilter);
}

function pickedInVisible() {
  return visibleRows().filter(function (item) { return picked.has(item.umo); });
}

function chipHtml(item, type) {
  const draft = draftOf(item);
  const on = draft.allowed_types.indexOf("*") >= 0 || draft.allowed_types.indexOf(type.type_id) >= 0;
  return '<button type="button" class="chip-toggle' + (on ? " on" : "") + '" data-act="pick-type"' +
    ' data-umo="' + esc(item.umo) + '" data-type="' + esc(type.type_id) + '"' +
    ' data-tip="' + esc(type.description || type.name || "") + '">' + esc(type.name || type.type_id) + "</button>";
}

function rowHtml(item) {
  const draft = draftOf(item);
  const allOn = draft.allowed_types.indexOf("*") >= 0;
  const kinds = state.types.map(function (type) { return chipHtml(item, type); }).join("") +
    '<button type="button" class="chip-toggle' + (allOn ? " on" : "") + '"' +
    ' data-act="pick-type" data-umo="' + esc(item.umo) + '" data-type="*"' +
    ' data-tip="全部种类：显式授予所有种类（保存时提交 *）；点任一具体种类则改为只授予该种类">全部种类</button>';
  const status = draft.bound ? "" : badge("未绑定", "warn");
  const modeOptions = MODES.map(function (mode) {
    return '<option value="' + mode.value + '" data-tip="' + esc(mode.desc) + '"' +
      (draft.mode === mode.value ? " selected" : "") + ">" + mode.label + "</option>";
  }).join("");
  return '<tr data-umo="' + esc(item.umo) + '">' +
    '<td class="ck"><input type="checkbox" data-act="pick" data-umo="' + esc(item.umo) + '"' +
    (picked.has(item.umo) ? " checked" : "") + " /></td>" +
    '<td class="win"><b>' + esc(item.label || item.nick || item.umo) + "</b>" +
    ' <span class="tag">' + esc(windowKind(item.kind)) + "</span>" +
    (item.source ? ' <span class="tag">' + esc(item.source) + "</span>" : "") +
    '<div class="mono muted">' + esc(item.umo) + "</div></td>" +
    '<td><div class="chips-cell">' + kinds + "</div>" +
    '<div class="muted small">' + (allOn ? "全部种类：所有种类都可能被召回"
      : (draft.allowed_types.length ? "已授予 " + draft.allowed_types.length + " 个种类"
        : "未授予任何种类：零候选、不注入")) + "</div></td>" +
    '<td><select data-act="row-mode" data-umo="' + esc(item.umo) + '">' + modeOptions + "</select>" +
    '<div class="muted small">' + esc(modeMeta(draft.mode).short) + status + "</div></td>" +
    '<td><input class="note" data-act="row-note" data-umo="' + esc(item.umo) + '" placeholder="备注（可空）" value="' +
    esc(draft.note) + '" /></td>' +
    '<td class="act"><button class="btn primary" data-act="save-row" data-umo="' + esc(item.umo) + '">保存</button>' +
    (draft.bound ? ' <button class="btn danger" data-act="delete-row" data-umo="' + esc(item.umo) + '">删除</button>' : "") +
    "</td></tr>";
}

function renderFilterOptions() {
  const node = $("tg-kind");
  if (!node) return;
  const items = [{ value: FILTER_ALL, label: "全部窗口" }, { value: FILTER_NONE, label: "未绑定任何种类" }];
  (state.types || []).forEach(function (type) {
    items.push({ value: type.type_id, label: "仅允许「" + (type.name || type.type_id) + "」" });
  });
  items.push({ value: "*", label: "允许全部种类（*）" });
  node.innerHTML = items.map(function (item) {
    return '<option value="' + esc(item.value) + '"' + (item.value === kindFilter ? " selected" : "") + ">" +
      esc(item.label) + "</option>";
  }).join("");
  // 类型被删除后回退到「全部窗口」，避免筛出空列表却看不出原因
  if (!items.some(function (item) { return item.value === kindFilter; })) kindFilter = FILTER_ALL;
}
// 批量允许类型下拉的选择必须跨重渲染保留：整个 #tg-batch 会在每次 render 时重建，
// 若只依赖 DOM 里的 <select>，勾选窗口导致的重渲染会把用户刚选的类型冲回「保持原样」。
let batchType = "__keep";

// 常驻勾选状态条：筛选只影响显示，勾选集合跨筛选保留——这里把三个数量分开写，避免歧义。
function renderBatch() {
  const box = $("tg-batch");
  if (!box) return;
  const total = picked.size;
  const visible = visibleRows();
  const visiblePicked = pickedInVisible().length;
  const hidden = total - visiblePicked;
  const disabled = total ? "" : " disabled";
  // 「应用允许类型（注入）」额外要求下拉已选种类；停在「保持原样」时禁用并说明原因，「取消」不受下拉影响。
  const applyDisabled = total && batchType !== "__keep" ? "" : " disabled";
  const statusText = total
    ? "已勾选 <b>" + total + "</b> 个窗口（当前筛选可见 <b>" + visiblePicked + "</b> 个，其中 <b>" + hidden + "</b> 个被筛选隐藏）"
    : "尚未勾选任何窗口：勾选后可批量设置（筛选只影响显示，不影响已勾选集合）";
  const typeOptions = (state.types || []).map(function (type) {
    return '<option value="' + esc(type.type_id) + '"' + (type.type_id === batchType ? " selected" : "") + ">" +
      esc(type.name || type.type_id) + "</option>";
  }).join("");
  box.innerHTML = '<div class="scope">' + statusText + tip("「当前筛选可见」指筛选结果里已勾选的行数；被筛选隐藏的已勾选窗口仍算被选中，批量设置会一起处理，批量按钮文案里的数量就是真正会写库的窗口数。") +
    '<button class="btn" data-act="clear-picked"' + disabled + ">清空勾选</button></div>" +
    '<div class="scope small">当前筛选命中 <b>' + visible.length + "</b> / 共 <b>" + rows.length + "</b> 行 · " +
    "批量设置只作用于<b>已勾选</b>窗口；筛选按钮/下拉只影响列表显示" +
    tip("筛选不会改变任何窗口的允许类型，也不改变已勾选集合；「全部种类（*）」作为筛选值只是「显示已显式授予全部种类的窗口」，与把窗口授权设为 * 是两件事（后者在行内 chips 或「批量允许类型」里设置）。") + "</div>" +
    '<div class="row tight" style="flex-wrap:wrap"><span class="muted">批量允许类型</span>' +
    '<select id="tg-batch-type" data-tip="选好种类点「应用允许类型（注入）」= 写入该种类并把注入状态置为注入；点「取消允许类型（不注入）」= 清空这 N 个窗口的种类授权并置为不注入（零候选）。">' +
    '<option value="__keep"' + (batchType === "__keep" ? " selected" : "") + '>保持原样（不改）</option>' +
    '<option value="*"' + (batchType === "*" ? " selected" : "") + '>全部种类（*）</option>' + typeOptions + "</select>" +
    '<button class="btn primary" data-act="batch-types-apply"' + applyDisabled + ">" +
    (total ? "对已勾选的 " + total + " 个窗口应用允许类型（注入）" : "批量应用允许类型（注入）") + "</button>" +
    '<button class="btn danger" data-act="batch-types-clear"' + disabled + ">" +
    (total ? "对已勾选的 " + total + " 个窗口取消允许类型（不注入）" : "批量取消允许类型（不注入）") + "</button></div>" +
    (total && batchType === "__keep" ? '<div class="scope small warn">「应用允许类型（注入）」已禁用：先在下拉里选择要应用的种类；「取消允许类型（不注入）」不依赖下拉。</div>' : "") +
    (total ? "" : '<div class="scope small warn">批量按钮已禁用：先勾选列表行（表头复选框可全选当前筛选可见行）再操作。</div>') +
    (hidden ? '<div class="scope small warn">注意：有 ' + hidden + " 个已勾选窗口不在当前筛选结果里，批量设置仍会作用于它们。</div>" : "");
}

function syncAll(visible) {
  const node = $("tg-all");
  if (!node) return;
  const on = visible.filter(function (item) { return picked.has(item.umo); }).length;
  node.checked = visible.length > 0 && on === visible.length;
  node.indeterminate = on > 0 && on < visible.length;
}

function syncRowChecks() {
  document.querySelectorAll('#tg-body input[data-act="pick"]').forEach(function (node) {
    node.checked = picked.has(node.dataset.umo);
  });
}

function emptyHtml() {
  return '<div class="empty-state"><h3>没有可注入的会话窗口</h3>' +
    '<p class="muted">窗口来自陪伴插件（扩展 API 或只读 sqlite）。请确认陪伴插件已安装且已产生会话；' +
    "也可以先在「诊断」页看降级原因。</p>" +
    '<div class="row"><button class="btn" data-act="refresh">重新读取</button></div></div>';
}

function noMatchHtml() {
  return '<div class="empty-state"><h3>当前筛选没有匹配的窗口</h3>' +
    '<p class="muted">共有 ' + rows.length + " 个窗口；已勾选的窗口不会因为被筛选隐藏而取消勾选。" +
    "清空搜索或把筛选改回「全部窗口」即可看到全部行。</p>" +
    '<div class="row"><button class="btn" data-act="clear-filter">清空搜索与筛选</button></div></div>';
}

function renderBody() {
  const box = $("tg-body");
  if (!box) return;
  const warn = degraded ? '<p class="warn">窗口读取降级：' + esc(degradedReason || "未知原因") +
    "（仍可用手工配置的窗口，见设置 advanced）</p>" : "";
  if (!rows.length) {
    box.innerHTML = warn + emptyHtml();
    return;
  }
  const visible = visibleRows();
  if (!visible.length) {
    box.innerHTML = warn + noMatchHtml();
    return;
  }
  box.innerHTML = warn +
    '<table class="grid"><thead><tr>' +
    '<th class="ck"><input type="checkbox" id="tg-all" /></th>' +
    "<th>窗口" + tip("会话的展示名与唯一标识（umo）；下面一行是真正写库的身份。搜索按窗口名/umo 模糊匹配。") + "</th>" +
    "<th>允许类型" + tip("该窗口允许召回哪些种类。「全部种类」= 显式授予所有种类（提交 *）；一个都不选 = 未授予任何种类（零候选、不注入）。多选时按种类逐条过滤。") + "</th>" +
    "<th>注入状态" + tip("单一状态列：注入 / 不注入。「未绑定」表示该窗口还没有任何配置。") + "</th>" +
    "<th>备注" + tip("只影响面板显示，便于区分同名窗口。") + "</th>" +
    '<th class="act">操作</th></tr></thead><tbody>' +
    visible.map(rowHtml).join("") + "</tbody></table>";
  syncAll(visible);
}

function render() {
  renderBatch();
  renderBody();
}

async function load() {
  if (!state.bootstrap) return;
  const data = await apiGet("panel/windows");
  rows = data.items || [];
  degraded = !!data.degraded;
  degradedReason = data.reason || "";
  const missing = [];
  Array.from(picked).forEach(function (umo) {
    if (!rows.some(function (item) { return item.umo === umo; })) { picked.delete(umo); missing.push(umo); }
  });
  Object.keys(drafts).forEach(function (umo) {
    if (!rows.some(function (item) { return item.umo === umo; })) delete drafts[umo];
  });
  renderFilterOptions();
  render();
  if (missing.length) {
    toast("有 " + missing.length + " 个已勾选窗口已不存在，已从勾选集合移除：" + missing.join("、"), true);
  }
}

async function saveRow(umo) {
  const draft = drafts[umo];
  if (!draft) return;
  // 空列表是显式的「不授予任何种类」：保存前明确告知零注入，避免误存
  if (draft.mode !== "off" && !draft.allowed_types.length) {
    if (!(await confirmDo("该窗口将不授予任何种类（零候选、不注入），确认保存？"))) return;
  }
  try {
    await apiPost("panel/targets", {
      umo: umo, enabled: draft.mode !== "off", mode: draft.mode,
      allowed_types: draft.allowed_types, note: draft.note,
    });
    toast("已保存：" + umo);
    delete drafts[umo];
    load();
  } catch (err) { toast("保存失败：" + err.message, true); }
}

async function deleteRow(umo) {
  if (!(await confirmDo("确认删除该窗口的注入配置？删除后按未绑定处理（require_binding 打开时不注入）。"))) return;
  try {
    await apiPost("panel/targets/delete", { umo: umo });
    toast("已删除配置：" + umo);
    delete drafts[umo];
    picked.delete(umo);
    load();
  } catch (err) { toast("删除失败：" + err.message, true); }
}

// 批量确认：写全「作用多少个窗口 / 几个被筛选隐藏仍会设置 / 允许类型与注入状态去向」。
async function confirmTypes(clear) {
  const hidden = picked.size - pickedInVisible().length;
  const typeText = clear ? "清空为「未授予任何种类」（零候选）"
    : "设为「" + (batchType === "*" ? "全部种类" : typeName(batchType)) + "」";
  const modeText = clear ? "不注入（off）" : "注入（inject）";
  return confirmDo("批量设置确认\n\n将作用于已勾选的 " + picked.size + " 个窗口" +
    (hidden ? "（其中 " + hidden + " 个被当前筛选隐藏，也仍会被设置）" : "") + "：\n" +
    "· 允许类型：" + typeText + "\n· 注入状态：" + modeText + "\n\n确认执行？");
}

// 一次请求同时写允许类型与注入状态（后端 also_mode），不会出现类型写成功、状态写失败的半成功。
async function applyTypes(clear) {
  if (!picked.size) return toast("先勾选窗口", true);
  if (!clear && batchType === "__keep") return toast("先在下拉里选择要应用的种类", true);
  if (!(await confirmTypes(clear))) return;
  try {
    const data = await apiPost("panel/targets/batch", {
      umos: Array.from(picked), action: "types", value: clear ? [] : [batchType],
      also_mode: clear ? "off" : "inject",
    });
    toast("已对 " + data.updated + " 个窗口" + (clear ? "取消允许类型并置为不注入" : "应用允许类型并置为注入"));
    Object.keys(drafts).forEach(function (umo) { delete drafts[umo]; });
    load();
  } catch (err) { toast("批量设置失败：" + err.message, true); }
}

function bind(root) {
  // 搜索框是常驻节点（不随列表重渲染），因此输入即筛不会丢焦点。
  // 记住批量允许类型下拉的选择（节点每次重渲染都会被替换，所以用 change 委托到 root）
  root.addEventListener("change", function (event) {
    if (event.target && event.target.id === "tg-batch-type") batchType = String(event.target.value || "__keep");
  });
  root.addEventListener("input", function (event) {
    const node = event.target;
    if (!node || node.id !== "tg-q") return;
    query = node.value;
    renderBatch();
    renderBody();
  });
  delegate(root, {
    refresh: function () { load().catch(function (err) { toast("读取窗口失败：" + err.message, true); }); },
    "clear-q": function () {
      query = "";
      if ($("tg-q")) $("tg-q").value = "";
      render();
    },
    "clear-filter": function () {
      query = "";
      kindFilter = FILTER_ALL;
      if ($("tg-q")) $("tg-q").value = "";
      renderFilterOptions();
      render();
    },
    "clear-picked": function () {
      picked.clear();
      syncRowChecks();
      render();
    },
    "pick-type": function (node) {
      const draft = draftByUmo(node.dataset.umo);
      const typeId = node.dataset.type;
      if (typeId === "*") draft.allowed_types = ["*"];
      else if (draft.allowed_types.indexOf("*") >= 0) draft.allowed_types = [typeId];
      else if (draft.allowed_types.indexOf(typeId) >= 0) draft.allowed_types = draft.allowed_types.filter(function (item) { return item !== typeId; });
      else draft.allowed_types = draft.allowed_types.concat([typeId]);
      renderBody();
    },
    "save-row": function (node) { saveRow(node.dataset.umo); },
    "delete-row": function (node) { deleteRow(node.dataset.umo); },
    "batch-types-apply": function () { applyTypes(false); },
    "batch-types-clear": function () { applyTypes(true); },
  }, {
    pick: function (node) {
      if (node.checked) picked.add(node.dataset.umo); else picked.delete(node.dataset.umo);
      renderBatch();
      syncAll(visibleRows());
    },
    "row-mode": function (node) { draftByUmo(node.dataset.umo).mode = node.value; },
    "row-note": function (node) { draftByUmo(node.dataset.umo).note = node.value; },
    "tg-all": function (node) {
      // 表头复选框只作用于「当前筛选可见行」：勾上=全选可见行，取消=取消可见行；隐藏的已勾选行不动。
      const visible = visibleRows();
      if (node.checked) visible.forEach(function (item) { picked.add(item.umo); });
      else visible.forEach(function (item) { picked.delete(item.umo); });
      syncRowChecks();
      renderBatch();
      syncAll(visible);
    },
    "tg-kind": function (node) {
      kindFilter = node.value || FILTER_ALL;
      renderBatch();
      renderBody();
    },
  });
}

const view = {
  id: "targets",
  title: "注入对象",
  desc: "逐窗口登记注入策略，支持搜索/筛选与批量设置",
  mount: function (root) {
    root.innerHTML = '<div class="page-head"><h2>注入对象' +
      tip("只有这里登记过、且状态不是「不注入」的窗口才会注入（require_binding=true 时未登记的窗口一律不注入）。") +
      '</h2><button class="btn" data-act="refresh">刷新窗口</button></div>' +
      '<p class="muted">' + tip("改完记得点该行「保存」；或勾选多行用下方批量栏统一设置（批量立即生效，执行前会确认一次）。") +
      " 改完记得点该行「保存」；或勾选多行用下方批量栏统一设置（批量立即生效，执行前会确认一次）。</p>" +
      '<div class="batch-bar" id="tg-tools"><div class="row tight" style="flex-wrap:wrap">' +
      '<input id="tg-q" type="search" placeholder="搜索窗口名 / umo（模糊匹配，输入即筛）"' +
      ' style="flex:1 1 200px;min-width:140px;max-width:340px" />' +
      '<button class="btn" data-act="clear-q">清空搜索</button>' +
      '<span class="muted">按允许类型筛选（仅影响显示）' +
      tip("只过滤当前列表的显示，不改变任何窗口的允许类型，也不改变已勾选集合。「允许全部种类（*）」是筛选值，指窗口已显式授予全部种类；把窗口授权设为 * 请用行内 chips 或「批量允许类型」。") +
      "</span><select id=\"tg-kind\" data-tip=\"只影响列表显示；口径是库中已保存的允许类型（含「全部种类 *」覆盖）\"></select></div></div>" +
      '<div class="batch-bar" id="tg-batch"></div><div id="tg-body" class="table-wrap"></div>';
    renderFilterOptions();
    bind(root);
  },
  refresh: function () { return load(); },
};

export default view;
