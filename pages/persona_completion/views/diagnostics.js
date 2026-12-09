// 诊断：运行诊断 JSON + 最近一次语义整理摘要 + 最近 turn_logs + 注入判定记录 + 导入/重建历史，用于定位降级原因。
// v32：最近注入记录改用紧凑表格渲染 v31 新字段（judge_mode/type_id/budget/judge_ms/fill_ms/batches/
// questions/payload_bytes/skipped），列多的表格放进横向滚动容器，不撑破面板。
import { apiGet, apiPost } from "../api.js";
import { $, esc, toast, tip, fmtTime, delegate } from "../ui.js";

function recordsHtml(items, emptyText) {
  if (!items || !items.length) return '<p class="muted">' + esc(emptyText) + "</p>";
  return items.map(function (item) {
    const time = fmtTime(item.ts || item.created_at || item.started_at || item.at);
    const rest = Object.keys(item).filter(function (key) {
      return ["ts", "created_at", "started_at", "at"].indexOf(key) < 0;
    }).map(function (key) {
      const value = item[key];
      return key + "=" + (typeof value === "object" ? JSON.stringify(value) : String(value));
    }).join(" · ");
    return '<details class="rec"><summary><span class="mono muted">' + esc(time) + "</span>" +
      ' <span class="ellipsis">' + esc(rest.slice(0, 120)) + "</span></summary>" +
      '<pre class="report">' + esc(JSON.stringify(item, null, 2)) + "</pre></details>";
  }).join("");
}

// v31 注入判定字段表：每列一个字段，缺失显示 —；表头带列说明（悬停）便于判读。
const INJECT_COLUMNS = [
  ["时间", "ts"], ["窗口", "window"], ["判定", "reason"], ["注入", "injected"],
  ["候选", "candidates"], ["条目", "entries"], ["字数", "chars"],
  ["裁决方式", "judge_mode"], ["种类", "type_id"], ["预算", "budget"],
  ["裁决 ms", "judge_ms"], ["装填 ms", "fill_ms"], ["批", "batches"],
  ["题", "questions"], ["payload B", "payload_bytes"], ["跳过", "skipped"],
];

function cell(key, value) {
  if (key === "ts") return esc(fmtTime(value));
  if (key === "window") {
    const text = String(value == null ? "" : value);
    return '<span class="mono" title="' + esc(text) + '">' + esc(text.length > 14 ? "…" + text.slice(-12) : text) + "</span>";
  }
  if (key === "injected") return value ? '<span class="ok">是</span>' : '<span class="muted">否</span>';
  if (value === true || value === false) return value ? "是" : "否";
  if (value == null || value === "") return "—";
  return esc(value);
}

// 紧凑表格：列多时由外层 .table-wrap 横向滚动，不撑破页面（tidy 页/诊断页共用风格）。
export function injectionTableHtml(items, emptyText) {
  const list = items || [];
  if (!list.length) {
    return '<p class="muted">' + esc(emptyText || "暂无注入判定记录：确认插件已加载、窗口已授权，且消息触发过 on_llm_request") + "</p>";
  }
  const head = INJECT_COLUMNS.map(function (item) {
    return '<th title="' + esc(item[1]) + '">' + esc(item[0]) + "</th>";
  }).join("");
  const rows = list.map(function (item) {
    return "<tr>" + INJECT_COLUMNS.map(function (col) { return "<td>" + cell(col[1], item[col[1]]) + "</td>"; }).join("") + "</tr>";
  }).join("");
  return '<div class="table-wrap"><table class="compact">' +
    '<thead><tr>' + head + "</tr></thead><tbody>" + rows + "</tbody></table>" +
    '<p class="muted small">共 ' + esc(list.length) + " 条（内存环形缓冲最近 50 条）；" +
    "「裁决方式」empty=启发式、choice=两步 choice；「跳过」是预算/概率/分批等原因被跳过的条目数。</p></div>";
}

// 一张小卡：主值 + 一句「这个字段是什么意思」，字段缺失时显示占位符而不是空白。
function tidyCard(label, value, desc) {
  const shown = value == null || value === "" ? "—" : value;
  return '<div class="card"><div class="muted">' + esc(label) + '</div><b>' + esc(shown) + "</b>" +
    '<div class="muted small">' + esc(desc) + "</div></div>";
}

