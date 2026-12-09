// 全量重建进度卡（v36）：四阶段步骤条 + 已完成 done/total + 当前子步 detail + 本地走字的时长。
// 纯渲染模块（不做 DOM 查询/网络），由 views/full.js 负责挂载、2s 轮询与每秒重绘。
import { esc } from "../../ui.js";

const PHASES = [["parse", "解析素材"], ["blueprint", "生成蓝图"], ["judge", "语义裁决"], ["persist", "落库"]];
const MAX_EXTRAPOLATE_S = 30; // 本机时钟与后端偏差大时最多外推 30s，避免秒数乱跳

// 毫秒 → 本机可读（“12 秒” / “3 分 20 秒” / “1 小时 2 分”）。
export function fmtDuration(ms) {
  const total = Math.max(0, Math.round(Number(ms || 0) / 1000));
  if (total < 60) return total + " 秒";
  const min = Math.floor(total / 60);
  if (min < 60) return min + " 分 " + (total % 60) + " 秒";
  return Math.floor(min / 60) + " 小时 " + (min % 60) + " 分";
}

// 毫秒 → mm:ss / h:mm:ss（后端 2s 轮询之间仍每秒走字）。
export function fmtClock(ms) {
  const total = Math.max(0, Math.round(Number(ms || 0) / 1000));
  const sec = total % 60;
  const min = Math.floor(total / 60);
  const pad = function (v) { return (v < 10 ? "0" : "") + v; };
  if (min < 60) return pad(min) + ":" + pad(sec);
  return Math.floor(min / 60) + ":" + pad(min % 60) + ":" + pad(sec);
}

export function phaseIndex(progress) {
  const p = progress || {};
  const idx = PHASES.findIndex(function (item) { return item[0] === p.phase; });
  if (p.phase === "done") return PHASES.length;
  return idx < 0 ? 0 : idx;
}

// 四阶段步骤条：已完成绿、当前高亮、未到灰；failed 时末段标红并显示 error。
export function stepsHtml(progress) {
  const p = progress || {};
  const idx = phaseIndex(p);
  const steps = PHASES.map(function (item, i) {
    let cls = "pending";
    if (p.phase === "failed") cls = i <= idx ? "error" : "pending";
    else if (i < idx) cls = "done";
    else if (i === idx) cls = "active";
    return '<div class="step ' + cls + '"><span class="dot"></span><span class="step-label">' +
      esc(item[1]) + "</span></div>";
  }).join("");
  return '<div class="steps">' + steps + "</div>";
}

export function barHtml(progress) {
  const p = progress || {};
  const total = Number(p.total || 0);
  const done = Number(p.done || 0);
  const pct = total > 0 ? Math.max(0, Math.min(100, Math.round(done * 100 / total))) : 0;
  const unit = String(p.unit || "条");
  // v46：单位必须写进进度条本身（文件/批/条目/操作在不同阶段切换，不然用户以为进度倒退）。
  const label = total > 0
    ? "已处理 " + done + " / " + total + " " + unit + "（" + pct + "%）"
    : "阶段内处理中（总数未知）";
  return '<div class="gauge"><div class="gauge-fill" style="width:' + pct + '%"></div>' +
    "<span>" + esc(label) + "</span></div>";
}

// 运行中的“已用”时长：以后端 elapsed_ms 为基准，用 updated_ts 把两次轮询之间的时间补上。
export function liveElapsedMs(progress, nowMs) {
  const p = progress || {};
  const base = Math.max(0, Number(p.elapsed_ms || 0));
  const updated = Number(p.updated_ts || 0);
  const now = Number(nowMs || 0) / 1000;
  if (!p.running || !(updated > 0) || !(now > updated)) return base;
  return base + Math.min(MAX_EXTRAPOLATE_S, now - updated) * 1000;
}

