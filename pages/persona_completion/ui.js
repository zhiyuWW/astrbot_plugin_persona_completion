// 面板通用层：DOM 小工具、toast、跨视图共享状态与启动数据刷新。
// 约定：视图只从这里取状态和工具，不各自维护副本（类型清单会随「类型管理」增删而变化）。
import { apiGet } from "./api.js";

export const state = {
  bootstrap: null, types: [], importTypeNames: [], settings: null, settingsDefaults: null,
  weakAuth: false, activeTab: "",
};

export function $(id) { return document.getElementById(id); }

export function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

// 错误常驻显示（点击关闭）：初始化或写操作失败时，用户能一次性复制完整原因。
export function toast(message, isError) {
  const box = $("toast");
  if (!box) return;
  box.textContent = message;
  box.className = "toast " + (isError ? "error sticky" : "ok");
  if (isError) console.error("我来教你怎样开口面板错误：" + message);
  else setTimeout(function () { box.className = "toast hidden"; }, 3200);
}

document.addEventListener("click", function (event) {
  if (event.target && event.target.id === "toast") event.target.className = "toast hidden";
});

// 人话说明：? 图标 + 悬停气泡（标题、列头、参数都用它，避免长段落挤占版面）。
export function tip(text) {
  return '<span class="hint" data-tip="' + esc(text) + '">?</span>';
}

export function badge(text, cls) {
  return '<span class="badge ' + esc(cls || "") + '">' + esc(text) + "</span>";
}

// 后端时间戳统一存 UTC（带 Z）；这里换算成本机时区再显示，避免把 UTC 当本地时间。
export function fmtTime(value) {
  if (!value) return "—";
  const text = String(value);
  const at = new Date(text);
  if (isNaN(at.getTime())) return text.replace("T", " ").replace("Z", "").slice(0, 16);
  const pad = (n) => String(n).padStart(2, "0");
  return at.getFullYear() + "-" + pad(at.getMonth() + 1) + "-" + pad(at.getDate()) +
    " " + pad(at.getHours()) + ":" + pad(at.getMinutes());
}

export function num(value, digits) {
  const parsed = Number(value);
  return isFinite(parsed) ? parsed.toFixed(digits == null ? 2 : digits) : "—";
}

// 页内确认框：仪表盘把插件页嵌在 iframe（无 allow-modals），浏览器自带的确认弹窗会被拦截并立即返回 false，
// 于是「先确认再执行」的按钮点了没有任何反馈。这里改成自绘覆盖层，返回 Promise<boolean>：
// 确定=true；取消 / 点遮罩 / Esc=false。
export function confirmDo(message) {
  return new Promise(function (resolve) {
    const mask = document.createElement("div");
    mask.className = "confirm-mask";
    const box = document.createElement("div");
    box.className = "confirm-box";
    const text = document.createElement("p");
    text.className = "confirm-text";
    text.textContent = String(message == null ? "" : message);
    const actions = document.createElement("div");
    actions.className = "confirm-actions";
    const cancelBtn = document.createElement("button");
    cancelBtn.className = "btn";
    cancelBtn.textContent = "取消";
    const okBtn = document.createElement("button");
    okBtn.className = "btn primary";
    okBtn.textContent = "确定";
    actions.appendChild(cancelBtn);
    actions.appendChild(okBtn);
    box.appendChild(text);
    box.appendChild(actions);
    mask.appendChild(box);
    document.body.appendChild(mask);

    let settled = false;
    function close(value) {
      if (settled) return;
      settled = true;
      document.removeEventListener("keydown", onKey);
      if (mask.parentNode) mask.parentNode.removeChild(mask);
      resolve(value);
    }
    function onKey(event) { if (event.key === "Escape") close(false); }
    okBtn.addEventListener("click", function () { close(true); });
    cancelBtn.addEventListener("click", function () { close(false); });
    mask.addEventListener("click", function (event) { if (event.target === mask) close(false); });
    document.addEventListener("keydown", onKey);
    okBtn.focus();
  });
}

export function debounce(fn, ms) {
  let timer = null;
  return function () {
    const args = arguments;
    clearTimeout(timer);
    timer = setTimeout(function () { fn.apply(null, args); }, ms == null ? 200 : ms);
  };
}

export function typeName(typeId) {
  const hit = state.types.find(function (item) { return item.type_id === typeId; });
  return hit ? (hit.name || hit.type_id) : (typeId || "不限");
}

export function typeOptions() {
  return state.types.map(function (item) {
    return { value: item.type_id, label: item.name || item.type_id };
  });
}

export function fillSelect(node, items, valueKey, labelKey, placeholder) {
  if (!node) return;
  const head = placeholder == null ? "" : '<option value="">' + esc(placeholder) + "</option>";
  node.innerHTML = head + (items || []).map(function (item) {
    const value = typeof item === "string" ? item : item[valueKey];
    const label = typeof item === "string" ? item : (item[labelKey] || item[valueKey]);
    return '<option value="' + esc(value) + '">' + esc(label) + "</option>";
  }).join("");
}

// 统一事件委托：data-act 命中 click，data-act 或 id 命中 change；视图 mount 时绑定一次。
export function delegate(root, actions, changes) {
  root.addEventListener("click", function (event) {
    const node = event.target.closest("[data-act]");
    if (!node || !root.contains(node)) return;
    const handler = actions[node.dataset.act];
    if (handler) { event.preventDefault(); handler(node, event); }
  });
  root.addEventListener("change", function (event) {
    const node = event.target;
    const key = (node.dataset && node.dataset.act) || node.id;
    const handler = changes && changes[key];
    if (handler) handler(node, event);
  });
}

export function goTab(name) {
  window.dispatchEvent(new CustomEvent("panel:tab", { detail: name }));
}

export async function reloadBootstrap() {
  const data = await apiGet("panel/bootstrap");
  state.bootstrap = data;
  state.types = data.types || [];
  state.importTypeNames = data.import_type_names || [];
  const ver = $("ver");
  if (ver) ver.textContent = "v" + (data.version || "0.1.0");
  return data;
}

// 写操作 fail-closed：GET /panel/settings 带回 weak_auth，供全站横幅提示只读。
export async function reloadAuth() {
  const data = await apiGet("panel/settings");
  state.settings = data.settings || {};
  state.settingsDefaults = data.defaults || state.settingsDefaults;
  state.importTypeNames = data.import_type_names || state.importTypeNames || [];
  state.weakAuth = !!data.weak_auth;
  const foot = $("degraded");
  if (foot) {
    foot.innerHTML = state.weakAuth
      ? '<span class="warn">写操作已禁用：未配置 advanced.panel_user_ids（允许写面板的仪表盘用户名），当前仅可只读浏览。</span>'
      : "";
  }
  return data;
}

export function pageHead(title, tipText, actionsHtml) {
  return '<div class="page-head"><h2>' + esc(title) + (tipText ? tip(tipText) : "") + "</h2>" +
    '<div class="row tight">' + (actionsHtml || "") + "</div></div>";
}

