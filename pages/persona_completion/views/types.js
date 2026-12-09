// 类型管理：类型是可扩展数据，增删改后所有涉及类型的界面自动跟随（前端不硬编码类型 ID）。
import { apiGet, apiPost } from "../api.js";
import { $, esc, toast, tip, badge, confirmDo, delegate, reloadBootstrap } from "../ui.js";

let items = [];
let editing = "";

function template() {
  return '<div class="page-head"><h2>类型管理' +
    tip("类型决定「注入库」的一级分组（如亲密互动、语言自然化…）。新增类型后，注入对象的允许类型、导入默认类型会自动出现它。") +
    '</h2><button class="btn" data-act="refresh">刷新</button></div>' +
    '<p class="muted">层级说明：<b>种类是最高层级</b>，只由你手动授予不同窗口（注入对象的允许类型）；' +
    tip("章节由插件按内容自动维护（重建/导入时更新），低于种类这一层。种类边界要高度概括、彼此不重叠，才能让你在授予窗口时不纠结。") +
    "章节由插件按内容自动维护，低于种类。新增种类请写清「管什么、不管什么」。</p>" +
    '<div class="add-bar"><input id="ty-name" placeholder="新类型名称（必填）" />' +
    '<input id="ty-desc" placeholder="边界说明（必填）：一句话说清这个种类管什么" />' +
    '<input id="ty-order" type="number" value="100" title="排序值：数字小的排前面" />' +
    '<button class="btn primary" data-act="add">新增类型</button>' +
    '<span class="muted">排序值小的排前面' + tip("类型顺序影响面板里的 chips 顺序；导入/重建不受影响。") + "</span></div>" +
    '<div id="ty-body" class="table-wrap"></div>';
}

function rowHtml(row) {
  const stats = row.stats || {};
  const id = esc(row.type_id);
  if (editing === row.type_id) {
    return '<tr><td class="mono muted">' + id + "</td>" +
      '<td><input id="ty-edit-name" value="' + esc(row.name || "") + '" /></td>' +
      '<td><input id="ty-edit-desc" value="' + esc(row.description || "") + '" /></td>' +
      '<td><input id="ty-edit-order" type="number" value="' + esc(row.order == null ? 0 : row.order) + '" /></td>' +
      '<td>' + (row.enabled === false ? badge("已停用", "warn") : badge("启用中", "ok")) + "</td>" +
      "<td>" + Number(stats.chapters || 0) + " 章</td><td>" + Number(stats.entries || 0) + " 条</td>" +
      '<td class="act"><button class="btn primary" data-act="save-edit" data-id="' + id + '">保存</button>' +
      ' <button class="btn" data-act="cancel-edit">取消</button></td></tr>';
  }
  return '<tr><td class="mono muted">' + id + "</td>" +
    "<td><b>" + esc(row.name || row.type_id) + "</b></td>" +
    '<td class="muted small">' + esc(row.description || "—") + "</td>" +
    "<td>" + Number(row.order || 0) + "</td>" +
    "<td>" + (row.enabled === false ? badge("已停用", "warn") : badge("启用中", "ok")) + "</td>" +
    "<td>" + Number(stats.chapters || 0) + " 章</td><td>" + Number(stats.entries || 0) + " 条</td>" +
    '<td class="act"><button class="btn" data-act="edit" data-id="' + id + '">编辑</button>' +
    ' <button class="btn" data-act="toggle" data-id="' + id + '">' + (row.enabled === false ? "启用" : "停用") + "</button>" +
    ' <button class="btn danger" data-act="delete" data-id="' + id + '">删除</button></td></tr>';
}

