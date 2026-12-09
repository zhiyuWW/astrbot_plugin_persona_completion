// 渲染小工具（纯 helper，不是视图）：条目折叠行、触发词行、字符数统计。
import { esc, badge } from "../ui.js";

export function clip(text, size) {
  const value = String(text == null ? "" : text);
  return value.length > size ? value.slice(0, size) + "…" : value;
}


export function charsOf(ids, map) {
  return (ids || []).reduce(function (sum, id) {
    return sum + String((map[id] || {}).text || "").length;
  }, 0);
}
export function entryHtml(entryId, map) {
  const info = map[entryId] || {};
  const text = String(info.text || "");
  return '<details class="rec"><summary data-eid="' + esc(entryId) + '">' +
    '<span class="ellipsis">' + esc(info.title || entryId) + " · " + esc(clip(text, 60)) + "</span>" +
    badge(text.length + " 字") + "</summary>" +
    '<div class="report" data-fill="1"><span class="muted small">展开后显示全文（折叠时不预渲染正文）</span></div>' +
    "</details>";
}
export function triggerLine(node) {
  const items = (node && node.triggers) || [];
  const hints = (node && node.overlap_hints) || [];
  if (!items.length && !hints.length) return "";
  return '<div class="muted small">' +
    (items.length ? "触发词：" + esc(items.join(" / ")) : "") +
    (hints.length ? (items.length ? " · " : "") + "归并提示：" + esc(hints.join("；")) : "") +
    "</div>";
}
