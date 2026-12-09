// 设置：每个参数一句人话说明 + 推荐值 + 分组「一键填入推荐配置」。
import { apiGet, apiPost } from "../api.js";
import { $, toast, tip, esc, state, delegate, reloadAuth } from "../ui.js";
import { SETTINGS_GROUPS, KIND_HINTS } from "../meta-settings.js";

// 字段 key 支持点分路径（如 diversity.temperature）：读值按 "." 下钻，写值深拷贝建节点，
// 保证三级字段能写进 patch 的 {"judge":{"diversity":{"temperature":0.3}}}，单级字段行为不变。
function readPath(obj, key) {
  return String(key).split(".").reduce(function (node, part) {
    return node && typeof node === "object" ? node[part] : undefined;
  }, obj);
}

function writePath(root, path, value) {
  let node = root;
  const parts = String(path).split(".");
  for (let index = 0; index < parts.length - 1; index += 1) {
    const part = parts[index];
    if (!node[part] || typeof node[part] !== "object") node[part] = {};
    node = node[part];
  }
  node[parts[parts.length - 1]] = value;
  return root;
}

function providerList(kind) {
  const providers = (state.bootstrap && state.bootstrap.providers) || {};
  return providers[kind] || [];
}

// 「默认导入类型」的下拉选项来自导入白名单的一级子目录名；旧配置里的 type_id 显示成对应种类名。
function typeNameOf(value) {
  const text = String(value == null ? "" : value).trim();
  if (!text) return "";
  const hit = (state.types || []).find(function (item) { return item.type_id === text; });
  return hit ? (hit.name || text) : text;
}

function importTypeNames(value) {
  const names = (state.importTypeNames || []).slice();
  const current = typeNameOf(value);
  if (current && names.indexOf(current) < 0) names.push(current);
  return names;
}

// 下拉里带上 provider 的默认模型名，用户不用去宿主配置页核对。
function providerLabel(item) {
  return (item.name || item.id) + (item.model ? " · " + item.model : "");
}

// 「模型覆盖」输入框下方实时显示当前所选 provider 的默认模型。
function updateModelHints() {
  document.querySelectorAll("[data-model-of]").forEach(function (node) {
    const path = node.dataset.modelOf;
    const select = path ? document.querySelector('[data-path="' + path + '"]') : null;
    const kind = select && select.dataset.kind ? select.dataset.kind.split(":")[1] : "";
    const pid = select ? select.value : "";
    const hit = providerList(kind).find(function (item) { return item.id === pid; });
    node.textContent = !pid
      ? "当前：未指定 Provider，自动使用第一个可用项（模型由该 Provider 决定）"
      : (hit && hit.model ? "当前 Provider 默认模型：" + hit.model : "当前 Provider 未报告模型名");
  });
}

function widget(group, field, value) {
  const path = group + "." + field.key;
  const common = ' data-path="' + esc(path) + '" data-kind="' + esc(field.kind) + '"';
  if (field.kind === "bool") {
    return '<label class="inline"><input type="checkbox"' + common + (value ? " checked" : "") + " /> 开启</label>";
  }
  if (field.kind === "enum" && Array.isArray(field.options)) {
    return '<select' + common + '>' + field.options.map(function (item) {
      const optionValue = typeof item === "string" ? item : item.value;
      const label = typeof item === "string" ? item : item.label;
      return '<option value="' + esc(optionValue) + '"' + (optionValue === value ? " selected" : "") +
        ">" + esc(label) + "</option>";
    }).join("") + "</select>";
  }
  if (field.kind === "int" || field.kind === "float") {
    return '<input type="number"' + common + ' value="' + esc(value == null ? "" : value) + '"' +
      (field.kind === "float" ? ' step="0.01"' : ' step="1"') + " />";
  }
  if (field.kind === "list") {
    const text = Array.isArray(value) ? value.join("\n") : (value == null ? "" : value);
    return '<textarea rows="2"' + common + ">" + esc(text) + "</textarea>";
  }
  if (field.kind === "type") {
    const current = typeNameOf(value);
    return '<select' + common + '><option value="">（不指定：按子目录名自动定种类）</option>' +
      importTypeNames(value).map(function (name) {
        return '<option value="' + esc(name) + '"' + (name === current ? " selected" : "") + ">" +
          esc(name) + "</option>";
      }).join("") + "</select>";
  }
  if (field.kind === "model") {
    const modelOf = group + "." + (field.modelOf || "");
    return '<input' + common + ' placeholder="留空 = 使用该 Provider 默认模型" value="' +
      esc(value == null ? "" : value) + '" /><span class="rec" data-model-of="' + esc(modelOf) + '"></span>';
  }
  if (field.kind.indexOf("provider:") === 0) {
    const kind = field.kind.split(":")[1];
    return '<select' + common + '><option value="">（跟随宿主默认）</option>' + providerList(kind).map(function (item) {
      return '<option value="' + esc(item.id) + '"' + (item.id === value ? " selected" : "") + ">" +
        esc(providerLabel(item)) + "</option>";
    }).join("") + "</select>";
  }
  return '<input' + common + ' value="' + esc(value == null ? "" : value) + '" />';
}