// 语义整理摘要：数据来自 GET /panel/tidy/diagnostics 的 last_report（库里 kv last_tidy_report）。
export function tidySummaryHtml(report) {
  if (!report || !Object.keys(report).length) {
    return '<p class="muted">尚无整理记录：还没有跑过「全量重建」或语义整理，所以没有 last_report。</p>';
  }
  const tidy = report.tidy || {};
  const prompt = report.prompt || {};
  const sha = tidy.prompt_sha256 || prompt.sha256 || "";
  const edited = tidy.prompt_edited == null ? !!prompt.edited : !!tidy.prompt_edited;
  const candidates = tidy.candidates_unique == null ? tidy.candidates_total : tidy.candidates_unique;
  const rejected = tidy.rejected_ops == null ? 0 : tidy.rejected_ops;
  const mode = tidy.mode || "none";
  const applied = report.semantic === "applied" || mode === "applied";
  const degrade = tidy.degrade_reason || (applied ? "未降级（语义整理已生效）" : "未做语义整理");
  return '<div class="cards">' +
    tidyCard("提示词指纹 sha256", sha, "整理时使用的提示词内容指纹；改过提示词后这里会变，用来对账。") +
    tidyCard("提示词来源", edited ? "用户已编辑" : "随包默认", "区分本次用的是随包默认提示词还是用户改过的版本。") +
    tidyCard("整理方式", applied ? "语义整理" : "机械降级", "语义整理=调用模型做合并/拆分；机械降级=只按结构切分与去重。") +
    tidyCard("候选数", candidates, "从全量条目里提出的待判定候选（重复/合并/拆分）数量。") +
    tidyCard("rejected 数", rejected, "模型给出但被安全校验拒绝的操作数；过多说明输出与当前库结构不符。") +
    tidyCard("降级原因", degrade, "没有可用 decision provider、超时或校验失败时的具体原因。") +
    '</div><p class="muted small">共 ' + esc(report.files || 0) + " 个素材文件、解析 " +
    esc(report.parsed || 0) + " 条，成章 " + esc(report.chapters || 0) + "、成节 " +
    esc(report.sections || 0) + "；采纳合并 " + esc(tidy.ops || 0) + " 条、分 " +
    esc(tidy.batches || 0) + " 批，用时 " + esc(report.duration_ms || 0) + " ms。" +
    (report.note ? " 备注：" + esc(report.note) : "") + "</p>";
}

// 上次整理失败原因：来自 GET /tidy/diagnostics 的 health（成功/降级/失败都记）。
export function failureHtml(health) {
  const h = health || {};
  if (h.ok !== false) return "";
  return '<div class="report" style="border:2px solid var(--danger);border-radius:8px;padding:10px;margin:8px 0">' +
    '<b class="warn">上次整理失败原因</b>' +
    '<div class="small">时间：' + esc(fmtTime(h.ts) || "—") + " · 阶段：" + esc(h.stage || "—") +
    " · 异常：" + esc(h.error_type || "—") + (h.status_code ? " · HTTP " + esc(h.status_code) : "") + "</div>" +
    '<div class="small">provider=' + esc(h.provider || "—") + " · model=" + esc(h.model || "—") +
    " · 候选 " + esc(h.candidates || 0) + " / 对 " + esc(h.pairs || 0) + " / " +
    esc(h.batches || 0) + " 批</div>" +
    '<div class="small">原因：' + esc(h.reason || "—") + "</div>" +
    (h.body_head ? '<div class="muted small">响应体前 200 字：' + esc(h.body_head) + "</div>" : "") +
    '<div class="small">建议：' + esc(h.advice || "—") + "</div></div>";
}

// ---------------------------------------------------------------- 注入库备份（v33b）
// 原因码 → 中文：后端只给稳定原因码，展示文案集中在这里，避免散落在模板里。
const REASON_LABELS = {
  manual: "手动", auto_import: "导入前自动", auto_adopt: "采纳前自动",
  before_rebuild: "重建前", before_restore: "回滚前",
};

export function reasonLabel(code) {
  const key = String(code == null ? "" : code);
  return REASON_LABELS[key] || (key || "未知");
}

