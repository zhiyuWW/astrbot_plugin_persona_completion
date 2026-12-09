# 现阶段代码设计书（DESIGN）

> **权威范围**：本文描述**现阶段代码实际实现**（快照），不是目标契约。契约见 [SPEC.md](SPEC.md)，结构约束见 [ARCHITECTURE.md](ARCHITECTURE.md)，自动生成的地图见 [CODE-MAP.md](CODE-MAP.md)。
> **书写方式**：先读代码再写，只写能从代码/测试中证实的事实；无法证实的明显标注「未验证」，尚无实现的标注「未实现」。
> **代码基线**：`metadata.yaml` 声明 v0.1.0；对应 git HEAD `feb85c5`（2026-12-05）。
> **维护**：代码变更后必须刷新本文件相关小节 + 重跑 `python3 tools/docmap.py`，见 §7 维护规程。

## 1. 分层与模块职责

### 1.1 分层

| 层 | 文件 | 职责 | 依赖方向 |
|---|---|---|---|
| L3 装配 | `main.py` | 插件入口：解析数据目录、装配 store/运行时/面板、钩子注册、配置读写、启动自检与降级 | 只向下依赖 core/* |
| L3 适配 | `core/panel_api.py` | 39 条面板 REST 路由，统一 JSON 信封，不直连 sqlite | 只依赖 constants/models/panel_guard |
| L2 业务 | `core/{store,importer,importer_parse,rebuild,recall,judge,pipeline,identity,injection}` | 存储、导入、重建、召回、裁决、注入、身份桥 | 只依赖 constants/models |
| L2 契约 | `core/{constants,models,panel_guard}.py` | 常量与配置读取、dataclass、面板通用工具 | 无 |
| 非运行时 | `pages/ tests/ tools/ docs/` | 面板前端、测试、门禁/地图脚本、文档 | 不被运行时 import |

铁律（由 `tools/gate.py` 静态检查）：core/ 不 import main 或 panel_api；pages/ 只通过 REST 取数；直连 sqlite 仅限 `core/store.py`、`core/store_sections.py` 与 `core/identity.py`（后者必须 `mode=ro`）；禁止给 `req.system_prompt` 赋值。

### 1.2 模块职责速览（完整行数/符号见 CODE-MAP）

| 模块 | 现阶段职责 |
|---|---|
| `main.py` | `PersonaCompletionPlugin`：懒加载 core 模块（`_import_core`），任一模块缺失只记 `degraded` 原因不崩溃；装配 `LibraryStore`、`RecallEngine`、`JudgeEngine`、`InjectionPipeline`、`PersonaInjector`；注册面板；提供 `get_settings/apply_settings`（面板热更新 + `save_config_async` 落盘）；`@filter.on_llm_request(priority=100000)` 钩子 |
| `core/constants.py` | 插件名/版本/MARKER/注入优先级/默认窗口类型/长度阈值/重建权重与硬触发阈值；`get_cfg(config, dotted, default)` 统一点路径读取，`allowed_window_kinds` 容错解析 |
| `core/models.py` | 全部 dataclass（Entry/Chapter/PromptType/WindowInfo/TargetBinding/RecallCandidate/JudgeDecision/PipelineResult/RebuildMetrics）、`TABLE_DDL`、内置 20 章映射 `CHAPTERS`、ID 与 content_hash 工具 |
| `core/store.py` | `LibraryStore`：SQLite 连接复用 + 可重入写锁 + 嵌套事务 + FTS5/LIKE 兜底；11 张表的 CRUD、修订历史、导入/重建历史、kv（turn_logs 见 store_turns，节存储见 store_sections） |
| `core/store_turns.py` | `TurnLogsMixin`（v66 分区模块）：turn_logs 全字段写入 + 容错读取（JSON 列反序列化，老行 NULL/空串回退）；避免 core/store.py 超 400 行 |
| `core/importer.py` | `Importer.scan`：递归扫描 → 解析切段 → 类型/章映射 → 三级去重合并 → 无损校验 → 落库/报告 → 评分（可选自动重建） |
| `core/importer_parse.py` | 解析内核：标题/粗体小节/表格/段落切分、覆盖校验、gap 补齐、章节代码映射；纯函数便于单测 |
| `core/rebuild.py` | `RebuildEngine`：五指标需求度评分 + 硬触发；确定性 k-means 聚章、相似簇合并、超长条目无损拆分；重建前后字符多重集 sha256 校验，失败回滚 |
| core/tidy.py / core/tidy_apply.py | 语义整理：确定性预筛候选条目对 → Jev 分批布尔裁决（合并/名称/拆节）→ 结构型 op → 预览 → 用户确认后单事务落库；无 provider 降级机械路径 |
| core/tidy_blueprint.py | 两步互补的生成段：LLM（chat）产「种类→章→节→条目」蓝图与润色改写，Jev（decision）复核名称/拆节；蓝图决定章/节数量与名称，改写做事实溯源校验；无 chat provider 返回 mode=none 由调用方降级 |
| core/tidy_prompt.py / prompts/tidy_system.md | 三段式提示词资源（规范与边界/经验与踩坑/技巧）：随包默认 → 首次 seed 到数据目录 → 用户可编辑/恢复默认 → 保存只校验不阻止；sha256 指纹进诊断 |
| `core/recall.py` | `Embedder`（provider 能力探测，失败返回 None）+ `RecallEngine`：向量余弦召回与字符 bigram 倒排召回双路合并，可选 rerank（见 §8 未实现项） |
| `core/judge.py` | `JudgeEngine`：两步裁决入口（种类 → 条目）；任何异常/未配置 provider/阶段超时 → 启发式降级：按候选来源分档阈值（`SOURCE_THRESHOLDS`：layer 0.30 / vector 0.55 / rerank 0.55 / fts 0.60；layer 另需**节/条目级**命中分 ≥ `retrieval.trigger_threshold`，仅种类/章级触发词扩散来的候选不直选）过滤后按分数降序取至多 `judge.max_entries` 条（v69 默认 3）；`core/judge_fallback.py` 供 pipeline 在 judge 超时/异常时复用同一规则直选，零新增请求 |
| `core/judge_choice.py` / `core/judge_type.py` / `core/judge_entry.py` / `core/judge_catalog.py` | 两步裁决实现：第一步种类（宿主走 noul 是/否题、一次 `ask` 批量提交，失败整体回退 choice；单种类免问），第二步条目（宿主优先 noul 每候选一问、按端点上限 16 题分片并发提交，单片失败按 0 容错、全部失败/非宿主回退 choice；≤255 option；**v73 起单候选批次照常发问、不再免问直采 1.0**），按 `injection.max_chars` 贪心装填；种类目录与触发词读取 |
| `core/selection.py` | 装填前的相关性约束发散（v73）：概率带 + 章节去重 + Gumbel 噪声重排 `ranked`，只改排序、只作用于已过 `judge.entry_threshold` 的候选，不碰概率/阈值/条数/字数预算 |
| `core/pipeline.py` | `InjectionPipeline`：binding 门禁 → 窗口类型门禁 → query 组装 → 召回 → 裁决 → 权限过滤 → 拼 block → turn_logs；总计受 `injection.timeout_seconds` 约束 |
| `core/injection.py` | `PersonaInjector`：先删自有 MARKER 块再加新块（幂等）；只走 `extra_user_content_parts` 的 `mark_as_temp()`；同 event 并发去重；异常静默 |
| `core/identity.py` | `CompanionBridge`：从陪伴插件读窗口，优先级 扩展 API → 只读 sqlite（`mode=ro`，TTL 缓存）→ 手工配置；任何失败返回缓存 + degraded 原因 |
| `core/panel_api.py` | `PanelApi`：`_ROUTE_SPEC` 单表定义 39 条路由（路径 方法 处理函数 说明），`routes()`/`register()` 由表生成；处理函数只调插件对象暴露的工厂/读接口 |
| `core/panel_guard.py` | 面板公共工具：`PanelError`、`ok/err` 信封、`safe`/`write` 装饰器、`admin_denial` fail-closed 鉴权、导入目录 realpath 白名单 |
| `core/panel_actions.py` | 面板动作后端：`types_payload`（类型 + 章数/条数统计）、`type_save`（新增/更新类型，缺 ID 时按名称生成 `type-<slug>`）、`type_delete`（有条目 409、仅有空章节需 `force=true`）、`targets_batch`（批量改注入状态/允许类型/边界上限，≤200 窗口） |
| `core/bootstrap.py` | 首次运行引导：数据目录库为空 + 未引导过（kv `devdata_seeded`）+ 随包 `devdata/library.db` 存在时复制一次；用户清空库后不再回灌；pytest 环境跳过 |

## 2. 数据模型与存储

### 2.1 数据模型

- 全部 dataclass（`frozen=False`，便于序列化/编辑）；`model_to_dict/model_from_dict` 负责驼峰无关的普通字典映射。核心实体：
  - `Entry`：正文条目，含 `type_id/chapter_id/title/text/summary/tags/role(body|shell|meta)/source_file/source_heading/source_start/source_end/content_hash/status(active|archived)`（历史 DB 列 `boundary_level` 保留但不再读写）；
  - `Chapter`、`PromptType`：章节与类型；`WindowInfo`：可注入窗口（umo/platform/kind/...）；`TargetBinding`：注入对象绑定（enabled/mode/allowed_types + allowed_type_names 名称快照；历史 DB 列 `max_boundary_level` 保留但不再读写）；
  - `RecallCandidate`、`JudgeDecision`、`PipelineResult`、`RebuildMetrics`：流水线与重建的传递对象（不落库，turn_logs 里存摘要）。
- **ID 规则**：`chapter_id = {type}-{slug}`；`entry_id = {type}-{chapter_slug}-{seq:04d}`，导入时按「该章已有最大序号 + 1」分配；**已存在的 entry_id 永不改变**（移动章节只改 `chapter_id`）；`content_hash = sha256(规范化文本)` 用于去重。

### 2.2 存储（SQLite，`LibraryStore`）

- 连接：单连接 `check_same_thread=False` + `threading.RLock` 可重入写锁；PRAGMA `journal_mode=WAL`、`synchronous=NORMAL`、`foreign_keys=ON`、`busy_timeout=15000`。
- 事务：`transaction()` 为可嵌套上下文管理器，最外层 `BEGIN IMMEDIATE` / commit / 回滚；所有写走它。
- 11 张表：`types / chapters / entries / entry_vectors / entry_revisions / import_runs / rebuild_history / targets / turn_logs / kv`，另加 FTS5 虚表 `entries_fts(entry_id UNINDEXED, title, text, tokenize='unicode61')`。
- **FTS5 不可用即降级**：`_init_fts` 捕获 `sqlite3.Error` 置 `_fts_available=False`，关键字查询退回 `(title LIKE ? OR text LIKE ?)`；读写 FTS 失败也只告警，不得影响主链路。FTS5 在宿主内置 SQLite 上的实际可用性**未验证**（见 §8）。
- 向量：`entry_vectors(entry_id, model, dim, vector_blob)`，float32 `struct` 打包；按 `(entry_id, model)` 主键，换 embedding 模型不覆盖旧模型向量。
- **变更留档**：`update_entry` 在写库前把旧正文插入 `entry_revisions(reason='manual'|'refine:...')`；**删除留档**：`delete_entries` 不物理丢数据——先为每条写 `entry_revisions(reason='delete')`，再把被删行的完整快照写入 `kv('batch_delete:<时间戳>')`，最后才删 `entries/entry_vectors/entries_fts`（按 `batch_delete:*` 键可取回，误删可人工恢复；现阶段**没有**面板一键恢复入口）。
- 一致性细节：章节的 `entry_count/char_count` **不落库**，由 `list_chapters` 的 `LEFT JOIN entries` 聚合实时算出（章节表只存自身字段）；`turn_logs.query` 只存 ≤120 字符摘要（完整长度以 `query_len=N` 追加进 `reason`）；`tags/errors/metrics` 等字段以 JSON 文本存储、读取时容错解析；v66 起 `turn_logs` 另含 status/candidate_ids/recall_source/should_inject/overall/confidences/selected/block_chars，由 `core/store_sections.migrate_turn_columns` 幂等补列（老库不重建）、`core/store_turns` 读写（`ts` 与 created_at 重叠，只落 created_at）。
- 数据目录：AstrBot `plugin_data/<插件名>/`，取不到时退到插件目录 `data/`（见 `main.py::_resolve_data_dir`）；文件名 `library.db`。

## 3. 导入与重建

### 3.1 导入（`core/importer.py` + `core/importer_parse.py`）

- 入口：`Importer(store, config, embedder).scan(dirs, dry_run=False, default_type='')` 为同步接口：启动自动导入在后台线程调用，面板在请求处理中直接调用（未做线程池隔离，见 §8）。扫描 `.md/.txt`，跳过隐藏文件/目录；解析单文件不落库，`scan` 批量落库。
- **重叠目录去重**：`dirs` 里父目录与其子目录同时配置时，`_walk` 按 `os.path.realpath` 跨 root 去重，同一文件只解析/落库一次，`rel` 取**首个命中 root**（种类判定稳定）；`rebuild_full._read_docs` 与 `import_tidy` 复用同一入口。
- **种类推导（`core/type_resolve.py`）**：扫描/导入/重建共用 `TypeRegistry`——目录名 → 种类名 → 既有 `type_id`；未命中时新建种类（`enabled=1`、`description` 空、`sort_order` 最大值+10、`triggers='[]'`），不写 `targets`、不写 `"*"`，故新种类默认零授权零注入。`Importer.scan` 与 `rebuild_full._read_docs` 都用它，机械降级与语义路径的类型口径一致；诊断字段 `types_created`/`types_resolved`（dry-run 时 `types_created` 只是「将新建」预览，不落库）。白名单根目录下的散文件不导入（`skipped_root_files`），同一文件内容 sha256 在一次导入内只入一份（`skipped_duplicate_content`），`Importer.scan` 与 `rebuild_full._read_docs` 共用 `core/type_resolve.py:read_materials` 这一套遍历/推导/去重口径。`default_type` 为空=不指定（每个文件按首层目录名分流），非空=整批归该种类。
- **无损解析**：解析内核按标题（`#/##/###`）、`**【…】**` 粗体小节、表格行、段落切段，目标 600 字、上限 900 字；切分只做「取行」不做「改字」。落库前逐文件四项校验：① `coverage['lossless']`（丢行/重行计数）② 按 `source_start` 排序后 `"\n".join(entry.text) == 原文` ③ 每条首行 == 原文对应行 ④ 非空起始行；任一失败**不落库**，只写 `errors` 报告，不中断其他文件。
- **教材外壳**：`role='shell'` 的原文行照样入库（保证无损、可在面板查看），但召回阶段被过滤（`_eligible_entries` 丢弃 shell/meta），默认不参与注入。
- **幂等 / 三级去重**：对每条新解析条目，用内容 `content_hash` 与字符 bigram/4-shingle Jaccard 在「现有池」中找最相似项：① 完全相同或「新文本是旧文本子集」→ `skipped_dup`；② 近似但含**新增段落** → `merged`：把 `_new_paragraphs` 结果追加到旧条正文末尾（`\n\n` 分隔，不改写不删除），写 `entry_revisions(reason='refine:{file}#{heading}')`；③ 其余 → 新增。同一目录重复导入的期望结果是 0 新增（测试覆盖）。
- dry-run：只统计不写库（不建类型/章节、不写 `import_runs`），面板先 dry-run 看报告再正式导入。
- 章映射：内置 20 章映射表（`core/models.py` 的 `CHAPTERS`）命中 → 否则按 embedding 最近章 centroid / bigram Jaccard → 仍未中落 `{type}-inbox`（待整理）；新章/新类型在落库时自动创建。
- 每次扫描写 `import_runs`（扫描/解析/新增/合并/跳过/错误/报告）并更新 `kv('dup_char_ratio')` 供重建 D 指标；扫描结束对`本次触及的类型`计算需求度，若 `rebuild.auto` 且超过阈值则触发自动重建。

### 3.2 重建需求度（`RebuildEngine.compute_score`）
| core/tidy.py / core/tidy_apply.py | 语义整理（2026-12-05 反转：不再全确定性）：确定性预筛候选条目对 → decision provider 分批布尔裁决 → 结构型 op → 预览 → 用户确认后单事务落库；无 provider 降级机械路径 |
| core/tidy_prompt.py / prompts/tidy_system.md | 三段式提示词资源（规范与边界/经验与踩坑/技巧）：随包默认 → 首次 seed 到数据目录 → 用户可编辑/恢复默认 → 保存只校验不阻止；sha256 指纹进诊断 |

五项指标（均截断到 [0,1]，权重与硬触发阈值定义在 `core/constants.py`）：

| 指标 | 含义 | 现阶段实现 |
|---|---|---|
| I 失衡 | 章节规模失衡 | `1 - H/ln(n)`，`H=-Σp·ln p`，`p`=章字符占比；章数 ≤1 或总字符 0 时记 0 |
| O 重叠 | 章节主题重叠 | 章 centroid 两两 cosine 均值 `/0.75` 后截断；缺向量时用稳定哈希向量兜底（不是真实语义，仅保证确定性） |
| F 碎片 | 条目长度与章规模离散 | `1 - 长度∈[150,900] 的 active 条目占比`，再 `+0.5·min(1, 章条目数变异系数/1.5)` 后截断 |
| D 重复 | 重复字符占比 | `kv('dup_char_ratio')`（导入时写入） |
| G 增量 | 上次重建后新增 | `min(1, 新增字符 / max(总字符×0.25, 500))`；上次重建字符数取自 `rebuild_history` |

- 总分 `score = 100×Σ(权重×指标)`，权重 `I .25 / O .30 / F .20 / D .15 / G .10`；**硬触发**三项（单章字符占比 > 0.35、章间最大 cosine > 0.55、超 900 字条目占比 > 0.15）每个 `+8` 分、总分封顶 100，触发项写入 `hard_triggers`。
- 评分默认**纯读**（`persist=False` 不写向量缓存），同输入结果确定；`need_rebuild` 为 `score >= threshold`。

### 3.3 重建执行（`rebuild`，确定性结构重建，不调用 LLM 改写）

> 本节只描述旧有 `rebuild()` 的确定性路径；「从素材原文全量重建 + 语义整理（decision provider 布尔裁决）」是另一条路径，见 §2.1 模块表里的 `core/rebuild_full.py` / `core/tidy.py`。

- **全量重建 = 后台任务 + 四阶段进度（v32）**：`POST panel/rebuild/full` 与 `.../adopt` 只做鉴权与单飞检查后立即返回 `{started, apply, progress}`，真实执行在 `asyncio` 后台任务（`core/tidy_progress.start`，同一 store 单飞，重复请求 409）；阶段按 parse→judge→blueprint→persist 推进（blueprint 依赖 judge 的合并操作），每阶段边界与每跨 10% 写 `kv('last_tidy_progress')`，单次运行 ≤25 次；`GET panel/tidy` 与 `GET panel/tidy/diagnostics` 的 `data.progress` 暴露同一份 kv（不新增路由、路由仍 36）。进程重启后遗留 `running=true` 读到无活任务时归一为 `failed`，并在 message 注明上次未正常结束。**未验证**：真机面板 300s 长任务下每 2s 轮询的实际时延与 kv 写库开销未实测。

1. 先 `compute_score(persist=True)` 并持久化向量；记录重建前「全部字符的多重集 sha256」签名。
2. 按向量 k-means 聚章（`k = clamp(round(条目数/18), 3, 20)`，固定迭代次数；无 embedding 时用稳定哈希向量，仍确定性）；合并 centroid cosine > `MERGE_COS` 的簇；章名取簇内最常见的 `source_heading` 关键词，章 ID 形如 `{type}-rNN`。
3. 落库：新建/更新目标章 → `bulk_update_chapter` 搬条（entry_id 不变）→ 超 900 字条目按段落边界拆分（`"\n\n".join(拆分结果) == 原文`）→ 清理空章（不存在条目的旧章；`inbox` 章保留）。
4. **无损校验**：重建后再取一次字符多重集签名，必须与重建前相等，否则抛 `ValueError` 回滚整个事务，结果 `ok=False`；成功/失败都写 `rebuild_history`。
5. 手动重建不检查 `rebuild.min_entries`（只有自动路径 `auto_rebuild_if_needed` 检查「开关 + 条目数 ≥ min_entries + 超阈值」三个条件）——这是现状，非缺陷判定。
- 全量重建（`core/rebuild_full.py:run_full`）与增量导入同口径读 `source.default_type`（空串=不指定，按目录名分流；非空=整批归该种类），并共用 `core/importer.read_materials` + `core/type_resolve.TypeRegistry` 定种类（散文件跳过、内容 sha256 去重同源）；机械降级路径的条目去重按 `content_hash` **跨文档全局**保留 docs 顺序首份，诊断 `mechanical_skipped_duplicate` 记录丢弃数、`types_created`/`types_resolved` 记录种类推导结果。

## 4. 两步混合流水线

### 4.1 一次请求的时序（`InjectionPipeline.run`）

```text
PersonaInjector.on_llm_request
  └─ remove_own_parts(req)            # 先删旧的自有 MARKER 块（幂等）
     └─ InjectionPipeline.run (asyncio.wait_for timeout_seconds)
        1) binding 门禁：injection.enabled / require_binding / binding.enabled / mode=off
        2) 窗口类型门禁：window.kind ∈ allowed_window_kinds（kind 解析不出一律阻断，仅 allow_unknown_kind=true 放行）
        3) judge.enabled 关 → skip
        4) 组装 ctx：umo/kind/window persona/allowed_types + query
        5) RecallEngine.recall(query, ctx, top_k, pool)   # 向量 + 字符 bigram 双路
        6) JudgeEngine.decide(candidates, ctx)            # 两步裁决：种类（noul/choice）→ 条目（≤2 次 ask）→ 装填前相关性发散
        7) 权限复核：allowed_types（裁决结果再做一次硬过滤）
        8) 机械拼 block（章→节→条目，≤injection.max_chars，零 LLM）
        9) 写 turn_logs（log_turns 开时），返回 PipelineResult
     └─ format_block(result.block) → TextPart(...).mark_as_temp() 追加
```

- **召回（第一跳）**：向量余弦召回（条目向量缺失时现算并写缓存，单次回填有上限）+ 字符 bigram 倒排（IDF 加权覆盖率）双路合并去重，按分数降序取 pool；查询向量同 (model, query) 45s 内复用，缓存硬上限 64 条、写时清过期并按最久未使用淘汰；可选重排后取 top_k。词法路保证「无 embedding provider 时仍可召回」，此时候选 `source='fts'`。
- **裁决（第二跳）**：**两步裁决**。第一步选已授权种类：宿主 `DecisionService`/`DecisionProvider` 走 noul 是/否题（每种类一问、同一次 `ask` 批量提交，请求数与旧两步一致；取 top-2 且概率 ≥ `judge.overall_threshold`），测试桩/老宿主与 noul 抛错时整体回退 choice（`step1.noul_fallback` + warning）；单种类免问。第二步对所选种类候选优先走 noul 是/否题（每个可问候选一问；因端点单请求硬上限 16 题，按 16 分片 `asyncio.gather` 并发提交，缺题头/整片失败按概率 0、全部失败或宿主不支持回退 choice，`step2.noul_fallback`）；choice 路径按 chapter 分批（≤255 option/题、≤16 题、请求体 ≤1 MiB）提交，利用概率分布排序后按 `injection.max_chars` 预算贪心装填；**v73 起单候选批次照常发问**（不再免问直采 1.0，概率由裁决给出；choice 回退路径的单候选批次仍不发问，未获概率的候选按「召回分×0.4」保守先验），排序在装填前经 `core/selection.py` 做相关性约束发散（只改排序，见 §4.5），种类命中后能装下就至少注入 1 条（`forced_top1`）。请求 `state` 与 option 只含 id/标题/触发词/字数，**不含正文**。provider 未配置/抛异常/答案非法/**judge 阶段超时** → 启发式降级：按来源分档阈值过滤后按分数降序取至多 `judge.max_entries` 条（默认 3），`degraded=True`、`provider='heuristic'`；超时路径由 `core/judge_fallback.py` 直选，不新增 LLM 请求。**类型回退**（所选种类在召回池无候选）只回退第一步概率 ≥ `judge_type.FALLBACK_MIN_PROBABILITY`(0.15) 的种类，全部低于下限 ⇒ `type_no_candidates` 不注入（fail-closed）。judge 阶段动态预算 = min(0.8s, 剩余墙钟 − render 预留)：剩余墙钟允许时下限 0.3s，总预算不足时按剩余墙钟比例缩小且不小于 0.01s。详情见 SPEC §6.3。
- **注入块**：首行 `MARKER`，再 `<persona_completion_context>` + 提示语 + 按 章→节→条目 机械堆积的 `【章：…】/【节：…】/【标题】\n正文` + 收尾标签；总长受 `injection.max_chars`（旧键 `judge.max_chars` 迁移回落）约束，单条超预算按字符截断并加「…」，保证整块不超预算。整条渲染路径零 LLM（`core/cot_mech.py`，`cot_diag.llm_calls=0`）。block 只作为 `extra_user_content_parts` 的临时块，**不改 `req.system_prompt`**；同一 event 并发时 `_inflight` 去重。
- **降级矩阵（fail-open 给主回复，绝不打断）**：

| 触发条件 | 行为 | 标记/记录 |
|---|---|---|
| 无 binding 且 `require_binding=true` / binding 停用 / mode=off | 不召回不注入 | `reason='skip：…'`，turn_logs status=skip |
| 窗口 kind 不在放行列表 | 不注入 | `reason='window_kind_blocked'` |
| `judge.enabled=false` | 不召回不裁决 | `reason='judge_disabled'` |
| 无 embedding provider / 向量调用失败 | 退化为 bigram 词法召回 | 候选 source=fts，不标 degraded（召回结果仍可用） |
| 决策 provider 缺失或异常；judge 阶段超时 | 启发式按来源分档阈值过滤后直选取至多 `judge.max_entries` 条（layer 需节/条目级命中） | `degraded=True`；超时记 `judge_timeout_fallback` |
| 整条流水线超时（`wait_for`）或异常 | 空结果、不注入 | `degraded=True`，turn_logs status=timeout/error |
| 无候选 | 空结果 | `reason='无召回候选'` |
| 窗口 kind 解析失败（空/未知） | 不注入 | `reason='window_kind_unknown'`，仅 `injection.allow_unknown_kind=true` 放行 |

### 4.2 种类授权与 turn_logs 契约（2026-12-05 收尾）

- **v66 已修（原 v65 审计 P1-3）**：turn_logs 现持久化 umo/kind/query/injected/reason/latency_ms/degraded/created_at 既有八列 **+ status/candidate_ids/recall_source/should_inject/overall/confidences/selected/block_chars**（共 16 列；`ts` 与 created_at 语义重叠，只落 created_at）。实现拆两处：`core/store_turns.TurnLogsMixin.record_turn/list_turns`（写入全量 + 容错读取，JSON 列 ensure_ascii=False，老行 NULL/空串回退默认值不抛）+ `core/store_sections.migrate_turn_columns`（`PRAGMA table_info(turn_logs)` → 缺列 `ALTER TABLE … ADD COLUMN … DEFAULT`，老库不重建、不丢数据；init_schema 时幂等执行）。故下表以 turn_logs status 描述 skip/timeout 的口径现在可直接从库里读出；`JudgeDecision.diagnostics` 仍只进 INFO 判定日志与面板内存态，不入 turn_logs。

- `allowed_types` **fail-closed**：`[]`/NULL/缺键 = 未授予任何种类（零候选、零注入）；显式全部种类只能写 `"*"`，判定统一走 `core/pipeline.py:type_allowed`；面板批量空提交 = 显式清除该批窗口的授权（fail-closed 零候选、不注入），不再返回 400。
- **授权按种类名称生效（2026-12-05 收口）**：`targets.allowed_type_names` 是名称快照（`store.upsert_target` 服务端写入）；`store.resolve_grant` 按名称在当前 `types` 表解析生效 type_id，名称已改名/删除 ⇒ 该授予失效（`reason=grant_stale_name`，`injection_log` 同名原因码）。旧库无名称快照的历史行 = 未授予（需用户重新授权，不自动回填）；`"*"` 仅由用户显式选择产生，导入/重建/adopt 一律不创建、不改写 `targets`。
- `injection.allow_unknown_kind` 默认 **false**：窗口 kind 解析失败（陪伴桥不可用 / UMO 约定不一致）一律阻断，仅显式打开才按原逻辑放行。
- `turn_logs.query` 只存 **≤120 字符摘要**；完整长度以 `query_len=N` 追加进 `reason`，正文不落库。
- **批量双字段原子写（2026-12-05）**：`POST panel/targets/batch` 的可选 `also_mode`（off/inject）在 types 动作执行后写注入状态并同步 `enabled`，一次请求一次 `upsert_target` ⇒ 允许类型与注入状态不会半成功；缺省时行为与旧版一致。面板批量条只保留「应用允许类型（注入）」（下拉未选种类时 disabled）与「取消允许类型（不注入）」两个按钮。

### 4.3 场景摘要与「只写在思考里」（v50–v62）

- **链路位置**：采集在 `on_llm_response`（`core/scene_digest.on_response`）：解析窗口 → 复用注入侧门禁（`binding_gate_reason` / `window_kind_reason`，与 `InjectionPipeline.run` 同一实现）→ `collect` 写 `window_digests`；读侧 `apply_context` 只在摘要新鲜（`source='cot'`、`turns_seen>0`、`age ≤ scene.max_age_turns`）时把 ≤`scene.query_extend_chars` 的扩展段拼进召回查询（**不改注入正文**），指令段由 `PersonaInjector._inject` 单独追加。窗口被拒 / 思考为空 / 加密思考 / 超长等一律不写行，旧摘要保留。
- **v54 现状：reasoning 唯一来源**。`collect` 只从 `resp.reasoning_content` 尾部（默认 20000 字）抽【场景】/【预想】，两段都非空才写库（`digest_source=reasoning`）；正文里的标记不再作摘要来源，只记违约信号（`marker_in_text`，累计进 `violation_turns`）。抽不到两行 ⇒ **fail-closed**，不覆盖旧值。v53 的「可见正文优先 + 抽完即删」已废除。
- **v56 现状：指令模板可配置**。`instruction_text()` 读 `scene.instruction_template`（键缺失回落默认指令；键存在但为空/纯空白⇒不注入，v64 修订），把 `{turns}` 替换为 `scene.lookback_turns`；默认文本「When reasoning, consider the most recent {turns} turns to determine: [Scenario] What is happening now; [Anticipation] What I most want to do next, and how he would like me to do it (each ≤200 characters).」**不套 system-reminder 标签**（陪伴插件会清洗控制标签，可能被当控制块）。解析主前缀随之改为 `[Scenario]` / `[Anticipation]`（大小写不敏感），旧的中文【场景】/【预想】保留兼容；两段各允许 200 字（`digest_max_chars` 默认 400）。注入路径不变：`extra_user_content_parts` 的 `mark_as_temp()` 临时块（`core/injection.py:131-133`），**未改 `req.system_prompt`**。**v64 语义修订**：显式留空（键存在、值为空/纯空白）不再回落默认，而是视为用户主动不用模板——`instruction_text()` 返回空串、注入侧跳过该 part，`effective` 同样返回空串（面板 textarea 保持为空）；仅键缺失才回落 `DEFAULT_INSTRUCTION`，老配置向后兼容。
- **v57 现状：三段提示词**。`scene.instruction_template` 默认改为用户给的英文原文（逐字保留 `resonning` 拼写）：「When resonning, need to combine/consider most recent {turns} turns of dialogue: [Scenario] What is happening now; [Willingness/Intent] To what extent should I take initiative? [Anticipation] What will happen next (each ≤200 characters).」——解析新增第三段 `[Willingness/Intent]`（别名 `[Willingness]`/`[Intent]`/【意愿】/【主动程度】），存入 `window_digests.intent`；第三段缺失不 fail-closed，旧两段输出继续成功。三段捕获遇 `<pc_` 控制标签立即截断（修 forecast 混入 `<pc_tts>`/推理残句的脏数据缺陷）；`apply_context` 扩展段纳入 intent（仍受 `query_extend_chars` 150 字与 `_STATE_LINE_CHARS` 150 字约束），探针新增 `marker_intent`/`intent_len`。零新增 LLM 调用。
- **v58 现状：四段提示词（新增 `[Approach]`）**。默认模板改为用户给的英文原文（逐字保留 `resonning` 拼写与 `[Approach]` 前后双空格）：「When resonning, need to combine/consider most recent {turns} turns of dialogue: [Scenario] What is happening now; [Willingness/Intent] To what extent should I take initiative?  [Approach] What should I do so that he will like it?  [Anticipation] What will happen next (each ≤200 characters).」；`DEFAULT_INSTRUCTION` 与 `_conf_schema.json` 的 default 逐字一致。解析新增第四段 `[Approach]`（别名 `[How]`/`[做法]`/【做法】），存入 `window_digests.approach`；intent/approach 缺失都只落空串、不 fail-closed。标记正则表与分段抽取重构为表驱动并拆到 `core/scene_marks.py`（`SEGMENTS = scene/intent/approach/forecast`，新增一段只需加一行表项），`scene_digest.extract_digest` 签名不变、改为薄封装；`apply_context` 扩展段纳入 approach（分段优先级 预想 → 意愿 → 做法 → 场景尾部，仍受 `query_extend_chars`/`_STATE_LINE_CHARS` 150 字约束），探针新增 `marker_approach`/`approach_len`，诊断页新增「做法标记」「做法长度」。零新增 LLM 调用。
- **v62 现状：中文四段默认指令 + 缺段显性化 + 配置漂移迁移**。`DEFAULT_INSTRUCTION` 改为中文四段固定标记（【场景】/【意愿】/【做法】/【预想】+ 英文别名，末尾硬约束「四段必须齐全、正文不得出现这些标记、不可沿用旧两段」），`_conf_schema.json` 的 default 与代码常量逐字一致（测试双向精确断言）。`digest_max_chars` 语义不变（场景+预想合计 ≤ budget，意愿/做法各 ≤ budget//2），预算不会造成「丢段」只会让每段变短。探针新增 `missing_segments` / `turns_missing_intent` / `turns_missing_approach` / `scene_len` / `forecast_len`，诊断页据此显示「四段没抓全」红字；**intent/approach 仍不 fail-closed**（真机取证：模型历史上从未产出意愿/做法，fail-closed 会让摘要整体作废、注入直接消失）。新增 `core/config_migrate.py` 做一次性漂移迁移（只改写等于历史默认的保存值，用户自改值不动，初始化时 `save_config_async` 落盘、幂等、逐条 warning）。真机效果（模型是否照四段写）未验证。
- **v63 现状：四段各自预算（默认 1000）+ 探针采样 2000**。`scene.digest_max_chars` 默认 1000（schema 40~4000）；`extract` 四段各自独立裁剪：budget≥800 每段 ≤budget//4（默认 250，四段各 200 合计 800 完整保留、四段合计 ≤budget），<800 沿用每段 ≤budget//2（400 旧预算仍每段 200）；forecast 不再依赖 scene 长度。迁移链 300→400→1000 一次跑完，只命中历史默认值。探针 `reasoning_sample` 上限 300→2000（原文 ≤2000 整段返回），`marker_*`/`missing_segments` 仍基于完整 reasoning。`window_digests` 列无长度约束，四段 200 字完整落库（单测锁）。
- **v68 现状：默认不再注入场景提示词模板**。`scene.enabled` 默认 **false**（`_conf_schema.json` default / `main.SETTING_DEFAULTS` / `core/scene_digest.DEFAULT_ENABLED` 三处一致，缺键同样按关闭）；关闭时 `instruction_text()` 返回空串、`collect` 直接短路，不再把四段提示词拼进请求（用户反馈：强行注入会让模型混乱、在回复里漏出思维链）。开关与模板仍保留、面板可编辑，供知情者自行开启；`scene.catalog_enabled` 仍与 `scene.enabled` 解耦（目录照旧独立注入）。`core/config_migrate` 追加一步老配置迁移：模板未被自定义（缺键 / 历史默认 / 当前默认）⇒ `scene.enabled` 置 false 并落盘；自定义过模板的不动；幂等。
- **v54 仍有效：默认不剥离正文**。`scene.strip_body=false`（默认）⇒ 回复正文逐字不动；只有 `true` 时才是 v53 的应急路径（`core/scene_text.strip_resp` 按行删两行，含行首空白/紧邻空行，多组件放弃并记 `strip_skipped`）。
- **观测**：探针 `kv.scene_diag` 累计 `violation_turns`（正文出现标记的轮数）、`strip_body`（当轮开关）与 `instr_custom`（v56：用户是否自定义指令模板），其余字段见 SPEC「场景摘要与采集探针」；面板「采集探针」卡在 `violation_turns>0` 时红字提示「她在正文里写了标记（应只写在思考里）」。
- **已知残余风险（用户裁决，非缺陷）**：默认不剥离 ⇒ 模型若违约在正文里写出【场景】/【预想】，这两行会**原样发给用户**，插件只能靠 `violation_turns` 观测、不能自动消除。这是用户「让她不生成优于事后剥离」的明确裁决；v53 的剥离降级为默认关闭的应急开关。真机是否真的不再在正文出标记，只能靠违约计数观测。

### 4.4 可用素材目录（catalog_digest，v61）

- **链路**：`core/catalog_digest.build(store, config, umo)` 在 `PersonaInjector._inject` 中于 `scene_digest.instruction_text` 之后调用；结果非空则 `_append_part` 追加裸临时 part（不包 MARKER，不改 `req.system_prompt`）；每轮都注入。stats 增加 `catalog_chars`。
- **范围**：只含**章 + 节**（**不含条目**）。种类来自现成 fail-closed 授权（`store.get_target` + `store.resolve_grant`；星号 → `store.list_types()` 全部 type_id），清单直查 SQL（`store._rows`）——`Chapter/Section` dataclass 不含 `triggers`，走 `list_*` 会丢关键词；题目 = `title`，关键词 = `triggers`（JSON 数组，去重、每节点 ≤5）。
- **两段装填**：总上限 `scene.catalog_max_chars`（默认 **4000**，独立于 `injection.max_chars`）；装填顺序**先全部章、再全部节**（章帽吃满预算时节整段截掉），输出保留层级——节行紧跟在所属章之后。有截断则末尾加「…（目录已截断）」，截到完整行边界。实测 language 章+节 1236 字、intimate 3389 字，默认 4000 均不截断；两种类都授权约 4610 字会截断，属预期。
- **独立门控**：`scene.catalog_enabled`（默认 true）与 `scene.enabled` 解耦——场景摘要关掉时目录仍注入；关闭时 `build()` 返回空串，行为与 v60 逐字一致。`build()` 整体 try/except → 空串（注入链路的失败静默原则）。
- **取舍**：这是提示不是索引，不为装全而无限膨胀；不按场景预筛、不复用 `instruction_every_turns` 跳轮、零 LLM 调用。

### 4.5 装填前的相关性约束发散（v73）

- **动机**：真机 `turn_logs` #211–#215 连续五轮注入完全相同的两条（章 b25「手、足与胸部的刺激」/条「用手指刺激阴道/阴蒂」+ 章 b36「自拍与身体展示」/条「镜子自拍」），#216 只因 judge 超时降级才换条目——注入长期集中在同几条、重复度高。v73 在装填前加一点随机发散，但只朝**相关**处发散。
- **接线**：`core/judge_choice.py::decide_two_step` 在 `_entry_ranks` 之后、`fill_by_budget` 之前调用 `selection.diversify(ranked, pool, config)`；`core/selection.py` 只做**排序**，不产生概率、不判断是否注入。
- **三条规则**：① 概率带 `judge.diversity.band`（默认 0.12）——每步只在「与剩余最高概率相差 ≤ band」的候选里挑，带外不参与随机；② 章节去重 `judge.diversity.chapter_penalty`（默认 0.20）——已入选条目所在 chapter 的候选减分，促使跨章/跨情景轮换；③ Gumbel 噪声 `judge.diversity.temperature`（默认 0.12）——带内加噪制造逐轮变化，`temperature=0` 退化为确定性排序。
- **边界（不放松任何闸门）**：只发散**自己已过 `judge.entry_threshold`** 的候选；低于阈值的保持原序追加在尾部，故 `forced_top1` 等降级路径不被随机化。注入概率、阈值语义、条数（`judge.max_entries`）、字数预算（`injection.max_chars`）仍全部由 `fill_by_budget` 施加，本模块不放松任何一条。
- **可复现**：`judge.diversity.seed`（默认 0）——0 每轮重新随机（真机默认），非 0 固定序列（测试/复现）；单测用固定 seed 锁排序结果。
- **代价**：不改请求次数与裁决耗时，仅本地排序，毫秒级。

### 4.6 推理增强（v74）与旧场景摘要链停用

- **背景**：旧链路（scene_digest）要求模型在思考里写【场景】/【意愿】/【做法】/【预想】四段标记；真机 207 轮里 206 轮因 marker_missing 被丢弃，摘要恒为空；scene_probe 还把 reasoning 原文样本写进 kv.scene_diag（隐私泄漏）。用户裁决：放弃标记协议，改无标记、被动、fail-open。
- **采集（core/reasoning_ctx.capture）**：on_llm_response 读 resp.reasoning_content，同一轮（一次用户轮会多次触发：工具轮 + 最终轮）只保留最长的一次，修掉旧 _finish 覆盖后只剩最终轮 28 字思考的缺陷；纯内存，单轮 TTL（begin_turn 在 on_llm_request 开始把上一轮冻结为 _PREV 再清空本轮）。不落库、不写 kv、不写 reasoning 正文日志。
- **读侧**：pipeline._build_ctx 取上一轮推理尾部 ≤240 字，单行化；与上一轮实际注入正文（scene_digest.last_injected，仅内存）做 bigram 重合检查，≥0.7 视为自我强化并丢弃（复用 scene_digest.echo_overlap）。通过后 query_suffix 取 ≤200 字追加召回 query（空串时 query 逐字不变、仍受 2000 字上限），her_state 取 ≤120 字进裁决 state。
- **零额外 LLM 调用、不碰阶段预算**：不新增 ask/请求，不改 injection.timeout_seconds 与各阶段上限；最坏情况只多一次纯字符串比对（<1ms）。
- **fail-open**：开关关闭、reasoning_content 缺失/空串、读取抛错、比对抛错一律返回空串，绝不向主链路抛错；关闭时行为与 v73 逐字一致。
- **旧链路状态（v74 用户裁决：暂留待清理）**：core/scene_digest.py、scene_marks.py、scene_probe.py、scene_text.py 保留在源码树，但 main.py 不再调用其 response 入口，scene 配置组已从 schema 删除；scene_digest 仅剩无副作用 helper（binding_gate_reason / window_kind_reason / remember_injection / last_injected / echo_overlap）被 pipeline/推理增强复用。清理待后续版本。

## 5. 面板双通道

### 5.1 为什么必须走 bridge

AstrBot 插件页由宿主以 `sandbox` 属性的 iframe 注入，且**不带 `allow-same-origin`**。这使 iframe 处于**不透明源**（opaque origin）：页面里 `window.location.origin` 与宿主不同源，页内 `fetch('/api/v1/...')` 既带不上宿主 dashboard 的登录凭据，也会被跨源策略拦截——**直连 fetch 拿不到 dashboard 凭据**，初始化必然失败（这正是 v0.1 面板首次打开空白的原因，见 CHANGELOG）。

### 5.2 前端网络层（`pages/persona_completion/api.js`，125 行）

| 环节 | 现实现 |
|---|---|
| 通道优先级 | 首选宿主 bridge `window.AstrBotPluginView.apiGet / apiPost`（兼容 `AstrBotPluginPage`）；bridge 不可用或抛错才降级到直连 `fetch`（仅作独立打开页面时的兜底） |
| 就绪等待 | bridge 首帧 context（含 session）到达前拒绝请求，因此 `waitBridge()` 等一次 `view.ready()`，2500ms 超时后降级直连。**坑**：`ready()` resolve 的是首帧 context 元数据，**不是 bridge 本身**，因此要 `.then(() => view)` 再返回；直接把它当 bridge 用会抛 `view.apiGet is not a function` 并静默降级到直连（沙箱内必被 CORS 拦） |
| 查询串 | bridge 的 `endpoint` **不允许带问号**：`splitPath()` 把 `path?k=v&k2=v2` 拆成 `endpoint` + `params` 对象，GET 时以第二参数传入 |
| 方法限制 | bridge **只有 get/post**，没有 DELETE：因此删除类操作统一用 **POST 孪生路由**（如 `POST panel/targets/delete` 对应 `DELETE panel/targets`） |
| 直连兜底 | 两套前缀 `/api/v1/plugins/extensions/<插件名>/` 与 `/api/plug/<插件名>/`；插件名从页面路径 `/plugins/<名>/views/` 推导，不写死端口 |
| 信封统一 | bridge 与直连返回形态不同，`unwrap()` 统一成 `{ok,data}`：`ok=false` 抛错，否则取 `data` |

> 现阶段结论：**面板数据访问只有 bridge 一条可靠通道**；直连分支在沙箱内不可用，保留仅为「脱离宿主直接打开页面」的场景。
>
> 真机验证（2026-12-05，dashboard 127.0.0.1:6185 沙箱 iframe）：`bridge-sdk.js` 200 且 `window.AstrBotPluginView` 存在、`ready()` 正常 resolve、`apiGet("panel/bootstrap")` 经宿主 axios 成功返回；页内直连的同名请求预检 `OPTIONS` 返回 405 且无 `Access-Control-Allow-Origin` ⇒ `net::ERR_FAILED`。症状：面板右下角 toast「面板初始化失败：Failed to fetch」。回归由 `tests/test_panel_api_js.py` 锁定（要求桥可用时**必须**走 `apiGet`、不得降级直连）。

### 5.3 后端路由（`core/panel_api.py`）

- **v59**：设置读写从 `core/panel_api.py` 抽到 `core/panel_settings.py`（`PanelSettingsMixin`，`/settings` 路径与信封不变，仍 36 条路由）；`_plain` 提升为 `core/panel_guard.plain` 供两个模块共用。响应新增 `defaults`（默认值快照），供设置页「恢复默认」使用。**v75**：场景摘要整链路停用后 `effective.scene` 死契约一并移除，响应只留 `settings`/`defaults`；设置页字段（`meta-settings.js` 的 `SETTINGS_GROUPS`，`key` 支持点分路径表示二级对象如 `judge.diversity.temperature`）与 `_conf_schema.json` 叶子键的双向一致由 `tests/test_panel_frontend_contract.py` 兜底；`core/setting_store.SETTING_DEFAULTS`（面板保存白名单，从 `main.py` 拆出）与 schema 叶子/默认值一致由 `tests/test_panel_scene_settings.py` 兜底，避免「面板有字段但保存被静默丢弃」。

- 单一数据源 `PanelApi._ROUTE_SPEC`：36 条「路径 方法 处理函数 说明」以 `|` 拼接；`routes()` 逐条解析并 `getattr` 取处理函数，`register()` 逐条 `context.register_web_api(ROUTE_PREFIX + suffix, ...)`；`ROUTE_PREFIX = '/' + constants.PLUGIN_NAME + '/panel'`。清单由 `tools/docmap.py` 自动解析，见 CODE-MAP §4（当前 **36 条**）。
- 统一信封 `{ok, data, error, status}`，成功响应追加 `_meta`（含 `weak_auth`）。`@safe` 装饰器把 `PanelError` 转成对应状态码，其它异常一律 500 + 固定文案 + 异常类型与首行消息 + `trace_id`（**不回显正文与堆栈**），完整详情只写服务端日志。
- 处理函数只通过插件对象暴露的工厂/读接口取数据（`_store/_p/_s/_call/_need` 辅助），核心模块缺失时返回 503 信封而不是崩溃。
- 前端模块化（2026-12-05 重构，均为无构建链的原生 ES module）：
  - `api.js`：bridge 网络层（见 §5.2）；
  - `ui.js`：DOM 小工具、toast、tooltip、跨视图共享状态（`state`）、`reloadBootstrap/reloadAuth`、事件委托；
  - `meta.js`：注入状态/边界档/重建指标/空库引导等展示元数据；`meta-settings.js`：每个配置项的说明、推荐值与「一键填入」值；
  - `views/{targets,library,types,import,rebuild,settings,diagnostics}.js`：每页一个模块，导出 `{id,title,mount,refresh}`；
  - `app.js`：侧栏 tab 路由 + 视图懒挂载 + **切页自动刷新**（每次激活调用 `refresh()`）。
- 前端调用点（按视图）：targets → `windows / targets(post) / targets/delete(post) / targets/batch(post)`；library → `types(get) / library / entry(get,post) / entries.batch-delete / entries.move`；types → `types(get,post) / types/delete(post)`；import → `import / import.history`；rebuild → `rebuild.score / rebuild / rebuild.history / settings(post)`；settings → `settings(get,post)`；diagnostics → `diagnostics`；app → `bootstrap / settings`。

### 5.4 展示规范（类型可扩展，前端不得硬编码 type_id）

类型由 `types` 表驱动、可随时增删，因此面板所有涉及类型的界面一律消费 `GET /panel/types`（含 `stats`），并遵守：

| 位置 | 规范 |
|---|---|
| 类型选择器 | ≤6 个类型用 chips 一行；>6 个时在 chips 前加下拉选择器，chips 行横向滚动、高度恒定（30px），不因类型变多而变高 |
| 注入库 | 类型 → **章节折叠树**（每章带条数徽标）→ 条目列表；条目列表有关键字过滤（标题/摘要/标签）与分页（默认 50 条/页），1000+ 条仍紧凑 |
| 注入对象 | **一行一窗口**的紧凑表格；类型列为多选 chips（全不选 = 不限类型）；注入状态为**单一两态列**（注入 / 不注入），「未绑定」用角标区分，消除旧版「启用勾选框 + 关闭选项」的语义冲突 |
| 注入对象批量条 | 常驻勾选状态条不提供「批量注入状态」；只保留「批量允许类型」下拉 + 两个按钮：应用（写所选种类并把注入状态置为注入，下拉为「保持原样」时 disabled 并说明原因）/ 取消（清空种类授权并置为不注入，不依赖下拉）。两者都先确认，确认文案写清作用窗口数、其中被筛选隐藏仍会被设置的数量、允许类型与注入状态去向；失败 toast 报错 |
| 空库 | 显示三步可操作引导（去导入 / 配置 `source.import_dirs` / 说明 devdata 首次灌入），不留空白页 |
| 说明文字 | 列头/选项用 `?` 图标 + 悬停气泡（`data-tip`）；设置页每个参数都有「一句人话说明 + 推荐值」与分组「一键填入推荐配置」 |
| 注入对象授权口径 | `GET panel/windows` 的 `items[].binding`（及 `POST panel/targets` 响应）由 `panel_api._binding_view` 用 `store.resolve_grant` 解析：`allowed_types` = 生效 type_id 列表（前端按它筛 chips）、`allowed_type_names` = 名称快照、`allowed_types_stale` = 改名/删除导致失效的名称；空授权三列均为空数组、不以 `["*"]` 兜底，未登记窗口 `binding=null`。**前端现阶段只消费 `allowed_types`，stale 名单尚未渲染**（见 §8 诚实清单） |

初始数据：打包时随包携带 `devdata/library.db`（`tools/install.sh`、`tools/package.sh` 均复制，且不再排除 `library.db`）；插件**首次启动**若数据目录（`plugin_data/<插件名>/library.db`）库为空且未引导过（kv 键 `devdata_seeded`），则从 `devdata/` 复制一次并写标记——因此必须走这份引导而不能只靠随包文件；用户清空库后不会被回灌。测试环境（pytest）跳过引导以保持空库基线。
### 5.5 类型层级与拆分提议（2026-12-05）

- **层级原则**：种类（`types`）是最高层级，只由用户手动授予窗口（`targets.allowed_types`）；章节（`chapters`）由插件在导入/重建时按内容自动维护，低于种类。因此种类必须高度概括、边界清楚，否则「授予哪个窗口」无从选择。
- **默认零注入**：新窗口没有 `targets` 行即视为未授权——`TargetBinding.mode` 默认 `off`，`pipeline` 在 `injection.require_binding=true`（默认）下直接返回 skip。注入模式只有 inject / off 两种；历史 `recall_only` 旧行由 `core/modes.py:normalize_mode()` 在读取路径归一为 `off`（fail-closed、不迁移不改历史行），写入路径 400 拒绝。面板/导入/重建/提议生成都**不会**自动创建或改写 binding；`tests/test_pipeline.py` 与 `tests/test_rebuild_split.py` 锁死该语义。
- **拆分提议只建议、不执行**：`core/rebuild_split.py` 纯计算 + 只读库；`core/proposals_store.py` 管 `type_proposals` 表（store.py 已到 400 行上限，DAO 独立成模块，仍只经 LibraryStore 连接/事务读写）；`core/panel_proposals.py` 提供列表/生成/决定三条路由逻辑。只有用户点「创建新类型并迁移」时，`decide(accept)` 才在一个事务里建类型、建「迁移条目」章、搬条目并关闭提议；插件绝不自动采纳。
- **算法参数**：`propose_splits(store, min_entries=24, min_cluster=5, max_proposals=3)`；有向量 → k=2 确定性 k-means（固定种子 `SEED`、≤10 轮），簇质心余弦 < `VEC_COS_MAX=0.62` 且两簇各 ≥ min_cluster；无向量 → 章节级启发式：正文先剔标点与高频虚词，候选章节先过簇内凝聚门槛（`IN_SIM_MIN=0.06`，抽样两两正文 3-gram Jaccard 均值），再过簇间门槛（与最近邻章节的相似度 < `TEXT_SIM_MAX=0.25`，相似度 = 0.8×正文 3-gram + 0.2×标题词面）；剩余部分簇内凝聚一并写进 rationale 供判断；门槛可由配置 `rebuild.split_in_sim_min`（默认 0.06，范围 0.02~0.50）或 generate body 的 `in_sim_min` 覆盖（参数优先），列表与生成接口都回显生效值；名字取小簇章节标题 ≤12 字、说明 ≤60 字；同来源类型 + 同条目集合的 pending 提议去重。
- **面板**：重建页「类型拆分建议」区展示 pending 提议卡片（名字/边界说明/条数与理由/展开条目），点「审阅」展开抽屉：可改名字与边界说明、勾选要迁移的条目、实时显示「迁移后原类型剩 N 条 / 新类型 M 条」，两个按钮「创建新类型并迁移」「忽略这条」。类型页顶部固定一句层级说明，新增种类的边界说明为必填。
- **契约**：`docs/SPEC.md` §8 的路由清单与 `type_proposals` 表结构是本节的权威来源。

## 6. 安全与默认值

### 6.1 fail-closed 写鉴权

- 写路由统一 `\u0040write` 装饰器 → `panel_guard.admin_denial(plugin, req)`：
  1. `req.username` 为空 → **401**（未登录）；
  2. `advanced.panel_user_ids` 为空/未配置 → **403**（默认拒绝，**fail-closed**：宁可写不了，也不默认放行）；
  3. 用户名不在名单 → **403**。
- 只读路由放行，但成功信封 `_meta.weak_auth=true` 明确标记「当前是弱鉴权状态」。写操作通过后 `weak_auth=false`。
- 名单读取兼容列表/逗号/分号；与聊天侧 `admin.user_ids` 无关（面板用 **dashboard 用户名**）。

### 6.2 导入目录白名单

- 只接受 `source.import_dirs` 及其子目录：`allowed_import_dirs` 做 `os.path.realpath`，`within()` 按「分隔符边界」前缀比较（`/foo` 不会误命中 `/foobar`）；不在名单一律 400，并回显允许目录。
- 素材目录 `/Users/xxx/Downloads/示例素材` **只读**：导入路径不写素材，解析失败只报错不修改源文件。

### 6.3 默认值（默认最保守）

| 项 | 默认 | 安全含义 |
|---|---|---|
| `injection.allowed_window_kinds` | `['private']` | 默认只允许私聊；群聊必须显式加 group（防止亲密内容误注入群聊） |
| `injection.require_binding` | true | 只有面板登记过且启用的窗口才注入 |
| `injection.allow_unknown_kind` | false | 窗口 kind 解析失败（陪伴桥不可用 / UMO 约定不一致）一律阻断，仅显式打开才按原逻辑放行 |
| `TargetBinding.mode` | `'off'`（DDL 默认；面板新建也默认 off） | **默认不注入**，必须人工选择 inject；注入模式只有 inject / off（历史 recall_only 读时归一 off、零注入，写入侧 400 拒绝） |
| `injection.enabled` | true（总开关），但上述 binding 门禁仍生效 | 总开关打开 ≠ 会注入 |
| `advanced.panel_user_ids` | `[]` | 未配置 ⇒ 所有写操作 403 |
| `judge.enabled` | true | 关掉则整条流水线 skip（不召回不裁决） |
| `judge.diversity.temperature` / `band` / `chapter_penalty` / `seed` | 0.12 / 0.12 / 0.20 / 0（v73） | 装填前相关性约束发散的强度、概率带、同章惩罚与种子：只影响排序，不改注入概率/阈值/条数；`temperature=0` 关闭随机，`seed=0` 每轮重新随机 |
| `rebuild.auto` | false | 默认不自动重建，手动触发 |
| `retrieval.min_vector_score` | 0.25 | 低分候选丢弃 |
| `rebuild.split_in_sim_min` | 0.06 | 拆分提议的簇内凝聚门槛（0.02~0.50）：越低越容易提议、边界越不可靠 |
| `scene.enabled` | **false**（v68） | 默认不注入场景提示词模板：开启后模型会在思考里写四段标记，可能漏出思维链、干扰语气，仅知情者开启；未自定义模板的老配置由 `core/config_migrate` 自动置 false |
| `scene.strip_body` | false | 默认不剥离回复正文：模型违约写在正文的 [Scenario]/[Anticipation] 或【场景】/【预想】会原样发给用户（仅 `violation_turns` 观测）；开启才应急删四段标记行 |
| `scene.instruction_template` | 默认中文四段固定标记指令（v62，见 docs/SPEC.md §9；仅 `scene.enabled=true` 时注入） | 用户可改的场景/意愿/做法/预想提示词模板（v57 第三段 `[Willingness/Intent]`、v58 第四段 `[Approach]`）；`{turns}` 替换为最近轮数；键缺失回落默认，显式留空=不注入（v64）；不套 system-reminder 标签；v59 起面板设置页可直接编辑（多行 textarea + 恢复默认，默认值由后端下发） |
| `scene.catalog_enabled` / `scene.catalog_max_chars` | true / 4000 | 每轮随场景摘要注入授权种类目录（仅章+节题目与关键词）；独立门控，`scene.enabled` 关闭仍生效；4000 字独立预算，超了截断，不占正文 5000 字 |

- 注入侧硬约束：只操作 `extra_user_content_parts`，只加 `mark_as_temp()` 临时块，只删**含 MARKER 的自有块**；不碰 `req.system_prompt` 与其它插件的 part；异常/超时静默降级。
- 外部陪伴库只读：`sqlite3.connect('file:<path>?mode=ro', uri=True)` + 60s TTL 缓存；加载失败回退最近一次缓存并标 `degraded` 原因。
- 面板 500 只回异常类型与首行消息（正文/堆栈不进响应，trace_id 定位）；日志用简体中文。

## 7. 维护规程（改什么 → 同步什么）

| 改动类型 | 必须同步 | 必须验证 |
|---|---|---|
| 面板路由 / API 请求响应结构 | `docs/SPEC.md` §8、本文件 §5、`docs/ARCHITECTURE.md`「面板契约」、`pages/persona_completion/api.js` | `python3 tools/docmap.py` 刷新 CODE-MAP（路由表自动更新）+ `pytest tests/ -q` |
| core 模块新增/重命名/职责变化 | 本文件 §1、`docs/ARCHITECTURE.md` 分层表、CODE-MAP | `python3 tools/docmap.py` + `--check`（模块表/行数会变） |
| 数据表 / 字段 / ID 规则 / 删除留档 | `docs/SPEC.md` §2/§3、本文件 §2 | `pytest tests/test_store.py` 等 + 刷新 CODE-MAP |
| 配置项新增/默认值变化 | `docs/SPEC.md` §9、`_conf_schema.json`、`README.md` 配置段、本文件 §6 | 面板 `GET/POST /panel/settings` 冒烟 + `pytest tests/ -q` |
| 注入/召回/裁决算法或降级策略 | 本文件 §4、`docs/SPEC.md` §6、CHANGELOG | `pytest tests/test_pipeline.py tests/test_recall.py tests/test_judge.py -q` |
| 导入/重建行为 | 本文件 §3、`docs/SPEC.md` §4/§5、CHANGELOG | `pytest tests/test_importer.py tests/test_rebuild.py -q` |
| 功能/行为变化（用户可见） | `docs/CHANGELOG.md` **追加**新条目（不改旧条目）；`README.md` 对应说明 | `python3 -m pytest tests/ -q` |
| 安全/鉴权/默认值 | 本文件 §6、`docs/SPEC.md` §8/§9、`README.md`「路由与鉴权」 | `pytest tests/test_panel_smoke.py tests/test_panel_frontend_contract.py -q` |
| 任何代码改动（含注释/行数） | `python3 tools/docmap.py` 刷新地图 | `python3 tools/docmap.py --check` 退出码 0；`python3 tools/gate.py` 全 PASS |
| 新增文档 | `docs/README.md` 索引表 + 阅读顺序 | `pytest tests/test_docs_current.py -q` |

**硬规则**：CODE-MAP 地图区（`docmap:begin` 与 `docmap:end` 之间）只能由工具改写，禁止手改；地图区外文字可手改但不要移动标记。

## 8. 未验证 / 未实现（诚实清单）

| # | 项 | 状态 | 证据/说明 |
|---|---|---|---|
| 1 | 重排序（rerank） | **未实现（未接线）** | `main.py::_build_runtime` 构造 `RecallEngine(store, embedder, rewriter=None)` 未传 `reranker`，因此 `retrieval.use_rerank` 实际不生效，`_maybe_rerank` 路径不会被触发 |
| 2 | `retrieval.min_vector_score` / `use_rerank` 配置 | **未生效** | 同上：构造 `RecallEngine` 时未传 `config`，`get_cfg(None,...)` 取代码默认值（`min_vector_score=0.25`） |
| 3 | 宿主 bridge 的 `apiGet/apiPost/ready` 签名与行为 | **已验证（2026-12-05 真机）** | 沙箱 iframe 实测：`ready()` resolve 首帧 context（非 bridge 本身）；`apiGet("panel/bootstrap")` 经宿主 axios 返回 `{types,chapters,settings}`；`tests/test_panel_api_js.py` 用 Node 真跑 `api.js` 锁住「必须真正使用 bridge」 |
| 4 | 陪伴插件扩展 API（`get_private_companion_api`） | **未验证** | `core/identity.py` 会探测该能力，但真实 AstrBot/陪伴插件版本是否暴露、返回结构如何，未在运行环境验证；失败走 sqlite/手工列表降级 |
| 5 | 陪伴 sqlite 的表/字段结构 | **未验证（可能随版本漂移）** | `core/identity.py` 按 recon 报告读取 targets/group_targets/role_bindings 等候选表并逐级降级，未见真实库联调记录 |
| 6 | 决策 provider 的 `DecisionChoiceQuestion/DecisionChoiceAnswer` 实体 | **实体已按 4.30 构造/单测，真实端点未联调** | v31 起裁决改用 choice 题型（`criteria: Mapping[str,str]`、`analysis` 概率分布）；单测用 fake decision service 覆盖问答形态，真实 AstrBot 4.30 Jev 端点未发过请求，字段若漂移会走启发式降级 |
| 7 | FTS5 在宿主内置 SQLite 的可用性 | **未验证** | `core/store.py` 捕获建表失败后切 LIKE 兜底；未确认 AstrBot 打包的 SQLite 是否编译 FTS5 |
| 8 | 重建 k-means / 哈希向量的聚章质量 | **未验证** | 无 embedding 时用稳定哈希向量保证确定性，语义质量未评估；真实 embedding 下聚类效果未做人工评估 |
| 9 | 面板导入是否阻塞事件循环 | **现状（未优化）** | `Importer.scan` 是同步实现，面板请求处理中直接调用；大目录导入可能占用请求线程，未做线程池隔离 |
| 10 | 删除后「一键恢复」 | **未实现** | 数据可恢复（`entry_revisions(reason='delete')` + `kv('batch_delete:<ts>')`），但没有面板/接口入口 |
| 11 | 面板路由数一致性 | **已对齐** | docstring、`_ROUTE_SPEC`（36 条）、CODE-MAP 自动解析结果三者一致，由 `tools/docmap.py --check` 与 `tests/test_panel_frontend_contract.py` 共同看守 |
| 12 | 拆分提议阈值在真实大库上的效果 | **未验证** | 0.62（向量）/ 0.06（簇内凝聚）/ 0.25（簇间）阈值只在构造样本与 devdata 规模上验证；真实陪伴库的误报/漏报率需人工抽查。devdata 实测：20 个章节的簇内凝聚度 0.0014~0.0273 全部低于 0.06 → 启发式在真实初始库上零提议（宁漏报不误报） |
| 14 | 启发式路径对「同文风模板条目」之外的召回 | **未验证** | 真实长文本条目两两 3-gram Jaccard 普遍低于 0.03，0.06 门槛只对高度模板化/近重复条目起效；要覆盖「同主题不同措辞」需接入向量路径 |
| 13 | 拆分审阅抽屉真机交互 | **未验证** | 仅通过 node --check 与前端契约扫描；尚未在 dashboard 沙箱 iframe 内实际点击验证勾选/改名/迁移全流程 |
| 12 | 群聊窗口的身份识别 | **未验证** | 依赖陪伴插件的 group target 数据；`allowed_window_kinds` 默认仅 private，群聊场景未做端到端验证 |
| 15 | 两步 choice 在真实 Jev 端点上的行为 | **未验证** | 本机无宿主实例；只验证了请求序列化（无正文、≤255 option/题、≤16 题、≤1 MiB）与 fake provider 应答路径，真实 choice 题型是否被 Jev 接受、`analysis` 概率分布是否返回未验证 |
| 16 | 真实网络往返下的注入时延 | **未验证** | 单测实测 `duration_ms` 只含本地两步 ask 调度 + 构造（fake provider 立即返回），不含真实 decision provider 的 HTTP/模型耗时；2.5s 预算在真实网络下是否够用需真机测 |
| 17 | noul 是/否题在真实 System One（tokenrhythm）端点的接受度 | **已验证（2026-12-08 直连实测）** | 单值 `noul` 概率 ∈[0,1]、无概率和校验；**单请求题数上限 16**：16 题 200、17 题起 422 `JEV_INVALID_REQUEST`（与 payload 字节数无关，16 题配 11KB 指令仍 200）。故 v71 起按 16 题分片并发；单片失败按 0 容错、全失败回退 choice，不打断主回复 |
| 18 | 相关性约束发散在真实库上的轮换效果 | **未验证** | 单测只锁「只改排序 / 只作用于过阈值候选 / 同 seed 可复现」；真机注入多样性（是否真的换条目、重复率下降多少）未统计，默认参数（band/temperature 0.12、chapter_penalty 0.20）未做 A/B |

| 19 | 推理增强（v74）的实际增益 | **未验证** | 仅为被动读取 reasoning 补 query/state，无标记、fail-open；真实模型下「她这一侧」信息是否提升条目判定贴合度、以及 240/200/120 字上限是否够用，未做真机 A/B 统计 |
## 四层触发词与入库闸门（2026-12-05 新增）

**一条链路**：LLM 蓝图给词 → `_sanitize` 规范化/补足 → `_create_ops` 带词 → `adopt` 单事务 `set_triggers`
→ `triggers` 列 → `get_triggers/trigger_maps` 读回 → 三处消费：面板展示、召回加权、相似归并建议。

- 降级顺序（任一层坏都不阻断主流程）：LLM 不给词 → 机械 fallback 补足并计诊断 → 写库失败/旧库无列 →
  读成 `[]`（`get_triggers` 吞 `sqlite3.Error` 返回 `{}`）→ 触发词整体不可用 → `boost_scores` 返回 `{}`、
  面板 triggers 为空数组。降级次数进诊断/日志，不静默。
- 闸门：`entry_filter.screen` 只判定 `create`/`rewrite`，**不判定** `merge`/`move`/建章/建节，
  避免误伤既有短文本合并用例；拒收按原因码计数进 `adopt()["diagnostics"]["entry_filter"]`。
- 归并建议只进诊断与审阅页，不改变 op 集合；是否合并由用户决定。

**未验证 / 未实现（诚实清单，追加）**
- 真实 LLM 蓝图能否稳定产出三层 triggers：本机无宿主实例，只在构造样本（fake chat）上验证；
  真实模型可能大量走 fallback，fallback 词表质量未做人工评估。
- `OVERLAP_THRESHOLD=0.5` 的归并建议误报/漏报率未在真实大库上评估（构造样本需 3/3 词重叠才触发）。
- `boost_scores` 的层权重（1.0/0.6/0.4/0.3）未与真实召回排序做 A/B：2026-12-05 已接线（见下条），
  但权重只证明「命中者分数更高」，未在真实库上评估排序收益。
- **召回加权已接线（2026-12-05 收口）**：`core/recall.py:_lexical_recall` 调用
  `boost_scores(self.store, query, entries)`，把归一后的四层权重加到 bigram 关键词分数并 `min(1.0, …)` 封顶；
  `entries` 是 `_eligible_entries` 按窗口授权过滤后的条目，**候选池不因加权扩大**，跨窗口隔离不变。
  测试：`tests/test_recall.py::test_trigger_boost_raises_lexical_score` /
  `::test_trigger_boost_does_not_widen_window_pool`。
- **面板授权三字段**：`allowed_types/allowed_type_names/allowed_types_stale` 已进只读载荷并有契约测试，
  但前端（`views/targets.js`，本次不在写域）尚未展示 stale 提示；真实 dashboard 沙箱内未逐窗口点击核对。
- 面板四层触发词只做 JS 语法校验 + 载荷单测，未在 dashboard 真机逐层点击核对渲染样式。

## 附录 · provider 用户可选配（2026-12-05）

- 四类用途（判定 / 改写 / 嵌入 / 重排）的 provider 均可在面板或插件配置页选择；来源顺序统一为「配置 id → 与宿主实时列表比对命中 → 静默回落第一个可用项」。
- 比对实时列表再命中，是为了绕开 `context.get_provider_by_id` 对失效 id 的 "provider not found" warning；未命中直接回落，不调用它。
- 改写通道额外支持模型覆盖：`tidy.chat_model` 非空时用 `_ChatModelOverride` 包装 provider，把 `text_chat(model=None)` 替换为配置模型；其余三类只选 provider，模型由 provider 自身决定。
- 重排序已真接线：`main.py:_build_runtime` 用 `core/recall.py:make_reranker` 取 `provider_manager.rerank_provider_insts` 注入 `RecallEngine(reranker=...)`；无 provider 返回 None。
- 面板：设置页「语义整理（改写）」组含 Provider 下拉 + 模型覆盖输入，下拉选项显示各 provider 默认模型名；写操作 403（fail-closed）文案原样展示，不静默失败。
- 诊断：`GET panel/tidy/diagnostics.providers` 回显 `chat_provider_source`/回落原因/生效模型；`GET panel/bootstrap.providers` 四类均为 `{id,name,model}`。

## 提示词三件套与第一人称过滤（2026-12-05 新增）
- 真源：数据目录 prompts/{tidy_system,maintain_system,content_norms}.md；随包 prompts/ 只是默认模板，seed 一次不覆盖。
- 共享内容规范由 {{content_norms}} 注入两套提示词，避免第一人称等规则两份副本漂移。
- 时间戳双向同步：kv prompt_meta:<name> 与磁盘 header（缺失退回 mtime）比较，较新者为准；相等且 sha 相同为 no-op。
- 面板保存乐观锁：请求带 base_updated_at，磁盘已更新返回 409 + 双方时间戳 + 当前 sha256。
- 第一人称过滤：core/tidy_first_person.py 做确定性检测（引号内对白白名单）与改写调度；改写过 fact_grounded + first_person_ok 双校验，不过保留原文；诊断字段 first_person_* 记录改写/拒收/原因/字符增减/样例。
- 候选经验/技巧只登记在 kv prompt_candidates:<name>，用户采纳后才追加进对应章节（同一 save 通道 + 时间戳）。
- 面板候选卡（v60）：`<details class="rec">` 折叠，summary = 种类 + clip(60) 摘要 + 「N 字」+ 时间；展开区显示全文（esc + pre-wrap）与「编辑」——编辑用 `document.createElement('textarea')`（rows=4、`.value` 赋值、保留换行），「保存并采纳」把文本放进 adopt 请求的可选 `text`（服务端扁平化）；每条一个 `.cand-err` 红字容器写失败原因（textContent，不弹窗）。正文 textarea 带 dirty 标记：切换 tab、采纳成功后的 render 均不覆盖未保存的正文，只提示「重新读取」；`window.confirm` 仍为 0。
- 未验证：真实 AstrBot 宿主下三 provider 的端到端行为未在本机跑通（无对外网络/宿主实例），按现有单测与门禁验收。

## 出库 CoT 调用链与 llm_cache 回退链

调用链（注入侧，同步等待但有总超时）：

```
core/pipeline.InjectionPipeline._run
  → recall.recall(...) / judge.decide(...) / _apply_permission(...)
  → cot_render.apply_to_selected(selected, candidates, config, provider_getter, get_entry)   # 一行调用
       → configured(config)：injection.cot_format / cot_mode
       → 逐条 render_async(entry, text, config, provider)
            ├─ template：render_template(text)（毫秒、零 LLM，库内正文不动）
            └─ llm_cache：_llm(entry, text, config, provider)
                 ├─ 命中 _CACHE[entry_id:sha16] → 直接返回（cache_hit）
                 └─ chat_text(provider, …) with wait_for(cot_llm_timeout) → 校验「有步骤行且长度合理」
                      ├─ 成功 → 写缓存、返回渲染文本
                      └─ 超时/异常/格式不合规 → 回退原文，reason=llm_failed（不抛出）
       → (rendered, diag)：cot_formatted/cot_steps/cot_ms/cot_fallback/cot_reasons
  → _build_block(selected, candidates, rendered)：仅替换块内展示文本，不写库
```

provider 解析：`main._cot_provider` → `import_tidy.resolve_chat_provider(context, config)`
（`context.get_all_providers()` 活体枚举 + `tidy.chat_provider_id` 命中 + 静默回落第一个有 `text_chat` 的 provider）。
template 模式完全不调用 provider_getter（零 LLM、零 provider 枚举）。llm_cache 无 provider 时 `diag.mode` 回落 `template`。

## 注入判定事件与日志链

```
core/pipeline.InjectionPipeline._run（所有返回分支：skip / ok / 超时 / 异常）
  → _record_turn(umo, ctx, candidates, result, status, cot_diag)
       → injection_log.record_decision(...)（先记录，不受 injection.log_turns 开关影响）
            ├─ 写进程内 deque(maxlen=50)
            └─ INFO 一行：[persona_completion] inject=… reason=… umo=… …（不写用户原文/注入正文）
       → store.record_turn(record)（原有 turn_logs，受 injection.log_turns 控制）
```

诊断：`GET /panel/diagnostics` 的 `injection_log` = `injection_log.recent(50)`，诊断页「最近注入记录」直接渲染。
原因码映射在 `injection_log._reason_code`：status=timeout/error 直接返回同名码；skip 分支按 reason 文案区分
`no_grant / window_not_allowed / judge_disabled`；ok 分支按 candidates/selected/injected 区分
`injected / no_hit / no_grant（无授权种类）/ type_not_allowed / judged_irrelevant`；
历史 recall_only 归一 off 后落 skip 分支的 `no_grant`，不再产出 `recall_only`。

## 素材登记与溯源替换（v26 设计）

### 为什么用 realpath + sha256 双键

- `realpath` 是「这是哪个文件」的身份：父/子白名单目录重复配置、符号链接、`~/` 与相对路径写法，都要归成一行，否则同一素材会被反复当成新素材。
- `sha256` 是「内容变没变」的身份：只按路径记，内容改了会判「未变」；只按内容记，判不出「同一路径被改写」（会误判成新素材或重复）。
- 组合起来才是完整语义：**路径定身份、sha 定版本**，`(realpath, old_sha256)` 才是可精确删除的旧内容锚点。
- 条目侧的 `source_realpath/source_sha256` 是同一对键的投影：删除条件与写入条件同构，才能「删的正好是该素材的旧内容、不多删一条」；空串（历史条目）天然不匹配任何键值，于是兼容被写成数据判断而不是分支判断。

### 为什么采纳后才写登记表

- 若扫描/预览就写，一次「只是看看」会把未落库的素材登记成 imported，台账与条目不再一致：下次扫描判 unchanged ⇒ 永远不落库的幽灵素材。
- 运行时入口（面板 `panel/import`、启动自动导入）都只产方案：`Importer.scan` 在面板里只以 `dry_run=True` 调用，`_auto_import_plan` 走 `import_tidy.semantic_import`。机械 `Importer.scan(dry_run=False)` 同样「落库后才提交台账」，但它不在运行时入口上（仅开发/初始库构建与测试使用），因此「采纳后才写」在运行时成立。
- 预览与采纳是两次独立点击，中间可能被丢弃或替换方案；计划必须随方案走——计划存 `kv('import_sources_plan:<proposal_id>')`，台账只在 `adopt` 的同一事务提交。于是「dry-run 零写入」可在数据层验证（types/entries/import_sources 行数不变），不靠代码自觉。
- 全量重建把**本次消费的全部素材**写进计划（含 unchanged/duplicates/missing/errors），否则素材清单会随 id 变化断裂（老素材消失）。

### 为什么替换必须在单事务

- 修改素材的语义是「旧内容失效 + 新内容生效」，中间态是**旧内容仍可被召回注入**的错误状态：删旧与写新分两个事务，第二步失败就留下「条目已删、内容未入」的空洞；先写后删则失败后旧内容继续污染注入库。
- `adopt` 的外层 `store.transaction()` 把 `apply_sources`（删旧，含向量/FTS/修订留档）与 `commit_sources`（补溯源/补种类/写台账/标 missing）包在一起：任一步异常整体回滚，台账与条目同时回到采纳前。`apply_sources` 内部再套可嵌套事务，在独立调用路径（`Importer.scan` 直连落库）里同样原子。
- 删除走 `store.delete_entries` 而非裸 SQL：批次快照进 `kv('batch_delete:<ts>')`、旧正文进 `entry_revisions(reason='delete')`，误删仍可人工恢复。

### 面板两处数据的来源（不新增路由）

- 「将跳过 N」：预览响应的计划计数 `summary_of`（total/imported/modified/unchanged/duplicate/root_files/missing/read_errors）。
- 「已导入素材」：`panel_view(store, 100)` 的截断列表（rel/type_name/chars/status/last_imported_at/entry_count）+ total + missing。
- 两者都挂在**既有路由的附加字段**：`POST panel/import` 的 `data.sources`、`GET panel/bootstrap` 的 `data.import_sources`；`views/import.js` 直接消费，面板路由总数不变（`tools/docmap.py` 以 `MIN_ROUTES=36` 校验）。

## 失败可见性（2026-12-05）

全量重建把「解析 → Jev 语义裁决 → LLM 蓝图 → 机械降级」的每个失败点都转成用户可见状态：后端 `run_full` 限时 300s，异常/超时/降级写 kv `last_tidy_health` 并回统一错误信封或 degraded 字段；前端 full.js/tidy.js/diagnostics.js 分别渲染错误横幅、Jev 降级横幅、上次失败原因，loading 一律在 finally 清除。修正「失败只进日志、界面永远在等」的旧行为。


## 入库质量（生成侧）闸门（2026-12-05）

- **元话语闸门**：`core/entry_filter.screen` 新增 `meta_discourse` 原因码，词表 `META_DISCOURSE_WORDS`（教材/学习目标/训练目标/本节你将学到/练习/本章小结/结语/参考资料/目录/更新日志/首先我们/接下来/训练总纲/学习路径/使用边界/免责声明 等）；命中即拒收，计入 `diagnostics.entry_filter.reasons.meta_discourse`；`configure()` 可运行期整体替换词表（`words()` 读回）。
- **章级闸门**：`CHAPTER_BLOCK_WORDS`（总纲/前言/序/目录/说明/导论/免责/使用边界/学习路径/训练总纲/概述）；单字词（序）只按整名/前缀匹配，避免误伤「秩序」类章名。`tidy_blueprint._sanitize` 在蓝图清洗阶段整章丢弃（`chapters_rejected/rejected_chapter_titles` 进诊断与 `[tidy]` 日志行）；`tidy_apply.adopt` 先对 `create_chapter` 标题建被拒章集合，再拒收引用该章的所有 op（`chapter_rejected:<词>`），并同时守住 `_create` 的补建章兜底，杜绝「章被拒、条目另起章」。
- **人称改写校验**：`entry_filter.person_ok(text, source)` 做确定性硬校验（引号白名单；主体须有「我」；引号外不残留 女方/男方/她；不残留 AI/模型/本助手；原文有 用户/你/男方 时成品须有 你/他/对方 承接）；`tidy_blueprint` 对 `accepted_rewrite_ops` 与第一人称改写 op 统一过滤，不合格拒收保留原文，计 `person_rejected/person_reasons`。
- **诊断链路**：`blueprint_plan` 与 `adopt` 返回的 `diagnostics` 新字段经 `import_tidy` 合并、`rebuild_full` 落 kv `last_tidy_health`、面板 `GET panel/tidy/diagnostics` 原样下发（路由数不变，仍 36 条）；`[tidy]` 日志行新增 `chapters_rejected/person_rejected`。
- **提示词**：`prompts/content_norms.md` 重写为人称口径/改写规则/元话语闸门/章级结构闸门/内容底线/有效信息闸门（A1–A8）；`tidy_system.md`、`maintain_system.md` 去掉与实现矛盾的旧口径（「他→我、她→我」等），补人称口径与两道闸门。
- **提示词时间戳**：`core/prompt_store.effective` 新增「插件默认更新」分支——用户从未编辑（正文 sha 仍等于播种基线）且随包默认模板变新时，自动接管并写新时间戳（source=default）；面板改过的副本不被覆盖。`norms` 关键词新增「女方/元话语」，缺失时面板警告可见。
- **未验证**：真实 AstrBot 宿主 + 真实 LLM 全量重建下元话语/章级/人称三道闸门的拒收比例与误伤率未在真实素材上评估（本机仅构造样本单测）；「练习/训练」类词在行为指导中的误伤风险需用户重建后按诊断计数判断，必要时用 `entry_filter.configure()` 调词表。

## 四层触发词分层评分（v30，2026-12-05）

- **为什么逐层独立**：种类/章/节/条目是同一库的四个粒度，各自触发词描述该粒度的语义中心；若把命中词
  跨层合并成一个分数，一个词同时出现在四层会被重复计分，也无法判断「命中发生在哪一层」，就做不了
  「上层命中⇒下层全量候选」。逐层独立后每层分数只由本层词表决定，层间权重相等。
- **为什么不降权**：用户明确要求「每层独立计算匹配概率，不因深度降权」。深度是索引位置，不是相关性先验；
  给内层更高权重等于假设条目词比种类词更可信，会把「种类命中⇒全部条目进候选」压掉。
- **为什么上层命中后下层不过滤**：用户原话「种类命中就必定注入该种类下条目，只需再定章/节/条目」。
  命中层的行是「准入」信号，下属条目全量进候选；更细层分数只参与排序、不参与入选，避免章/节词没命中
  就把种类命中扩散出来的条目筛掉。
- **泛词抑制选型**：静态表归零（人工确认的误触发词，代价可控）；动态 df 只按 1/(1+ln(1+df)) 衰减
  （语料统计会把合法共用词抬成高频，归零会误杀）。阈值 0.5 与 df_ratio 0.6 是启发式默认值。
- **降级**：触发词不可用（trigger_maps 异常/旧库空表）⇒ bundle 返回空扩散，召回完全走原向量/词法路径；
  评分异常不抛到流水线。
- **接线**：`core/recall.py:recall()` 调 `recall_layers.build_layer_bundle` 与 `layer_merge`；
  `core/judge_fallback.recall_source` 输出多标签来源（`layer+vector+fts`，v69 起不再单值掩盖）。单文件 ≤400 行：四层行元数据收集放在
  `core/recall_layers.py`，`core/triggers.py` 只保留归一化、词元权重与层评分公式。

**未验证 / 未实现（v30 诚实清单）**
- 阈值 0.5、df_ratio 0.6、默认泛词表均为启发式默认值；未在真实大库（300+ 条目、真实导入词表）上评估
  命中率/误触发率，也未与真实对话日志做 A/B。
- 「上行命中⇒下层全量候选」使有命中时传给裁决的候选数上界升到 recall_pool（默认 24），裁决 provider
  的问题数随候选线性增长；本机无宿主实例，2.5s 注入预算下的时延未实测。
- 重排序 provider 接线后，重排会覆盖融合分但保留 layer_scores/trigger_hits；重排与分层融合的相对收益未评估。
- 面板逐层展示触发词仍属 v32，本批未改 pages/。
## 两步 choice 裁决与机械思维链（v31，2026-12-05）

**为什么把布尔裁决换成两步 choice**：布尔题一次只能答「这条要不要」，`should_inject` 与 N 个 `cand_<id>` 混在一次 ask 里，既没有「先定种类」的粗粒度，也拿不到可直接用于排序的概率分布。改成两步后：第一步只问「这次落在哪个已授权种类」（option 数量等于授权种类数，天然 ≤255），第二步只问「该种类下哪条最贴近」，候选按章分批压到 255 以内；`DecisionChoiceAnswer.analysis` 的概率分布正好当成多条目排序依据，`choice` 仍只用一次，不违背 choice 题型的单选取值。

**为什么 state/option 里不放正文**：裁决只需要「选哪条」，判断依据是标题/触发词/字数与对话语境，正文放进去会把请求体推向 1 MiB，也把用户私密正文多送一次给 provider。装填阶段才用 `entry_lookup` 读正文拼块。`test_payload_contains_no_entry_body` 对序列化后的真实请求体做子串断言，`test_state_has_no_entry_body` 锁住 state。

**预算迁移为什么用启发式**：AstrBot 先按 `_conf_schema.json` 默认值补齐配置再进插件，插件看到的新键永远存在（=5000），无法区分「用户主动改过该键」与「默认补齐」。旧键 `judge.max_chars` 是用户可能改过的唯一证据，因此只在「新键=默认且旧键≠默认」时采用旧值并标 `budget_source=judge.max_chars(migrated)`；用户一旦在面板改过新键，新键优先。这条口径写进 SPEC §6.3，避免下次再按「缺键」判断。

**为什么机械 CoT 不用 LLM**：用户要求「把选中条目堆积起来，不用 LLM 生成」。`core/cot_mech.py` 只做 章/节标题查目录 + 正文转义 + 预算截断，注入路径 `llm_calls=0`；LLM 只在整理/重建的生成侧使用。测试给 pipeline 挂一个「被调用即抛错」的 provider getter，证明注入路径零文本 provider 依赖。

**装填与硬约束**：概率降序贪心 + 逐条试拼判断预算，保证「种类命中且存在能装下的条目 ⇒ 至少注入 1 条」；全部低于阈值时 `forced_top1`，都装不下时 `should_inject=false` 且 skipped 里有明确原因（over_budget/max_entries/...）。真实库上的「注入率/条数分布」未做 A/B。

**取舍**：v30 遗留的「recall_pool=24 时 2.5s 预算下时延未实测」本轮补了本地实测（见 CHANGELOG v31 条目），但那是 fake provider 的本地调度耗时，不含真实网络往返；真实数字仍待真机。

## 面板四层树与重建进度 UI（v32）

- **注入库四层树**：`views/library.js` 由扁平的 chapters/sections/entries 拼树（章缺节时条目挂「章默认节」）。**每层都渲染本层触发词**：种类读 `GET panel/library` 的 `trigger_maps.types[type_id]`（`_attach_triggers` 只给行挂 triggers，种类触发词走 trigger_maps），章/节/条目读各自行的 `triggers`；chips 独立成行（`.tree-triggers` + `.layer-tag`）与标题分离，空层显示「无（该层未配置触发词）」。计数：种类=章数/条目数，章=节数/条目数/字数，节=条目数/字数，条目=字数；条目若有 `layer_scores`/trigger_hits（v30 候选字段）再显示命中分与命中词。空种类/空章/空节渲染占位文案而非空白。
- **重建进度**：后端把进度写 kv `last_tidy_progress`，在既有 GET `panel/tidy`（及 `panel/tidy/diagnostics` 镜像）响应顶层下发 `progress`；前端不新增路由。`views/full.js` 的 `progressHtml/stepsHtml/barHtml` 渲染四阶段与 done/total/elapsed，运行中 `POLL_MS=2000` 轮询，`phase` 为 done/failed 后停止轮询并按结果渲染（失败展示 progress.error + health 横幅）。
- **空状态语义**：区分「本次未发起重建」（无本次结果：只说明未发起 + 既有待审方案 N 条 + 去整理审阅跳转）与「本次运行产出 0 操作」（保留「方案未生成」失败说明）。v28 的误报根因是把「没有本次结果」当成「方案未生成」；v32 用 `last`（本会话是否已有结果）与 `progress.phase` 分流，初次加载不再出现与库状态不符的失败文案。
- **诊断注入表**：`injectionTableHtml` 把 injection_log 事件按 v31 字段逐列紧凑渲染（列头 title=字段名），外层横向滚动；缺字段显示 —。
- **视图拆分边界**：`views/tidy.js`（视图：列表/动作/空状态/降级横幅）+ `views/tidy/blueprint.js`（纯渲染：诊断/蓝图树/ops，无 DOM 与网络）。蓝图模块放子目录，因为 `views/*.js` 的既有契约断言每个文件都导出默认视图；`views/tidy.js` 保留 `export { renderProposal }` 兼容既有 node 契约测试。
- **未验证**：本机无宿主面板实例，四阶段进度条、2s 轮询停止、空状态跳转均只有「Node 桩真跑纯渲染 + 源码契约」证据，**未真机点击**；与后端 progress 的联调需 v32a 落地后在宿主验证。

## 注入库备份与回滚（v33 设计取舍）

- **一致性快照用 VACUUM INTO，不用裸 copy**：运行库是 WAL 模式且持续可写，文件级 copy 可能拷到半提交页；`VACUUM INTO` 在运行库连接上跑一次读事务，输出单文件（无 -wal/-shm），并顺带压实。快照后把文件 sha256 与最近一份比较做去重。
- **不新建 sqlite 连接**：gate 的「直连 sqlite 仅限 store/identity」保持不动；快照/计数复用运行库 `_conn`，回滚后的只读探测用 `LibraryStore(auto_init=False)` 临时实例，不触发整库迁移。
- **计数从快照文件取，不取实时库**：`ATTACH` 快照文件只读计数（ATTACH 不改写文件内容），manifest 的 counts 与快照内容严格对应，回滚后才能做「四层计数逐项相等」的硬校验。
- **原子替换 + 失败自动还原**：备份文件先复制到运行库同目录的临时文件并 fsync，再 `os.replace`（同文件系统原子）；替换前删除旧 `-wal/-shm`，替换后校验失败则用 `before_restore` 快照走同一替换链路还原。选择「同目录临时文件」而非跨目录，是为了保证 rename 原子性。
- **store 对象原地重开**：回滚时把新 `LibraryStore` 的连接换回原对象（`store.__dict__.update`），保证 pipeline/importer/recall 等所有持有者引用继续有效；重开用 `auto_init=False`，因为回滚源是**同版本**运行库快照，表结构已就绪，避免把结构迁移的历史脏数据问题带进回滚路径（该迁移缺陷已单列为未验证缺口）。
- **保留策略分两类**：只有 auto_import/auto_adopt 参与自动裁剪；manual 与 before_* 是用户意图/安全锚点，永不自动删除。
- **触发点选在写事务之外**：adopt 在事务前备份一次；导入在 `apply_sources`（唯一写入口）前备份一次，`commit_sources` 不重复触发，保证一次操作最多一份自动备份。
- **未做**：面板路由与前端由并行任务负责；本模块只提供后端函数（`create_backup/list_backups/delete_backup/prune_auto/restore_backup`），路由层拿到 store 引用后直接调用。

## 注入库备份面板 UI（v33b 设计取舍）

- **不新增路由**：AstrBot 面板写操作只能走已注册路由，路由数 36 是既有契约（`tests/test_panel_frontend_v32.py` 硬断言）。列表/配置搭既有 `GET panel/diagnostics` 的便车；三个动作复用既有写路由 `POST panel/settings`，靠 body 的 `action` 分发，不带 action 时语义完全不变（设置页保存配置）。
- **备份 UI 放诊断页而非新 tab**：备份是运维/救火动作，用户来诊断页时恰好要看库状态；新增菜单 tab 会破坏既有前端契约（视图数量、导航渲染测试）。诊断页顶部一行显示「自动备份开关 / 保留份数 / 实际目录」，列表一行一份。
- **二次确认做成按钮内两段式**（第一次点变「确认回滚？」/「确认删除？」，第二次点才发请求），不引入依赖、不用 `window.confirm`：回滚会整体替换运行库，误点代价高；同时后端仍强制 `confirm=true`，前端两段式只是体验层，不能绕过服务端。
- **orphan 标识前置**：manifest 有登记但快照文件缺失的项直接显示「快照文件缺失，无法回滚」并隐藏两个操作按钮，避免用户点了才收到 409/404。
- **重建运行中拒绝回滚**：回滚要关连接并替换 `library.db`，与后台重建（持连接写库）冲突；用 `tidy_progress.busy(store)` 判定并回 409 + 可读原因（带当前阶段 message），而不是让两个操作互相踩坏库。
- **自动备份配置渲染**：复用 v31 设置页的 `meta-settings.js` 分组机制（backup 组 enabled/keep_auto/dir），dir 留空显示默认目录提示；实际解析路径由后端 `backup_dir()` 下发，前端不自己拼路径（避免数据目录差异导致提示错误）。
- **未验证**：本机无宿主实例，没有真机点击验证（按钮渲染、二次确认交互、回滚后页面刷新仅为 Node 纯渲染 + 源码契约测试覆盖）；真实 AstrBot 仪表盘桥接下的 POST /panel/settings 行为未实测。

## 整理链路请求瘦身与停滞看门狗（v34 设计取舍）

- **复用注入裁决的纪律**：`core/judge_choice.py` 在 v31 已用「state 只放规范+统计、选项只放短标识、按预算分批、请求体硬闸门」根治注入链路的同类 422；v34 把这套纪律原样搬到整理链路（`core/tidy_payload.py`），tidy.py 只留接线。合并判定确实需要正文，但只需要**该批参与比较的两条**，所以每批带每侧 ≤160 字摘要，而非整库正文。
- **分批两层**：先按题数上限（≤16 题/批）切；再按字符预算（≤24000 字符/批）贪心合并，发车前再用 JSON 字节守卫（≤256 KiB）裁题。这样既覆盖候选对很少时的一次性批量，也覆盖候选对很多/正文很长时的极端批次。
- **为什么把 state 和 instructions 分开**：AstrBot decision provider 的 `state` 是全批共享上下文，一旦塞正文就会随批数重复放大；instructions 天然按题隔离，正文摘要放这里不会跨批复用。历史 117k tokens 的主因正是「整份候选正文当 state」。
- **进度拆子步**：蓝图阶段本身是 for 循环分批调用 chat provider，天然有 done/total；`begin_blueprint` 用与 `blueprint_plan` 相同的候选数与 `tidy.blueprint_batch` 预计算总批数，每批结束回调 `blueprint_hook`。前端契约字段一个没动，只是 done/total 从固定 0/1 变成真实批数。
- **看门狗判据从「总时长」改「停滞」**：v28 的 `asyncio.wait_for(300s)` 会把正常但慢的蓝图（实测 485/547s）当失败杀掉。新实现每 5s 轮询一次进度：`Progress.idle_seconds()` 只在 `begin/update/set_total` 时刷新（与 kv 写节流无关，避免长跑时写库被节流导致误判停滞）；只有连续 240s 无推进才中止，另设 3600s 总硬顶防死循环。
- **未验证**：本机无 AstrBot 宿主实例，未实测真实 Jev 端点下单批请求的 token 数与 422 是否彻底消失（仅用假 provider + 体积估算验证）；真机 485–547s 蓝图重跑未执行，停滞看门狗在真实 provider 下的推进节奏（每批间隔是否可能 >240s）未实测——若单批耗时可能超 240s，需调大 `STALL_SECONDS`。


## 重建进度可见性：detail/updated_ts/心跳/秒级重绘（v36 设计取舍）

- **问题不是「进度条不动」，而是「看不出来在动什么」**：真机 blueprint 阶段 candidates=439 → 11 批、单批 50–80s、整段 913s，旧实现只在每批**结束后**写 done/total，且阶段内写库受 10% 节流；用户看到 done=5 静止数分钟，误判卡死并要求「真的能看到处理了多少、在处理什么」。v36 用两条互补手段解决：后端把「当前具体对象」写进 `detail`，前端把秒数做成与后端轮询解耦的本地走字。
- **批开始回调为何要新模块**：`core/tidy_blueprint.py` 已 399 行（硬上限 400），因此把「批开始/批结束」的回调实现放进新模块 `core/tidy_watch.py`（只依赖 `time`，不 import `tidy_progress`，避免循环）；`tidy_blueprint` 的批循环首行原本已有 `on_batch` 调用，v36 仅把它从 2 参改为 4 参（批序号/总批数/本批大小/候选总数，同一行内完成，行数仍 399），把批开始语义从「只有 done」扩成「第 k/N 批 + 条目区间」。
- **detail 的粒度选择**：parse 每文件、judge 每批、blueprint 每批、persist 每 10%（不逐 op 强制写，439 个 op 逐条写会刷爆 kv 且无信息增量）。写入策略：阶段边界必写 + 10% 节流 + 批开始强制写（`force=True`）。这样真机上 blueprint 的 11 批每批开始都有新 detail，judge/parse 至少每 10% 有，total 里能看到「处理了多少」。
- **「秒数在走」靠 `updated_ts` 而不是「假推进 done」**：`updated_ts` 是最后推进/心跳的 epoch 秒，前端用 `elapsed_ms + min(30s, now - updated_ts)` 外推「已用 mm:ss」，并用 `createMonitor` 以「phase+detail」为键本地计「本步已 Xs」；后端仍每 2s 轮询一次，但界面每秒重绘（`createTicker`），done 不变时数字也在动。外推上限 30s 是为了防本机时钟漂移把时长吹大；`detail` 变化即「本步」重置（本步=当前批/当前文件/当前落库区间）。
- **心跳与停滞看门狗必须解耦**：`Progress.touch()` 刷新 `elapsed_ms/updated_ts` 但**不**刷新 `_last_advance`（`idle_seconds()` 的时钟）。若心跳也刷新停滞时钟，连续无进展永远不会被看门狗中止——这是 v36 最容易写错的地方，测试 `test_touch_heartbeat_rate_limited_and_keeps_stall_clock` 锁死该语义。
- **写库预算**：心跳每 5s tick 一次、≥2s 最小写间隔，913s 级重建约 180 次心跳 + 各阶段子步写入 ≈ 250 次；`MAX_WRITES` 200→600 留余量，同时 `_write(final=True)` 仍不受预算限制（收尾必落库）。测试 `test_heartbeat_writes_bounded_by_budget` 用 `MAX_WRITES=5` 锁「心跳不会导致无界写」。
- **前端拆分边界**：`views/full.js`（386 行）把进度渲染与计时迁到子目录模块 `views/full/progress.js`，full.js 保留挂载/轮询/动作与 `export { fmtDuration, stepsHtml, progressHtml }` 兼容既有 Node 契约测试；子目录模块沿用 `views/tidy/blueprint.js` 的先例——`views/*.js` 每文件导出默认视图的契约只约束视图文件。
- **未验证**：本机无 AstrBot 宿主实例，v36 只有「Node 桩真跑 progress.js（含注入时钟证明秒数本地推进）+ 假 provider 跑真实 `blueprint_plan` 3 批」的证据，**未在真实浏览器/真机面板点击**；真实 chat provider 单批 50–80s 下前端 2s 轮询 + 1s 重绘的实际体感、以及心跳写 sqlite 的实际开销（kv set 每 2s 一次）未实测。

## 入库内容质量硬闸门（v37 设计）

- **为什么放在落库而不是放在提示词**：v29 已把同一批规范写进提示词，真机 391 条里「女方」仍出现 1050 次、「教材」仍残留 21 条 ⇒ 提示词是 soft 约束，必须在 `tidy_apply`/`tidy_blueprint` 落库路径加 hard 闸门，形成「LLM 尽力 + 代码兜底」双保险。
- **归一而非只拒收**：人称是本插件契约的一部分（第一人称主体=我、用户=你），机械替换是确定性且语义安全的；只拒收会让亲密互动类条目大幅流失。归一后仍有残留才拒收，用于兜住替换盲区。
- **合并不拒收章**：近似重复章（如「内射后的腔内感觉 / 腔内余韵」）内容各自有效，合并保留信息；只有上游过程章（素材的编写/培训过程）才整章拒收，因为那不是注入库的结论内容。
- **只影响蓝图路径的同义章合并**：机械降级路径仅在 adopt 阶段拒收上游过程章，不做相似度合并（降级路径本身不是正确路线，用户已裁决机械整理不入候选）。
- **未验证**（诚实缺口）：无真实 chat provider/宿主，真实素材（50 章/391 条）下的拒收率、章合并数、残留归零率均未实测；`rejected_person` 是 fail-closed 兜底，健康运行应为 0。

## 召回回归修复与触发词兜底（v75 设计）

- **为什么不是简单恢复 apply_context**：v74 schema 删除 scene 组后宿主已把 `scene.enabled` 整组删掉，apply_context 内部仍受该键门控（缺键=关闭）。v75 在 scene_digest 抽只读 `stored_extension(store, config, umo)`：只读 window_digests + 原 age/turns_seen 判断，不改写行数据、不发起写事务、不产 marker、不看 scene.enabled，供 query 组装备用；旧 scene_* 模块继续**停接线保留**（不删文件、不重新接入 main.py），清理仍留待后续版本。
- **A 只是过渡止血，不是长期方案**：读侧止损而已——采集自 v74 起已停用（main.py 不再调 `scene_digest.collect`），库内旧 digest 行一旦超过 `max_age_turns` 就自然失效且无新行补充；长期靠 B（bigram 滑窗归一）让长 query 不依赖扩展段也能召回，恢复无标记采集/改写扩展来源列为后续任务。另外「不写库」的准确语义是**不改写任何行数据且不发起写事务**：读侧走 `load_digest(ensure=False)` 只读分支（不建表、不 BEGIN IMMEDIATE），表缺失/任何异常 fail-open 返回空串，`compose_extension` 外层再包一层 try/except 兜住其余异常。
- **为什么 query 扩展放在新模块**：`core/pipeline.py` 已正好 400 行（仓库 AGENTS 上限），改动前先拆出 `core/query_build.py` 承载 `build_ctx/build_query/compose_extension/decorate_query`，pipeline 只保留门禁/预算/裁决/拼块/落库；拆分为纯搬移 + 扩展段优先级，门禁复跑。
- **为什么滑窗归一**：词法路的分数长期被长 query 的整段 idf 和稀释（239~413 字时命中十几 gram 也只有 0.03~0.06 < 0.15），等于永不贡献。滑窗把「query 中某一段与条目主题相近」作为充分信号，短 query 退化为原口径，避免重写整套词法。
- **为什么 forced_top1 加下限**：种类命中的保底设计在候选池塌成 1 条噪声时会把「仅触发词『一样』命中」的条目注入；下限取 `max(0.30, threshold*0.6)`（默认 0.33），既保留高分保底，又让低分轮次 fail-closed 不注入，原因码进 reason 与 turn_logs。**这是行为变更（非纯修复）：低于下限本轮不注入，旧版会强选一条**，真机注入条数需按此新口径观测。
- **未验证**：真机重启后的 query_len/候选池恢复幅度、滑窗阈值与 24/12 窗口参数是否在真实素材上产生误召回，均未复测（本轮只做单测与静态门禁）；reason 文案未在真机日志核对。

## 依赖懒补齐（late binding，v77 设计）

- **时序缺陷（真机取证）**：宿主启动是「先加载插件 → 后加载 provider」。真机 backend.log 13/13 次重启里 `Loading plugin astrbot_plugin_persona_completion` 都比 `provider.manager Loading model openai_embedding(Qwen3-Embedding-0.6B)` 早 76~223ms（最近一次 21:12:54.921 vs 21:12:55.144）。于是 `initialize()` 里同步执行的 `_build_runtime()` 调 `bootstrap.pick_embedding_provider` → `context.get_all_embedding_providers()` 得到**空列表** ⇒ `Embedder(None).available=False` ⇒ `_embedder=None`；同一时序 `make_reranker()` 也拿到 None。两处都是**构造时一次性固化**，而 `_build_runtime` 有 `if self.injector is not None: return` 短路，重启后永不重建 ⇒ 每轮 `core/recall.py` 判 `no_embedder`（`recall_skip:no_embedder` 逐轮写进 turn_logs.reason），rerank 全程关闭。库内 660 条向量是 importer/rebuild 走 `_make_embedder()` 重试成功的，说明 provider 本身完全正常。
- **为什么必须放在首次请求补齐，而不是启动时重试**：provider 由宿主**异步加载**，插件 `initialize()` 返回时无法知道宿主何时装完；在插件侧 sleep/轮询会阻塞启动且时序仍不可保证。请求到达时 provider 一定已加载完（否则本轮本来也用不上），此时补齐是唯一确定的时机。
- **实现（`main.py:_ensure_live_deps`）**：`on_llm_request` 在 injector 就绪之后、真正注入之前调用一次：① `recall.embedder is None` ⇒ 清空 `self._embedder`（`_make_embedder` 对 None 不缓存，清空是显式重申）并重试，非 None 才写回 `recall.embedder`；② `recall.reranker is None` ⇒ `recall.make_reranker(context, config)` 重试，非 None 才写回。**只在缺失时枚举 provider**；补齐成功后每轮只做两次 `getattr` 判断，零 provider 枚举、零额外 `await`、零库写。
- **fail-open**：两段各自 try/except，补齐失败只 warning、不改本轮流程；注入照旧走词法召回 / 不重排。无 embedding provider 时 `pick_embedding_provider` 静默返回 None（不刷日志），只有枚举异常才记 warning。
- **遗留（未做）**：`embed_warm.start_for_plugin` 在 `_build_runtime` 里同样拿到 None，只写一条 kv「no_embedder」即返回，**不会在后续补齐后自动重启**；`EmbedWarmer._refresh_embedder` 只在已有预热任务运行中每批触发，任务没起来就无从触发。故本轮**未改** embed_warm：补齐只保证注入侧向量召回/重排生效，缺向量条目的后台预热仍需等下次启动（或面板手动预热）——记为遗留，不在注入热路径上追加启动逻辑。
- **验证边界**：单测 `tests/test_lazy_deps.py` 锁死「启动期空列表 ⇒ embedder 为 None」「晚注册 provider ⇒ 补齐且 available」「成功后不再枚举」「reranker 同样补齐」「补齐后 turn_logs.reason 无 recall_skip:no_embedder」；**未在真机复测**重启后 backend.log 的 provider 枚举时机与 660 条向量的实际召回命中（本轮禁止同步真机/重启）。

## v78 阈值标定：judge 超时与单条入选阈值（证据优先，2026-12-08）

- **为什么要标定**：v77 让向量召回 + rerank 首次真机生效后，暴露两个遗留：judge 阶段 0.8s 预算偶发超时（真机 21:50:58 整轮降级、0 注入），以及 noul 单条概率整体落到 0.24~0.50、`entry_threshold=0.55` 使正常轮无一过阈、只能靠 forced_top1 且多数轮只注 1 条。
- **判官墙钟模型**：`core/judge_entry.noul_entry_step` 对每个候选发一道布尔题，按宿主单请求 16 题硬上限分片，`asyncio.gather` 并发提交（`core/judge_entry.py::ask_chunks`）。24 候选 = 16+8 两片并发，墙钟取较长片而非两片之和；但两片共享同一后端，尾部长请求更容易顶满预算。16 候选 = 恰好 1 片，是「单请求 + 单分片」的最省组合。
- **A 设计取舍**：judge 上限 0.8→1.2，recall_pool 12→16（真实配置 24→16）。不抬总超时 2.5s：`StageBudget` 已按 0.9×总超时把超出的阶段额度重新分配，v72 起裁决优先，judge 可拿满 1.2s、recall 让出到 0.68s；召回实耗在真机为百毫秒级，0.68s 仍足够。替代方案（未采用）：抬 `injection.timeout_seconds` 到 3.4s 让各阶段上限之和直接落进 0.9×总预算——但这违背「不靠抬总超时换裁决时间」的既有设计。
- **B 语义边界**：noul 概率是判官对「这条贴合当前语境」判真的概率（宿主 `DecisionBooleanQuestion` 的单值 probability），不是压缩/相对分数。故 0.24 轮次应判为不注入；`entry_threshold` 只从 0.55 降到 0.45，把「多数倾向贴合」的 0.46~0.49 区间放进来，forced_top1 下限公式保持 `max(0.30, threshold*0.6)`（0.45 ⇒ 0.30），不把下限压到 0.22 去强选 0.24。
- **C 未修（遗留）**：`core/judge.py::SOURCE_THRESHOLDS` 的 rerank 档 0.55 与 v77 rerank relevance 实际量纲（真机 0.001~0.002）不匹配，judge 超时降级时 24 条全部落空。本轮只调 A/B，未改分档阈值；下一步需以 v77 后的真机 rerank 分数分布重新标定（建议先采 30 轮 relevance 分布再定档）。
- **可测性**：默认值三处（schema / `SETTING_DEFAULTS` / 面板 meta）由既有 `test_panel_scene_settings` 与新增 `test_v78_calibration_defaults_single_shard` 双向锁死；行为由 forced_top1 边界、[0.46,0.49,0.24] 装填、16/17 分片三个用例锁死。

