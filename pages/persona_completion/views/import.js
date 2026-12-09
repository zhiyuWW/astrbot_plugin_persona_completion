// 导入：素材目录白名单内扫描；登记表提供「将跳过」预览与已导入素材（溯源）两块视图。
import { apiGet, apiPost } from "../api.js";
import { $, esc, toast, tip, fmtTime, state, delegate, fillSelect } from "../ui.js";

let loadedDirs = false;

function template() {
  return '<div class="page-head"><h2>导入素材' +
    tip("扫描素材目录 → 解析切段 → 去重合并 → 落库；白名单根下的首层目录名即种类名（同名复用、缺失自动新建，新种类默认零授权）。散落在白名单根目录下的文件非法、一律不导入；同一内容按 sha256 只入一份；素材内容改动后旧条目在采纳时被替换。") +
    '</h2><button class="btn" data-act="refresh">刷新</button></div>' +
    '<p class="muted">素材目录只读，导入不会修改源文件。目录必须在设置 source.import_dirs 白名单内，否则 400 拒绝。' +
    tip("相对路径/不在白名单的路径会被拒绝；白名单在「设置 · 素材来源」配置。") + "</p>" +
    '<div class="card"><h3>分享库（导出 / 导入）</h3>' +
    '<p class="muted">导出只含类型 / 章节 / 条目业务数据（含触发词），不含本机路径、配置或账号。导入先试运行看清单，确认后落库；落库前自动留一份快照，重复内容跳过、冲突不覆盖。</p>' +
    '<div class="row tight"><button class="btn" data-act="export-library">导出库</button>' +
    '<label class="inline">导入分享包<input type="file" id="lib-file" accept=".json,application/json" /></label>' +
    '<button class="btn" data-act="lib-preview" id="lib-preview-btn" disabled>试运行</button>' +
    '<button class="btn primary" data-act="lib-apply" id="lib-apply-btn" disabled>确认落库</button></div>' +
    '<div id="lib-preview"><p class="muted">尚未选择分享包。</p></div></div>' +
    '<div class="card"><textarea id="import-dirs" rows="3" placeholder="每行一个素材目录的绝对路径（留空则用设置里的 import_dirs）"></textarea>' +
    '<div class="row tight"><label class="inline">默认类型' + tip("指定后整批子文件夹内文件都归该种类；根目录散文件仍然不导入") +
    '<select id="import-type"></select></label>' +
    '<label class="inline"><input type="checkbox" id="import-dry" checked /> 先 dry-run' +
    tip("只解析并报告「未变更/重复内容/散文件非法/已修改」与将新增/错误多少条，不写库。建议每次改目录后先跑一次。") + "</label>" +
    '<button class="btn primary" data-act="run-import">开始扫描</button></div></div>' +
    '<h3>将跳过预览</h3><div id="import-skip"><p class="muted">尚未扫描。</p></div>' +
    '<h3>已导入素材</h3><div id="import-sources"><p class="muted">加载中…</p></div>' +
    '<h3>扫描报告</h3><pre id="import-report" class="report">尚未扫描</pre>' +
    '<h3>导入历史</h3><div id="import-history"></div>';
}

function prefillDirs() {
  if (loadedDirs) return;
  loadedDirs = true;
  const settings = state.settings || {};
  const dirs = (settings.source && settings.source.import_dirs) || [];
  if (dirs.length) $("import-dirs").value = dirs.join("\n");
}

function renderSkip(summary) {
  const box = $("import-skip");
  const data = summary || {};
  const rows = [
    ["未变更（同路径同哈希，跳过）", data.unchanged],
    ["重复内容（同哈希只入一份，跳过）", data.duplicate],
    ["散文件非法（根目录下，不导入）", data.root_files],
    ["已修改（采纳时替换旧条目）", data.modified],
    ["将新增素材", data.imported],
    ["磁盘缺失（只报告，不删条目）", data.missing],
    ["读取失败", data.read_errors],
  ];
  box.innerHTML = '<div class="row tight">' + rows.map(function (item) {
    return '<span class="pill">' + esc(item[0]) + '：<b>' + esc(String(item[1] == null ? 0 : item[1])) + '</b></span>';
  }).join("") + "</div>" +
    '<p class="muted">数字来自最近一次扫描/导入；dry-run 不写库。</p>';
}

