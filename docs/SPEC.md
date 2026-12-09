# SPEC · 我来教你怎样开口（AstrBot 插件）— 冻结接口契约 v1

> 本文件是实现的唯一契约。实现者只改自己名下的文件；跨文件接口以本文件为准。
> 环境：AstrBot 4.30.0，核心源码 `<AstrBot安装目录>/backend/app/astrbot`，
> 解释器 `<AstrBot安装目录>/backend/python/bin/python3`，插件目录 `~/.astrbot/data/plugins/`。
> 侦察报告（必读，按需 grep，不要整读）：`内部侦察记录

## 0. 硬约束（违反即返工）
1. 素材 `/Users/xxx/Downloads/示例素材` 只读：不改写、不删减、不净化；导入必须无损（覆盖校验：所有 entry 文本 + 教材外壳行按原顺序拼回 == 原文）。
2. 只使用 AstrBot 已启用 provider（decision/embedding/rerank），不新增模型依赖、不联网下载模型。无 provider 时必须降级（FTS/关键词 + 启发式）并标记 degraded，绝不抛错打断主回复。
3. 注入只走 `req.extra_user_content_parts` 的 `TextPart(...).mark_as_temp()`，**禁止改 req.system_prompt**；只删自己标记的 part，不碰别人的。
4. 与陪伴/记忆/生活插件联动：身份与窗口从陪伴插件读（只读 sqlite + 实例探测，二者均为非对方公开契约的 best-effort，失败降级；v65 审计 P1-4 见 内部审计报告），不重复注入人格/记忆。
5. 代码规范参考生活插件（见 recon/life.md 附录 A.7）：单文件 ≤400 行、函数 ≤60 行、嵌套 ≤4 层；模块只按层单向依赖（core → storage/adapters，pages/ 只通过 API）；禁用命名 `legacy/old/v2/copy/tmp/backup/test1/_bak`；同一能力只保留一套实现；外部 sqlite 一律 `mode=ro` + TTL 缓存 + degraded 原因。
6. 语言：代码注释、日志、UI、文档用简体中文；标识符英文。

## 1. 目录布局（最终形状）
```
astrbot_plugin_persona_completion/
  main.py                     # 插件入口：注册钩子/指令/Web API/启动自检
  metadata.yaml               # name/display_name=我来教你怎样开口/version/desc/author
  _conf_schema.json           # 配置（见 §7）
  requirements.txt            # 空（无第三方依赖，numpy 可选）
  README.md                   # 安装/配置/面板/算法说明
  docs/SPEC.md  docs/ARCHITECTURE.md  docs/STANDARDS.md
  core/__init__.py constants.py models.py store.py
  core/importer.py rebuild.py recall.py judge.py pipeline.py
  core/identity.py injection.py panel_api.py
  pages/persona_completion/index.html app.js style.css
  tests/ (conftest.py test_store.py test_importer.py test_rebuild.py test_recall.py test_judge.py test_injection.py test_identity.py test_panel_smoke.py)
  tools/gate.py build_initial_library.py install.sh
```

## 2. 数据模型（core/models.py，dataclass，全部 frozen=False 便于序列化）
- `Entry`: entry_id:str, type_id:str, chapter_id:str, title:str, text:str, summary:str, tags:list[str], role:str('body'|'shell'|'meta'), source_file:str, source_heading:str, source_start:int, source_end:int, content_hash:str, status:str('active'|'archived'), canonical_of:str(''), created_at:str, updated_at:str
- `Chapter`: chapter_id, type_id, title, summary, order:int, entry_count:int=0, char_count:int=0
- `PromptType`: type_id, name, description, order, enabled:bool
- `WindowInfo`: umo:str, platform:str, kind:str('private'|'group'), native_id:str, label:str, nick:str, persona_id:str, source:str('companion_sqlite'|'companion_api'|'manual'), degraded:bool=False
- `TargetBinding`: umo, enabled:bool, mode:str('off'|'inject')（历史 recall_only 读时归一 off，见 §6）, allowed_types:list[str]（type_id 展示用）, allowed_type_names:list[str]|None（名称快照，判定锚；None=未记录旧对象）, note:str, updated_at
- `RecallCandidate`: entry_id, score:float, source:str('vector'|'fts'|'rerank'), title, summary, type_id, chapter_id
- `JudgeDecision`: should_inject:bool, selected:list[str], confidences:dict[str,float], overall:float, reason:str, degraded:bool, provider:str
- `PipelineResult`: injected:list[str], block:str, recall_source:str, judge:JudgeDecision|None, latency_ms:int, degraded:bool, reason:str
- `RebuildMetrics`: imbalance, overlap, fragmentation, duplicate, growth, score:float, hard_triggers:list[str], per_chapter:list[dict]
ID 规则：type_id ∈ {'intimate','language'} 可扩展；chapter_id=`{type}-{slug}`；entry_id=`{type}-{chapter_slug}-{seq:04d}`，导入时若冲突则重新分配但**已有 entry_id 永不改变**；content_hash=sha256(规范化文本)。
- 历史列：SQLite 的 `entries.boundary_level` 与 `targets.max_boundary_level` 仍保留（旧库兼容），但 dataclass 与运行期代码都不再读写（tests/test_sections.py 断言字段不存在）。

## 3. 存储（core/store.py，SQLite，`LibraryStore`）
表：types, chapters, entries, entry_vectors(entry_id,model,dim,vector_blob,updated_at), entry_revisions(rev_id,entry_id,text,reason,created_at), import_runs, rebuild_history, targets, turn_logs, kv。
- v66 起 `turn_logs` 列：既有 log_id/umo/kind/query/injected/reason/latency_ms/degraded/created_at + **status/candidate_ids/recall_source/should_inject/overall/confidences/selected/block_chars**（JSON 列存文本；老库由 `core/store_sections.migrate_turn_columns` 幂等 ALTER 补列，不重建表；`ts` 与 created_at 语义重叠，只落 created_at）。
公开 API（其他模块只准用这些）：
- `__init__(db_path: str)`, `init_schema()`, `close()`
- `list_types()`, `ensure_type(type_id,name,description,order)`, `update_type(...)`
- `list_chapters(type_id=None)`, `get_chapter(id)`, `create_chapter(type_id,title,summary='',order=0)`, `update_chapter(id,**kw)`, `delete_chapter(id)`
- `list_entries(type_id=None,chapter_id=None,keyword=None,status='active',limit=None,offset=0)`, `get_entry(id)`, `create_entry(Entry)`, `update_entry(id,**kw)`（自动写 entry_revisions）, `delete_entries(ids:list[str])->int`, `bulk_update_chapter(ids,chapter_id)`
- `set_entry_embedding(entry_id,model,vector)`, `get_entry_embeddings(model)->dict[str,list[float]]`
- `record_import_run(run:dict)`, `list_import_runs(limit)`, `record_rebuild(metrics:dict,result:dict)`, `list_rebuilds(limit)`
- `list_targets()`, `get_target(umo)`, `upsert_target(TargetBinding)`, `delete_target(umo)`, `snap_grant_names(ids)`（写授权时按当前 types 快照名称）, `resolve_grant(binding) -> {type_ids, stale_names, wildcard, recorded}`（按名称 fail-closed 解析；名称失效零注入）
- **种类授权解析口径（2026-12-05 收口：存什么 / 判什么 / 返回什么）**：
  - **存**：`targets.allowed_types` 存用户提交的 type_id（展示与兼容用）；`targets.allowed_type_names` 存服务端按当前 `types` 表写入的名称快照（`upsert_target` 服务端写入，不信任前端；判定锚）。
  - **判**：`resolve_grant(binding)` 按**名称**在当前 `types` 表解析生效 type_id；名称改名/删除 ⇒ 该授予失效并给 `stale_names`（运行时零注入、`reason=grant_stale_name`）；旧库无名称快照（`None`）= 未记录、判零授予；`"*"` 仅用户显式选择时存在。
  - **返回**：只读载荷 `GET panel/windows` 的 `data.items[].binding`（以及写响应 `POST panel/targets`）在既有字段上**追加**三个字段，字段名与既有语义不变、不新增路由：
    `allowed_types` = 解析后的生效 type_id 列表（前端筛选用，语义同旧字段）；`allowed_type_names` = 名称快照列表；`allowed_types_stale` = 因改名/不存在而失效的名称列表。
    已登记但空授权 ⇒ 列表均为 `[]`，**不得**以 `["*"]` 兜底；未登记窗口 `binding=null`（前端按「未绑定」渲染，不伪造空绑定对象）。
- `record_turn(dict)`, `list_turns(limit)`, `get_kv(key,default=None)`, `set_kv(key,value)`
- `stats(type_id=None)->dict`（types/chapters/entries/chars/待整理数）
SQLite 连接 `check_same_thread=False` + 写锁（threading.Lock）；所有写操作用 contextmanager `transaction()`；FTS5 不可用时用 `LIKE` 兜底（不得因建表失败崩溃）。

## 4. 导入（core/importer.py）
`ImportResult`: scanned_files, parsed_entries, added, merged, skipped_dup, skipped_shell, new_chapters, errors:list[str], rebuild_score:float, report:dict
`class Importer: __init__(store, config, embedder=None); def scan(self, dirs:list[str], dry_run=False, default_type='') -> ImportResult`（同步，供后台线程/面板调用）；`def parse_file(path, type_hint='')->list[Entry]`。
规则：
1. 递归扫 `.md/.txt`；按 `#/##/###` 标题、`**【…】**` 粗体小节切段；切 entry 不跨 H2，目标 600 字符、上限 900，按段落→句子→表格行切分，**保证文本无损**。
2. 教材外壳（如「本教材讲解…」「*教材完*」）role='shell' 保留入库、默认不参与注入召回。
3. 类型：**首层目录名决定种类**。只有位于子文件夹内的素材才导入；种类名 = 文件相对白名单根的首个目录分量。直接散落在白名单根目录下的文件没有种类可属，**一律跳过**并计入 `skipped_root_files`。`default_type` 为空（不指定）⇒ 每个文件按自己的首层目录名分流；非空 ⇒ 整批文件都归该种类（名称按 `types.name` **精确匹配**复用，旧配置里的 type_id 也兼容）。未命中则自动新建种类：`type_id` 由名称规范化生成且同名称稳定复现、enabled=1、description 留空、sort_order=现有最大值+10、triggers='[]'。新建种类**不写 targets、不写 "*"** ⇒ 零授权零注入（fail-closed）。
7. 扫描去重：`dirs` 内按 `os.path.realpath` **跨目录去重**；同一内容（文件 sha256）在一次导入内**只入一份**，跨目录/跨白名单 root 亦然，诊断 `skipped_duplicate_content` 给清单（`file` + `same_as` 首份路径）。`rel` 取首个命中 root（种类判定稳定）。结果 `report` 给种类诊断 `types_created`（本轮实际新建的名称列表）、`types_resolved`（名称→type_id 映射）与跳过诊断 `skipped_root_files`/`skipped_duplicate_content`；同一素材重复导入第二次 `types_created` 为空。
4. 章节映射：先按配置/内置映射表（recon/materials.md §2 的 20 章）按标题关键词匹配 → 未命中用 embedding 最近的章 centroid（无 embedding 用 bigram Jaccard）→ 仍不中则 chapter_id=`{type}-inbox`（待整理）。
5. 去重：content_hash 完全相同 → skipped_dup；规范化后 bigram Jaccard≥0.92 且新文本是子集 → skipped_dup；近似但新增信息 → **合并细化**：把新增段落追加到已有 entry.text 末尾（`\n\n` 分隔），原文不改写不删除，写 entry_revisions 记录 reason='refine:{file}#{heading}'。
6. 每次扫描写 import_runs；更新 kv('dup_char_ratio') 供重建评分。