export function sizeText(size) {
  const n = Number(size) || 0;
  if (n >= 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
  if (n >= 1024) return Math.round(n / 1024) + " KB";
  return n + " B";
}

function backupActionsHtml(item) {
  if (item.orphan) return '<span class="warn small">快照文件缺失，无法回滚</span>';
  const id = ' data-id="' + esc(item.id) + '"';
  return '<button class="btn" data-act="backup-restore"' + id + ">回滚到此</button>" +
    '<button class="btn" data-act="backup-delete"' + id + ">删除</button>";
}

// 备份列表：时间走 fmtTime（UTC→本地），原因中文，大小/条目数/sha256 前缀；缺失文件标 orphan。
export function backupHtml(items, config) {
  const cfg = config || {};
  const list = items || [];
  const dir = cfg.dir_actual || cfg.dir || "（未报告）";
  const custom = String(cfg.dir || "").trim() !== "";
  const head = '<div class="row tight"><button class="btn primary" data-act="backup-create">立即备份</button>' +
    '<span class="muted small">自动备份：' + (cfg.enabled ? "已开启" : "已关闭（手动备份仍可用）") +
    " · 自动保留 " + esc(cfg.keep_auto == null ? "—" : cfg.keep_auto) + " 份 · 目录：" +
    '<span class="mono">' + esc(dir) + "</span>" +
    (custom ? "（自定义）" : "（默认：插件数据目录下 backups/）") + "</span></div>";
  if (!list.length) {
    return head + '<p class="muted">暂无备份：点「立即备份」创建第一份；导入素材/采纳整理方案前会自动备份。</p>';
  }
  const rows = list.map(function (item) {
    const counts = item.counts || {};
    const entries = counts.entries == null ? "—" : counts.entries;
    return "<tr><td class=\"mono\">" + esc(fmtTime(item.created_at)) + "</td>" +
      "<td>" + esc(reasonLabel(item.reason)) +
      (item.label ? ' <span class="muted">' + esc(item.label) + "</span>" : "") + "</td>" +
      "<td>" + esc(sizeText(item.size)) + "</td>" +
      '<td title="types / chapters / sections / entries / targets">' + esc(entries) + " 条</td>" +
      '<td class="mono muted">' + esc(item.sha256 || "—") + "</td>" +
      '<td class="row tight">' + backupActionsHtml(item) + "</td></tr>";
  }).join("");
  return head + '<div class="table-wrap"><table class="compact"><thead><tr>' +
    "<th>时间（本地）</th><th>原因</th><th>大小</th><th>条目</th><th>sha256 前缀</th>" +
    "<th>操作（需二次确认）</th></tr></thead><tbody>" + rows + "</tbody></table></div>";
}

function renderBackup(data) {
  const box = $("backup-box");
  if (!box) return;
  box.innerHTML = backupHtml((data && data.backups) || [], (data && data.backup_config) || {});
}

async function runBackupAction(action, payload, doneText) {
  try {
    await apiPost("panel/settings", Object.assign({ action: action }, payload || {}));
    toast(doneText);
    await load();
  } catch (err) {
    toast("备份操作失败：" + err.message, true);
  }
}

// 二次确认：第一次点击只把按钮改成「确认回滚？/确认删除？」，再点一次才真正执行。
function confirmThen(root, node, question, action, payload) {
  if (node.dataset.confirm !== "1") {
    root.querySelectorAll("[data-confirm='1']").forEach(function (other) {
      other.dataset.confirm = "";
      other.textContent = other.dataset.label || other.textContent;
    });
    node.dataset.label = node.textContent;
    node.dataset.confirm = "1";
    node.textContent = question;
    return;
  }
  node.dataset.confirm = "";
  const doneText = action === "backup_restore" ? "已回滚到所选备份" : "已删除备份";
  runBackupAction(action, payload, doneText);
}

async function loadTidySummary() {
  const box = $("tidy-summary");
  if (!box) return;
  try {
    const data = await apiGet("panel/tidy/diagnostics");
    const progress = data && data.progress;
    box.innerHTML = failureHtml(data && data.health) + tidySummaryHtml(data && data.last_report) +
      (progress && progress.phase ? '<p class="muted small">最近一次重建进度：' + esc(progress.message || progress.phase) +
        "（" + esc(progress.phase) + "，" + esc(progress.done || 0) + " / " + esc(progress.total || 0) + " 阶段/条目）</p>" : "");
  } catch (err) {
    box.innerHTML = '<p class="warn">读取整理摘要失败：' + esc(err.message) + "</p>";
  }
}

// v50 场景摘要诊断：来源/年龄/长度/思维链长度/回显拦截（只读，不新增路由）
function sceneDiagHtml(scene) {
  const rows = [
    ["摘要来源", scene.scene_source || "none"],
    ["距上次更新", (scene.digest_age_turns || 0) + " 轮"],
    ["摘要长度", scene.digest_len || 0],
    ["思维链长度", scene.reasoning_len || 0],
    ["回显拦截", scene.echo_blocked ? "是" : "否"],
  ];
  return '<div class="small">场景摘要：' + rows.map(function (row) {
    return row[0] + "=" + row[1];
  }).join(" · ") + "</div>";
}

// v51 场景探针：kv scene_diag —— 一次真机运行即可区分「宿主没调用 / 思考为空 / 仅加密 / 无标记 /
// 命中回显 / 窗口被拒 / 过长 / 写库失败 / 成功」九种判定（not_invoked 由面板判读，不写入库）。
const DISCARD_LABELS = {
  none: "成功", empty_reasoning: "思考为空", encrypted: "仅加密思考", marker_missing: "无标记",
  reasoning_no_marker: "思考无标记（正文有）",
  echo_block: "命中回显", window_blocked: "窗口被拒", too_long: "过长", db_error: "写库失败",
  not_invoked: "未触发",
};

// v52 判定提示：明文提到场景/预想却没有【】标记 ⇒ 解析可放宽；两类明文信号都没有 ⇒ 指令未生效。
// v54：正文出现标记 = 违约（应只写在思考里），累计轮数 >0 时红字提示。
function probeJudgement(d) {
  const plain = d.has_plain_scene === true || d.has_plain_forecast === true;
  const marked = d.marker_scene === true || d.marker_forecast === true;
  const violations = Number(d.violation_turns || 0);
  const hint = violations > 0
    ? '<p class="warn">她在正文里写了标记（应只写在思考里），累计 ' + violations + " 轮。</p>" : "";
  if (plain && !marked) {
    return hint + '<p class="warn">模型提到了场景/预想但没加【】标记，解析可放宽。</p>';
  }
  if (d.has_plain_scene === false && d.has_plain_forecast === false && !marked) {
    return hint + '<p class="warn">推理里没有场景内容，指令未生效。</p>';
  }
  return hint;
}

function sceneProbeHtml(diag) {
  const d = diag || {};
  const handled = Number(d.handled || 0);
  const injects = Number(d.inject_turns || 0);
  const discard = DISCARD_LABELS[d.discard] || "—";
  const instrs = Number(d.instr_turns || 0);
  const STYLE_LABELS = { bracket: "双括号", mixed: "混用", plain: "散文", none: "无" };
  const SOURCE_LABELS = { reasoning: "推理", none: "无", text: "可见正文（旧）" };
  let hint;
  if (handled === 0 && injects > 0) {
    hint = '<p class="warn">注入侧已跑 ' + injects + " 轮，但 on_llm_response 未被调用：宿主没触发采集钩子，" +
      "摘要永远不会产出（情形①）。</p>";
  } else if (handled === 0) {
    hint = '<p class="muted small">两个计数都是 0：先确认插件已加载，且最近真的触发过 LLM 请求。</p>';
  } else if (!d.stored) {
    hint = '<p class="muted small">最近一次判定没有写库：看「最近判定」的中文原因定位停在哪一步。</p>';
  } else {
    hint = '<p class="muted small">最近一次判定已写入 window_digests。</p>';
  }
  const instrHint = instrs === 0 && injects > 0
    ? '<p class="muted small">场景提示词未注入：默认关闭属预期（scene.enabled=false）；若已在设置里开启而此处仍为 0，再检查 instruction_every_turns。</p>' : "";
  const has = function (value) { return value == null ? "—" : value; };
  const sample = typeof d.reasoning_sample === "string" && d.reasoning_sample ? d.reasoning_sample : "（暂无样本）";
  return '<div class="cards">' +
    tidyCard("采集进入次数 handled", handled, "累计传入 on_llm_response 的次数（kv 持久，重启不清零）。") +
    tidyCard("注入尝试 inject_turns", injects, "累计 on_llm_request 的次数；它涨而 handled 不涨 = 采集钩子没被调用。") +
    tidyCard("最近判定", discard, "最近一次采集停在哪一步；成功显示「成功」。") +
    tidyCard("最近写入 stored", d.stored ? "是" : "否", "是否真的写成 window_digests 行。") +
    tidyCard("最近时间", has(d.last_ts), "最近一次采集判定的本地时间。") +
    tidyCard("窗口哈希前 12", has(d.last_umo_sha12), "umo 的 sha256 前 12 位，只用于区分窗口，不落明文。") +
    tidyCard("思维链字数", has(d.reasoning_chars), "本次 reasoning_content 的字符数；0 = 思考为空。") +
    tidyCard("思考 / 加密部件", has(d.think_parts) + " / " + has(d.encrypted_parts), "result_chain 里可读思考部件与加密部件数；只有加密部件 = 模型思考不可读。") +
    tidyCard("标记【场景】/【预想】", (d.marker_scene ? "有" : "无") + " / " + (d.marker_forecast ? "有" : "无"), "思维链尾部有没有两行标记；有场景无预想也算无标记。") +
    tidyCard("意图标记", d.marker_intent == null ? "—" : (d.marker_intent ? "有" : "无"), "思维链里有没有 [Willingness/Intent] 或【意愿】标记；缺失不算失败（旧两段仍可用）。") +
    tidyCard("意图长度", has(d.intent_len), "最近一次解析出的第三段（主动程度）字数；0 = 模型没写第三段。") +
    tidyCard("做法标记", d.marker_approach == null ? "—" : (d.marker_approach ? "有" : "无"), "思维链里有没有 [Approach] / [做法] / [How] 标记；缺失不算失败（旧两段/三段仍可用）。") +
    tidyCard("做法长度", has(d.approach_len), "最近一次解析出的第四段（我该怎么做）字数；0 = 模型没写第四段。") +
    tidyCard("本轮缺段", d.missing_segments ? d.missing_segments : "无", "四段（场景/意愿/做法/预想）中本轮没解析到的段名，逗号连接；齐全时为「无」。") +
    tidyCard("缺意愿累计轮数", has(d.turns_missing_intent), "累计没解析出【意愿】的轮数；>0 说明模型没按模板写四段。") +
    tidyCard("缺做法累计轮数", has(d.turns_missing_approach), "累计没解析出【做法】的轮数；>0 说明模型没按模板写四段。") +
    tidyCard("场景 / 预想字数", has(d.scene_len) + " / " + has(d.forecast_len), "最近一次解析出的场景、预想两段字数，便于对照 digest_max_chars 预算。") +
    tidyCard("推理原文总字数", has(d.reasoning_full_len), "reasoning_content 的原始字符数；与「思维链字数」同源，单列便于对照。") +
    tidyCard("明文提到场景", d.has_plain_scene == null ? "—" : (d.has_plain_scene ? "是" : "否"), "推理原文（不区分大小写）是否出现「场景」或 scene。") +
    tidyCard("明文提到预想", d.has_plain_forecast == null ? "—" : (d.has_plain_forecast ? "是" : "否"), "推理原文是否出现「预想」「预测」或 forecast。") +
    tidyCard("指令已附带", instrs + " 轮", "instruction_text 返回非空的累计轮数（内存态，重启清零）；为 0 而注入尝试 >0 = 指令没送到模型。") +
    tidyCard("解析风格", STYLE_LABELS[d.parse_style] || "—", "最近一次解析：双括号=【场景】【预想】；混用=一方括号；散文=无括号写法；无=未解析。") +
    tidyCard("摘要来源", SOURCE_LABELS[d.digest_source] || "—", "只从思考（reasoning）里抽；正文不再作摘要来源。") +
    tidyCard("正文标记（违约）", d.marker_in_text == null ? "—" : (d.marker_in_text ? "有" : "无"), "本轮正文里是否出现【场景】/【预想】；出现即违约（应只写在思考里）。") +
    tidyCard("正文违约轮数", has(d.violation_turns), "累计在正文里写出标记的轮数；>0 说明指令未生效或模型违反。") +
    tidyCard("strip_body 开关", d.strip_body == null ? "—" : (d.strip_body ? "开启（应急剥离）" : "关闭（默认）"), "关闭=默认让她只写在思考里、不剥离正文；开启=应急删除正文两行。") +
    tidyCard("正文删除", has(d.stripped) + (d.strip_skipped ? "（多组件跳过）" : ""), "仅 strip_body 开启时才可能非 0；多组件时宁可漏删也不毁链。") +
    "</div>" +
    '<div class="small" style="margin-top:8px">推理样本（单行化，前 120 + … + 后 160，≤300 字；只读）</div>' +
    '<pre class="report mono" style="white-space:pre-wrap;word-break:break-all">' + esc(sample) + "</pre>" +
    hint + instrHint + probeJudgement(d);
}

// v62 缺段红字：用 createElement/textContent 追加到诊断容器（不把诊断值拼进 innerHTML）。
function appendMissingWarning(host, diag) {
  const d = diag || {};
  const missed = String(d.missing_segments || "").trim();
  const intent = Number(d.turns_missing_intent || 0);
  const approach = Number(d.turns_missing_approach || 0);
  if (!host || (!missed && !intent && !approach)) return;
  const p = document.createElement("p");
  p.className = "warn";
  p.textContent = "四段没抓全：模型未按模板写意愿/做法" +
    (missed ? "（本轮缺：" + missed + "）" : "") +
    "；累计缺意愿 " + intent + " 轮、缺做法 " + approach + " 轮。";
  host.appendChild(p);
}

async function load() {
  const limit = Number(($("diag-limit") && $("diag-limit").value) || 50);
  const data = await apiGet("panel/diagnostics?limit=" + limit);
  const box = $("diag-info");
  box.innerHTML = '<details class="rec" open><summary>运行诊断（diag）</summary><pre class="report">' +
    esc(JSON.stringify(data.diag || {}, null, 2)) + "</pre></details>" + sceneDiagHtml(data.scene || {}) +
    sceneProbeHtml(data.scene_diag || {});
  appendMissingWarning(box, data.scene_diag || {});
  $("injection-log").innerHTML = injectionTableHtml(data.injection_log || []);
  $("turn-logs").innerHTML = recordsHtml(data.turns || [], "暂无 turn_logs（可在设置里打开 injection.log_turns）");
  $("import-history").innerHTML = recordsHtml(data.import_history || [], "暂无导入记录");
  $("rebuild-history").innerHTML = recordsHtml(data.rebuild_history || [], "暂无重建记录");
  renderBackup(data);
  await loadTidySummary();
}

function bind(root) {
  delegate(root, {
    "backup-create": function () { runBackupAction("backup_create", {}, "已创建备份"); },
    "backup-restore": function (node) {
      confirmThen(root, node, "确认回滚？", "backup_restore", { backup_id: node.dataset.id, confirm: true });
    },
    "backup-delete": function (node) {
      confirmThen(root, node, "确认删除？", "backup_delete", { backup_id: node.dataset.id, confirm: true });
    },
    refresh: function () { load().catch(function (err) { toast("读取诊断失败：" + err.message, true); }); },
  }, { "diag-limit": function () { load(); } });
}

const view = {
  id: "diagnostics",
  title: "诊断",
  desc: "查问题用：运行状态、降级原因、最近注入判定字段、最近一次整理摘要与导入/重建历史",
  mount: function (root) {
    root.innerHTML = '<div class="page-head"><h2>诊断' +
      tip("面板数据读不到时先看这里：降级原因、身份桥来源、最近注入判定记录都在这一页。") +
      "</h2>" +
      '<p class="muted">判读顺序：① 先看「运行诊断」里的 degraded/reason ② 再看「最近一次语义整理」的 ops/降级原因，' +
      "以及重建进度卡（parse/blueprint/judge/persist 四阶段）③ 然后看最近注入记录表的 judge_mode/budget/skipped 等字段 " +
      "④ 最后看导入/重建历史有没有失败记录。</p>" +
      '<div class="row tight"><select id="diag-limit" data-act="diag-limit">' +
      '<option value="20">最近 20 条</option><option value="50" selected>最近 50 条</option>' +
      '<option value="100">最近 100 条</option></select>' +
      '<button class="btn" data-act="refresh">刷新</button></div></div>' +
      '<div id="diag-info"></div>' +
      '<h3>注入库备份（查看 / 立即备份 / 一键回滚 / 删除）</h3><div id="backup-box"></div>' +
      '<h3>最近一次语义整理 / 重建进度</h3><div id="tidy-summary"></div>' +
      '<h3>最近注入记录（最近 50 次判定，注入与不注入都在；v31 裁决字段）</h3><div id="injection-log" class="scroll-x"></div>' +
      '<h3>最近 turn_logs</h3><div id="turn-logs"></div>' +
      '<h3>最近导入</h3><div id="import-history"></div>' +
      '<h3>最近重建</h3><div id="rebuild-history"></div>';
    bind(root);
  },
  refresh: function () { return load(); },
};

export default view;