function renderSources(data) {
  const box = $("import-sources");
  const view = data || {};
  const items = view.items || [];
  if (!items.length) {
    box.innerHTML = '<p class="muted">暂无已导入素材（台账为空）。' +
      (view.total ? "共 " + esc(String(view.total)) + " 条，" : "") + "</p>";
    return;
  }
  const rows = items.map(function (row) {
    const status = String(row.status || "");
    const tone = status === "missing" ? "warn" : status === "modified" ? "warn" : "";
    return '<tr><td class="mono ellipsis">' + esc(String(row.rel || "")) + "</td>" +
      "<td>" + esc(String(row.type_name || "")) + "</td>" +
      "<td>" + esc(String(row.chars == null ? 0 : row.chars)) + "</td>" +
      '<td class="' + esc(tone) + '">' + esc(status) + "</td>" +
      "<td>" + esc(fmtTime(row.last_imported_at)) + "</td>" +
      "<td>" + esc(String(row.entry_count == null ? 0 : row.entry_count)) + "</td></tr>";
  }).join("");
  box.innerHTML = '<p class="muted">共 ' + esc(String(view.total || 0)) + " 条素材（最近 " +
    esc(String(items.length)) + " 条，缺失 " + esc(String(view.missing || 0)) + "）。</p>" +
    '<div class="scroll"><table class="grid"><thead><tr><th>相对路径</th><th>种类</th><th>字符数</th>' +
    "<th>状态</th><th>最近导入时间</th><th>产出条目数</th></tr></thead><tbody>" + rows +
    "</tbody></table></div>";
}

function renderHistory(items) {
  const box = $("import-history");
  if (!items || !items.length) {
    box.innerHTML = '<p class="muted">暂无导入记录。</p>';
    return;
  }
  box.innerHTML = items.map(function (run) {
    const time = fmtTime(run.started_at || run.created_at || run.at);
    const summary = Object.keys(run).filter(function (key) {
      return ["run_id", "started_at", "created_at", "at"].indexOf(key) < 0;
    }).map(function (key) {
      const value = run[key];
      return key + "=" + (typeof value === "object" ? JSON.stringify(value) : value);
    }).join(" · ");
    return '<details class="rec"><summary><span class="mono muted">' + esc(time) + "</span>" +
      ' <span class="ellipsis">' + esc(summary.slice(0, 120)) + "</span></summary>" +
      '<pre class="report">' + esc(JSON.stringify(run, null, 2)) + "</pre></details>";
  }).join("");
}

// ------------------------------------------------- 分享库：导出 / 导入
let pendingBundle = "";
let pendingPlanSha = "";