function render() {
  const box = $("ty-body");
  if (!items.length) {
    box.innerHTML = '<div class="empty-state"><h3>还没有类型</h3><p class="muted">用上方表单新增第一个类型，之后即可导入素材或手工建条目。</p></div>';
    return;
  }
  box.innerHTML = '<table class="grid"><thead><tr>' +
    "<th>类型 ID" + tip("内部标识，创建后不变；导入/条目 ID 都带上它。") + "</th>" +
    "<th>名称" + tip("面板里显示的名字，随时可改。") + "</th>" +
    "<th>边界说明" + tip("每个种类的边界说明（必填）：一句话说清它管什么、不管什么，便于区分种类边界。") + "</th>" +
    "<th>排序" + tip("数字小的排前面。") + "</th>" +
    "<th>启用" + tip("停用后不出现在导入默认类型与批量类型里，但已有条目不受影响。") + "</th>" +
    "<th>章节</th><th>条目</th><th class=\"act\">操作</th></tr></thead><tbody>" +
    items.map(rowHtml).join("") + "</tbody></table>";
}

async function load() {
  const data = await apiGet("panel/types");
  items = data.items || [];
  editing = "";
  render();
}

function findRow(typeId) {
  return items.find(function (item) { return item.type_id === typeId; }) || null;
}

async function save(payload) {
  await apiPost("panel/types", payload);
  await reloadBootstrap();
  await load();
}

async function add() {
  const name = $("ty-name").value.trim();
  if (!name) return toast("类型名称不能为空", true);
  const description = $("ty-desc").value.trim();
  if (!description) return toast("请填写边界说明：这个种类管什么、不管什么（用于区分种类边界）", true);
  try {
    await save({
      name: name, description: description,
      order: Number($("ty-order").value || 0),
    });
    $("ty-name").value = ""; $("ty-desc").value = ""; $("ty-order").value = "100";
    toast("已新增类型");
  } catch (err) { toast("新增失败：" + err.message, true); }
}

async function saveEdit(typeId) {
  const row = findRow(typeId);
  if (!row) return;
  try {
    await save({
      type_id: typeId, name: $("ty-edit-name").value.trim(), description: $("ty-edit-desc").value.trim(),
      order: Number($("ty-edit-order").value || 0), enabled: row.enabled !== false,
    });
    toast("已保存");
  } catch (err) { toast("保存失败：" + err.message, true); }
}

async function toggle(typeId) {
  const row = findRow(typeId);
  if (!row) return;
  try {
    await save({
      type_id: typeId, name: row.name, description: row.description || "",
      order: Number(row.order || 0), enabled: row.enabled === false,
    });
    toast(row.enabled === false ? "已启用" : "已停用");
  } catch (err) { toast("操作失败：" + err.message, true); }
}

async function drop(typeId) {
  const row = findRow(typeId);
  if (!row) return;
  const stats = row.stats || {};
  if (Number(stats.entries || 0) > 0) {
    return toast("该类型下还有 " + stats.entries + " 条条目，不能删除；请先删除或移动条目（或直接用「注入库」页批量删除）。", true);
  }
  if (!(await confirmDo("确认删除类型「" + (row.name || typeId) + "」？此操作不可撤销。"))) return;
  try {
    await apiPost("panel/types/delete", {
      type_id: typeId, force: Number(stats.chapters || 0) > 0,
    });
    toast("已删除类型");
    await reloadBootstrap();
    await load();
  } catch (err) { toast("删除失败：" + err.message, true); }
}

function bind(root) {
  delegate(root, {
    refresh: function () { load().catch(function (err) { toast("读取类型失败：" + err.message, true); }); },
    add: function () { add(); },
    edit: function (node) { editing = node.dataset.id; render(); },
    "cancel-edit": function () { editing = ""; render(); },
    "save-edit": function (node) { saveEdit(node.dataset.id); },
    toggle: function (node) { toggle(node.dataset.id); },
    delete: function (node) { drop(node.dataset.id); },
  });
}

const view = {
  id: "types",
  title: "类型管理",
  desc: "新增/改名/排序/启停/删除类型",
  mount: function (root) { root.innerHTML = template(); bind(root); },
  refresh: function () { return load(); },
};

export default view;

