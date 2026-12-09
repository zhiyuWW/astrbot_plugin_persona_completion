// 整理审阅的蓝图详情纯渲染（v32 从 tidy.js 拆出，保证两文件都远低于 400 行）：
// 诊断区 + 蓝图树（章 → 节 → 条目）+ 逐条 ops 变更；只产 HTML，不碰 DOM，可被 node 测试直接调用。
import { esc, tip, badge, typeName } from "../../ui.js";
import { charsOf, entryHtml, triggerLine } from "../../lib/render.js";

const KIND_LABEL = {
  create_chapter: ["新建章", "ok"], create_section: ["新建节", "ok"], create: ["新建条目", "ok"],
  create_type: ["新建种类", "ok"], move: ["移动", "warn"], assign: ["移动", "warn"],
  move_entry: ["移动条目", "warn"], move_section: ["移动节", "warn"],
  split: ["拆分", "warn"], merge: ["合并（不可逆）", "warn"], rewrite: ["改写", "warn"],
};

function kindChip(kind) {
  const meta = KIND_LABEL[kind] || [kind || "未知操作", "warn"];
  return badge(meta[0], meta[1]);
}

// 条目全文索引：只用 kind=create 的行建（改写行同 id 但文本是改写后，不能当原文）。
function entryMap(preview) {
  const map = {};
  (preview.rows || []).forEach(function (row) {
    if (row.kind !== "create" || !row.entry_ids || !row.entry_ids.length) return;
    map[row.entry_ids[0]] = { title: row.title || "", text: row.text || "" };
  });
  return map;
}
function sectionHtml(sec, map) {
  const ids = sec.entry_ids || [];
  return '<div class="small" style="margin:8px 0 2px;display:flex;gap:6px;align-items:center">' +
    '<span class="muted">节</span><b>' + esc(sec.title || "正文") + "</b>" +
    badge(ids.length + " 条 · " + charsOf(ids, map) + " 字") + "</div>" +
    triggerLine(sec) +
    ids.map(function (id) { return entryHtml(id, map); }).join("");
}
function chapterHtml(chapter, map) {
  const sections = chapter.sections || [];
  const ids = sections.reduce(function (all, sec) { return all.concat(sec.entry_ids || []); }, []);
  // 种类列显示中文名（来自 /panel/bootstrap 的 types）；拿不到中文名时兜底显示 id，不留空白。
  return '<details class="rec"><summary>' +
    badge(chapter.type_id ? typeName(chapter.type_id) : "未分类") +
    '<span class="ellipsis">' + esc(chapter.title || "（未命名章）") + "</span>" +
    badge(ids.length + " 条 · " + charsOf(ids, map) + " 字 · " + sections.length + " 节") +
    "</summary>" + triggerLine(chapter) +
    sections.map(function (sec) { return sectionHtml(sec, map); }).join("") +
    "</details>";
}
function blueprintHtml(blueprint, map) {
  if (!blueprint || !blueprint.length) {
    return '<p class="muted">本方案没有蓝图树（本次未产出 LLM 语义蓝图）：结构请看下面变更列表里的新建章/新建节。</p>';
  }
  return blueprint.map(function (chapter) { return chapterHtml(chapter, map); }).join("");
}
function diagItem(label, value, tipText) {
  return '<span class="inline"' + (tipText ? ' data-tip="' + esc(tipText) + '"' : "") + ">" +
    '<span class="muted">' + esc(label) + "</span><b>" +
    esc(value == null || value === "" ? "—" : value) + "</b></span>";
}
function degradeText(tidy, llmProduced) {
  const reason = String(tidy.degrade_reason || "");
  const code = String(tidy.degrade_code || "");
  if (code === "no_chat_provider" || reason.indexOf("未启用文本生成") >= 0) {
    return "未启用文本生成 provider：本次只判定不改写";
  }
  if (code && !llmProduced) {
    return "LLM 未产出可用蓝图（" + code + "），本次只有机械整理（分节/去重），语义不可靠";
  }
  if (code || reason) {
    return (reason || "部分批次失败（" + code + "）") +
      (llmProduced ? "；本次仍为 LLM 语义蓝图，未降级" : "");
  }
  return "未降级（蓝图/改写已生效）";
}
function diagHtml(item) {
  const report = item.report || {};
  const tidy = report.tidy || {};
  const prompt = report.prompt || {};
  const preview = item.preview || {};
  const sha = String(prompt.sha256 || tidy.prompt_sha256 || "");
  const edited = prompt.edited == null ? !!tidy.prompt_edited : !!prompt.edited;
  const candidates = tidy.candidates_unique == null
    ? (tidy.candidates_total == null ? report.parsed : tidy.candidates_total) : tidy.candidates_unique;
  const llmProduced = String(preview.mode || report.semantic || "") === "blueprint"
    || (preview.blueprint || []).length > 0 || (report.blueprint || []).length > 0;
  const degrade = degradeText(tidy, llmProduced);
  const warn = degrade.indexOf("未降级") < 0;
  return '<h3>诊断' + tip("先看这一区：降级了就只能判定/不能改写，别期待蓝图外的润色。") + "</h3>" +
    '<div class="batch-bar"><div class="row tight">' +
    diagItem("整理方式", preview.mode || report.semantic) + diagItem("provider", tidy.provider) +
    diagItem("model", tidy.model) +
    diagItem("提示词 sha256", sha ? sha.slice(0, 8) : "—", "完整 sha256：" + (sha || "—")) +
    diagItem("提示词版本", edited ? "用户已编辑" : "随包默认") + diagItem("候选数", candidates) +
    diagItem("批次", String(tidy.batches || 0) + " 批 / 每批 " + (tidy.batch_size || "—")) +
    diagItem("token 估算", tidy.token_estimate || 0) +
    diagItem("蓝图计数", "章 " + (tidy.blueprint_chapters || 0) + " / 节 " +
      (tidy.blueprint_sections || 0) + " / 条目 " + (tidy.blueprint_entries || 0)) +
    diagItem("op 数", preview.total == null ? (tidy.ops || 0) : preview.total) +
    diagItem("用时", String(report.duration_ms || tidy.duration_ms || 0) + " ms") +
    '</div><div class="small ' + (warn ? "warn" : "muted") + '">降级原因：' + esc(degrade) + "</div></div>";
}
function mergeHtml(row) {
  const dropped = row.dropped || [];
  const kept = String(row.keep_text || "");
  const dropHtml = dropped.map(function (item) {
    return '<div class="small" style="margin-top:6px">将被删除：' + esc(item.title || item.entry_id || "") +
      "（" + esc(item.entry_id || "—") + "）</div>" +
      '<div class="report" style="margin:2px 0">' + esc(item.text || "") + "</div>";
  }).join("");
  return '<div style="border:1px solid var(--danger);border-radius:8px;padding:8px;margin:6px 0">' +
    '<div class="warn">合并不可逆：将删除 ' + dropped.length + " 条正文（共 " +
    esc(row.drop_chars || 0) + " 字）。" + esc(row.warning || "") + "</div>" +
    '<div class="small" style="margin-top:6px">保留正文（' + kept.length + " 字）</div>" +
    '<div class="report" style="margin:2px 0">' + esc(kept) + "</div>" + dropHtml + "</div>";
}
function rewriteHtml(row, map) {
  const entryId = (row.entry_ids || [])[0] || "";
  const info = map[entryId] || {};
  const before = row.before != null ? String(row.before) : String(info.text || "");
  const label = row.before != null ? "原文" : (info.text ? "原文（取自同批新建条目）" : "原文（预览未下发）");
  const after = String(row.text || "");
  return '<div class="small" style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:6px 0">' +
    '<div><div class="muted">' + esc(label) + " · " + before.length + ' 字</div>' +
    '<div class="report" style="margin:2px 0">' + esc(before || "—") + "</div></div>" +
    '<div><div class="muted">改写后 · ' + after.length + ' 字</div>' +
    '<div class="report" style="margin:2px 0">' + esc(after) + "</div></div></div>";
}
function rowHeadHtml(row) {
  const ids = row.entry_ids || [];
  const target = [];
  if (row.chapter_id) target.push("章 " + row.chapter_id);
  if (row.section_id) target.push("节 " + row.section_id);
  const textLen = String(row.text || "").length;
  return '<div class="row tight">' +
    '<input type="checkbox" class="op-ck" data-index="' + esc(row.index) + '"' +
    (row.checked ? " checked" : "") + ">" + kindChip(row.kind) +
    '<b>' + esc(row.title || "(无标题)") + "</b>" +
    '<span class="badge">' + esc(ids.length) + " 条</span>" +
    (target.length ? badge(target.join(" / ")) : "") +
    (textLen ? badge(textLen + " 字") : "") + "</div>";
}
function rowHtml(row, map) {
  let body = "";
  if (row.merged || row.kind === "merge") body = mergeHtml(row);
  else if (row.rewritten || row.kind === "rewrite" || row.kind === "split") body = rewriteHtml(row, map);
  return '<div style="border-bottom:1px solid var(--line);padding:6px 0">' + rowHeadHtml(row) +
    (row.rationale ? '<div class="muted small">理由：' + esc(row.rationale) + "</div>" : "") +
    (row.invalid ? '<div class="warn small">' + esc(row.invalid) + "</div>" : "") + body + "</div>";
}
function badHtml(preview, report) {
  const tidy = report.tidy || {};
  const truncated = Number(preview.truncated || report.truncated_ops || tidy.clamped_ops || 0);
  const rejected = preview.rejected || [];
  const invalid = (preview.rows || []).filter(function (row) { return !!row.invalid; });
  if (!truncated && !rejected.length && !invalid.length) return "";
  let body = "";
  if (truncated) {
    body += '<div class="small">被截断：' + esc(truncated) + " 个操作超过上限未纳入本方案，需分批整理。</div>";
  }
  invalid.forEach(function (row) {
    body += '<div class="small">#' + esc(row.index) + " " + esc(row.kind) + "：" + esc(row.invalid) + "</div>";
  });
  rejected.forEach(function (row) {
    body += '<div class="small">#' + esc(row.index) + " " + esc(row.kind) + "：" +
      esc(row.reason || JSON.stringify(row)) + "</div>";
  });
  return '<div style="border:1px solid var(--warn);border-radius:8px;padding:8px;margin:8px 0">' +
    '<div class="warn small">以下操作不在可采纳范围（单列，不会随采纳落库）</div>' + body + "</div>";
}
// 条目创建操作能落库的条目数：章/节/种类/移动这类结构项都不算条目。
function entryOpsCount(rows) {
  return (rows || []).reduce(function (sum, row) {
    if (row.kind !== "create") return sum;
    return sum + Math.max(1, (row.entry_ids || []).length);
  }, 0);
}
// 空库风险提示（只提示文字，不改默认勾选）：本方案含条目创建，但当前勾选里一个条目创建都没有。
// checked 为勾选行的 index 数组；勾上任意条目后返回空串（提示随勾选状态消失）。
export function entryWarnHtml(rows, checked) {
  const list = rows || [];
  if (!entryOpsCount(list)) return "";
  const picked = {};
  (checked || []).forEach(function (index) { picked[Number(index)] = true; });
  const chosen = list.filter(function (row) { return picked[Number(row.index)]; });
  if (entryOpsCount(chosen) > 0) return "";
  const head = chosen.length
    ? "当前只勾选了章/节结构项，直接采纳会得到 0 条条目的空库"
    : "当前没有勾选任何操作，只落库结构项同样会得到 0 条条目的空库";
  return '<div class="report" style="border:2px solid var(--warn);border-radius:8px;padding:8px;margin:8px 0">' +
    '<b class="warn">' + head + "；建议点「按方案落库（追加）」或手动勾上条目。</b></div>";
}
function opsHtml(item, map) {
  const preview = item.preview || {};
  const rows = preview.rows || [];
  const checked = rows.filter(function (row) { return !!row.checked; }).length;
  const total = preview.total == null ? rows.length : preview.total;
  // 列表可能被后端 preview(max_rows=500) 截断：标题里的操作数取真实总数，同时把截断写明，
  // 避免用户把「只看到 500 条」误当成「只采纳 500 条」。
  const truncated = Number(total) > rows.length;
  return '<h3>变更列表' + tip("逐条勾选后「采纳选中」只落库勾选项；「按方案落库（追加）」落库整批、不清空现有库。合并会删正文，先看清全文。") + "</h3>" +
    '<p class="muted small">判读：改写不得新增事实，只能压缩/澄清；合并保留的那条必须覆盖被删条目的信息；章名应概括内容。共 ' +
    esc(total) + " 个操作，默认勾选 " + esc(checked) + " 个（章/节创建这类结构项；条目创建/合并/改写默认不勾选）。" +
    (truncated ? "（列表只显示前 " + esc(rows.length) + " 条，采纳仍按全部 " + esc(total) + " 条执行）" : "") + "</p>" +
    // 初始内容按后端下发的默认勾选渲染；后续由 tidy.js 随勾选变化实时更新。
    '<div id="tidy-entry-warn">' + entryWarnHtml(rows, rows.filter(function (row) {
      return !!row.checked;
    }).map(function (row) { return Number(row.index); })) + "</div>" +
    '<div class="row tight"><button class="btn primary" data-act="accept-selected">采纳选中</button>' +
    '<button class="btn danger" data-act="accept-all">按方案落库（追加，不清空现有库）</button>' +
    '<button class="btn" data-act="discard">驳回</button>' +
    '<button class="btn" data-act="check-all">全选</button>' +
    '<button class="btn" data-act="check-none">清空勾选</button></div>' +
    // v45 P4：按钮旁边就地说明副作用差别（追加 vs 清空重建），不改 id/handler。
    '<p class="muted small" data-hint="adopt-append">「采纳选中」/「按方案落库（追加）」都是非破坏追加：只把本方案的操作合并进现有注入库，不清空、不删除库里已有条目；要清空重建请去「全量重建」页。</p>' +
    rows.map(function (row) { return rowHtml(row, map); }).join("") + badHtml(preview, item.report || {});
}
function metaHtml(item) {
  return '<p class="muted small">方案 <span class="mono">' + esc(item.proposal_id || "—") + '</span> · 来源 ' +
    esc(item.source || "—") + " · 批次 " + esc(item.batch_id || "—") + " · 生成于 " + esc(fmtCreated(item.created_at)) + "</p>";
}
// fmtTime 由调用页传入会引入循环依赖，这里只做与 ui.fmtTime 一致的本地换算。
function fmtCreated(value) {
  if (!value) return "—";
  const at = new Date(String(value));
  if (isNaN(at.getTime())) return String(value).replace("T", " ").replace("Z", "").slice(0, 16);
  const pad = function (n) { return String(n).padStart(2, "0"); };
  return at.getFullYear() + "-" + pad(at.getMonth() + 1) + "-" + pad(at.getDate()) +
    " " + pad(at.getHours()) + ":" + pad(at.getMinutes());
}

// 纯渲染入口：给定一条 GET /tidy 返回项，返回「诊断 + 蓝图树 + ops」整块 HTML（测试可直接调用，不碰 DOM）。
// 降级横幅由 tidy.js 的 degradeBanner 统一在页首渲染，避免同一提示重复出现。
export function renderProposal(item) {
  const preview = item.preview || {};
  const report = item.report || {};
  const map = entryMap(preview);
  const blueprint = preview.blueprint || report.blueprint || [];
  const treeTip = tip("章名应概括内容，不应是素材文件名；章/节/条目顺序就是落库后的结构。");
  return metaHtml(item) + diagHtml(item) + '<h3>蓝图树' + treeTip + "</h3>" +
    '<p class="muted small">判读：章→节→条目三层，章显示条目数与字符数（字符数按同批新建条目原文累计）。</p>' +
    blueprintHtml(blueprint, map) + opsHtml(item, map);
}
