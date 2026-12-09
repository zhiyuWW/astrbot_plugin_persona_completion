// 展示元数据：注入状态、重建指标等「人话说明 + 推荐值」集中在此。
// 这里不出现任何具体类型 ID（类型是数据驱动的，名称/说明一律来自 /panel/types）。
// 注入模式只有两种：inject（注入）/ off（不注入）。历史 recall_only 数据由后端读时归一为 off。
export const MODES = [
  { value: "inject", label: "注入", short: "注入",
    desc: "参与召回与裁决，命中后写入本轮提示词。" },
  { value: "off", label: "不注入", short: "不注入",
    desc: "该窗口完全跳过（等价于旧版的「关闭」）。" },
];

export function modeMeta(value) {
  return MODES.find(function (item) { return item.value === value; }) || MODES[MODES.length - 1];
}

export const WINDOW_KINDS = {
  private: "私聊", group: "群聊", guild: "频道", channel: "频道", other: "其他",
};

export function windowKind(kind) {
  return WINDOW_KINDS[kind] || (kind || "未知");
}

// 重建需求度：权重与硬触发阈值必须与 core/constants.py 保持一致（这里只用于文案说明）。
export const METRICS = [
  { key: "imbalance", label: "规模失衡 I", weight: 0.25,
    desc: "各章节条目数差异过大（某些章过胖/过瘦），说明按主题切分已经不均衡。" },
  { key: "overlap", label: "主题重叠 O", weight: 0.30,
    desc: "不同章节内容语义相似度过高，存在重复主题，应合并。" },
  { key: "fragmentation", label: "碎片化 F", weight: 0.20,
    desc: "同一主题被拆成很多短条目，检索命中噪声大。" },
  { key: "duplicate", label: "重复 D", weight: 0.15,
    desc: "正文近似重复的条目占比。" },
  { key: "growth", label: "增量 G", weight: 0.10,
    desc: "最近新增条目相对存量增长过快，结构可能已跟不上内容。" },
];

export const HARD_TRIGGERS = [
  { key: "chapter_share", label: "单章占比", threshold: 0.35,
    desc: "某个章节条目数超过全库 35%：单章过胖，建议拆章。" },
  { key: "chapter_max_cos", label: "章间最大相似度", threshold: 0.55,
    desc: "任意两章的中心相似度超过 0.55：主题重复，建议合并。" },
  { key: "oversize_ratio", label: "超长条目占比", threshold: 0.15,
    desc: "超过 15% 的条目逼近长度上限：建议拆分。" },
];

// 重建页「一键填入推荐配置」写入的配置（与 _conf_schema.json 默认值一致）。
export const REBUILD_RECOMMEND = { threshold: 65, auto: false, min_entries: 20 };

export const SCORE_HINT = "需求度 0-100：越高表示现有库结构越该重建。计算方式是 5 项指标加权求和（见下方权重），" +
  "任一硬触发命中会单独提示。达到 rebuild.threshold 且 rebuild.auto=true 时，导入结束后会自动重建；" +
  "条目数少于 rebuild.min_entries 时不触发，避免空库抖动。建议阈值 65（太低会频繁重建，太高会长期不整理）。";

// 空库引导：面板读到 0 条时给出可操作的三步排查，而不是空白页。
export const EMPTY_LIBRARY_STEPS = [
  "还没导入素材：到「导入」页填素材目录，先 dry-run 看报告，确认无错误再正式导入。",
  "导入目录没配置：到「设置 · 素材来源」填 source.import_dirs（素材目录本身或其父目录），否则会被白名单拒绝（400）。",
  "刚装好插件、随包示例库没生效：插件首次启动会把随包 devdata/library.db 复制到数据目录一次（之后清空不会被覆盖）。重启插件或点刷新再读；仍为空就按前两步导入。",
];

export const BATCH_SCOPE_HINT = "批量设置只作用于当前勾选的窗口，未勾选的窗口保持原样；操作立即写库，不需要逐行保存。";

