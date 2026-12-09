// 全量重建：从素材原文重新解析四层结构 → 语义/机械整理 → 预览 → 二次确认后落库。
// v32：POST 改为真后台任务（立即返回 started），本页每 2 秒轮询既有 GET panel/tidy 的 data.progress，
// 渲染四阶段（parse → blueprint → judge → persist）步骤条 + done/total + 已耗时 + 当前阶段；done/failed 停止轮询。
// v36：进度卡追加 detail（当前批/文件/落库操作）+ updated_ts 外推时长，并在两次 2s 轮询之间每秒重绘，
// 用户即使看到 done 没变，也能看到秒数在走、当前在处理哪一批；done/failed 后停掉 1s 计时器。
// 失败可见性契约（v30/v28）：每次请求都有 loading（按钮禁用 + 已等待秒数），finally 必清除；
// 硬失败渲染错误横幅，软降级渲染 Jev 降级横幅；没有本次运行结果时显示「本次未发起重建」而不是旧文案。
import { apiGet, apiPost } from "../api.js";
import { $, esc, toast, tip, confirmDo, num, fmtTime, goTab } from "../ui.js";
import { fmtDuration, progressHtml, createMonitor, createTicker, shouldTick } from "./full/progress.js";

export { fmtDuration, stepsHtml, progressHtml } from "./full/progress.js";

const WAIT_MS = 330000; // 后端限时 300s + 30s 余量（后台任务时 POST 秒回，仅作兜底）
const POLL_MS = 2000;   // 运行中每 2 秒轮询既有 GET 状态接口（不新增路由）
let last = null;
let busySince = 0;
let busyTick = null;
let pollTick = null;
let liveProgress = null;
const monitor = createMonitor();
const ticker = createTicker(redrawProgress);

function card(label, value) {
  return '<div class="card"><div class="muted">' + esc(label) + "</div><b>" +
    esc(value == null ? "—" : value) + "</b></div>";
}

function setBusy(on, text) {
  const buttons = Array.prototype.slice.call(document.querySelectorAll("#full-actions .btn"));
  buttons.forEach(function (node) { node.disabled = on; });
  const box = $("full-status");
  if (on) {
    busySince = Date.now();
    if (box) {
      box.className = "warn small";
      box.textContent = (text || "正在生成…") + " 已等待 0 秒";
    }
    if (busyTick) clearInterval(busyTick);
    busyTick = setInterval(function () {
      const node = $("full-status");
      if (!node) return;
      node.textContent = (text || "正在生成…") + " 已等待 " +
        Math.round((Date.now() - busySince) / 1000) + " 秒";
    }, 1000);
    return;
  }
  if (busyTick) clearInterval(busyTick);
  busyTick = null;
  buttons.forEach(function (node) { node.disabled = false; });
}

function withTimeout(promise, ms) {
  return Promise.race([promise, new Promise(function (_resolve, reject) {
    setTimeout(function () {
      reject(new Error("等待超时（" + Math.round(ms / 1000) +
        " 秒）：请求可能仍在后台运行，请到「诊断」页查看上次整理失败原因"));
    }, ms);
  })]);
}

// 每秒重绘：不重新请求后端，只用最近一次 progress + 本机时间把秒数续上。
function redrawProgress() {
  if (!liveProgress) return;
  const box = $("full-progress");
  if (box) box.innerHTML = monitor.html(liveProgress);
}

// done/failed 或离开运行态：停 1s 计时器，秒数不再走。
function stopProgressTick() {
  ticker.stop();
  liveProgress = null;
}

function renderProgress(progress) {
  liveProgress = progress || null;
  const box = $("full-progress");
  if (box) box.innerHTML = liveProgress ? monitor.html(liveProgress) : progressHtml(null);
  if (shouldTick(liveProgress)) ticker.start();
  else ticker.stop();
}

// 空状态（v28 误报修复）：没有本次运行结果时只说「本次未发起重建」；已有待审方案必须提示并给跳转。
// v46：文案以 GET 下发的 progress.landed 为准（后端用真实 tidy_proposals + 四层计数校正），
// 本页绝不自己拼「未落库」这类静态串，accepted 后旧 kv 的静态文案也不会再显示。
export function idleHtml(progress, pending) {
  const p = progress || {};
  const count = Number(pending || 0);
  const pendingHtml = count > 0
    ? '<div class="row tight"><b>已有 ' + esc(count) + ' 条待审阅方案</b>' +
      '<span class="muted small">可能是之前运行留下的，可直接去审阅/采纳，不必重新生成。</span>' +
      '<button class="btn primary" data-act="go-tidy">去整理审阅</button></div>'
    : '<p class="muted small">当前没有待审阅的整理方案。</p>';
  const doneText = (p.landed && p.landed.message) || p.message;
  const lastDone = p.phase === "done" && doneText && doneText !== "尚未运行过全量重建"
    ? '<p class="muted small">最近一次后台任务：' + esc(doneText) +
      "（已耗时 " + esc(fmtDuration(p.elapsed_ms)) + "）</p>"
    : "";
  return '<div class="empty-state"><h3>本次未发起重建</h3>' +
    '<p class="muted small">本页不会自动开始生成。点上方「生成重建方案（预览）」才会启动后台四阶段任务（解析 → 蓝图 → 裁决 → 落库），' +
    "进度每 2 秒自动刷新；done/failed 后停止轮询并显示结果。</p>" + lastDone + pendingHtml + "</div>";
}