## 5. 重建需求度与重建（core/rebuild.py）
`class RebuildEngine(store, embedder=None)`:
- `compute_score(type_id)->RebuildMetrics`：
  I（章节规模失衡）=1 - H/log(n)，H=-Σp·ln p，p=章字符占比；无章或 n<=1 → 0
  O（主题重叠）=章节 centroid 两两 cosine 的均值截断到 [0,1]：O=clamp(mean_cos/0.75)；无向量用字符 bigram Jaccard 代替
  F（碎片化）=1 - 长度在[150,900]的 active entry 占比；再加 0.5*min(1, 章条目数变异系数/1.5)，截断 [0,1]
  D（重复）=kv('dup_char_ratio',0)
  G（增量）=min(1, 上次重建以来新增字符/ max(总字符*0.25, 500))
  score = 100*(0.25I+0.30O+0.20F+0.15D+0.10G)，硬触发（单章字符占比>0.35、max_cos>0.55、entry>900 字符占比>0.15）各 +8 分上限 100，并写入 hard_triggers
- `need_rebuild(type_id, threshold)->bool`；`auto_rebuild_if_needed(type_id, threshold, auto)`
- 【2026-12-05 反转】「重建全确定性、不调用 LLM 改写」的旧约定作废：core/tidy.py 语义整理会在用户确认后调用 AstrBot decision provider 做分批布尔裁决（provider 只有选择/布尔/打分，没有自由文本生成，因此语义部分只做合并重复与结构裁决，不改写措辞；**2026-12-05 升级**：语义整理改为「Jev 判定 + LLM 改写」两步互补——Jev（decision）分批判定合并/名称/拆节（带超时，单批失败不阻塞），LLM（chat）产出结构蓝图（种类→章→节→条目归属与顺序）与润色改写；章/节的数量与名称由蓝图决定，素材标题只作内容线索；改写经「数字子集 + 原文 3-gram 覆盖率」校验，不通过拒收。无 chat provider 时降级为「只判定不改写」的布尔合并路径，并在 tidy.degrade_reason 写明）。无 provider 或失败时自动降级机械路径，并在报告 summary.note 与 summary.tidy.degrade_reason 写明。整理方案先存 tidy_proposals(pending)，用户确认后才单事务落库；merge/rewrite 前正文自动写 entry_revisions。提示词三段式（规范与边界/经验与踩坑/技巧）存于数据目录 prompts/tidy_system.md，面板可查看、编辑、恢复默认。
- `rebuild(type_id, reason='manual')->dict`：全确定性、不调用 LLM 改写：补缺失向量→按向量 k-means（k=clamp(round(条目数/18),3,20)）聚章→合并 centroid cos>0.85 的簇→章名取簇内最常见的 source_heading 关键词→超长 entry 按段落边界**拆分**（文本拼接不变）→写库。
- 重建前后做无损校验：`sha256(''.join(sorted(原 entry.text)))` 必须不变；不等则回滚并报错。写 rebuild_history。
- 全量重建（`core/rebuild_full.py:run_full`）：调用方从 `source.default_type` 读取后传入 `default_type`（空串即「不指定」，按目录名分流；旧 type_id 值按种类名兼容）；机械降级路径按 `content_hash` **跨文档全局去重**（保留 docs 顺序首份），诊断字段 `mechanical_skipped_duplicate` 记录丢弃数。

## 6. 两步流水线（core/recall.py, core/judge.py, core/pipeline.py）
`class Embedder`: `__init__(provider_or_none, model_name)`; `async embed(texts:list[str])->list[list[float]]|None`；provider 获取顺序：config.retrieval.embedding_provider_id → context.get_all_embedding_providers()[0]（用 `get_embeddings_batch` 或 `get_embeddings`，能力探测，失败返回 None）。
`class RecallEngine(store, embedder, rewriter=None)`：`async recall(query:str, ctx:dict, limit:int=8, pool:int=24) -> list[RecallCandidate]`：向量召回（entry 向量缺失则现算并缓存）→ 可选 RerankProvider.rerank(query, docs, top_n=limit) → 去重排序；无向量时 bigram FTS 召回（jieba 不可用时用字符 bigram 倒排，存 entry_vectors 表 model='bigram' 或内存缓存）。`ctx` 含 umo/kind/persona_id/allowed_types；**种类授权 fail-closed**：`allowed_types` 为 `[]`/NULL/缺键 ⇒ 零候选（未授予任何种类），显式全部种类用通配 `["*"]`；判定统一走 `core/pipeline.py:type_allowed`。

**provider 用户可选配（2026-12-05）**：四类用途的 provider 由用户在 AstrBot 配置页/插件面板选择，来源顺序统一为「配置 id → 与宿主实时列表比对命中 → 静默回落第一个可用项」；无配置、配置失效、宿主无该类 provider 时一律回落，不报错、不刷 warning，只有真正调用失败才记一次 warning 并降级。选择与传递路径：
- 嵌入：`retrieval.embedding_provider_id` → `get_all_embedding_providers()` 实时比对命中才用，否则第一个可用项（`main.py:_embedding_provider`）；无嵌入退字面召回。
- 重排序：`retrieval.rerank_provider_id` → `provider_manager.rerank_provider_insts` 比对命中才用，否则第一个可用项；命中后由 `main.py:_build_runtime` 经 `core/recall.py:make_reranker` 注入 `RecallEngine(reranker=...)`，`retrieval.use_rerank=false` 时不重排；宿主无重排序 provider 时 `None`（不重排、不报错）。
- 改写/语义整理：`tidy.chat_provider_id` → `get_all_providers()` 中具备 `text_chat` 的实例比对命中，否则第一个可用文本 provider；`tidy.chat_model` 非空时由 `_ChatModelOverride`（`core/panel_tidy.py`）把 `text_chat(model=...)` 覆盖为配置模型（`tidy_blueprint._chat_text` 固定传 `model=None`，会被包装层替换）。
- 裁决：`judge.decision_provider_id` → `judge.py:_ask` 以 `provider_id=` 交给宿主 decision 服务，异常/未配置走启发式降级。
模型覆盖范围：只有改写通道 `tidy.chat_model` 真正覆盖模型（宿主 `text_chat` 支持 `model` 参数）；其余三类只选择 provider，模型由该 provider 自身决定。面板 `GET panel/bootstrap.providers` 的每项为 `{id,name,model}`（chat/embedding/rerank/decision 四类，下拉直接显示默认模型名）；`GET panel/tidy/diagnostics` 的 `providers` 回显 `chat_provider_source=config|fallback|none`、回落原因与生效模型。
`class JudgeEngine(decision_service)`：`async decide(candidates, ctx) -> JudgeDecision`；调用 `core/judge_choice.py:decide_two_step`，**两步裁决（种类 → 条目）**（契约见 §6.3）：
  第一步选种类：宿主 `DecisionService`/`DecisionProvider` 走 noul 是/否题（`core/judge_type.build_noul_questions`，每种类一问、同一次 `ask` 批量提交，**不增加每轮请求数**；`pick_types` 按概率取 top-2 且只留 ≥ `judge.overall_threshold`），测试桩/老宿主整体回退 `ask({"type_choice": DecisionChoiceQuestion})`（option id = type_id、描述 = 种类名｜章/节/条目数｜触发词）；只有 1 个种类时不发问直接选中（`step1.skipped=true`）；choice 选中项不在 option 里 → `no_grant:choice_not_allowed`；概率低于阈值 → `no_grant:low_probability`；noul 抛错/无可用概率 → 回退 choice（`step1.noul_fallback` 记异常类名并 warning）。
  第二步对所选种类的候选按 chapter_id 分批（每批 ≤255 option、总题数 ≤16，超出按章截断记 `batch_cap`；序列化请求体 >1 MiB 时从末尾裁题记 `payload_cap`）构造 `DecisionChoiceQuestion`，option id = entry_id、描述 = `标题｜触发词｜字数`；`state` 只含窗口/用户原话/近 6 轮摘要/her_state（v74 可选，默认空串）/候选索引，**绝不包含条目正文**。v73 起：宿主 noul 路径下**单候选照常发问**（不再免问直采 1.0，缺题头/未获答案按 0）；choice 回退路径的单候选批次仍不发问（`skipped` 记 `single_candidate` 仅作信息），未获概率的候选按「召回分×0.4」保守先验（可被 `judge.entry_threshold` 过滤）。
  概率按 1 题或多题合并后排序，按 `injection.max_chars`（旧键 `judge.max_chars` 回落，见 §6.3）预算贪心装填，跳过原因 `low_probability`/`over_budget`/`max_entries`/`batch_cap`/`payload_cap`；种类命中后只要有一条能装下就**至少注入 1 条**（`forced_top1`）。DecisionError/未配置/答案结构非法 → 启发式降级：按候选来源分档阈值（layer≥0.30 **且必须有节/条目级命中分 ≥ `retrieval.trigger_threshold`**——仅种类/章级触发词扩散来的候选不直选；vector≥0.55、rerank≥0.55、fts≥0.60，常量在 `core/judge.py` 顶部 `SOURCE_THRESHOLDS`）过滤后按分数降序取至多 `judge.max_entries` 条（v69 默认 3；v67 前只取 top1），degraded=True。**judge 阶段超时/异常也走同一分档直选**（`core/judge_fallback.judge_fallback`，零新增 LLM 请求），reason 记 `judge_timeout_fallback` / `judge_error_fallback`。
  诊断：`JudgeDecision.diagnostics` 记录 mode/type_id/step1/skipped/batches/questions/payload_bytes/budget_chars/budget_source/duration_ms/fill_ms/injected_chars/ask_calls。
`class InjectionPipeline(store, recall, judge, config)`：`async run(event, req) -> PipelineResult`：解析 umo/window→binding 门禁（无 binding 或 normalize_mode(mode)=off → skip，历史 recall_only 归一 off 后同样 skip）→ 组装 query（本轮 user prompt + 近 3 轮 contexts 文本尾部，截断 2000 字）→ recall→judge→按 allowed_types/role 过滤（`type_allowed` 同一 helper）→机械拼 block（`core/cot_mech.py`，按 章→节→条目 堆积，≤injection.max_chars，零 LLM）→返回。窗口 kind 解析失败（空/未知）默认阻断（reason=`window_kind_unknown`），仅 `injection.allow_unknown_kind=true` 时按原逻辑放行。turn_logs 的 `query` 只存 ≤120 字符摘要，完整长度以 `query_len=N` 追加进 `reason`。总耗时受 config.injection.timeout_seconds 约束（asyncio.wait_for），超时返回 degraded；judge 阶段自身超时/异常时用已召回候选按分档阈值直选 top-k（不再整轮不注入）。v69 起总超时保持 2.5s，judge 用动态预算（剩余墙钟 − render 预留；**剩余墙钟允许时** 0.3~0.8s，不足时按剩余墙钟比例缩小且不小于 0.01s），`retrieval.recall_pool` 默认 24→12，同 query 45s 内复用查询向量（缓存硬上限 64 条、写时清过期并淘汰最久未使用，reason 记 `embed_cache_hit`）。`PipelineResult.recall_source` 是**多标签字符串**：按 rerank/layer/vector/fts 顺序去重后以 `+` 连接（如 `layer+vector`），无来源为 `none`。注入模式只有 inject / off：`core/modes.py` 的 `normalize_mode()` 是唯一归一入口——写入侧（POST panel/targets、batch 的 also_mode/mode）严格只接受这两个值，遇 recall_only 或其它值一律 400 且不落库；历史 `mode='recall_only'` 的旧行在读取路径（`models.model_from_dict` → `store.get_target/list_targets`、pipeline 门禁）统一归一为 off，不写迁移脚本、不改历史行，运行时零注入（fail-closed）。