function fieldHtml(group, field, value) {
  return '<div class="field"><span class="field-label">' + esc(field.label) + tip(field.desc) +
    '<span class="badge">' + esc(KIND_HINTS[field.kind] || field.kind) + "</span></span>" +
    widget(group, field, value) +
    '<span class="rec">推荐：' + esc(field.recommend || "—") + "</span></div>";
}

function render() {
  const settings = state.settings || {};
  const box = document.getElementById("settings-form");
  box.innerHTML = SETTINGS_GROUPS.map(function (group) {
    const values = settings[group.group] || {};
    const canFill = group.fields.some(function (field) { return field.fill !== undefined; });
    return '<div class="group"><div class="group-head"><h3>' + esc(group.title) + tip(group.desc) + "</h3>" +
      (canFill ? '<button class="btn" data-act="recommend" data-group="' + esc(group.group) + '">一键填入推荐配置</button>' : "") +
      "</div>" + group.fields.map(function (field) {
        return fieldHtml(group.group, field, readPath(values, field.key));
      }).join("") + "</div>";
  }).join("");
  box.querySelectorAll("select[data-kind^='provider:']").forEach(function (node) {
    node.addEventListener("change", updateModelHints);
  });
  updateModelHints();
}

function collect() {
  const patch = {};
  document.querySelectorAll("[data-path]").forEach(function (node) {
    const kind = node.dataset.kind;
    let value;
    if (kind === "bool") value = node.checked;
    else if (kind === "int") value = Number(node.value || 0);
    else if (kind === "float") value = Number(node.value || 0);
    else if (kind === "list") {
      value = node.value.split("\n").map(function (line) { return line.trim(); }).filter(Boolean);
    } else value = node.value;
    writePath(patch, node.dataset.path, value);
  });
  return patch;
}

async function save() {
  try {
    const data = await apiPost("panel/settings", { settings: collect() });
    toast("设置已保存（热更新）；改注入优先级需重载插件");
    state.settings = data.settings || state.settings;
    render();
  } catch (err) {
    // fail-closed（403）的服务端文案必须原样展示，不允许静默失败。
    toast("保存设置失败（未写入）：" + err.message, true);
  }
}

function fillRecommend(groupKey) {
  const group = SETTINGS_GROUPS.find(function (item) { return item.group === groupKey; });
  if (!group) return;
  let count = 0;
  group.fields.forEach(function (field) {
    if (field.fill === undefined) return;
    const node = document.querySelector('[data-path="' + groupKey + "." + field.key + '"]');
    if (!node) return;
    count += 1;
    if (field.kind === "bool") node.checked = !!field.fill;
    else if (field.kind === "list") node.value = [].concat(field.fill).join("\n");
    else node.value = String(field.fill);
  });
  toast("已填入 " + count + " 项推荐值，点「保存设置」后生效");
}

function bind(root) {
  delegate(root, {
    save: function () { save(); },
    recommend: function (node) { fillRecommend(node.dataset.group); },
    "reload-settings": function () {
      reloadAuth().then(render).catch(function (err) { toast("读取设置失败：" + err.message, true); });
    },
  });
}

const view = {
  id: "settings",
  title: "设置",
  desc: "每个参数都有说明与推荐值，支持一键填入",
  mount: function (root) {
    root.innerHTML = '<div class="page-head"><h2>设置' +
      tip("修改后立即写回插件配置（热更新）；个别项注明「需重载插件」的除外。") +
      '</h2><div class="row tight"><button class="btn" data-act="reload-settings">放弃修改并重读</button>' +
      '<button class="btn primary" data-act="save">保存设置</button></div></div>' +
      '<div id="settings-form" class="settings"></div>';
    bind(root);
  },
  refresh: function () {
    return reloadAuth().then(render);
  },
};

export default view;

