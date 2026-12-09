// 面板框架：侧栏 tab 路由 + 各视图懒挂载 + 切页自动刷新。业务逻辑全部在 views/ 下。
import { $, esc, state, toast, reloadBootstrap, reloadAuth, delegate } from "./ui.js";
import targets from "./views/targets.js";
import library from "./views/library.js";
import types from "./views/types.js";
import importView from "./views/import.js";
import rebuild from "./views/rebuild.js";
import settings from "./views/settings.js";
import diagnostics from "./views/diagnostics.js";
import fullView from "./views/full.js";
import tidyView from "./views/tidy.js";
import promptView from "./views/prompt.js";

const VIEWS = [targets, library, types, importView, rebuild, fullView, tidyView, promptView, settings, diagnostics];

function buildShell() {
  $("nav").innerHTML = VIEWS.map(function (view) {
    return '<button class="tab" data-tab="' + esc(view.id) + '" data-tip="' + esc(view.desc || "") + '">' +
      esc(view.title) + "</button>";
  }).join("");
  $("panels").innerHTML = VIEWS.map(function (view) {
    return '<section class="panel" id="tab-' + esc(view.id) + '"></section>';
  }).join("");
}

// 切页自动刷新：每次激活都调 view.refresh()，用户不用手动点刷新（同时保留页内刷新按钮）。
function activate(name, force) {
  const view = VIEWS.find(function (item) { return item.id === name; }) || VIEWS[0];
  if (state.activeTab === view.id && !force) return;
  state.activeTab = view.id;
  document.querySelectorAll(".tab").forEach(function (btn) {
    btn.classList.toggle("active", btn.dataset.tab === view.id);
  });
  document.querySelectorAll(".panel").forEach(function (panel) {
    panel.classList.toggle("active", panel.id === "tab-" + view.id);
  });
  const panel = $("tab-" + view.id);
  if (!panel.dataset.mounted) {
    view.mount(panel);
    panel.dataset.mounted = "1";
  }
  Promise.resolve(view.refresh()).catch(function (err) {
    toast("读取「" + view.title + "」失败：" + err.message, true);
  });
}

function bindRouting() {
  document.addEventListener("click", function (event) {
    const tab = event.target.closest(".tab");
    if (tab && tab.dataset.tab) activate(tab.dataset.tab);
  });
  window.addEventListener("panel:tab", function (event) { activate(event.detail, true); });
}

async function boot() {
  bindRouting();
  buildShell();
  try {
    await reloadBootstrap();
    activate(VIEWS[0].id, true);
  } catch (err) {
    toast("面板初始化失败：" + err.message, true);
  }
  reloadAuth().catch(function () { /* 只读状态下失败不影响浏览 */ });
}

boot();

