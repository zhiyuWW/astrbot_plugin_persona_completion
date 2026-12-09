// 注入库：四层树（种类 → 章 → 节 → 条目），默认全折叠，支持关键词过滤与单条目查看/编辑。
// v32：每层节点都显示「该层自己的触发词」chips（后端四层 triggers 数据），并显示章/节/条目计数；
// 条目显示字数，若候选/记录带 layer_scores / trigger_hits 也一并展示命中分数。
// 类型来自 /panel/types（数据驱动，不硬编码任何类型 ID）；章/节/条目来自 /panel/library。
import { apiGet, apiPost } from "../api.js";
import { $, esc, toast, tip, badge, typeName, state, delegate } from "../ui.js";

const PAGE = 40;
const LAYER_LABEL = { type: "种类触发词", chapter: "章触发词", section: "节触发词", entry: "条目触发词" };
const LAYER_KEYS = ["type", "chapter", "section", "entry"];
let expanded = { types: {}, chapters: {}, sections: {}, entries: {} };
let keyword = "";

function match(text) {
  if (!keyword) return true;
  return String(text || "").toLowerCase().indexOf(keyword) >= 0;
}

// 单层触发词 chips：视觉上与标题分离（独立一行 + 层名小标签），空层显示占位而不是留白。
function triggerChips(layer, node) {
  const items = ((node && node.triggers) || []).filter(function (item) { return String(item || "").trim(); });
  const head = '<span class="layer-tag">' + esc(LAYER_LABEL[layer] || "触发词") + "</span>";
  const body = items.length
    ? items.slice(0, 24).map(function (item) { return '<span class="trig-chip">' + esc(item) + "</span>"; }).join("") +
      (items.length > 24 ? '<span class="muted small">+' + (items.length - 24) + " 个</span>" : "")
    : '<span class="muted small">无（该层未配置触发词）</span>';
  return '<div class="tree-triggers">' + head + body + "</div>";
}

// 条目命中分数：候选/记录若带 layer_scores（四层已是 0..1）或 trigger_hits 就展示，没有则只显示字数。
function scoreChips(entry) {
  const scores = entry && entry.layer_scores;
  const hits = (entry && entry.trigger_hits) || [];
  let out = "";
  if (scores && typeof scores === "object") {
    const parts = LAYER_KEYS.map(function (key) {
      const value = Number(scores[key]);
      return isFinite(value) && value > 0 ? key.slice(0, 1) + " " + value.toFixed(2) : "";
    }).filter(Boolean);
    if (parts.length) out += badge("命中分 " + parts.join(" / "), "ok");
  }
  if (hits.length) {
    out += hits.slice(0, 4).map(function (hit) {
      const text = typeof hit === "string" ? hit : ((hit && (hit.word || hit.trigger || hit.term)) || "");
      return text ? '<span class="hit-chip">' + esc(text) + "</span>" : "";
    }).join("");
  }
  return out;
}

function charSum(entries) {
  return (entries || []).reduce(function (sum, entry) {
    return sum + Number(entry.chars || ((entry.text || "").length));
  }, 0);
}

// 把扁平的 chapters/sections/entries 拼成四层结构（节可缺省：条目直接挂在章的默认节下）。
function buildTree(data) {
  const chapters = (data.chapters || []).slice().sort(function (a, b) { return (a.order || 0) - (b.order || 0); });
  const sections = (data.sections || []).slice().sort(function (a, b) { return (a.sort_order || 0) - (b.sort_order || 0); });
  const entries = (data.entries || []).slice();
  const secMap = {};
  sections.forEach(function (section) {
    secMap[section.chapter_id] = secMap[section.chapter_id] || [];
    secMap[section.chapter_id].push({ section: section, entries: [] });
  });
  chapters.forEach(function (chapter) {
    if (!secMap[chapter.chapter_id]) secMap[chapter.chapter_id] = [];
    chapter.sections = secMap[chapter.chapter_id];
  });
  entries.forEach(function (entry) {
    let host = null;
    for (const chapter of chapters) {
      for (const bucket of chapter.sections) {
        if (bucket.section.section_id === entry.section_id) host = bucket;
      }
    }
    if (!host) {
      const chapter = chapters.find(function (item) { return item.chapter_id === entry.chapter_id; });
      if (!chapter) return;
      host = chapter.sections.find(function (bucket) { return !bucket.section; });
      if (!host) {
        host = { section: null, entries: [] };
        chapter.sections.push(host);
      }
    }
    host.entries.push(entry);
  });
  const typeTriggers = (data.trigger_maps || {}).types || {};
  const types = state.types.length ? state.types : [];
  const tree = types.map(function (type) {
    return { type_id: type.type_id, name: type.name || type.type_id,
             triggers: typeTriggers[type.type_id] || type.triggers || [],
             chapters: chapters.filter(function (chapter) { return chapter.type_id === type.type_id; }) };
  });
  const known = tree.map(function (item) { return item.type_id; });
  chapters.forEach(function (chapter) {
    if (known.indexOf(chapter.type_id) >= 0) return;
    tree.push({ type_id: chapter.type_id, name: typeName(chapter.type_id),
                triggers: typeTriggers[chapter.type_id] || [], chapters: [chapter] });
  });
  return tree;
}