function downloadText(name, text) {
  const blob = new Blob([text], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
}

async function exportLibrary() {
  try {
    const data = await apiGet("panel/library/export");
    const bundle = data.bundle || {};
    const counts = bundle.counts || {};
    const stamp = new Date().toISOString().replace(/[-:T]/g, "").slice(0, 14);
    downloadText("library-" + stamp + ".json", JSON.stringify(bundle, null, 2));
    toast("已导出分享包：类型 " + (counts.types || 0) + " / 章节 " + (counts.chapters || 0) +
      " / 条目 " + (counts.entries || 0));
  } catch (err) { toast("导出失败：" + err.message, true); }
}

function renderPlan(plan, summary) {
  const box = $("lib-preview");
  const counts = plan.counts || {};
  const rows = [["新增（会写入）", counts.new], ["重复（跳过）", counts.duplicate],
    ["冲突（不覆盖）", counts.conflict]];
  const info = summary || {};
  const conflicts = plan.conflict || [];
  box.innerHTML = '<p class="muted">分享包：插件 ' + esc(String(info.plugin_version || "?")) +
    " · 导出于 " + esc(fmtTime(info.exported_at)) + " · 共 " +
    esc(String((info.counts || {}).entries || 0)) + " 条</p>" +
    '<div class="row tight">' + rows.map(function (item) {
      return '<span class="pill">' + esc(item[0]) + "：<b>" +
        esc(String((item[1] || {}).total || 0)) + "</b></span>";
    }).join("") + "</div>" +
    (conflicts.length ? '<p class="muted">冲突清单（不会覆盖既有内容，需手动处理）：</p>' +
      '<div class="scroll"><table class="grid"><thead><tr><th>层级</th><th>标题 / 名称</th><th>原因</th></tr></thead><tbody>' +
      conflicts.map(function (row) {
        const name = row.title || row.name || row.chapter_id || row.type_id || "";
        return "<tr><td>" + esc(String(row.kind || "")) + "</td><td>" + esc(String(name)) +
          "</td><td>" + esc(String(row.reason || "")) + "</td></tr>";
      }).join("") + "</tbody></table></div>" : "");
  $("lib-apply-btn").disabled = !((counts.new || {}).total > 0);
}

async function previewLibrary() {
  const input = $("lib-file");
  const file = input && input.files ? input.files[0] : null;
  if (!file) { toast("请先选择导出的 library-*.json 分享包", true); return; }
  try {
    pendingBundle = await file.text();
    pendingPlanSha = "";
    $("lib-apply-btn").disabled = true;
    const data = await apiPost("panel/library/import/preview", { bundle: pendingBundle });
    pendingPlanSha = String(data.plan_sha256 || "");
    renderPlan(data.plan || {}, data.bundle || {});
    toast("试运行完成（未写库）：确认无误后再点「确认落库」");
  } catch (err) {
    $("lib-preview").innerHTML = '<p class="muted">试运行失败：' + esc(err.message) + "</p>";
    toast("试运行失败：" + err.message, true);
  }
}

async function applyLibrary() {
  if (!pendingBundle || !pendingPlanSha) { toast("请先试运行", true); return; }
  try {
    const data = await apiPost("panel/library/import/apply", {
      bundle: pendingBundle, plan_sha256: pendingPlanSha,
    });
    const written = data.written || {};
    const skipped = data.skipped || {};
    const backup = data.backup || {};
    $("lib-apply-btn").disabled = true;
    pendingPlanSha = "";
    $("lib-preview").innerHTML = '<p class="muted">已落库：新增类型 ' +
      esc(String(written.types || 0)) + " / 章节 " + esc(String(written.chapters || 0)) +
      " / 条目 " + esc(String(written.entries || 0)) + "；跳过重复 " +
      esc(String(skipped.duplicate || 0)) + "、冲突 " + esc(String(skipped.conflict || 0)) +
      "；落库前快照：" + esc(String(backup.status || "") || "未创建") + "。</p>";
    toast("落库完成");
    loadHistory().catch(function () {});
    loadSources().catch(function () {});
  } catch (err) { toast("落库失败：" + err.message, true); }
}

async function loadHistory() {
  const data = await apiGet("panel/import/history?limit=20");
  renderHistory(data.items || []);
}

async function loadSources() {
  const boot = await apiGet("panel/bootstrap");
  const view = boot.import_sources || {};
  renderSources(view);
  renderSkip(view.preview || {});
}

async function runImport() {
  const dirs = $("import-dirs").value.split("\n").map(function (line) {
    return line.trim();
  }).filter(Boolean);
  try {
    const data = await apiPost("panel/import", {
      dirs: dirs, dry_run: $("import-dry").checked, default_type: $("import-type").value || "",
    });
    $("import-report").textContent = JSON.stringify({
      dry_run: data.dry_run, result: data.result, report: data.report,
    }, null, 2);
    const sources = data.sources || {};
    renderSkip(sources.summary || {});
    renderSources(sources.registry || {});
    toast(data.dry_run ? "dry-run 完成（未写库）" : "导入完成");
    loadHistory().catch(function () {});
  } catch (err) { toast("导入失败：" + err.message, true); }
}

function bind(root) {
  delegate(root, {
    refresh: function () {
      loadHistory().catch(function (err) { toast("读取历史失败：" + err.message, true); });
      loadSources().catch(function (err) { toast("读取素材台账失败：" + err.message, true); });
    },
    "run-import": function () { runImport(); },
    "export-library": function () { exportLibrary(); },
    "lib-preview": function () { previewLibrary(); },
    "lib-apply": function () { applyLibrary(); },
  });
  if ($("lib-file")) {
    $("lib-file").addEventListener("change", function () {
      pendingBundle = "";
      pendingPlanSha = "";
      if ($("lib-apply-btn")) $("lib-apply-btn").disabled = true;
      const file = $("lib-file").files[0];
      if ($("lib-preview")) {
        $("lib-preview").innerHTML = '<p class="muted">' + (file
          ? "已选择 " + esc(file.name) + "（" + esc(String(file.size)) + " 字节），点「试运行」查看清单。"
          : "尚未选择分享包。") + "</p>";
      }
    });
  }
  fillSelect($("import-type"), state.types, "type_id", "name", "（不指定：按首层目录名分流）");
  prefillDirs();
}

const view = {
  id: "import",
  title: "导入",
  desc: "素材导入、分享库导出/导入",
  mount: function (root) { root.innerHTML = template(); bind(root); },
  refresh: function () {
    loadHistory().catch(function () {});
    loadSources().catch(function () {});
  },
};

export default view;