// 软降级横幅：只在本次确实没有 LLM 语义结果时出现；如实说明用了什么整理、结果不可靠，不引导机械路径。
// 用户裁决：机械整理会不准 —— 有 LLM 产出时禁止把它说成机械整理，也不引导用户走机械路径。
function degradeBanner(view) {
  const h = view || {};
  const code = String(h.degrade_code || "");
  const why = h.reason || h.degrade_reason || "";
  const head = code === "no_chat_provider"
    ? "本次没有可用的文本生成 provider，只做了机械整理（结构分节/去重，无 LLM 语义改写）；结果可能不准，配置 provider 后可重跑。"
    : "本次 LLM 未产出可用语义方案（" + (why || code || "原因未记录") +
      "），结构整理退化为机械整理（只做分节/去重）；结果可能不准，请处理后重跑。";
  return '<div class="report" style="border:2px solid var(--warn);border-radius:8px;padding:10px;margin:8px 0">' +
    '<div class="warn"><b>' + esc(head) + "</b></div>" +
    '<div class="small">降级原因：' + esc(h.reason || h.degrade_reason || "未做语义整理") + "</div>" +
    '<div class="muted small">provider=' + esc(h.provider || "—") + " · model=" + esc(h.model || "—") +
    " · 候选 " + esc(h.candidates || 0) + " 条 / 对 " + esc(h.pairs || 0) + " / " +
    esc(h.batches || 0) + " 批" + (h.status_code ? " · HTTP " + esc(h.status_code) : "") + "</div>" +
    '<div class="small">建议：' + esc(h.advice || "见诊断页") + "</div></div>";
}

// 硬失败横幅：provider / model / 原因 / 时间 / 建议，error 原文一并展示便于复制。
function errorBanner(message, health) {
  const h = health || {};
  return '<div class="report" style="border:2px solid var(--danger);border-radius:8px;padding:10px;margin:8px 0">' +
    '<div class="warn"><b>生成重建方案失败（已停止等待，loading 已清除）</b></div>' +
    '<div class="small">错误：' + esc(message || "未知错误") + "</div>" +
    '<div class="muted small">时间=' + esc(fmtTime(h.ts) || "—") + " · provider=" +
    esc(h.provider || "—") + " · model=" + esc(h.model || "—") + " · 异常=" +
    esc(h.error_type || "—") + (h.status_code ? " · HTTP " + esc(h.status_code) : "") + "</div>" +
    (h.body_head ? '<div class="muted small">响应体前 200 字：' + esc(h.body_head) + "</div>" : "") +
    (h.reason ? '<div class="small">原因：' + esc(h.reason) + "</div>" : "") +
    '<div class="small">建议：' + esc(h.advice || "到「诊断」页查看最近一次整理失败原因") + "</div></div>";
}

// 仅用于「本次运行真的产出了 0 个操作」：不是空状态，而是本次运行的失败/空结果说明。
function emptyPlanHtml() {
  return '<div class="report" style="border:1px solid var(--warn);border-radius:8px;padding:10px;margin:8px 0">' +
    '<b class="warn">方案未生成</b><div class="small">本次请求没有产出可审阅方案（未落库 tidy_proposals）：' +
    "请看上方降级原因与错误详情，或到「诊断」页查看「上次整理失败原因」。</div></div>";
}

function summaryHtml(report, view) {
  const s = (report && report.summary) || {};
  const tidy = s.tidy || {};
  const h = view || {};
  return '<div class="cards">' +
    card("素材文件", s.files) + card("解析条目", s.parsed) +
    card("章 / 节", (s.chapters || 0) + " / " + (s.sections || 0)) +
    card("正文内容字符", s.content_chars) +
    card("结构记号剥离率", num(s.stripping_ratio, 4)) +
    card("语义整理", s.semantic === "applied" || s.semantic === "blueprint" ? "已应用" : "未应用") +
    "</div>" +
    '<p class="muted">用时 ' + esc(s.duration_ms || 0) + " ms；提示词指纹 " +
    esc((s.prompt || {}).sha256 || "—") + ((s.prompt || {}).edited ? "（用户已编辑）" : "（默认）") +
    "；候选 " + esc(tidy.candidates_unique || 0) + " 条，分 " + esc(tidy.batches || 0) +
    " 批，tokens≈" + esc(tidy.token_estimate || 0) + "，采纳合并 " + esc(tidy.ops || 0) +
    " 条；provider=" + esc(h.provider || tidy.provider || "—") + " model=" +
    esc(h.model || tidy.model || "—") +
    (h.reason ? "；降级原因：" + esc(h.reason) : "") + "</p>";
}

