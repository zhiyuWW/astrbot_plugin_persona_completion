// 提示词三件套：入库整理 / 维护重建 / 共享内容规范。查看、编辑、恢复默认与采纳候选经验。
import { apiGet, apiPost } from "../api.js";
import { $, esc, toast, tip, confirmDo, fmtTime, badge } from "../ui.js";
import { clip } from "../lib/render.js";

const TABS = [
  { name: "tidy", label: "入库整理" },
  { name: "maintain", label: "维护重建" },
  { name: "norms", label: "共享内容规范" },
];
const state = { prompts: [], active: "tidy", candidates: [], dirty: false };

function byName(name) {
  return state.prompts.find(function (item) { return item.name === name; }) || {};
}

function metaHtml(item) {
  if (!item || !item.text) return '<p class="warn">尚未读取到提示词。</p>';
  return '<div class="cards">' +
    '<div class="card"><div class="muted">当前生效来源</div><b>' + esc(item.source_label || item.source || "—") + "</b>" +
    '<div class="muted small">' + esc(item.label || "") + (item.edited ? " · 用户已编辑" : " · 未编辑") + "</div></div>" +
    '<div class="card"><div class="muted">更新时间（本地）</div><b>' + esc(fmtTime(item.updated_at_local || "")) + "</b>" +
    '<div class="muted small">' + esc(item.updated_at || "无时间戳") + "</div></div>" +
    '<div class="card"><div class="muted">版本指纹（sha256 前 16 位）</div><b>' + esc(item.sha256 || "—") + "</b>" +
    '<div class="muted small">' + esc(item.changed || "") + "</div></div></div>" +
    (item.drift ? '<p class="warn">检测到 drift：磁盘文件与插件记录不一致，已按时间戳以最新为准同步。</p>' : "") +
    (item.warnings && item.warnings.length
      ? '<p class="warn">校验提示（不阻止保存）：' + item.warnings.map(esc).join("；") + "</p>" : "");
}

// 候选卡：summary 显示种类 + 摘要 + 字数 + 时间，展开看全文并可就地编辑。
// 正文一律 esc / textContent / .value 处理，data-* 只放候选 id（hex）。
function candidatesHtml() {
  if (!state.candidates.length) return '<p class="muted">本提示词暂无候选经验/技巧。整理或重建后会自动产出候选，需你点「采纳」才会写入。</p>';
  return '<div class="cards">' + state.candidates.map(function (row) {
    const text = String(row.text || "");
    return '<details class="rec"><summary><span class="ellipsis">' +
      esc(row.kind || "经验") + " · " + esc(clip(text, 60)) + "</span>" +
      badge(text.length + " 字") +
      '<span class="muted small">' + esc(fmtTime(row.at || "")) + "</span></summary>" +
      '<div class="report">' + esc(text) + "</div>" +
      '<div class="row tight"><button class="btn primary" data-act="adopt" data-cid="' + esc(row.id) + '">采纳并写入提示词</button>' +
      '<button class="btn" data-act="cedit" data-cid="' + esc(row.id) + '">编辑</button></div>' +
      '<div class="cand-edit"></div><div class="cand-err"></div></details>';
  }).join("") + "</div>";
}

function renderTabs() {
  $("tp-tabs").innerHTML = TABS.map(function (tab) {
    return '<button class="tab' + (tab.name === state.active ? " active" : "") +
      '" data-name="' + esc(tab.name) + '">' + esc(tab.label) + "</button>";
  }).join("");
}

function render() {
  const item = byName(state.active);
  renderTabs();
  if (!state.dirty) {
    $("tp-text").value = item.text || "";
    state.dirty = false;
  }
  $("tp-meta").innerHTML = metaHtml(item);
  $("tp-cand").innerHTML = candidatesHtml();
}

function applyPrompt(data) {
  const prompt = data && data.prompt;
  if (!prompt) return;
  state.prompts = state.prompts.map(function (row) {
    return row.name === state.active ? prompt : row;
  });
}

async function loadCandidates() {
  const data = await apiGet("panel/tidy/prompt/candidates?name=" + encodeURIComponent(state.active));
  state.candidates = data.items || [];
}

async function load() {
  try {
    const data = await apiGet("panel/tidy/prompt");
    state.prompts = data.prompts || [];
    if (!byName(state.active).text && state.prompts.length) state.active = state.prompts[0].name;
    state.dirty = false;
    await loadCandidates();
    render();
  } catch (err) { toast("读取提示词失败：" + err.message, true); }
}

async function switchTab(name) {
  if (name === state.active) return;
  if (state.dirty) {
    toast("当前提示词有未保存的编辑：请先「保存提示词」，或点「重新读取」放弃修改后再切换。", true);
    return;
  }
  state.active = name;
  state.dirty = false;
  try { await loadCandidates(); render(); }
  catch (err) { toast("读取候选经验失败：" + err.message, true); }
}

async function save() {
  const item = byName(state.active);
  try {
    const data = await apiPost("panel/tidy/prompt/save", {
      name: state.active, text: $("tp-text").value, base_updated_at: item.updated_at || "",
    });
    applyPrompt(data);
    state.dirty = false;
    await loadCandidates();
    render();
    toast("已保存，" + (data.applies || "下一次整理/重建生效"));
  } catch (err) { toast("保存失败：" + err.message, true); }
}

async function reset() {
  if (!(await confirmDo("恢复随包默认提示词会覆盖当前编辑，确定继续？"))) return;
  try {
    const data = await apiPost("panel/tidy/prompt/reset", { name: state.active, confirm: true });
    applyPrompt(data);
    state.dirty = false;
    render();
    toast("已恢复默认提示词");
  } catch (err) { toast("恢复失败：" + err.message, true); }
}