function entryRow(entry) {
  const key = entry.entry_id;
  const open = !!expanded.entries[key];
  return '<div class="entry-row' + (open ? " open" : "") + '">' +
    '<div class="entry-head"><button class="link" data-act="entry" data-id="' + esc(key) + '">' +
    esc(entry.title || entry.entry_id) + "</button>" +
    badge((entry.chars || ((entry.text || "").length)) + " 字", "muted") + scoreChips(entry) + "</div>" +
    triggerChips("entry", entry) +
    (open ? '<pre class="entry-text" id="entry-' + esc(key) + '">' + esc(entry.text || "读取中…") + "</pre>" +
      '<div class="row tight"><button class="btn" data-act="save" data-id="' + esc(key) + '">保存</button>' +
      '<button class="btn" data-act="close" data-id="' + esc(key) + '">收起</button></div>' : "") +
    "</div>";
}

function sectionBlock(bucket, chapterId) {
  const entries = bucket.entries.filter(function (entry) {
    return match(entry.title) || match(entry.text) ||
      (entry.triggers || []).some(function (word) { return match(word); });
  });
  if (bucket.section && !entries.length && !match(bucket.section.title)) return "";
  const key = (bucket.section && bucket.section.section_id) || chapterId + "-default";
  const shown = expanded.sections[key] ? entries.length : PAGE;
  const head = '<button class="link" data-act="toggle-section" data-key="' + esc(key) + '">' +
    (expanded.sections[key] ? "▾ " : "▸ ") + esc((bucket.section && bucket.section.title) || "（章默认节）") + "</button>";
  const body = expanded.sections[key]
    ? (entries.length ? entries.slice(0, shown).map(entryRow).join("") : '<div class="empty-slot">（本节暂无条目）</div>') +
      (entries.length > shown ? '<button class="btn" data-act="more" data-key="' + esc(key) + '">再显示 ' +
        (entries.length - shown) + " 条</button>" : "")
    : "";
  return '<div class="section-block"><div class="section-head">' + head +
    badge(entries.length + " 条", "muted") + badge(charSum(entries) + " 字", "muted") + "</div>" +
    triggerChips("section", bucket.section) + body + "</div>";
}

function chapterBlock(chapter) {
  const open = !!expanded.chapters[chapter.chapter_id];
  const count = chapter.sections.reduce(function (sum, bucket) { return sum + bucket.entries.length; }, 0);
  const chars = chapter.sections.reduce(function (sum, bucket) { return sum + charSum(bucket.entries); }, 0);
  return '<details class="chapter" data-chapter="' + esc(chapter.chapter_id) + '"' + (open ? " open" : "") + ">" +
    "<summary>" + esc(chapter.title || chapter.chapter_id) + badge(count + " 条", "muted") +
    badge(chapter.sections.length + " 节", "muted") + badge(chars + " 字", "muted") + "</summary>" +
    triggerChips("chapter", chapter) +
    chapter.sections.map(function (bucket) { return sectionBlock(bucket, chapter.chapter_id); }).join("") +
    (chapter.sections.length ? "" : '<div class="empty-slot">（本章暂无节）</div>') + "</details>";
}