### 6.3 两步 choice 裁决、注入预算与机械思维链（v31）

- **种类 → 条目两步**：`judge_choice.decide_two_step` 第一步对宿主 `DecisionService`/`DecisionProvider` 提交 noul 是/否题（`core/judge_type.py`；每种类一问、同一 `ask` 批量提交，**每轮请求数不变**）；宿主无 noul 题类/调用方不是宿主门面/`ask` 抛错/答案缺概率时整体回退 choice 题型（fail-closed），并记 `step1.noul_fallback=异常类名` + warning；其余调用方仍只走 choice。choice 答案的 `choice` 决定种类/主条目、概率分布用于多条目排序，答案兼容 dict 与实体两种形态（`choice_answer`）。
- **第一步（种类）**：选项只来自 `ctx.allowed_types` 且 `enabled` 的种类（`type_options`）；描述 = 种类名 + 章/节/条目数 + 触发词；**选项数 1 时不发问直接选中**；noul 通道按每种类「是否适合」的概率取 top-2（`judge_type.NOUL_TOP_K`）并只留 ≥ `judge.overall_threshold`（`pick_types`，全部低于阈值 → `no_grant:low_probability`，0 次 choice 请求）；choice 回退通道未知 option → `no_grant:choice_not_allowed`，概率低于阈值 → `no_grant:low_probability`；noul 抛错/无可用概率 → 回退 choice（不当作降级）；无授权种类 → `no_grant:无已授权且启用的种类`，一次 provider 都不调用。
- **第二步（条目）**：宿主 `DecisionService`/`DecisionProvider` 优先走 noul 是/否题（`core/judge_entry.py`：每个可问候选一问、题头上限 `NOUL_MAX_ENTRIES=255`；**端点单请求题数硬上限 16**（真机实测 16 题 200 / 17 题起 422 `JEV_INVALID_REQUEST`，与 payload 字节数无关），故按 `NOUL_MAX_QUESTIONS=16` 分片、`asyncio.gather` **并发**提交（实测 16+8 并发墙钟与单请求同量级，不增加 judge 阶段时间），`step2.asks` 记实际片数；单片失败按概率 0 容错，**全部片失败才上抛**交 choice 回退；缺题头/未获答案按概率 0，同分按召回分降序；v73 起**单候选照常发问**（不再钉 1.0，缺答案按 0）；ask 抛错/非宿主门面整体回退 choice，`step2.noul_fallback` 记异常类名 + warning）。choice 路径候选按 `chapter_id` 分组 → `plan_batches` 每批 ≤255 个 option、总题数 ≤16；超 16 题按召回分截断并记 `batch_cap`；`fit_payload` 保证序列化请求体 ≤1 MiB（`MAX_PAYLOAD_BYTES`），超限从末尾裁题并记 `payload_cap`；**choice 回退路径的单候选批次仍不发问**（`build_questions` 返回直采 id 列表，`skipped` 记 `single_candidate` 仅作信息），v73 起该条概率不再钉 1.0，未获概率的候选统一按「召回分×0.4」保守先验（可被 `judge.entry_threshold` 过滤）。option id=entry_id，描述 = 标题 + 触发词 + 字数（`META_DESC_CHARS` 截断）；`state` 只含 window/user_message/recent_turns/norm/her_state/候选索引（v74 起 her_state 为可选补充，默认空串），**断言级保证不含条目正文**（`tests/test_judge_choice.py::test_payload_contains_no_entry_body`）。
- **可选推理分支（v74，默认关闭）**：InjectionPipeline._build_ctx 在组装 query/state 时读 core/reasoning_ctx 的上一轮推理（仅内存、单轮 TTL：begin_turn 在注入开始冻结、capture 在 on_llm_response 取本轮最长）：尾部 ≤240 字经防自我强化（与上一轮注入正文 bigram 重合 ≥0.7 即丢弃）后，分别追加 ≤200 字到召回 query、≤120 字到裁决 state 的 her_state。query_suffix 为空时 query 逐字不变且仍受 2000 字上限；her_state 为空串时 state 与 v73 逐字一致。零额外 LLM 调用、不改任何阶段预算、fail-open（关闭/无推理/异常一律空串）。开关 reasoning.enabled 默认 false。
- **装填**：`fill_by_budget` 以概率降序贪心，逐条试拼 block 判断预算；跳过原因有 `low_probability` / `over_budget` / `max_entries` / `single_candidate`（仅 choice 回退路径的直采信息，不是拒绝）/ `batch_cap` / `payload_cap`；全部低于 `judge.entry_threshold` 时仍强制注入概率最高且能装下的一条（`forced_top1`）。种类命中后若一条都装不下，`should_inject=false` 并保留明确跳过原因。
- **装填前相关性约束发散（v73，`core/selection.py`）**：`decide_two_step` 在 `fill_by_budget` 之前调用 `selection.diversify(ranked, pool, config)` 重排 `ranked`，规则：概率带 `judge.diversity.band`（默认 0.12，只在「与剩余最高概率相差 ≤ band」的候选里挑）+ 章节去重 `judge.diversity.chapter_penalty`（默认 0.20，已入选 chapter 的候选减分）+ Gumbel 噪声 `judge.diversity.temperature`（默认 0.12，0=确定性排序）；`judge.diversity.seed`（默认 0）固定序列、0=每轮重新随机。**只改排序**：只作用于自己已过 `judge.entry_threshold` 的候选，低于阈值的保持原序追加在尾部（`forced_top1` 等降级路径不被随机化）；注入概率、阈值、条数 `judge.max_entries`、字数预算 `injection.max_chars` 语义不变。
- **注入预算（配置迁移口径）**：`budget_spec(config)` 优先读 `injection.max_chars`（200~20000，越界钳制），未配置时回落旧键 `judge.max_chars`；由于 AstrBot 会用 `_conf_schema.json` 默认值先补齐配置，「新键恰为默认 5000 且旧键被改成非 5000」视为用户改过旧值，采用旧值并标注 `budget_source=judge.max_chars(migrated)`。全新安装 `budget_source=inject.max_chars`。
- **机械思维链（零 LLM）**：`core/cot_mech.build_block` 把选中条目按 章（chapter order）→ 节（section order）→ 条目（召回分序）堆积，章/节标题取自目录，正文做越窗标签转义；单条超预算按字符截断并加「…」，保证 block 总长 ≤ 预算；`diag` 记录 budget/chars/entries/truncated/hierarchy/ms。**注入路径不 import、不调用任何文本 provider**（pipeline 中 `cot_diag.llm_calls=0`）。
- **可观测**：`JudgeDecision.diagnostics`（mode/type_id/type_ids/step1/skipped/batches/questions/payload_bytes/budget_chars/budget_source/duration_ms/fill_ms/injected_chars/ask_calls）落入 INFO 判定日志（v66 起 turn_logs 由 `core/store_turns.record_turn` 把 status/candidate_ids/recall_source/should_inject/overall/confidences/selected/block_chars 与既有 8 列一同落库，老库经 `core/store_sections.migrate_turn_columns` 幂等补列；`JudgeDecision.diagnostics` 本身仍只进 INFO 判定日志与面板内存态，不入 turn_logs）；`duration_ms` 为两步 ask 全程 monotonic 毫秒，`fill_ms` 为装填+拼块毫秒。
## 7. 注入与身份（core/injection.py, core/identity.py）
`class PersonaInjector(pipeline, config)`：`async on_llm_request(event, req)`：先 `remove_own_parts(req)`（扫描 extra_user_content_parts 里含 MARKER 的 TextPart 删除）→ pipeline.run → 有内容则 append `TextPart(text=block).mark_as_temp()`；异常只 log warning。
拼 block 时对正文里会被外部插件识别的标签（`<relation>`/`</relation>`、`<system_notice>`/`</system_notice>`）做可逆 HTML 实体转义（`core/pipeline.py:escape_absorb_tags`），避免被其它插件的「关系吸收」按人跨窗口收录；其余字符不变。
block 格式（MARKER 必须逐字）：`\n<!-- persona_completion_v1 -->\n<persona_completion_context>\n【情景提示·内部参考】…\n…条目正文…\n</persona_completion_context>`。
priority=100000（陪伴 250000 之后、记忆 -20 之前），`@filter.on_llm_request(priority=100000)`。
`class CompanionBridge(companion_db_path=None, ttl=60)`：`list_windows()->(list[WindowInfo], dict{source,degraded,reason})`；数据源优先级：① 陪伴插件实例探测（`get_private_companion_api()`，有 `target_inventory` 就用；注：该入口未见于对方 2026-12 版第三方文档，属非契约面，v65 审计 P1-4）② 只读 sqlite `~/.astrbot/data/plugin_data/astrbot_plugin_private_companion/installations/main/runtime/companion-v2.sqlite3`（mode=ro，读 targets/group_targets/role_bindings，具体表见 recon/life.md §1、recon/companion.md §1）③ 手动配置列表。任何失败 → 返回已加载缓存 + degraded=True + reason。`resolve_window(umo)`、`permission_hint(window)`。