function renderResult(data, keepTip) {
  const report = (data && data.report) || {};
  last = report;
  const view = (data && data.health) || {};
  const proposal = report.proposal || {};
  const ops = Number(proposal.ops || (report.preview || {}).total || 0);
  const parts = [];
  if (data && data.degraded) parts.push(degradeBanner(view));
  if (!report.proposal || !ops) parts.push(emptyPlanHtml());
  parts.push(summaryHtml(report, view));
  if (keepTip) parts.push('<p class="warn">预览不写库；确认无误后点「清空后重建落库」（会先归档并清空现有注入库）。只追加不清空请去「整理审阅」页。</p>');
  $("full-report").innerHTML = parts.join("");
  return ops;
}

async function fetchDiagnostics() {
  try {
    const data = await apiGet("panel/tidy/diagnostics");
    return data || {};
  } catch (err) {
    return {};
  }
}

// 状态渲染：progress 来自 GET panel/tidy（后端把同一份镜像到 tidy/diagnostics，两处字段一致）。
// running=true 时启动 2 秒轮询 + 1 秒本地重绘；done/failed 停止并显示结果；无本次结果时显示空状态（不误报）。
async function loadStatus() {
  let list = {};
  try {
    list = (await apiGet("panel/tidy")) || {};
  } catch (err) {
    const box = $("full-progress");
    if (box) box.innerHTML = '<p class="warn">读取重建状态失败：' + esc(err.message) + "</p>";
    return;
  }
  const diag = await fetchDiagnostics();
  const progress = list.progress || diag.progress || null;
  const pending = (list.items || []).length;
  renderProgress(progress);
  if (progress && progress.running) {
    setBusy(true, "后台重建进行中（" + (progress.phase_label || progress.phase) + "），每 2 秒刷新进度…");
    startPolling();
    return;
  }
  stopPolling();
  setBusy(false);
  if (last) return; // 本会话已渲染过本次运行结果，不被旧报告覆盖
  const report = diag.last_report || {};
  const reportBox = $("full-report");
  if (!reportBox) return;
  if (progress && progress.phase === "failed") {
    reportBox.innerHTML = errorBanner(progress.error || "后台重建失败", diag.health || {});
    return;
  }
  if (report.files) {
    renderResult({ report: report, degraded: !!report.degraded, health: diag.health || {} }, false);
    reportBox.insertAdjacentHTML("beforeend",
      '<p class="muted small">以上是上一次运行的结果摘要；本次未发起重建。</p>');
    return;
  }
  reportBox.innerHTML = idleHtml(progress, pending);
}

function stopPolling() {
  if (pollTick) clearInterval(pollTick);
  pollTick = null;
  stopProgressTick();
}

async function pollOnce() {
  let data = {};
  try {
    data = (await apiGet("panel/tidy")) || {};
  } catch (err) {
    return;
  }
  const progress = data.progress || null;
  renderProgress(progress);
  if (progress && progress.running) {
    setBusy(true, "后台重建进行中（" + (progress.phase_label || progress.phase) + "），每 2 秒刷新进度…");
    return;
  }
  // done / failed：停止轮询与 1s 计时器，并显示结果
  stopPolling();
  setBusy(false);
  const status = $("full-status");
  if (progress && progress.phase === "failed") {
    if (status) { status.className = "warn small"; status.textContent = "本次重建失败：" + (progress.error || "未知原因"); }
    const diag = await fetchDiagnostics();
    if ($("full-report")) $("full-report").innerHTML = errorBanner(progress.error || "后台重建失败", diag.health || {});
    return;
  }
  last = null; // 后台完成：让 loadStatus 用最新 last_report / 待审方案重新渲染
  const doneText = progress && ((progress.landed && progress.landed.message) || progress.message);
  if (status) { status.className = "small"; status.textContent = "本次重建已完成" + (doneText ? "：" + doneText : ""); }
  await loadStatus();
}

function startPolling() {
  stopPolling();
  pollTick = setInterval(function () { pollOnce(); }, POLL_MS);
}

// 发起后台任务后：立刻轮询，不等 POST 返回（backend 可能先返回 started，也可能旧版同步返回 report）。
function beginRun() {
  monitor.reset();
  startPolling();
  pollOnce();
}