// 进度卡：阶段标签 + 步骤条 + 已完成 done/total + 当前 detail + 已用 mm:ss（本步已 Xs）。
export function progressHtml(progress, nowMs, stepSeconds) {
  const p = progress || {};
  if (!p.phase) {
    return '<div class="progress-card"><b>重建进度</b><div class="muted small">尚未读取到进度（点「刷新状态」或发起一次重建）。</div></div>';
  }
  const done = Number(p.done || 0);
  const total = Number(p.total || 0);
  const live = liveElapsedMs(p, nowMs);
  const step = Math.max(0, Math.round(Number(stepSeconds || 0)));
  const badgeText = p.phase === "done" ? "已完成" : (p.phase === "failed" ? "失败" : "进行中");
  const badgeCls = p.phase === "failed" ? "warn" : (p.phase === "done" ? "ok" : "");
  const liveLine = '<div class="progress-live small"><span>已完成 <b>' + esc(done) + " / " +
    esc(total > 0 ? total : "—") + "</b>" + (p.unit ? " " + esc(p.unit) : "") +
    '</span><span>当前：<b>' +
    esc(p.detail || "等待后端上报子步骤") + '</b></span><span>已用 ' + esc(fmtClock(live)) +
    (p.running && p.phase !== "done" && p.phase !== "failed" ? "（本步已 " + step + " 秒）" : "") +
    "</span></div>";
  return '<div class="progress-card"><div class="row tight"><b>重建进度</b>' +
    '<span class="badge ' + badgeCls + '">' + esc(badgeText) + "</span>" +
    (p.phase_label ? '<span class="small">' + esc(p.phase_label) + "</span>" : "") +
    (p.unit ? '<span class="muted small">本阶段单位：' + esc(p.unit) + "</span>" : "") +
    '<span class="muted small">已耗时 ' + esc(fmtDuration(live)) + "</span>" +
    (p.started_at ? '<span class="muted small">开始于 ' + esc(p.started_at) + "</span>" : "") +
    (p.proposal_id ? '<span class="muted small">方案 ' + esc(p.proposal_id) + "</span>" : "") +
    "</div>" + stepsHtml(p) + barHtml(p) + liveLine +
    (p.message ? '<div class="small">' + esc(p.message) + "</div>" : "") +
    (p.landed && p.landed.status === "superseded" && p.landed.superseded_by
      ? '<div class="warn small">当前库已由新方案 ' + esc(p.landed.superseded_by) + " 落库</div>" : "") +
    (p.degraded ? '<div class="warn small">本次为降级路径（语义整理未完全生效），详情见诊断区。</div>' : "") +
    (p.error ? '<div class="warn small">失败原因：' + esc(p.error) + "</div>" : "") + "</div>";
}

// “本步”= 当前 phase+detail 组合；detail 在每批开始时变，秒数从本批开始计。
export function createMonitor(clock) {
  const now = clock || function () { return Date.now(); };
  let key = "";
  let started = 0;
  return {
    html: function (progress) {
      const p = progress || {};
      const next = String(p.phase || "") + "|" + String(p.detail || "");
      if (next !== key || !started) { key = next; started = now(); }
      const t = now();
      return progressHtml(p, t, (t - started) / 1000);
    },
    reset: function () { key = ""; started = 0; },
  };
}

export function shouldTick(progress) {
  const p = progress || {};
  return !!p.running && p.phase !== "done" && p.phase !== "failed";
}

// 每秒重绘器：done/failed 后必须 stop（由 views/full.js 在轮询收尾时调用）。
export function createTicker(render, opts) {
  const o = opts || {};
  const set = o.setInterval || setInterval;
  const clear = o.clearInterval || clearInterval;
  const ms = o.ms || 1000;
  let timer = null;
  return {
    start: function () {
      if (timer) return false;
      timer = set(render, ms);
      return true;
    },
    stop: function () {
      if (!timer) return false;
      clear(timer);
      timer = null;
      return true;
    },
    running: function () { return !!timer; },
  };
}