## 8. 面板与 Web API（core/panel_api.py + main.py + pages/）
注册：`context.register_web_api('/astrbot_plugin_persona_completion/panel/<route>', handler, ['GET'|'POST'], desc)`；页面目录 `pages/persona_completion/index.html`（AstrBot dashboard 自动提供 `/plugins/astrbot_plugin_persona_completion/views/persona_completion`）。
路由（全部 JSON；写操作必须 `_require_admin(request)`：`request.username` 在 dashboard panel_user_ids 或 admin 名单，失败 403）：
单表定义：`PanelApi._ROUTE_SPEC` 以 `|` 拼接 39 条「路径 方法 处理函数 描述」（30 条基础路由 + `TidyRoutesMixin.EXTRA_ROUTES` 9 条；v1.2.0 分享库 +3）（描述不得含空格，`item.split()` 恰好 4 段），`routes()/register()` 由表生成；`ROUTE_PREFIX='/astrbot_plugin_persona_completion/panel'`。
路由（全部 JSON；写操作统一 `@write` → fail-closed：`advanced.panel_user_ids` 未配置一律 403，未登录 401）：
- GET `panel/bootstrap` → {types, chapters(含 counts), settings, providers:{decision,embedding,rerank}, version, degraded, diag}
- GET `panel/windows` → {items:[WindowInfo+binding], source, degraded, reason}
- POST `panel/targets` {umo,enabled,mode('off'|'inject'),allowed_types,note} → upsert（写入侧非法 mode（含历史 recall_only）一律 400 不落库）；DELETE `panel/targets?umo=`
- POST `panel/targets/delete` {umo} → bridge 无 DELETE 的 POST 孪生通道
- POST `panel/targets/batch` {umos:list(≤200), action:'mode'|'types', value, also_mode?} → {umos,updated,action,value,also_mode}；mode 同时写 `enabled=(mode!='off')`；types 的 value 为字符串数组：**空数组 = 清除该批窗口的全部种类授权**（`allowed_types=[]`、`allowed_type_names=[]`，fail-closed 零候选、不注入，不再返回 400），全部种类显式传 `["*"]`，非空值原样写入并由服务端按名称快照；可选 `also_mode`（off|inject）在动作后于**同一次请求**写注入状态（同步 `enabled`），缺省不改注入状态：应用允许类型并注入 = {action:'types', value:[...], also_mode:'inject'}，取消允许类型并不注入 = {action:'types', value:[], also_mode:'off'}；非法 action / 非法 also_mode 400
- GET `panel/types` → {items:[{type_id,name,description,order,enabled,stats:{chapters,entries,chars,inbox_entries}}], total}
- POST `panel/types` {type_id?,name,description,order,enabled?} → {type,created}；缺 type_id 时按名称生成 `type-<slug>`
- POST `panel/types/delete` {type_id, force?} → {type_id,deleted}；类型下有条目 409，仅有空章节需 `force=true`
- GET `panel/library?type_id=&chapter_id=` → 章节+条目摘要（不含全文）
- GET `panel/entry?id=` → Entry 全文 + revisions；POST `panel/entry` → 新建/更新（校验）
- POST `panel/entries/batch-delete` {ids}；POST `panel/entries/move` {ids,chapter_id}
- POST `panel/import` {dirs:list, dry_run:bool, default_type} → ImportResult；GET `panel/import/history`
- GET `panel/rebuild/score?type_id=` → RebuildMetrics；POST `panel/rebuild` {type_id} → 结果；GET `panel/rebuild/history`
- GET/POST `panel/settings` → 读写配置（写后热更新内存配置）
- GET `panel/diagnostics?limit=50` → 最近 turn_logs + import/rebuild 状态
- GET `panel/proposals` → {items:[{proposal_id,source_type_id,source_type_name,status,suggested_name,suggested_description,entry_count,source_entry_count,entries:[{entry_id,title,chapter_title,chars,missing}],rationale,basis,truncated}], total}（只列 pending）
- POST `panel/proposals/generate` {min_entries?} → {created, min_entries, items, note}；跑一次拆分算法并保存 pending 提议，**不迁移任何条目、不改类型**
- POST `panel/proposals/decide` {proposal_id, action:'accept'|'reject', name?, description?, entry_ids?} → accept：事务内建新类型 + 「迁移条目」章 + 迁移条目 + 提议置 accepted（name/description 必填，entry_ids 必须属于原类型且非空，空集合/非法 id 400；重复处理 409）；reject 仅改状态；非法 action 400
- 语义整理/全量重建路由（`TidyRoutesMixin.EXTRA_ROUTES`，11 条；其中 POST `/panel/rebuild/full`、`/panel/rebuild/full/adopt` 自 v32 起是后台任务，进度见下节 `data.progress`）：GET `panel/tidy`（待审方案）、POST `panel/tidy/decide`（accept/discard）、GET `panel/tidy/prompt`、POST `panel/tidy/prompt/save`、POST `panel/tidy/prompt/reset`、GET `panel/tidy/diagnostics`（含 `providers` 诊断）、**POST `panel/tidy/rollback` {proposal_id}（回滚已采纳的整理方案）**、POST `panel/rebuild/full`（只产方案）、POST `panel/rebuild/full/adopt`（confirm 后落库）→ 与基础 30 条（v1.2.0 分享库 +3）合计 39 条
- 表 `type_proposals`：proposal_id(PK)、source_type_id、status('pending'|'accepted'|'rejected')、suggested_name、suggested_description、entry_ids(JSON)、rationale、created_at、decided_at；`init_schema` 用 CREATE TABLE IF NOT EXISTS，老库启动自动补表
- 拆分提议算法（`core/rebuild_split.py` 的 `propose_splits(store,min_entries=24,min_cluster=5,max_proposals=3)`，纯计算 + 只读库、绝不自动应用）：仅 enabled 类型且条目数 ≥ min_entries；有向量走 k=2 确定性 k-means（固定种子、≤10 轮），两簇质心余弦 < 0.62 且两簇各 ≥ min_cluster 才提议；无向量退化为章节级启发式：正文先去标点与高频虚词（虚词在 3-gram 交集里只贡献噪声），候选章节先过「簇内凝聚」门槛——抽样条目两两正文 3-gram Jaccard 均值 ≥ IN_SIM_MIN=0.06（低于它说明簇本身松散，不构成独立种类），再要求「与最近邻章节的相似度 < TEXT_SIM_MAX=0.25」且两簇各 ≥ min_cluster，其中簇间相似度 = 0.8×正文 3-gram Jaccard + 0.2×标题词面 Jaccard（TEXT_WEIGHT / TITLE_WEIGHT；不同章节标题本来就很少共享词，只能作辅助项）；「原类型剩余部分的簇内凝聚度」一并算入 rationale 供用户判断，不参与门槛；凝聚门槛可由配置 `rebuild.split_in_sim_min`（默认 0.06，范围 0.02~0.50，越界钳制并在响应 note 里说明）或 `POST panel/proposals/generate` body 的 `in_sim_min` 覆盖（参数优先于配置），`GET panel/proposals` 与 generate 响应都回显本次生效值；建议名字取较小簇章节标题（1~2 个、≤12 字），边界说明 ≤60 字；同 source_type_id + 同 entry_ids 集合的 pending 提议去重
- 类型收紧：POST `panel/types` **新增**类型时 description 为空 → 400「类型必须填写一句边界说明」；更新已有类型不强制（避免历史数据卡住）
前端：原生 HTML + ES module + CSS（不引入构建链）。模块：`api.js`（bridge 网络层）/ `ui.js`（DOM/状态/toast/tooltip）/ `meta.js`（状态与指标文案）/ `meta-settings.js`（配置项说明与推荐值）/ `views/{targets,library,types,import,rebuild,settings,diagnostics}.js` / `app.js`（侧栏路由 + 懒挂载 + 切页自动刷新）。侧栏 tab：注入对象 / 注入库 / 类型管理 / 导入 / 重建 / 设置 / 诊断。
类型自适应展示规范（前端不得硬编码 type_id，一律消费 `GET /panel/types`）：类型选择器 ≤6 用 chips、>6 加下拉且 chips 横向滚动高度恒定；注入库为「类型 → 章节折叠树（条数徽标）→ 条目分页 + 关键字过滤」；注入对象为一行一窗口紧凑表格，类型列多选 chips（不选 = 不限），注入状态单一两态列（注入/不注入），未绑定单独角标；空库给出可操作三步引导。
初始数据：打包随附 `devdata/library.db`（install/package 脚本复制，不排除 `library.db`）；插件首次启动若数据目录库为空且未引导过（kv `devdata_seeded`）则复制一次，清空后不再回灌。

## 9. 配置（_conf_schema.json；读取统一走 core/constants.py 的 `get_cfg(config, dotted, default)`）
source: import_dirs:list[str], default_type:string('' = 不指定，按目录名分流), auto_import_on_start:bool(false)
retrieval: embedding_provider_id:string(''), recall_top_k:int(8), recall_pool:int(16，v69 由 24 改 12、v78 由 12 改 16：16 = 判官单请求题数硬上限，16 候选恰好 1 个判官分片，24 会拆 16+8 两片并发), rerank_provider_id:string(''), use_rerank:bool(true), min_vector_score:float(0.25)
judge: decision_provider_id:string(''), enabled:bool(true), overall_threshold:float(0.5), entry_threshold:float(0.45，v78 由 0.55 下调；noul 单条概率语义 = P(该候选贴合当前语境)，真机正常轮次 0.24~0.50，0.55 使正常轮次只能靠 forced_top1), max_entries:int(3，v69 由 2 改 3), max_chars:int(5000，**旧键**：仅作 injection.max_chars 缺省/迁移回落，新装留默认值), diversity:object{ temperature:float(0.12，0~1), band:float(0.12，0~1), chapter_penalty:float(0.20，0~1), seed:int(0，0~2147483647) }（v73：装填前相关性约束发散参数；只影响排序，不改注入概率/阈值/条数/字数语义；temperature=0 关闭随机，seed=0 每轮重新随机）
injection: enabled:bool(true), priority:int(100000), timeout_seconds:float(2.5，v69 保持), judge_timeout_seconds:float(1.2，v69 新增且仅作上限语义；v78 由 0.8 改 1.2：真机 21:50:58 24 题两分片并发超 0.80s 预算，recall_pool 改 16 后单分片、1.2s 留冷启动余量；实际值 = min(本上限, 剩余墙钟 − render 预留)；v72 起各阶段上限之和超 0.9×总超时时裁决优先保满本上限、缺口从召回额度挪（总超时不变）；剩余墙钟允许时下限 0.3，总预算不足/剩余墙钟 <0.3s 时按剩余墙钟比例缩小且不小于 0.01；各阶段上限之和 ≤ timeout_seconds×0.9，超出按比例缩放并记 budget_clamped), allowed_window_kinds:list[str](['private']), require_binding:bool(true), allow_unknown_kind:bool(false), log_turns:bool(true), cot_format:bool(true), cot_mode:string('template'|'llm_cache'), max_chars:int(5000，每轮注入字符预算，200~20000；v61 由 2000 放宽，面板「注入」组可改)
reasoning: enabled:bool(**false**，v74 新增、默认关闭——schema default 与 main.SETTING_DEFAULTS 一致，缺键也按关闭；关闭时插件完全不读推理内容，行为与 v73 逐字一致。开启后被动读取主回复的 resp.reasoning_content（不要求模型输出任何标记）：采集侧累计同一轮内最长的一次推理（一次用户轮多次 on_llm_response 时不再只剩最终轮），仅内存保存单轮；下一轮读侧取尾部 ≤240 字，先与上一轮注入正文做 bigram 重合检查（≥0.7 丢弃，防自我强化），再分别给召回查询补 ≤200 字（reasoning_ctx.query_suffix）、给裁决 state 补 ≤120 字（reasoning_ctx.her_state）。无推理内容 / 读取失败 / 关闭一律空串；不落库、不写 kv、不写 reasoning 正文日志，零额外 LLM 调用)
rebuild: threshold:int(65), auto:bool(false), min_entries:int(20), split_in_sim_min:float(0.06)
tidy: chat_provider_id:string(''，配置页渲染为 provider 下拉，`_special=select_provider`), chat_model:string(''), first_person_enabled:bool(true), first_person_batch:int(20), llm_timeout_seconds:float(180), decision_max_tokens:int(6000)
advanced: panel_user_ids:list[str]([]，空=写操作 fail-closed), debug:bool(false)

## 10. 测试与门禁
- 离线测试：`tests/conftest.py` 把 `<AstrBot安装目录>/backend/app` 加入 sys.path；用 fake event/req/context（req 有 prompt/contexts/system_prompt/extra_user_content_parts；event 有 unified_msg_origin/get_message_str 等）。测试不得联网、不得读写 ~/.astrbot。
- 覆盖：无损导入（12 文件覆盖率 100%、丢字 0）、store CRUD/回滚、去重合并、重建评分确定性 + 无损校验、bigram 降级召回、judge 降级、注入幂等与标记清理、身份 sqlite 只读降级、panel 路由冒烟（fake request）。
- `tools/gate.py`：py_compile 全部 → `python3 -m pytest -q` → 检查 metadata/_conf_schema JSON 合法、文件行数≤400、禁用命名、无 system_prompt 赋值、无直连 sqlite（除 identity 只读）→ 全 PASS 退出码 0。