// 采纳走同一路由：不传 text = 写候选原文；传 text = 用面板里改过的文本（服务端扁平化换行）。
async function adoptCandidate(cid, text) {
  const item = byName(state.active);
  const payload = { name: state.active, candidate_id: cid, base_updated_at: item.updated_at || "" };
  if (text) payload.text = text;
  const data = await apiPost("panel/tidy/prompt/adopt", payload);
  applyPrompt(data);
  await loadCandidates();
  render();
  return data;
}

function adoptToast(section, verb) {
  if (state.dirty) {
    toast("已" + verb + "到" + section + "；提示词已在磁盘更新，但当前正文有未保存的编辑，未覆盖——请点「重新读取」拉取新正文。");
  } else {
    toast("已" + verb + "到" + section);
  }
}

async function adopt(cid) {
  if (!(await confirmDo("采纳后会把该候选写入当前提示词对应章节（可再手动编辑），确定继续？"))) return;
  try {
    const data = await adoptCandidate(cid, "");
    adoptToast(data.section || "提示词", "采纳并写入");
  } catch (err) { toast("采纳失败：" + err.message, true); }
}

function openEditor(cid, details) {
  if (!details) return;
  const box = details.querySelector(".cand-edit");
  const err = details.querySelector(".cand-err");
  if (!box || box.dataset.open === "1") return;
  const row = state.candidates.find(function (item) { return String(item.id) === String(cid); }) || {};
  box.dataset.open = "1";
  box.innerHTML = "";
  err.textContent = "";
  const area = document.createElement("textarea");
  area.className = "cand-text";
  area.rows = 4;
  area.value = String(row.text || "");
  const actions = document.createElement("div");
  actions.className = "row tight";
  const saveBtn = document.createElement("button");
  saveBtn.className = "btn primary";
  saveBtn.textContent = "保存并采纳";
  const cancelBtn = document.createElement("button");
  cancelBtn.className = "btn";
  cancelBtn.textContent = "取消";
  actions.appendChild(saveBtn);
  actions.appendChild(cancelBtn);
  box.appendChild(area);
  box.appendChild(actions);
  saveBtn.addEventListener("click", function () { saveCandidate(cid, details, area, saveBtn); });
  cancelBtn.addEventListener("click", function () {
    box.innerHTML = "";
    delete box.dataset.open;
    err.textContent = "";
  });
  area.focus();
}

async function saveCandidate(cid, details, area, saveBtn) {
  const err = details.querySelector(".cand-err");
  const text = area.value;
  if (!String(text || "").trim()) { err.textContent = "候选内容不能为空"; return; }
  err.textContent = "";
  saveBtn.disabled = true;
  saveBtn.textContent = "保存中…";
  try {
    const data = await adoptCandidate(cid, text);
    adoptToast(data.section || "提示词", "保存并采纳");
  } catch (error) {
    err.textContent = "保存失败：" + error.message;
    saveBtn.disabled = false;
    saveBtn.textContent = "保存并采纳";
  }
}

function bind(root) {
  root.addEventListener("click", function (event) {
    const node = event.target.closest("[data-act],[data-name]");
    if (!node) return;
    event.preventDefault();
    if (node.dataset.name) switchTab(node.dataset.name);
    if (node.dataset.act === "save") save();
    if (node.dataset.act === "reset") reset();
    if (node.dataset.act === "reload") load();
    if (node.dataset.act === "adopt") adopt(node.dataset.cid);
    if (node.dataset.act === "cedit") openEditor(node.dataset.cid, node.closest("details"));
  });
  const editor = $("tp-text");
  if (editor) editor.addEventListener("input", function () { state.dirty = true; });
}

const view = {
  id: "prompt",
  title: "提示词维护",
  desc: "入库整理 / 维护重建 / 共享内容规范三套提示词：可查看编辑、恢复默认、采纳候选经验；时间戳以最新为准",
  mount: function (root) {
    root.innerHTML = '<div class="page-head"><h2>提示词维护' +
      tip("三套提示词都可在面板编辑：入库整理与维护重建共享同一份内容规范段（含第一人称过滤），避免规则漂移；保存与磁盘改动按 updated_at 时间戳以最新为准，保存带乐观锁（409 时需重新加载）。") +
      '</h2><div class="row tight"><button class="btn" data-act="reload">重新读取</button>' +
      '<button class="btn" data-act="reset">恢复默认</button>' +
      '<button class="btn primary" data-act="save">保存提示词</button></div></div>' +
      '<div id="tp-tabs" class="row tight"></div>' +
      '<div id="tp-meta"></div>' +
      '<textarea id="tp-text" class="prompt-editor" spellcheck="false"></textarea>' +
      '<h3>候选经验与技巧</h3><p class="muted">整理/重建后只产出候选，点「采纳」才写入提示词对应章节，不会自动漂移。展开卡片可读全文；「编辑」可就地改文本并「保存并采纳」（换行会压成一行，避免破坏提示词的列表结构）。</p>' +
      '<div id="tp-cand"></div>' +
      '<p class="muted">保存后下一次整理/重建直接读取新文件（本模块无缓存）；诊断会记录三类提示词各自的 sha256 与来源。' +
      "「共享内容规范」里的第一人称规则会同时注入入库整理与维护重建两套提示词。</p>";
    bind(root);
  },
  refresh: function () { return load(); },
};

export default view;