async function previewRebuild() {
  if (pollTick) return;
  setBusy(true, "正在启动后台重建（解析 → 蓝图 → 裁决 → 落库）…");
  let message = "重建已启动（后台执行，请轮询进度）";
  try {
    const data = await withTimeout(apiPost("panel/rebuild/full", {}), WAIT_MS);
    setBusy(false);
    if (data && data.report) {
      const ops = renderResult(data, true);
      message = ops ? "方案已生成：待落库 " + ops + " 个操作" : "本次运行未产出可审阅方案（0 个操作）";
      toast(message, !ops);
    } else {
      beginRun();
      toast(message);
    }
  } catch (err) {
    setBusy(false);
    $("full-report").innerHTML = errorBanner("生成重建方案失败：" + err.message, (await fetchDiagnostics()).health || {});
    message = "重建方案生成失败：" + err.message;
    toast(message, true);
  } finally {
    setBusy(false);
    const box = $("full-status");
    if (box && message) { box.className = "small"; box.textContent = "本次生成：" + message; }
  }
}

async function adoptRebuild() {
  if (pollTick) return;
  if (!(await confirmDo("会先归档并清空现有注入库，再用新方案重建；原有条目与结构会被替换，且无法撤销。确定继续？"))) return;
  setBusy(true, "正在启动后台落库…");
  let message = "落库已启动（后台执行，请轮询进度）";
  try {
    const data = await withTimeout(apiPost("panel/rebuild/full/adopt", { confirm: true }), WAIT_MS);
    setBusy(false);
    if (data && data.report) {
      last = data.report || {};
      const entries = ((last.distribution || {}).entries || 0);
      $("full-report").innerHTML = summaryHtml(last, data && data.health) +
        '<p class="ok">已落库：' + esc(entries) + " 条。</p>";
      message = "全量重建已落库";
    } else {
      beginRun();
    }
    toast(message);
  } catch (err) {
    setBusy(false);
    $("full-report").innerHTML = errorBanner("落库失败（后端已回滚旧库）：" + err.message, (await fetchDiagnostics()).health || {});
    message = "落库失败：" + err.message;
    toast(message, true);
  } finally {
    setBusy(false);
    const box = $("full-status");
    if (box && message) { box.className = "small"; box.textContent = "本次落库：" + message; }
  }
}

function bind(root) {
  root.addEventListener("click", function (event) {
    const node = event.target.closest("[data-act]");
    if (!node) return;
    const act = node.dataset.act;
    if (act === "preview") { event.preventDefault(); previewRebuild(); }
    if (act === "adopt") { event.preventDefault(); adoptRebuild(); }
    if (act === "refresh") { event.preventDefault(); loadStatus(); }
    if (act === "go-tidy") { event.preventDefault(); goTab("tidy"); }
  });
}

const view = {
  id: "full",
  title: "全量重建",
  desc: "从素材原文重建四层库：先预览方案，确认后再清空现有注入库落库（破坏性；只想追加请用整理审阅页）",
  mount: function (root) {
    root.innerHTML = '<div class="page-head"><h2>全量重建' +
      tip("按素材原文重新解析种类/章/节/条目，先出预览方案，确认后才清库落库。后台任务四阶段进度每 2 秒刷新。") +
      "</h2></div>" +
      '<p class="muted">预览会调用已启用的 decision provider 做语义裁决（Jev）与 LLM 蓝图；任何失败或降级都会在下方横幅写明原因，不会静默停在「正在生成」。</p>' +
      '<p class="muted">「清空后重建落库」前会先把现有条目正文归档进 entry_revisions，但仍会清空当前注入库，不可撤销；只想追加并保留现有条目，请去「整理审阅」页用「按方案落库（追加）」。</p>' +
      '<div id="full-actions" class="row tight"><button class="btn primary" data-act="preview">生成重建方案（预览）</button>' +
      '<button class="btn danger" data-act="adopt">清空后重建落库（会清空现有注入库）</button>' +
      '<button class="btn" data-act="refresh">刷新状态</button></div>' +
      // v45 P4：按钮下方就地说明副作用差别（破坏性清空），不改 id/handler。
      '<p class="muted small" data-hint="adopt-clear">「清空后重建落库」＝破坏性操作：先归档、再清空现有注入库，用新方案整库重建；只想追加、保留现有条目请去「整理审阅」页用「按方案落库（追加）」。</p>' +
      '<div id="full-status" class="small muted"></div>' +
      '<div id="full-progress"></div>' +
      '<div id="full-report" class="report"></div>';
    setBusy(false);
    bind(root);
  },
  refresh: function () { return loadStatus(); },
};

export default view;