## 11. 验收（用户可见）
- 面板能列出陪伴插件窗口并配置注入对象/类型/边界档；能浏览类型→章→条目、查看全文、编辑、勾选批量删除。
- 把 12 份素材导入为初始库（297 条级别），展示条目数/章分布/重复报告；导入第二次同一目录应为 0 新增（幂等）。
- 重建页显示 0-100 需求度与 5 项指标；手动重建可用且无损；达阈值且开关打开时导入后自动重建。
- 运行时：符合权限与上下文的轮次注入 ≤max_entries 条情景提示；无 provider/超时/异常时静默降级不打断回复；turn_logs 可查原因。
## 四层触发词（types/chapters/sections/entries.triggers，2026-12-05 扩展）

- **存储**：`types/chapters/sections/entries` 四表各带 `triggers TEXT NOT NULL DEFAULT '[]'`（JSON 字符串数组）。
  老库由 `core/store_sections.migrate_trigger_columns` 幂等补列（**先加列、后建索引**），失败只告警不阻止启动。
- **读写 API**（唯一入口，其他模块不得直连 SQL）：`get_triggers(layer)->{row_id:[..]}`、
  `trigger_maps()->{layer:{row_id:[..]}}`、`set_triggers(layer,row_id,items)->list`、
  `merge_triggers(layer,row_id,items)->list`；layer ∈ {types,chapters,sections,entries}，未知 layer 读侧返回 `{}`、写侧抛 `ValueError`。
  旧库 NULL、非数组 JSON、非 JSON 文本一律读成 `[]`，**不抛异常**（读路径降级优先于报错）。
- **规范化**（`core/triggers.py`）：`MIN_ITEMS=3`、`MAX_ITEMS=8`、`MAX_LEN=6`；去重保序去空白；
  不足 3 条时 `fallback_triggers(*texts)` 从标题/摘要/正文机械补足（不调 LLM）。
- **生成契约**（`core/tidy_blueprint.blueprint_plan`）：LLM 蓝图 JSON 可含 `chapters[].triggers`、
  `chapters[].sections[].triggers`、顶层 `entry_triggers:[{entry_id,triggers}]`；缺失/不合规走
  `ensure_layer`→`fallback_triggers`，按层计入诊断 `triggers_fallback_chapters|sections|entries`（不静默）。
  create 操作集因此携带 triggers：`create_chapter.triggers`、`create_section.triggers`、`create.entry.triggers`；
  `_merge_tree` / `_split_long`（拆超长节）保留词表。
- **落库**（`core/tidy_apply.adopt`）：`create_chapter`/`create_section`/`create` 逐条 `set_triggers`；
  `adopt()` 返回 `diagnostics.triggers`（`triggers_set_<layer>` / `triggers_fallback_<layer>`）。
- **入库闸门**（`core/entry_filter.screen(title,text)->(bool,原因码)`）：在 `adopt` 唯一收口点对 `create`/`rewrite` 逐条判定；
  拒收计数进 `diagnostics.entry_filter.reasons`（另给 `passed`/`rejected`），原因码枚举：
  `empty_text` / `title_only`（正文 < `MIN_CONTENT=24`）/ `reference_section` / `structure_title` /
  `structure_residue:<code>` / `usage_boundary` / `example_standalone` / `transition_only` /
  `data_table` / `meta_discourse`（元话语/上游过程措辞，词表 `META_DISCOURSE_WORDS` 可运行期替换）/
  `ai_subject_left`（残留裸 `AI`、`AI 助手`、`模型`、`本助手`）。被拒 op 进 `rejected[]`（reason=`entry_filter:<code>`），
  **绝不静默丢弃**，且不参与事务。
- **章级闸门**（`entry_filter.chapter_blocked(title)`，词表 `CHAPTER_BLOCK_WORDS` 可运行期替换）：章名命中
  总纲/前言/序/目录/说明/导论/免责/使用边界/学习路径/训练总纲/概述 ⇒ **整章不建**；`blueprint_plan` 在蓝图清洗阶段
  丢弃该章并计 `diagnostics.chapters_rejected` + `rejected_chapter_titles`；`adopt` 对引用被拒章的
  `create_chapter/create_section/create` 一律拒收（`rejected[]` reason=`chapter_rejected:<命中词>`），
  `diagnostics.chapters_rejected/rejected_chapter_titles` 同步回显。