function render(tree) {
  const body = $("lib-body");
  if (!body) return;
  const html = tree.map(function (type) {
    const total = type.chapters.reduce(function (sum, chapter) {
      return sum + chapter.sections.reduce(function (acc, bucket) { return acc + bucket.entries.length; }, 0);
    }, 0);
    const open = !!expanded.types[type.type_id];
    return '<details class="type" data-type="' + esc(type.type_id) + '"' + (open ? " open" : "") + ">" +
      "<summary>" + esc(type.name) + badge(type.chapters.length + " 章", "muted") +
      badge(total + " 条", "muted") + "</summary>" + triggerChips("type", type) +
      type.chapters.map(chapterBlock).join("") +
      (type.chapters.length ? "" : '<div class="empty-slot">（该种类暂无章）</div>') + "</details>";
  }).join("");
  body.innerHTML = html || '<p class="muted">注入库还是空的：先到「导入」页导入素材，或到「全量重建」页从原文重建。</p>';
}

async function load() {
  try {
    const data = await apiGet("panel/library");
    state.library = data;
    render(buildTree(data));
  } catch (err) { toast("读取注入库失败：" + err.message, true); }
}

async function openEntry(entryId) {
  expanded.entries[entryId] = !expanded.entries[entryId];
  if (expanded.entries[entryId]) {
    try {
      const data = await apiGet("panel/entry?id=" + encodeURIComponent(entryId));
      const hit = findEntry(entryId);
      if (hit) hit.text = (data.entry || {}).text || hit.text;
    } catch (err) { toast("读取条目失败：" + err.message, true); }
  }
  render(buildTree(state.library || { chapters: [], sections: [], entries: [] }));
}

function findEntry(entryId) {
  const entries = (state.library && state.library.entries) || [];
  return entries.find(function (entry) { return entry.entry_id === entryId; });
}

async function saveEntry(entryId) {
  const node = $("entry-" + entryId);
  if (!node) return;
  try {
    await apiPost("panel/entry", { entry_id: entryId, text: node.textContent });
    toast("条目已保存（原文改动会记入 entry_revisions）");
  } catch (err) { toast("保存失败：" + err.message, true); }
}

function bind(root) {
  delegate(root, {
    entry: function (node) { openEntry(node.dataset.id); },
    close: function (node) { expanded.entries[node.dataset.id] = false; openEntry(node.dataset.id); },
    more: function (node) { expanded.sections[node.dataset.key] = true; render(buildTree(state.library || {})); },
    "toggle-section": function (node) {
      expanded.sections[node.dataset.key] = !expanded.sections[node.dataset.key];
      render(buildTree(state.library || {}));
    },
    save: function (node) { saveEntry(node.dataset.id); },
    collapse: function () { expanded = { types: {}, chapters: {}, sections: {}, entries: {} }; render(buildTree(state.library || {})); },
  }, {
    filter: function (node) {
      keyword = String(node.value || "").trim().toLowerCase();
      render(buildTree(state.library || {}));
    },
  });
  root.addEventListener("toggle", function (event) {
    const node = event.target;
    if (node.dataset && node.dataset.type) expanded.types[node.dataset.type] = node.open;
    if (node.dataset && node.dataset.chapter) expanded.chapters[node.dataset.chapter] = node.open;
  }, true);
}

const view = {
  id: "library",
  title: "注入库",
  desc: "日常主入口：种类 → 章 → 节 → 条目四层树，每层可见自己的触发词，可过滤/查看/编辑",
  mount: function (root) {
    root.innerHTML = '<div class="page-head"><h2>注入库' +
      tip("四层结构：种类最高，章按主题分组，节是章内分组，条目是最小单位。每层标题下方是该层自己的触发词 chips，用于判断检索为什么命中。") + "</h2>" +
      '<div class="row tight"><input id="lib-filter" data-act="filter" placeholder="按标题/正文/触发词过滤…" />' +
      '<button class="btn" data-act="collapse">全部收起</button></div></div>' +
      '<p class="muted">树默认折叠；每层节点显示该层触发词与计数，条目显示字数与（若有）命中分数。点条目标题展开正文并原地编辑保存（记入 entry_revisions）。</p>' +
      '<div id="lib-body"></div>';
    bind(root);
  },
  refresh: function () { return load(); },
};

export default view;