- **人称改写校验**（`entry_filter.person_ok` → `filter_person_ops`）：主体须有「我」、引号外不残留
  `女方/男方/她`、不残留 AI 自称、原文有用户侧指代时须有「你/他/对方」承接；不合格 rewrite 拒收保留原文，
  计 `diagnostics.person_rejected/person_reasons`。`
- **相似归并**：`triggers.overlap_suggestions(blueprint, threshold=0.5)` 对同层（章/节）触发词集合
  Jaccard ≥ `OVERLAP_THRESHOLD=0.5` 的两行给建议；结果写 `diagnostics.trigger_overlap`
  （`[{level,left,right,score}]`）与 `blueprint[].overlap_hints`，经 `save_proposal.preview` 进审阅页。
  **只建议，不自动合并**（op 集合不变）。
### 四层触发词评分与泛词抑制（v30，2026-12-05）

**索引口径**：四层触发词与标题、深度一起索引。`triggers.score_layers(store, query, type_ids=None, entries=None, config=None)`
返回 `{"types":[...],"chapters":[...],"sections":[...],"entries":[...]}`，每行
`{id, name(=标题), depth(0..3), score(0..1), hits:[{trigger,score}]}`（章/节/条目行另带其隶属 id）。
每层分数**只由该层自身触发词决定**；同一词命中多层分别计分、不跨层合并。

**归一化与匹配**：触发器与 query 同一口径归一化（去空白/标点、拉丁转小写）；中文按字符 bigram，英文/数字按词。
单条触发词覆盖率 `coverage = Σ_(t∈匹配且非泛词) w(t) / Σ_(t∈本层词元) w(t)`，中文触发词整词出现在
归一化 query 中直接记 1.0。层分数 = 各条触发词覆盖率的 noisy-OR 累积：
`score = 1 - Π_i (1 - s_i)`，天然落在 0..1，**不乘任何深度衰减系数**（四层等权）。

**泛词抑制**（两层）：
1. 静态泛词表（`triggers.DEFAULT_GENERIC_WORDS`，可 `retrieval.trigger_generic_words` 覆盖，或
   `triggers.configure(generic_words=...)`）：触发词剔除泛词后不足 2 字 ⇒ 整条不参与命中；词元命中泛词 ⇒ 权重**归零**。
2. 动态 IDF：同层全部触发词的词元频率 `df/N ≥ retrieval.trigger_df_ratio`（默认 0.6）时，权重按
   `1/(1+ln(1+df))` **平滑衰减**；未超阈值权重为 1。
选型理由：静态表是人工策展的明确误触发源 ⇒ 硬归零；动态 df 由分层语料估计，可能被合法共用的领域词抬高
⇒ 只衰减不归零，避免误杀真信号。

**上行命中 ⇒ 下层全量候选**（`recall_layers.build_layer_bundle`）：某层某行 `score ≥ retrieval.trigger_threshold`
（默认 0.5）即视为命中。种类命中 ⇒ 该种类下全部（已过窗口授权的）条目进入候选；章命中 ⇒ 该章全部；
节命中 ⇒ 该节全部；条目命中 ⇒ 条目自身。命中后**章/节/条目分数只用于排序，不再用于入选**（不做二次过滤）。
全部层都未命中 ⇒ 不扩散，退回既有向量/词法召回，**不产生空召回**。

**召回融合**：候选最终分 = 原有向量/词法相似度 + 四层归一分数之和（`type_score+chapter_score+section_score+entry_score`，
各层等权）；候选对象带 `layer_scores={type_score,chapter_score,section_score,entry_score}` 与
`trigger_hits=[{layer,id,trigger,score}]`（v32 面板可直接消费）。语义召回只减弱不关闭；有命中时返回条数上界
`max(recall_top_k, min(命中扩散条目数, recall_pool))`，最终注入条数仍受 judge 的 max_entries 约束。
跨窗口隔离不变：扩散只用 `_eligible_entries` 过滤后的条目与 `type_ids` 限定，触发词不扩大跨窗口候选。

**兼容层**：`triggers.boost_scores(store,query,entries)` 保留，内部转调 `score_layers`，
返回四层和并 `min(1.0, ·)` 封顶；触发词整体不可用时返回 `{}`。
- **面板载荷**（契约扩展，**路由数不变**）：`GET panel/library` → `data.chapters[].triggers`、
  `data.sections[].triggers`、`data.entries[].triggers`、`data.trigger_maps.types`（种类层词表）；
  `GET panel/entry` → `data.entry.triggers`；`GET panel/types` → `data.items[].triggers`。
  前端 `views/library.js`、`views/tidy.js` 在类型/章/节/条目四层渲染「触发词：…」，章/节额外显示归并提示。

## 提示词接口（2026-12-05 扩展）
- GET panel/tidy_prompt?name=tidy|maintain|norms：返回 prompts 数组（name/label/text/sha256/source/updated_at/changed/drift/warnings）与 prompt 当前项。
- POST panel/tidy_prompt/save：{name, text, base_updated_at}；乐观锁冲突返回 409（error 文案含双方时间戳与当前 sha256）。
- POST panel/tidy_prompt/reset：{name, confirm:true}。
- GET panel/tidy_prompt/candidates?name=...：候选经验/技巧列表。
- POST panel/tidy_prompt/adopt：{name, candidate_id, base_updated_at, text?}；采纳后追加进提示词对应章节并走同一 save 通道。可选 `text`（v60，面板「编辑后保存并采纳」）：非空时用它替代候选原文，写入前把换行扁平化（`' '.join(...splitlines())`）再拼 `- `，避免多行文本破坏 markdown 列表；缺省/空串仍逐字写候选原文（向后兼容）。

## 出库思维链（CoT）渲染契约（injection.cot_*）

- **位置**：只发生在「召回 → 裁决 → 组块」之间（`core/cot_render.apply_to_selected`），即命中条目进入
  `extra_user_content_parts` 临时块之前；库内 `entries.text` 与 `content_hash` 全程不变，DB 不写渲染结果。
- **默认模板**（`injection.cot_mode="template"`）：同步纯模板、零 LLM。按 `。！？；` 与换行切句：
  首句 → `情境/触发：…`，其余 → `步骤 N）…`，含「不要/避免/切记/注意/不得/切勿」的句子并入 `注意：…`；
  已有编号步骤的正文沿用原顺序；`MAX_STEPS=8`，超限合并进末步（不丢信息）。只加标签与编号，不改字句、不引入原文外数字/专名。
- **可选 LLM 缓存**（`injection.cot_mode="llm_cache"`）：借文本 provider 渲染，按 `entry_id + 正文 sha` 缓存（上限 512 条）；
  provider 选择与导入/整理同口径——`context.get_all_providers()` 活体列表 + `provider_pid` 配置命中 + 静默回落第一个可用项，
  **不使用** `context.get_provider_by_id`。单条超时 `injection.cot_llm_timeout`（默认 0.8s），整体受 `injection.timeout_seconds`（默认 2.5s）约束；
  超时/异常/空结果/格式不合规一律回退模板或原文，不抛出、不阻断本轮注入。
- **配置项**：`injection.cot_format`(bool, 默认 true，总开关) · `injection.cot_mode`(template 默认 | llm_cache) ·
  `injection.cot_llm_timeout`(float 秒，默认 0.8，仅 llm_cache 生效)。原 `tidy.cot_enabled` 已删除。
- **诊断字段**：`cot_formatted / cot_steps / cot_ms / cot_fallback / cot_reasons`（注入 reason 追加「思维链 N 条/M 步/Xms」）。

## 注入判定可见性（诊断注入记录）

- `core/injection_log.py` 维护进程内环形缓冲（`CAPACITY=50`），每次注入判定一条事件；
  `GET /panel/diagnostics` 返回 `injection_log` 数组（未新增路由，路由总数不变）：字段
  `ts, window, injected, reason, types, candidates, entries, ids, chars, cot, cot_steps, cot_ms, relevant, overall, ms`。
- INFO 日志统一前缀 `[persona_completion]`，一行一条：`inject=<0|1> reason=<码> umo=<窗口> types=<授权种类数>`
  `candidates=<召回数> relevant=<0|1> overall=<分> selected=<裁决选中> injected=<采纳> ids=<id前缀> chars=<字符数>`
  `cot=<步数>/<ms> ms=<总耗时>`；**不打印**用户消息原文、注入正文与其它窗口内容。
- 原因码：`injected`（已注入）、`no_grant`（无授权/未绑定/停用）、`type_not_allowed`（种类不在允许集）、
  `no_hit`（召回无命中）、`judged_irrelevant`（判定无关）、
  `judge_disabled`、`window_not_allowed`（窗口类型门禁）、`timeout` / `error`（降级未注入）。
- 历史 `recall_only` 已下线，原因码契约随之收敛：旧行读时归一为 `off`，走 skip 分支落为 `no_grant`
  （reason 文案含「模式为 off」），`injection_log` 不再产出 `recall_only`。

## 场景摘要与采集探针（scene_digest / scene_marks / scene_probe，v50–v63）

> **v74 状态：整条链路已停用**——main.py 不再调用 scene_digest.on_response，_conf_schema.json 的 scene 组已删除，scene_probe 不再写入新的 reasoning 样本；模块暂留源码树待清理（见 DESIGN §4.6）。

- **表**：`window_digests`（`umo` 主键，字段 `scene/forecast/intent/approach/source/turns_seen/created_ts/updated_ts`）；成功写入时 `source='cot'`。`intent` 为 v57 第三段（主动程度）、`approach` 为 v58 第四段（我该怎么做），可选段缺失落空串。老库由 `core/scene_digest.ensure_table` 与 `LibraryStore.init_schema` 的 `migrate_schema_columns` 用 `ALTER TABLE ... ADD COLUMN` 幂等补列（不重建表、不丢数据）。
- **采集（`collect`，v58 语义）**：**只从 `resp.reasoning_content` 抽标记，主前缀为 `[Scenario]` / `[Willingness/Intent]` / `[Approach]` / `[Anticipation]`（英文方括号，大小写不敏感、容忍内部空格），同时保留旧中文【场景】/【预想】、意图别名 `[Willingness]`/`[Intent]`/【意愿】/【主动程度】与做法别名 `[How]`/`[做法]`/【做法】**；可见正文不再作摘要来源，只用于违约诊断（`marker_in_text`，含可选段标记）。顺序假定 Scenario → Willingness/Intent → Approach → Anticipation；**scene 与 forecast 都非空才写库，intent/approach 缺失 = 各自空串，不因此 fail-closed**（旧两段/三段输出继续成功）。标记正则表与分段抽取集中在 `core/scene_marks.py`（`SEGMENTS` 表驱动，新增一段只需加一行表项）；四段捕获遇 `<pc_` 控制标签（`<pc_tts>`/`<pc_instr>` 等）立即截断，控制块不落库。`digest_source` 取值域为 `reasoning` / `none`（v53 的 `text` 不再产生；旧库历史 `text` 在面板标注为「可见正文（旧）」）。reasoning 里抽不到完整两段 ⇒ **fail-closed 不覆盖旧值**（旧摘要最多沿用 `scene.max_age_turns` 轮）。
- **discard 原因码（探针 `kv.scene_diag.discard`，9 个）**：`none`（成功）/ `empty_reasoning` / `encrypted` / `marker_missing` / **`reasoning_no_marker`**（正文出现标记而 reasoning 里没有 ⇒ 不覆盖旧值）/ `echo_block` / `window_blocked` / `too_long` / `db_error`。另有 `not_invoked` 不写入：面板按 `handled==0 且 inject_turns>0` 判读为「宿主没调用采集钩子」。
- **指令与注入（v68：默认关闭）**：`scene.enabled` 默认 **false**（三处默认值一致），关闭时不注入该模板、也不采集摘要；**v68 之前保存的老配置由 `core/config_migrate` 自动迁移**——模板未被自定义（缺键 / 等于历史默认 / 等于当前默认）⇒ 把 `scene.enabled` 置 false 并落盘，用户自定义过模板的一律不动，已 false 不重复记（幂等）。开启后 `instruction_text()` 读配置 `scene.instruction_template`（键缺失回落默认指令；键存在但为空/纯空白 ⇒ 不注入该模板，v64 语义见 §9），把占位符 `{turns}` 逐字替换为 `scene.lookback_turns`；默认文本为中文四段固定标记指令（v62；【场景】/【意愿】/【做法】/【预想】+ 英文别名，逐字见 `core/scene_digest.DEFAULT_INSTRUCTION` 与 `_conf_schema.json` 的 default，两者由测试断言双向精确相等；配置页可改写）——**不套 system-reminder 标签**（陪伴插件会清洗控制标签，可能被当控制块处理）；注入方式不变：`extra_user_content_parts` 的 `mark_as_temp()` 临时块（`core/injection.py:131-133`），**不改 `req.system_prompt`**，且不占用 `injection.max_chars` 预算。
- **v62 缺段显性化与配置迁移**：解析器本就认中文别名（`core/scene_marks.SEGMENTS`：intent 含【意愿】、approach 含【做法】），真机失败是模型只写两段而非解析不认；v62 把缺意愿/做法的轮次显性化——探针新增 `missing_segments`（本轮缺的段名，逗号连接；齐全时空串）、`turns_missing_intent` / `turns_missing_approach`（累计轮数，落 `kv.scene_diag`）、`scene_len` / `forecast_len`，**不把 intent/approach 改成 fail-closed**（否则整条摘要作废、注入消失，比缺段更糟）。新增 `core/config_migrate.py`：仅在保存值等于 git 历史默认（v56=e2c7ec4 / v57=b7c03a2 / v58=8a99357，比较前剥 `<system-reminder>`/`<system_reminder>` 包裹并压首尾空白）时才把 `scene.instruction_template` 改为新默认；`scene.digest_max_chars` 300→400、`injection.max_chars` 2000→5000 同规则；用户自改值一律不动，初始化时跑一次并 `save_config_async` 落盘，逐条 `logger.warning` 记「旧值 → 新值」，幂等。**v68 追加同流程一步**：模板未被自定义（缺键 / 历史默认 / 当前默认，比较前同样剥 system-reminder 包裹）⇒ `scene["enabled"] = False` 并记一条 change；自定义过模板的不动，已是 false 不重复记。
- **v63 预算与可观测性**：`scene.digest_max_chars` 默认 **400→1000**（schema 默认/范围同步：40~4000；`core/scene_digest.DIGEST_MAX_CHARS=1000`）。四段改为**各自独立上限**（`core/scene_marks.extract`）：budget≥800 时每段 ≤budget//4（默认 1000 ⇒ 250/段，四段各 200 字合计 800 可完整保留、四段合计 ≤budget）；低于 800 沿用旧口径每段 ≤budget//2（400 预算下仍每段 200，向后兼容），不再让 forecast 被 scene 长度挤占。`core/config_migrate.BUDGET_MIGRATIONS` 新增 `scene.digest_max_chars` 400→1000（与 300→400 并存、同键链式：真机 v62 保存的 400 会一路迁到 1000；仍只改写等于历史默认的值）。探针 `reasoning_sample` 采样上限 300→**2000**，面板能看到四段原文；`marker_*` / `missing_segments` 仍按完整 reasoning 判定，不受采样上限影响。`window_digests` 的 scene/intent/approach/forecast 均为 TEXT 无长度约束（落库无 400 级硬截断，单测锁「四段各 200 字完整落库」）。
- **面板配置（v59 起；v75 校准）**：设置页字段由 `pages/persona_completion/meta-settings.js` 的 `SETTINGS_GROUPS` 定义，`field.key` 允许点分路径（如 `diversity.temperature`）表示二级对象；`views/settings.js` 取值与保存都按点分深拷贝写入 patch（`{judge:{diversity:{temperature:0.3}}}`），后端 `core/setting_store.apply_settings` 按子键合并。字段集合与 `_conf_schema.json` 叶子键**双向集合相等**（`tests/test_panel_frontend_contract.py` 硬断言，并锁死不得出现 `scene.*`）；`core/setting_store.SETTING_DEFAULTS` 同样镜像 schema 叶子键与默认值（`tests/test_panel_scene_settings.py` 断言）。`GET panel/settings` 返回 `data.settings`（当前值）与 `data.defaults`（默认值，与白名单同源）；`POST panel/settings` 保存即热更新并 `save_config_async` 落盘，返回 `changed`/`settings`/`defaults`。v75 起不再返回 `data.effective.scene`（场景摘要整链路停用、配置组已删），路由数不变（仍 36 条）。
- **探针字段（单键 `kv.scene_diag`，只落本地 kv、不进日志）**：`handled / inject_turns / last_ts / last_umo_sha12`（umo 的 sha256 前 12 位）/ `reasoning_chars / reasoning_full_len / reasoning_sample`（单行化头尾样本，v63 起 ≤2000 字：原文 ≤2000 整段返回，超长取前 800 + … + 后 1199；`marker_*`/`missing_segments` 仍按完整 reasoning 判定）/ `has_plain_scene / has_plain_forecast / think_parts / encrypted_parts / marker_scene / marker_forecast / **marker_intent**（v57：第三段标记）/ **intent_len**（v57：第三段字数）/ **marker_approach**（v58：第四段标记）/ **approach_len**（v58：第四段字数）/ instr_turns / **instr_custom**（v56：用户是否自定义了 `instruction_template`，便于判读指令是否被改） / parse_style / digest_source / text_chars / marker_in_text`（正文出现标记）/ **`violation_turns`**（累计「她在正文写标记」的违约轮数）/ **`strip_body`**（当前开关注入快照）/ `stripped / strip_skipped`（仅 `strip_body=true` 时才可能非 0）/ `discard / stored`。
- **防泄漏（默认不剥）**：`scene.strip_body` 默认 **false** ⇒ 不做任何正文改写；仅 `true` 时 `on_response` 在采集之后调用 `scene_text.strip_resp` 按行删除命中的两行（`[Scenario]`/`[Anticipation]` 或【场景】/【预想】，应急；v57 第三段不参与应急剥离），多组件时宁可漏删并记 `strip_skipped=1`。
- **面板**：`GET panel/diagnostics` 在既有响应上追加 `scene`（读侧内存诊断：`scene_source/digest_age_turns/digest_len/reasoning_len/echo_blocked`）与 `scene_diag`（上表字段），路由数不变（仍 36）。

## 可用素材目录（catalog_digest，v61）

- **内容**：只含**章 + 节**（**不含条目**）。每轮把该窗口**被授权种类**（`store.get_target(umo)` + `store.resolve_grant(binding)`，fail-closed；星号展开为 `store.list_types()` 全部 type_id）下的清单拼成一段目录：`#章标题[词,词]` + `##节标题[词]`（题目列 = 各级 `title`，关键词列 = 各级 `triggers`——JSON 数组，解析失败则该节点只留题目；去重后每节点 ≤5 词）。节行**紧跟所属章之后**（保留层级），章/节均按库内 sort_order（类型 sort_order 优先）；**不按场景预筛**、零额外 LLM 调用。清单直查 SQL（`store._rows`）：`Chapter/Section` dataclass 不含 `triggers`，走 `list_*` 会丢关键词。
- **注入**：`PersonaInjector._inject` 在场景摘要行之后追加**裸临时 part**（`_append_part`，不包 MARKER），**不改 `req.system_prompt`**；每轮都注入，不复用 `scene.instruction_every_turns` 跳轮逻辑。stats 新增 `catalog_chars`（本轮目录字数，未注入为 0）。
- **预算（独立于 `injection.max_chars` 的正文预算）**：总上限 `scene.catalog_max_chars`（默认 **4000**，钳制 100~12000）；装填顺序**先全部章、再全部节**（章帽吃满预算时节整段截掉），输出保留层级——节行紧跟所属章之后；有截断时末尾追加一行「…（目录已截断）」，并截到完整行边界保证总长 ≤ 上限。实测只算章+节 language 约 1236 字、intimate 约 3389 字，默认 4000 均不截断（两种类都授权约 4610 字会截断，属预期）。
- **开关**：`scene.catalog_enabled`（默认 true）；**独立门控，不受 `scene.enabled` 影响**（场景摘要关闭时目录仍注入）；关闭时 `build()` 返回空串，注入行为与 v60 逐字一致。`build()` 内部任何异常一律返回空串（注入链路绝不因目录报错而断）。
- **配置来源**：v74 已删除 `_conf_schema.json` 的 scene 组、面板 scene 分组（整链路停用）；本节所述 `scene.catalog_enabled` / `scene.catalog_max_chars` 只剩代码默认值（true / 4000），不属于配置面，不回到 schema。

## 素材登记与去重（import_sources，v26）

- **表**：`import_sources`，迁移在 `core/store_sections.py::migrate_import_sources`（**建表 → 按需补列 → 最后建索引**，幂等；旧库无表/缺列不崩）。字段：
  `realpath TEXT PRIMARY KEY`、`rel`、`sha256`、`size`、`chars`、`type_name`、`type_id`、
  `first_imported_at`、`last_seen_at`、`last_status`、`batch_id`、`entry_count`、`same_as`；
  索引 `idx_import_sources_sha(sha256)`、`idx_import_sources_status(last_status, last_seen_at)`。
  `entries` 追加溯源列 `source_realpath` / `source_sha256`（空串 = 无来源的历史条目，见「修改语义」）。
- **六种 `last_status`**（枚举真源 `core/import_registry.STATUSES`）：
  `imported` 本轮新读到并落库的素材；`skipped_unchanged` 同 realpath 且 sha256 与台账一致 ⇒ 不碰条目、只刷 `last_seen_at`；
  `skipped_duplicate` 内容 sha256 与另一路径相同 ⇒ 只入一份，`same_as` 记首份 `rel`；
  `modified` 同 realpath 但 sha256 变了，登记行带 `old_sha256` 供采纳时精确删旧；
  `missing` 台账里有、本次扫描在其白名单根下已不存在；`failed` 读取失败（OSError），只登记不落条目。
  白名单根下的散文件**不是**登记状态：`core/type_resolve.read_materials` 直接判 `skipped_root_files`，
  不生成登记行（只进诊断与预览计数）。
- **写入时机：运行时只有用户采纳后才写台账。** 扫描/预览（`dry_run=true`、生成方案）只读台账、算计划；计划由
  `import_registry.save_plan` 存 `kv('import_sources_plan:<proposal_id>')`，`core/tidy_apply.adopt` 在**同一事务**里
  调 `apply_sources`（删旧）+ `commit_sources`（补溯源、补种类、写登记行、标 missing）。全量重建/语义整理生成方案时
  计划里放**本次消费的全部素材**（imported/modified/duplicates/unchanged/missing/errors），采纳时一次写全，
  而不是只记新文件——否则「素材清单」会随 id 变化断裂。机械 `Importer.scan(dry_run=False)` 也写台账，但它在落库完成后同事务提交，
  且不是运行时入口（面板与启动自动导入都只产方案），属开发/初始库构建路径的同一口径。
- **修改语义（同路径 sha256 变化 ⇒ `modified`）**：采纳时按 `(source_realpath, source_sha256=old_sha256)`
  **精确匹配**删除该素材的旧条目（含 `entry_vectors`/`entries_fts`，经 `store.delete_entries` 留档），
  再写新条目并把登记行 sha256 更新为新值。`source_realpath` 为空的历史条目永不命中 ⇒
  **旧库无来源的条目不会因该机制被删**。
- **missing 语义**：默认**只报告、不改库**——`commit_sources` 只把 `last_status` 置 `missing` 并刷新
  `last_seen_at`，不删条目；`missing` 计数进面板「将跳过」预览。
- **去重语义（两把键，各管一件事）**：① `realpath` 去重跨白名单重叠目录（父目录与子目录同时配置时同一文件只扫一次，
  `rel` 取首个命中 root，保证种类判定稳定）；② 内容 `sha256` 去重跨路径/跨 root：同内容只入一份，
  其余记 `skipped_duplicate` + `same_as`，诊断 `skipped_duplicate_content` 给 `{file, same_as}` 清单。
- **散文件无条件非法**：`rel` 少于两级（直接位于白名单根）⇒ 没有种类可属，**即使 `default_type` 指定了某种类也不导入**，
  计入诊断 `skipped_root_files`；`default_type` 只作用于一级子目录内的文件（空 = 按目录名分流，非空 = 整批归一）。
- **dry-run 零写入**：预览不建种类（`TypeRegistry(dry_run=True).resolve` 只登记计划）、不写 `import_sources`、
  不增删改条目；唯一副作用是方案预览路径把本次计数写入 `kv('import_registry_preview')`（面板「将跳过 N」数据源），
  不构成库内容变更。
- **面板（路由数不变）**：`POST panel/import` 响应新增 `sources` 附加字段 `{summary, items, registry}`
  （`summary` = 计划计数、`items` = 本批素材、`registry` = `panel_view` 截断 100 行）；
  `GET panel/bootstrap` 新增 `import_sources` 同结构。`views/import.js` 用 `sources.summary` 渲染「将跳过 N」、
  用 `sources.registry` / `boot.import_sources` 渲染「已导入素材」表（missing 用警示角标）。

### 失败可见性契约（2026-12-05）

- `POST /panel/rebuild/full` 与 `/panel/rebuild/full/adopt`：**后台任务**。成功立即回 200 与 `{started:true, apply:bool, progress:{...}}`（progress 为启动瞬间快照）；运行中重复 POST（preview 与 adopt 互斥）回 `{ok:false,status:409,error}`；adopt 缺 `confirm=true` 仍回 400；后台失败不抛 HTTP 500，而是写 `progress.phase='failed'` + `progress.error`，同时照旧写 `kv('last_tidy_health')` 失败诊断。
- **四阶段真实进度（kv `last_tidy_progress`）**：`parse`（解析素材，done/total=文件数）→ `judge`（Jev/decision 裁决，done/total=候选对批次数）→ `blueprint`（LLM 蓝图；它需要 judge 产出的合并操作作输入，故实际执行序为 parse→judge→blueprint→persist）→ `persist`（组装落库：蓝图批次返回后的章/节合并、Jev 名称复核、拆节、触发词重叠、组装 ops、改写收口，再到 save_proposal 序列化与 adopt 落库；done/total=操作数）→ `done`（必带 proposal_id）/ `failed`（必带 error）。阶段边界必写，阶段内每跨 10% 写一次，子步 detail 变化可强制写；看门狗每 5s tick 时刷新 `elapsed_ms`/`updated_ts`（心跳写库最小间隔 2s）；单次运行写入 ≤600 次（收尾 done/failed 必写，不受预算限制）。
- **progress 字段（既有 GET 载荷的 data.progress，不新增路由）**：

  | 字段 | 类型 | 说明 |
  | --- | --- | --- |
  | running | bool | 是否有活的后台任务 |
  | phase | str | parse / blueprint / judge / persist / done / failed |
  | phase_label | str | 中文阶段名（前端直显） |
  | done / total | int | 当前阶段已完成/总数（同阶段内 done 单调不减） |
  | elapsed_ms | int | 运行中按开始时间实时计算 |
  | started_at | str\|null | ISO 时间（UTC，Z 结尾） |
  | message | str | 人话进度/失败说明 |
  | detail | str | **v36** 当前正在处理的具体对象，如「第 6/11 批：候选条目 201–240（共 439）」「解析 a.md（3/12）」「落库操作 120/439」；旧记录为空串。**v38** 起蓝图批次返回后的组装尾部写「组装落库 k/n：<在做什么>」 |
  | updated_ts | float | **v36** 最后一次推进/心跳的 epoch 秒；前端据此外推本地秒数（2s 轮询之间也走字），旧记录为 0.0 |
  | degraded | bool | 是否降级（机械路径/无 provider） |
  | proposal_id | str\|null | 成功后产出的 tidy_proposals id |
  | error | str\|null | 失败原因（phase=failed 时） |

- **进度可见性（v36）**：`detail` 由各阶段回填写入——parse=「解析 <文件名>（i/n）」、judge=「裁决第 k/m 批，候选对 n」、blueprint=「第 k/N 批：候选条目 a–b（共 R）」+ 批结束时 message 带「上一批用时 Xs」、persist=「组装落库 k/n：<在做什么>」（组装期 n=步骤数，落库期 n=操作数）。blueprint 的批开始回调由 `core/tidy_watch.py::blueprint_hook` 接线（`core/tidy_blueprint.py` 只在批循环首行透传批序号/批大小/候选总数），因此**第 k 批开始前** kv 里就能看到 detail 且 done 仍为 k-1。看门狗 `guard` 每 tick 调 `Progress.touch()`：只刷新 `elapsed_ms/updated_ts`，**不刷新** `idle_seconds()` 用的停滞时钟，所以「界面秒数在走」与「停滞判死」互不干扰；心跳写库 ≥2s 一次且计入 `MAX_WRITES=600` 预算。
- **progress 挂载点与单飞**：`GET panel/tidy`（主轮询点）与 `GET panel/tidy/diagnostics` 的 `data.progress` 是同一份 kv（字段一致）。单飞：同一注入库同一时刻至多一个后台重建任务；进程重启后 kv 里遗留的 `running=true` 在没有活任务时归一为 `failed`（message 注明上次未正常结束）。
- `GET /panel/tidy/diagnostics` 增加 `health`（`last_tidy_health`）、`degraded`、`last_failure`；`GET /panel/tidy` 增加 `health`。
- 语义整理降级（`summary.semantic=="none"`）不得当作正常成功静默展示：前端必须显示含「Jev 判定不可用」的降级横幅；方案为空/未落库显示「方案未生成」。
- 诊断 kv `last_tidy_health` 字段：ts/ok/degraded/stage/mode/provider/model/degrade_code/reason/error_type/status_code/body_head/candidates/pairs/batches/questions/prompt_chars/prompt_bytes/advice。
## 注入库备份与回滚（v33）

### 文件与目录
- 运行库快照文件名：`library-<YYYYmmdd-HHMMSS>-<reason>.db`（UTC 时间戳；同秒冲突追加 `-1/-2`）。
- 默认目录：运行库（`library.db`）同级的 `backups/`，即插件数据目录下 `backups/`；可用 `backup.dir` 覆盖（绝对路径或相对数据目录的路径）。
- `manifest.json` 与快照同目录，结构 `{"version": 1, "backups": [...]}`，按创建顺序追加，写入用临时文件 + `os.replace` 原子替换。

### manifest 字段
`id`（文件名去后缀，唯一）、`file`（文件名）、`created_at`（UTC ISO8601，`Z` 结尾）、`reason`（原因码）、`label`（备注，≤120 字）、`size`（字节）、`sha256`（快照文件内容哈希）、`counts`（四层计数 `types/chapters/sections/entries` + `targets`）、`source`（来源运行库路径备注）。

### 原因码
白名单：`manual`（用户手动）、`auto_import`（导入新素材写库前）、`auto_adopt`（采纳整理方案落库前）、`before_rebuild`（预留：重建前）、`before_restore`（回滚前安全快照）。非法原因码直接 `ValueError` 拒绝。

### 保留策略
- `backup.enabled`（默认 true）：false 时**自动触发全部跳过**（手动备份与回滚仍可用）。
- `backup.keep_auto`（默认 10，1~100）：只裁 **auto_import / auto_adopt** 中超出份数的旧份；`manual`、`before_*` 永不自动删除。`prune_auto(keep_auto)` 可手动触发同一策略。
- 去重：新快照 sha256 与最近一份现存备份相同则删除新文件并返回 `status=skipped`（附上一份 id），避免刷屏。

### 回滚语义
`restore_backup(id)` 步骤：① 先对当前运行库创建 `before_restore` 安全快照（绕过 enabled，保证可还原）② 关闭并释放既有 sqlite 连接 ③ 删旧 `library.db-wal/-shm`，把备份文件复制到同目录临时文件（fsync）后 `os.replace` 原子替换运行库 ④ 重新打开连接，`PRAGMA integrity_check` + 与 manifest `counts` 逐项校验 ⑤ 任一步失败自动用 `before_restore` 快照还原并抛 `BackupRestoreError`，不留半替换状态。回滚前校验备份文件存在且 sha256 一致；快照缺失/被篡改直接拒绝。

### 自动触发点
- `core/tidy_apply.py: adopt()` 在写事务**之前**调用 `backup.safe_create("auto_adopt", store=store)`，一次 adopt 只备一次；结果写入返回值 `diagnostics.backup`。
- `core/import_registry.py: apply_sources()`（导入/采纳的唯一写库入口）在写事务之前调用 `backup.safe_create("auto_import", store=store)`；同一批导入只触发一次（`commit_sources` 不重复触发）；已在事务内（adopt 场景）返回 `status=skipped`，由 adopt 的 auto_adopt 覆盖。
- 备份失败只记 warning 与诊断字段，不中断采纳/导入主流程。

### 面板接口（v33b，路由数不变）
面板「注入库备份」区块**不新增路由**：列表与配置随既有 GET 载荷下发，动作复用既有 POST `panel/settings` 的 `body.action` 分发（实现见 `core/panel_actions.py`）。
- `GET panel/diagnostics` → 在既有 `data` 上追加：
  - `backups`：按 `created_at` 倒序的备份列表，每项 `{id,file,created_at,reason,reason_label,label,size,counts:{types,chapters,sections,entries,targets},sha256（前 12 位）,orphan}`；`orphan=true` 表示 manifest 有登记但快照文件缺失（不可回滚）。
  - `backup_config`：`{enabled,keep_auto,dir,dir_actual}`；`dir` 是配置原值（空=默认），`dir_actual` 是解析后的实际目录（`core/backup.py: backup_dir()`）。
- `GET panel/settings` → `data.backup_dir` 同上 `dir_actual`，供设置页显示实际路径。
- `POST panel/settings`：body 带 `action` 时执行备份动作并返回动作载荷（含刷新后的 `backups`/`backup_config`）；不带 `action` 时保持原配置保存语义（写门禁 `weak_auth` 对两者都生效，未配置 `advanced.panel_user_ids` 一律 403）。
  - `{action:"backup_create", label?}` → `{backups,backup_config,created,backup,skipped}`；原因码固定 `manual`；内容与上一份相同返回 `skipped=true`（不算失败）。
  - `{action:"backup_restore", backup_id, confirm:true}` → `{backups,backup_config,restored,counts,before_restore,integrity}`；**必须 `confirm=true`**，缺参数 400 且不动作；全量重建正在运行（`core/tidy_progress.busy`）时 409 且不动作；引擎 `BackupRestoreError` 的 message 原样作为 `error` 透出（status 409）。
  - `{action:"backup_delete", backup_id, confirm:true}` → `{backups,backup_config,deleted}`；**必须 `confirm=true`**，缺参数 400 且不动作；备份不存在 404。
- 原因码中文映射（前端 `views/diagnostics.js: REASON_LABELS`）：manual=手动、auto_import=导入前自动、auto_adopt=采纳前自动、before_rebuild=重建前、before_restore=回滚前。

## 6.4 整理链路 decision 请求契约（v34：请求瘦身 + 停滞看门狗）

- **state 只放规范摘要 + 统计数字**（`core/tidy_payload.build_state`）：语义整理的 state = 渲染后的规范摘要（`candidates` 槽位置空）+「候选 N 条 / 候选对 M 对 / 每批 ≤K 题 / 合并阈值 p」统计 + 判定契约短句；**候选正文绝不整份拼进 state**（v33 及以前的做法实测 tokens=117182、候选 400 ⇒ 上游 HTTP 422）。
- **候选只以短标识出现在问题里**：每条 `questions.instructions` 只含 `id｜标题｜章｜节｜字数` 与「本批真正参与比较的两条候选」的正文字摘要（每侧 ≤`PAIR_TEXT_CHARS=160` 字）；完整候选正文不进请求体。
- **按预算分批 + 发车前体积校验**（`core/tidy_payload.plan_batches / fit_payload`）：每批 ≤`MAX_QUESTIONS=16` 题且估算字符 ≤`MAX_PAYLOAD_CHARS=24000`；请求体 ≤`MAX_PAYLOAD_BYTES=256 KiB`，超限从末题裁剪记 `payload_cap`。单批失败仍「降级但不阻塞」，`diagnostics` 既有字段 `errors_detail/failed_batches/degrade_code/degrade_reason/batches/prompt_chars/prompt_bytes/token_estimate` 语义不变，新增 `state_chars/payload_bytes/payload_cap`。
- **蓝图按批进度**：`last_tidy_progress` 的字段名与前端渲染契约不变；blueprint 期 `done=已返回（含失败跳过）批数`、`total=总批数`、`message="生成蓝图 d/t 批"`、`detail="第 k/N 批：候选条目 a–b（共 R）"`（`core/tidy_progress.begin_blueprint` + `core/tidy_watch.blueprint_hook`；批开始强制写 detail，另有 10% 节流与 ≤600 次/run 预算）。
- **看门狗改为停滞检测**（`core/tidy_progress.guard`）：连续 `_STALL_SECONDS=240` 秒毫无进展（`Progress.idle_seconds()` 增长到阈值）才中止，报错含「连续 240s 无进度」，`stage=stall`；另设 `_REBUILD_MAX_SECONDS=3600` 总硬顶只为防死循环，`stage=timeout`。正常但慢的蓝图（历史 485–547s）不再被总时长误杀。
- **失败建议话术**：停滞/总超时只给中性建议（重跑全量重建 + 看诊断页），**不**归因 Jev token 上限、**不**推荐机械整理；仅 decision provider 调用失败导致的降级才给「仅影响候选合并判定，不影响出方案」的限定说明。


### 6.5 入库内容质量硬闸门（v37）

- 人称归一在**落库前**由代码机械执行，不依赖 LLM 遵守提示词：亲密互动类（含 declared 第一人称规范）正文中「女方」「指自己的她」→ `我`，「男方」「指用户的他」→ `你`；`她们/他们/其他人` 等词不参与替换。
- 归一后仍存在禁用人称词的条目 **拒收**（fail-closed，宁可丢条不进库），计数 `rejected_person`。
- 条目正文命中素材头（`教材编号`/`版本 v`/`教材性质`/`学习目标`/`训练目标`/`练习与验收` 等）或元话语词表 ⇒ 拒收，计数 `rejected_material`；词表复用 `core/entry_filter.py`。
- 章级：先按名称相似度（中文 bigram / 英文词，阈值 0.8）合并近似重复章（被并章的条目重挂保留章），再拒收上游过程章（`接入`/`排障`/`延伸阅读`/`对照演练`/`质量验收`/`附录` 等），计数进 `chapters_rejected`/`chapters_merged`。
- 章/节名称与数量仍由语义整理蓝图决定，不由素材文档结构决定；本闸门只做**否决与合并**，不生成结构。

### 6.6 召回回归修复与触发词兜底（v75）

- **query 扩展恢复且与 scene.enabled 解耦**：`core/query_build.py`（自 pipeline 拆出）组串规则为「reasoning.enabled=true 且后缀非空 ⇒ reasoning 后缀，否则 `scene_digest.stored_extension` 只读扩展」；扩展段整体 ≤150 字，两者皆空时 query 逐字不变；query 总长仍 ≤2000 字。stored_extension 只读 `window_digests`、保留原 age/turns_seen 过期判断，**不检查 scene.enabled、不产 marker**；**「不写库」的准确语义 = 不改写任何行数据且不发起写事务**（读走 `load_digest(ensure=False)` 只读分支，表缺失/任何异常 fail-open 返回空串）；`_conf_schema.json` 仍无 scene 组，面板仍只有 reasoning.enabled 一个开关。**A（本扩展）为过渡止血：只在读侧止损，采集自 v74 起已停用（main.py 不再调 `scene_digest.collect`），旧行超龄（`max_age_turns`）后自然失效；长期靠 B（bigram 滑窗归一）保证长 query 仍可召回，恢复采集另立后续任务。**
- **bigram 归一改为滑窗**：`core/recall_lexical.py` 把 query 切成 24 字、步长 12 的重叠窗口，逐窗按 idf 命中覆盖率归一后取最高分，阈值仍 `MIN_FTS_SCORE=0.15`；短 query（≤一个窗口）与原归一逐字等价。长 query（近轮尾部/扩展段）不再因整段权重和恒为零命中。
- **forced_top1 最低分下限**：`core/judge_choice.fill_by_budget` 仅在最高概率 ≥ `max(0.30, judge.entry_threshold*0.6)` 时才强制注入 1 条；否则本轮不注入，skipped 记 `forced_top1_floor` 并写入 reason 与 turn_logs。`core/selection.py` 语义不变（只排序）。**该下限是行为变更（非纯修复）：概率低于下限时本轮不注入，旧版会强选一条。** v78 起 `judge.entry_threshold` 默认 0.45 ⇒ 下限 = max(0.30, 0.45*0.6) = 0.30（旧默认 0.55 ⇒ 0.33）；阈值只下调到判官明确「多数倾向贴合」的区间，低于下限仍 fail-closed。
- **静默降级可观测**：RecallEngine 新增 `vector_skip` / `vector_dim_mismatch`；no_embedder 与「向量维度与查询不一致」各打一条 WARN（不打 query 正文；进程级按原因码去重，同码后续只计数不刷日志），pipeline reason 翻译为 `recall_skip:no_embedder` / `recall_skip:dim_mismatch`。
