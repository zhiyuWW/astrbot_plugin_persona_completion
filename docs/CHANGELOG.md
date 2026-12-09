# 变更日志（CHANGELOG）

> 只追加、不改旧条目；按时间正序排列（最新在最下方）。日期取自 git 提交日期。
> 每条包含「`## 日期 · 标题`」与要点；用户可见行为变化必须记录。

## 2026-12-05 · v0.1.0 插件实现

- 首次落地插件主体：`main.py` 装配 + `core/` 业务模块（存储/导入/重建/召回/裁决/注入/身份桥）+ `pages/persona_completion/` 原生 JS 面板 + `tests/` 单测 + `tools/gate.py` 门禁。
- 存储：SQLite（WAL、写锁、可嵌套事务），11 张表 + FTS5/LIKE 兜底；条目 ID 规则、修订历史、向量缓存、导入/重建历史、turn_logs。
- 导入：12 份素材无损解析（覆盖校验）、20 章映射、三级去重合并、dry-run 报告、幂等重复导入 0 新增。
- 重建：确定性五指标需求度（I/O/F/D/G）+ 硬触发 + k-means 聚章/超长拆分 + 字符多重集签名无损校验与回滚。
- 注入：两步流水线（召回 → 决策裁决 → 权限过滤 → 临时块注入），只写 `extra_user_content_parts` 的 `mark_as_temp()` 块，不改 `system_prompt`，异常/超时静默降级。
- 面板：18 条 REST 路由 + 6 个标签页（注入对象/提示词库/导入/重建/设置/诊断）。

## 2026-12-05 · 复审 P0/P1 修复

- 面板写操作改为 **fail-closed**：未配置 `advanced.panel_user_ids` 时一律 403，只读接口放行并标 `weak_auth`；新增 `core/panel_guard.py` 统一信封/异常兜底/鉴权。
- 导入目录改 **realpath 白名单**（`source.import_dirs` 及其子目录，按分隔符边界比较），越界一律 400。
- 新增窗口类型门禁：`injection.allowed_window_kinds` 默认仅 `private`，群聊需显式配置。
- 存储一致性/无损校验补强：导入四项校验（覆盖、全量拼接、起始行、非空起始）、删除留档（修订 + `batch_delete` 快照）、重建签名不一致即回滚。
- 身份桥：外部陪伴 sqlite 严格 `mode=ro` + TTL 缓存 + 失败回退缓存与 degraded 原因。
- 测试补充：面板鉴权/导入白名单/窗口门禁/存储一致性/无损导入等用例。

## 2026-12-05 · 打包脚本

- 新增 `tools/package.sh`：产出符合 AstrBot 插件目录结构的安装包（`dist/` 为构建产物，不入库跟踪业务逻辑）。

## 2026-12-05 · 面板 bridge 修复

- 面板页初始化失败修复：插件页是宿主注入的 `sandbox` iframe（无 `allow-same-origin` ⇒ 不透明源），页内直连 `/api/v1` 拿不到 dashboard 凭据；前端网络层改为优先走 `AstrBotPluginView.apiGet/apiPost` 宿主 bridge，直连 `fetch` 仅作独立打开时的兜底。
- bridge 适配：`ready()` 就绪等待（2500ms 超时降级）、查询串拆成 `params`、DELETE 改走 POST 孪生路由（`panel/targets/delete`）。
- 文档：在 `README.md` 故障排查与 `docs/ARCHITECTURE.md` 面板契约中补充本原因与结论。

## 2026-12-05 · 面板错误常驻 + 通道诊断

- 面板错误提示改为**常驻显示**（点击关闭），不再 3.2 秒自动消失，便于一次性复制完整失败原因。
- 前端网络层把两条通道的失败原因合并进错误信息：未加载宿主桥（`AstrBotPluginView` 未定义）/ `ready()` 超时 / 宿主桥返回 / 直连失败，各自带通道名与底层文案。
- 业务错误（宿主桥已送达且返回 `ok:false`）不再触发直连重试，避免重复请求掩盖真实原因。


## 2026-12-05 · 面板初始化失败根因修复（bridge 误用）

- **根因**：`pages/persona_completion/api.js` 的 `waitBridge()` 返回的是 `view.ready()` 的 resolve 值（首帧 context 元数据），却被 `request()` 当作 bridge 调用 `view.apiGet(...)` ⇒ `TypeError: view.apiGet is not a function`。该异常被 catch 吞掉后静默降级为沙箱内直连 `fetch`，而沙箱 iframe 是不透明源，预检 `OPTIONS` 405 且无 `Access-Control-Allow-Origin` ⇒ `Failed to fetch` ⇒ toast「面板初始化失败：Failed to fetch」。
- **修复**：`waitBridge()` 在 `ready()` 完成后显式返回 `window.AstrBotPluginView`；桥可用时请求不再降级直连。
- **真机取证（dashboard 127.0.0.1:6185 沙箱 iframe）**：`bridge-sdk.js` 200、`AstrBotPluginView` 存在、`ready()` 正常 resolve、直接调 `apiGet("panel/bootstrap")` 成功返回完整数据；页内直连请求预检 405 + CORS 拦截。
- **回归**：新增 `tests/test_panel_api_js.py`（Node 真跑 `api.js`）：桥可用时必须走 `apiGet` 且 `fetch` 调用数为 0；桥超时后必须报出「宿主桥：ready() 超时」且尝试两条直连基址。

## 2026-12-05 · 面板交互重构 + 类型可扩展 + 提示词库空库修复

- **提示词库空库修复（根因双管齐下）**：打包链路（`tools/install.sh`、`tools/package.sh`）随包携带 `devdata/library.db` 且不再排除 `library.db`；新增 `core/bootstrap.py` 首次启动引导——数据目录 `plugin_data/<插件名>/library.db` 为空且未引导过（kv `devdata_seeded`）时从 `devdata/` 复制一次，用户清空库后不回灌。此前仅随包带 devdata 无效，因为运行时读的是 plugin_data 目录。
- **面板拆分与 7 条交互改进**：`app.js` 只留侧栏路由/懒挂载；新增 `ui.js`、`meta.js`、`meta-settings.js`、`views/*`（7 个视图）。注入对象改为一行一窗口紧凑表格（类型多选 chips、单一三态注入状态列、未绑定角标），新增按功能批量设置（勾选后统一注入状态/类型/边界上限，并提示作用范围）；列头与选项统一 `?` 悬停人话说明；每页刷新按钮 + 切页自动刷新；提示词库为类型 → 章节折叠树 → 条目分页 + 关键字过滤，空库给可操作引导；重建页/设置页每个参数一句说明 + 推荐值 + 分组「一键填入推荐配置」。
- **类型可扩展（新增 4 条路由，18 → 22）**：`GET /panel/types`、`POST /panel/types`、`POST /panel/types/delete`、`POST /panel/targets/batch`；新增 `core/panel_actions.py` 承载类型增删改与批量动作，`core/store.py` 增 `delete_type`。类型管理页支持新增/改名/排序/启停/删除（有条目 409、仅有空章节二次确认）。前端所有涉及类型的界面按「≤6 chips、>6 下拉 + 横向滚动」自适应，视图层不出现任何硬编码 type_id。
- **测试/门禁**：`tests/test_panel_frontend_contract.py` 改为递归扫描全部面板 JS（路由覆盖、禁止视图内 fetch、禁止硬编码类型 ID、视图模块化与行数上限）；`tests/test_integration_smoke.py` 的路由数断言改为从 `_ROUTE_SPEC` 动态推导；CODE-MAP 刷新为 22 条路由。
- **文档**：SPEC §8、DESIGN §1/§5（新增 §5.4 展示规范与初始数据）、ARCHITECTURE 面板契约同步为 22 条路由；README 补充 devdata 与面板新交互说明。

## 2026-12-05 · 类型层级化 + 重建时提议拆分新种类

- **默认零注入锁定**：新窗口没有 `targets` 行即未授权（`TargetBinding.mode` 默认 `off`），流水线直接 skip；补回归测试锁死，面板/导入/重建/提议生成都不会自动创建或改写 binding。
- **种类 = 最高层级**：种类只由用户手动授予窗口（`allowed_types`），章节由插件自动维护；类型页顶部固定层级说明。
- **新增类型必须写边界说明**：POST `panel/types` 新增时 description 为空 → 400「类型必须填写一句边界说明」；更新已有类型不强制，避免历史数据卡住。
- **拆分提议（新增 3 条路由，22 → 25）**：`GET panel/proposals`、`POST panel/proposals/generate`、`POST panel/proposals/decide`；新增 `core/rebuild_split.py`（有向量 k=2 确定性 k-means、无向量章节级启发式；只读库、绝不自动应用）+ `core/proposals_store.py`（`type_proposals` 表 DAO，老库启动自动补表）+ `core/panel_proposals.py`（列表/生成/决定逻辑）；accept 在事务内建新类型 + 「迁移条目」章 + 迁移条目，reject 只改状态。
- **面板**：重建页新增「类型拆分建议」区与审阅抽屉（可改名字/边界说明、勾选迁移条目、实时显示迁移后条数）；类型页展示边界说明与条目数。
- **测试/文档**：`tests/test_rebuild_split.py`（向量/启发式/去重/采纳/忽略/400/403/老库补表/零注入）、panel smoke 补 description 必填、pipeline 补默认 skip、前端契约补三条路由；SPEC §8、DESIGN §5.5/§8、ARCHITECTURE、README 同步，CODE-MAP 刷新为 25 条路由。

## 2026-12-05 · 拆分提议启发式修复（真机暴露的过度提议）

- **根因**：无向量降级路径把「章节标题词面 Jaccard」当主项（与正文各 0.5）。章节标题本来就跨主题不共享词 ⇒ 标题项恒为 0，簇间相似度被压到 0.00~0.01，任何「标题不同 + 条目 ≥5」的章节都会被提议拆分。真机 devdata（2 类型/20 章/297 条）实测产出 2 条提议且 rationale 均为「簇间相似度 0.00」，与「宁漏报不误报」相反。
- **修复**（core/rebuild_split.py）：① 正文先归一化——去标点与高频虚词（STOP_CHARS），再做字符 3-gram；② 簇间相似度改为 0.8×正文 3-gram Jaccard + 0.2×标题词面 Jaccard（TEXT_WEIGHT / TITLE_WEIGHT），标题降为辅助项；③ 新增簇内凝聚门槛 IN_SIM_MIN=0.06（候选章节抽样条目两两正文 3-gram Jaccard 均值，低于它说明簇本身松散），并计算原类型剩余部分的簇内凝聚度；④ rationale 改为「簇内凝聚 X · 簇间相似度 Y · 剩余凝聚 Z · 原类型 N 条与候选 M 条 · 涉及章节：…」；⑤ 启发式候选章节数上限 CHAPTER_CANDIDATE_MAX=12、凝聚度抽样 COHESION_SAMPLE=20（控耗时，真实库 0.03s 出结果）。
- **实测（devdata/library.db 副本，无向量）**：修复前 2 条提议、相似度 0.00；修复后 0 条提议（20 个章节簇内凝聚 0.0014~0.0273 全部 < 0.06）；随机打散章节的虚构对照 0 条；合成两簇紧致样本 1 条（簇内 0.93 / 簇间 0.00）。
- **测试/文档**：tests/test_rebuild_split.py 新增 5 个用例（松散章节不提议、标题不同但正文相同不提议、停用词/标点归一化、阈值契约、rationale 同时报告两种凝聚度）；SPEC §8、DESIGN §5.5/§8 同步阈值与 rationale 格式。

## 2026-12-05 · 拆分提议凝聚门槛改为用户可调

- **配置键**：新增 `rebuild.split_in_sim_min`（float，默认 0.06，范围 0.02~0.50，越界钳制）。数值越低越容易提议拆分、但边界判断越不可靠：0.03 更积极 / 0.06 平衡（只在高度模板化或近重复条目时提议）/ 0.10 只提非常确定的。
- **后端**：`rebuild_split.propose_splits(store, ..., in_sim_min=None, config=None)` 门槛优先级 = 显式参数 > 插件配置 > 默认 0.06；新增 `resolve_in_sim_min(config, value)` 做钳制与说明。`GET panel/proposals` 与 `POST panel/proposals/generate` 都回显本次生效的 `in_sim_min`（generate 另带 `in_sim_min_note` 说明钳制原因），generate body 支持可选 `in_sim_min`。
- **面板**：设置页「重建」组新增「拆分提议凝聚门槛」（一句人话说明 + 推荐 0.06 + 0.03/0.06/0.10 提示）；重建页生成按钮旁显示当前生效门槛，0 结果时解释「当前门槛 X：库内没有足够凝聚的独立簇」并指引调低门槛或接入 embedding 走向量路径。
- **测试**：默认 0.06 与调低到 0.03 的同一份构造数据对比（0 → 1 条）、配置读取优先级、body 越界钳制、GET/generate 回显、设置页配置键契约。

## 2026-12-05 · 四层注入库重建 + 语义整理 + 可编辑提示词

- core/importer_parse.py / core/importer.py 重写：种类 → 章 → 节 → 条目四层解析；正文彻底去掉结构记号（第X章/第X节/【】/纯数字行/标题行）；双口径无损校验（字符多重集对账 + 抽样逐行重建）。
- devdata/library.db 真实重建：12 个素材文件、解析 559 条、入库 558 条、114 章、300 节、正文 115265 字符；旧 297 条库作废不迁移。
- 新增 core/tidy.py + core/tidy_apply.py：确定性预筛 → decision provider 分批布尔裁决（合并重复）→ 预览 → 用户确认后单事务落库；无 provider 自动降级机械路径；merge/rewrite 前正文写 entry_revisions。
- 新增 core/rebuild_full.py：全量重建（先归档旧条目再清库、单事务采纳、落 rebuild_history）；新增 4 条面板路由。
- 新增 core/tidy_prompt.py + prompts/tidy_system.md：三段式提示词，首次 seed 到数据目录、永不覆盖用户编辑、保存只警告不阻止、sha256 进诊断；新增 4 条提示词/诊断路由。
- 面板：注入库改为四层可折叠树（默认折叠、关键词过滤、分页加载、条目即点即看/可编辑）；新增「全量重建」「整理提示词」页；移除边界档 UI 与配置（default_boundary_level）。
- 测试：新增 tests/test_tidy_prompt.py（8 项）；tests/test_importer.py 重写覆盖四层与无损校验。

## 2026-12-05 · 修复轮：文档/提示词/docmap 对齐实现

- `tools/docmap.py`：路由解析支持 `_ROUTE_SPEC + TidyRoutesMixin.EXTRA_ROUTES` 字符串拼接（此前只取左操作数，CODE-MAP 漏登 8 条新路由且 `--check` 自洽假绿）；新增「解析路由数 < 33 直接失败」自检。CODE-MAP §4 现为 33 条。
- `prompts/tidy_system.md`：按用户裁定把两个维度拆开——①「合并重复 / 拆分过长 / 润色措辞 / 改写表达」允许（表达程度）；② 禁止新写内容、新增事实、改变原意（含义内容）；清理旧 JSON-op 残留（text 字段 / merge 必须给完整 text），并写明整理分两步：Jev 判定哪些该合并，合并/拆分/润色由 LLM 改写步骤执行。三段章节与四个槽位保留。
- 文档：README / SPEC / DESIGN 移除已失效的 `default_boundary_level` 与 `max_boundary_level` 描述（DB 列保留、运行期不再读写）；DESIGN §3.3 标题区分确定性 `rebuild()` 与全量重建/语义整理。
- 面板：整理提示词页「保存后立即清空缓存」改为如实说明（实际无缓存、每次读盘）；四个新页（全量重建 / 整理提示词 / 诊断 / 注入库四层树）补充用途、推荐做法与判读方式。

## 2026-12-05 · 语义整理升级为 Jev 判定 + LLM 改写两步互补，并由蓝图决定章/节

- 新增 `core/tidy_blueprint.py`：LLM（chat 通道）产出「种类→章→节→条目」结构蓝图与润色改写；Jev（decision 通道）分批判定名称是否合适、节是否过长需拆、条目是否重复合并；全部调用带超时，单批失败不阻塞其余批。
- 章/节的数量、名称、归属、顺序改由语义整理蓝图决定；素材标题层级只作内容线索，不再作为结构来源。条目正文唯一来源仍是素材原文，改写用「数字子集 + 原文 3-gram 覆盖率」硬校验，不通过即拒收并保留原文。
- `core/tidy_apply.py` 补齐 `create_chapter` / `move_section` / `move_entry` 落库；entry_id 不变、单事务、失败整体回滚；采纳前必须 `status=pending`；结构 op 与 merge 一并写入 `tidy_rollback:<id>` 支持回滚。
- 诊断补齐：provider/model、提示词 sha256 前 8 位与是否用户编辑、候选数、批次数/每批条数、token 估算、蓝图章/节/条目数、ops 类型分布、改写拒收数、降级原因、总耗时。
- 面板「重建」预告返回蓝图树（preview.blueprint）；修正整理提示词保存提示语（本模块无内存缓存，保存即生效）。
- 整理提示词扩写为两段式职责（判定段 / 生成段），保留原有三段结构与槽位。

## 2026-12-05 · provider 用户可选配（判定 / 改写 / 嵌入 / 重排）

- **配置**：新增 `tidy` 组——`chat_provider_id`（string，默认 `""`，`_special=select_provider`，配置页原生渲染 provider 下拉）与 `chat_model`（string，默认 `""`，留空=该 provider 默认模型）；`main.py:SETTING_DEFAULTS` 同步默认值。
- **改写/语义整理真接线**：`core/panel_tidy.py:_chat_provider` 改为按配置 id 在 `get_all_providers()` 中实时比对命中，未配置/失效/无 text_chat 时静默回落第一个可用文本 provider（不调用 `get_provider_by_id`、不刷 warning）；`chat_model` 非空时经 `_ChatModelOverride` 透传到 `text_chat(model=...)`，不改 `core/tidy_blueprint.py`。
- **重排序真接线**：`core/recall.py` 新增 `resolve_rerank_provider`/`make_reranker`（`rerank_provider_insts` 实时比对 + 静默回落），`main.py:_build_runtime` 注入 `RecallEngine(reranker=...)`；无可用 provider 为 None，不重排、不报错。
- **嵌入**：`main.py:_embedding_provider` 改为与 `get_all_embedding_providers()` 实时比对命中才用，失效 id 不再触发宿主 warning。
- **面板**：`GET panel/bootstrap.providers` 新增 chat 类且每项补 `model`（`{id,name,model}`）；设置页新增「语义整理（改写）Provider」下拉 +「模型覆盖」输入，下拉选项显示默认模型名，模型输入下方实时显示当前 provider 模型；403 fail-closed 文案原样展示。
- **诊断**：`GET panel/tidy/diagnostics` 新增 `providers`（来源 config/fallback/none、原因、生效模型、四类配置 id）。
- 测试：新增 `tests/test_provider_config.py`（14 项：命中/失效静默回落/无配置回落/无 provider/模型透传/brief 含 model/重排序接线与回落/schema 键）。

## 2026-12-05 · 面板路由补登 `POST /tidy/rollback`

- 回滚已采纳整理方案的路由 `POST /astrbot_plugin_persona_completion/panel/tidy/rollback` {proposal_id} 已在 `TidyRoutesMixin.EXTRA_ROUTES` 注册（路由总数 34），本次补进 `docs/SPEC.md` §8 路由表（此前文档漏登），并随 `tools/docmap.py` 刷新 CODE-MAP。

## 2026-12-05 · 重建取向量协程未 await 修复

- 新增 `core/embed_sync.py`：运行中事件循环下改用独立线程 `asyncio.run` 取真实向量（默认 30s 超时），失败/超时先 `close()` 协程再降级 `None` 并 `logger.warning` 记录原因（不含正文）；`core/rebuild.py` 的 `_embed_sync` 改为该模块别名，消除 `RuntimeWarning: coroutine 'Embedder.embed' was never awaited` 与静默哈希向量降级。

## 2026-12-05 · 修正：线程内新循环在真机不可用 + 注入库读取失败根因（前端 expanded 初始化）

- **A 取向量（真机实证修正上一轮结论）**：把协程丢进子线程新事件循环执行，在 AstrBot 4.30 + Ollama embedding 真机上**不可用**——provider 的 aiohttp 连接池绑定宿主主循环，子循环里 TCPConnector 解析 DNS 抛 `Task ... got Future ... attached to a different loop`，还会污染主循环后续 embedding 调用（`core/recall.py` 连续批次失败）。`core/embed_sync.py` 改为：无运行循环仍走 `asyncio.run`；有运行循环立即 `close()` 协程并降级 None（reason=`loop_thread_no_embed`），不建线程、无 RuntimeWarning、不触发 provider 报错。新增 `embed_async()` + `RebuildEngine.aprecompute_vectors()` + `rebuild_run()`：面板等 async 入口在调用方事件循环里 `await embedder.embed()` 并把真实向量落库，随后同步重建复用（`core/recall.py` 惰性补算路径不动）。
- **B 注入库读取失败根因**：**不是**旧库 schema 不兼容。真机两份真实库（用户库 297 条/20 章、随包库 558 条/114 章）只读副本上用宿主 python 逐个调 `list_types/list_chapters/list_sections/list_entries/_entry_summary` 全通，`GET panel/library` 返回 ok；旧表缺失由 `init_schema` 的建表/补列迁移覆盖。真因在前端 `pages/persona_completion/views/library.js`：`expanded` 只初始化了 `{sections, entries}`，`render()` 访问 `expanded.types[type.type_id]`（章同理）抛 `TypeError: Cannot read properties of undefined (reading 'intimate')`，被 `load()` 捕获成「读取注入库失败」。Node 真实 payload 复现后改为初始化四个桶。
- **错误透出**：`core/panel_guard.py` 的 `@safe` 500 响应体在固定文案后追加异常类型与首行消息（不含正文/堆栈，完整 traceback 仍只进服务端日志），面板可显示可读原因。
- **测试**：`tests/test_embed_sync.py` 重写（运行中循环→None/零警告/不建线程/理由正确、无循环 async 真向量、同步原样、异步抛异常→None、`embed_async` 与 `aprecompute_vectors``rebuild_run` 落库真向量）；新增 `tests/test_panel_api_read.py`（老 schema 库兼容读、四层 payload 字段、500 错误体含类型与首行、Node 跑真实 `library.js` 渲染回归）。



## 2026-12-05 · 隔离硬化：未知窗口类型 fail-closed + 种类授权空=未授予 + 吸收标签转义

- **FIX-1 窗口类型未知默认阻断**：`core/pipeline._window_kind_reason` 在 kind 为空（resolver 缺失/陪伴桥不可用/UMO 约定不一致）时不再放行，返回 `window_kind_unknown`（写进 skip 原因与 turn_logs.reason）；新增配置 `injection.allow_unknown_kind`（bool，默认 false，附中文说明「未知窗口类型的兜底放行，默认关闭更安全」）。私聊/群聊能正常解析 kind 的路径行为不变。
- **FIX-2 种类授权 fail-closed**：新增 `core/pipeline.type_allowed(allowed, type_id)` 统一判定——`[]`/NULL/缺键 ⇒ 零候选零注入（未授予任何种类），显式全部种类用通配 `["*"]`；`core/pipeline._apply_permission` 与 `core/recall._eligible_entries` 全部改走该 helper（去掉两处 `if allowed and ...` 空列表放行），召回在未授权时提前返回、不扫库。面板批量设置种类：空提交返回 400「需要至少选择一个种类；全部开放请用「全部种类」」，`"*"` 原样写入。库内既有空 `allowed_types` 行保持 fail-closed，不自动迁移。
- **FIX-3 turn_logs 只存 query 摘要**：`core/pipeline._record_turn` 的 `query` 列截断到 120 字符，超长时把完整长度以 `query_len=N` 追加进 `reason`；不新增列、不迁移。
- **FIX-4 吸收标签转义**：`core/pipeline.escape_absorb_tags` 把注入正文里的 `<relation>`/`</relation>`、`<system_notice>`/`</system_notice>` 转成 HTML 实体后再拼 block，避免 memory_companion 的「关系吸收」（扫描全部 extra_user_content_parts、按「人」写 profile）把 A 窗口文本带到该用户其他窗口；其余正文字符不变。`core/injection._inject` 注入后校验自有块仍在，被其它插件清掉时记 warning。
- 测试：新增 `tests/test_isolation.py`（9 项：A→B 不泄漏、两窗口交替只含自己种类、asyncio.gather 并发不串块、未知 kind 双向、空/通配判定、面板批量 400、turn_logs 摘要与不含正文、吸收标签转义）。既有断言随新语义更新：`tests/test_pipeline.make_config` 默认 `allow_unknown_kind=True`（未知 kind 语义单测改为显式 False）、`tests/test_integration_smoke` 中 `allowed_types=[]` 改 `["*"]`。

- 前端/默认值收尾：`views/targets.js` 的「不限」→「全部种类」（提交 `["*"]`，不再提交 `[]`）、批量类型选项同步；单行保存清空种类时二次确认「未授予任何种类」；`main.py` SETTING_DEFAULTS 补 `allow_unknown_kind: False`；`docs/DESIGN.md` 补 fail-closed/通配/未知 kind 默认阻断/query ≤120 字摘要四项契约。

## 2026-12-05 · 第一人称过滤 + 三套提示词 + 时间戳双向同步
- 新增 prompts/content_norms.md（共享内容规范，含第一人称规则）经 {{content_norms}} 槽位注入入库/维护两套提示词。
- 新增 prompts/maintain_system.md（维护/重建提示词），与 prompts/tidy_system.md 并列；两文件头写 updated_at。
- 语义整理新增第一人称过滤：改写须过「数字子集 + 原文 3-gram 覆盖率 + 第一人称校验」，不过则保留原文并记 rejected；无 chat provider 降级并明确标注。
- 提示词加载按 updated_at 时间戳双向同步（磁盘/插件以最新为准），面板保存带 base_updated_at 乐观锁（409 不覆盖）。
- 面板「提示词维护」三 tab（入库整理 / 维护重建 / 共享内容规范）+ 候选经验/技巧采纳。

## 2026-12-05 · 出库思维链渲染 + 注入判定可见性

**出库 CoT（思维链）渲染**：入库不再做格式改造（只保留视角归一），改为注入前由 `core/cot_render.py` 渲染——
默认 `injection.cot_mode=template` 同步纯模板、零 LLM、毫秒级，只加「情境/触发：」「步骤 1）」与「注意：」标签，不改字句；
`llm_cache` 借文本 provider（`get_all_providers()` 活体列表 + 静默回落，不用 `get_provider_by_id`）按「entry_id+正文sha」缓存，
超时（`injection.cot_llm_timeout`，默认 0.8s，整体受注入 2.5s 约束）或失败一律回退模板/原文，绝不抛出。库内正文与 DB 全程不变。
面板设置页新增「出库思维链渲染」「思维链渲染模式」「LLM 渲染超时」三项。

**注入判定可见性**：新增 `core/injection_log.py`，每次 `on_llm_request` 判定都写一条 INFO（统一前缀 `[persona_completion]`）
并进内存环形缓冲（最近 50 条）。注入日志含窗口 umo、授权种类数、候选数、判定 relevant/overall、采纳条目数与 id 前缀、注入字符数、
CoT 步数与耗时、总耗时；不注入日志必带原因码（`no_grant / type_not_allowed / no_hit / judged_irrelevant / timeout / error` 等）。
不打印用户原文与注入正文。诊断页新增「最近注入记录」区块（数据来自既有 `/panel/diagnostics` 的 `injection_log` 字段，未新增路由）。

**结构**：CoT 应用逻辑下沉到 `cot_render.apply_to_selected`；导入路由拆到 `core/panel_import.py`；
数据目录/嵌入 provider 选择辅助下沉到 `core/bootstrap.py`。三个文件行数回到 ≤400。

## 2026-12-05 · 种类授权改为按名称生效（fail-closed，修复全库重建后默认全种类注入）

- **根因**：授权只存 `type_id`（`targets.allowed_types`），种类改名后 id 不变 ⇒ 旧授权继续生效、重建后旧授权静默绑定到新内容；前端未绑定窗口默认提交 `allowed_types=["*"]`（`pages/.../targets.js`）导致保存即全量放行。
- **修法**：`targets` 新增 `allowed_type_names TEXT NOT NULL DEFAULT '[]'` 名称快照（`core/store.upsert_target` 服务端写入，不信任前端）；判定改走 `store.resolve_grant`——按名称在当前 `types` 表解析，名称已改名/删除 ⇒ 该授予失效、零注入，`reason=grant_stale_name`（`core/injection_log` 新增原因码）。`"*"` 仅当用户显式选择「全部种类」时存在。
- **默认零注入**：未登记窗口、空授权、旧库无名称快照的历史行一律零候选零注入；导入/重建/adopt 路径不创建、不改写、不扩写任何 `targets` 授权。
- **迁移**：`core/store_sections.migrate_grant_columns` 幂等补列，**先加列再建索引**（历史 `no such column` 教训），老库不崩；旧行不自动回填名称（安全优先，需用户重新授予）。
- 测试：新增 `tests/test_grants_rebuild.py`（9 项：改名失效、同名重建仍生效、未登记/空/未知授权零注入、`"*"` 仅显式且 adopt 不产生、跨窗口隔离、老库迁移幂等、写侧空提交 400）。

## 2026-12-05 · 四层触发词接线 + 入库闸门落库收口

- **生成**：`core/tidy_blueprint.py` 解析 LLM 蓝图的三层触发词（`chapters[].triggers` / `sections[].triggers` / 顶层 `entry_triggers`），
  缺失走 `triggers.fallback_triggers` 机械补足并按层计入诊断（`triggers_fallback_chapters|sections|entries`）；
  `create_chapter`/`create_section`/`create` 三类 op 携带 triggers，`_merge_tree`/`_split_long` 保留词表。
- **落库**：`core/tidy_apply.adopt` 逐条 `store.set_triggers`，章/节/条目三层真正写进 `triggers` 列；
  `adopt()` 新增 `diagnostics.triggers`（`triggers_set_*` / `triggers_fallback_*`）。
- **闸门**：入库前 `create`/`rewrite` 统一走 `core/entry_filter.screen`，拒收按原因码计数进
  `diagnostics.entry_filter.reasons`（`title_only`/`ai_subject_left`/`data_table`/`structure_residue:*` 等），
  被拒 op 进 `rejected[]`，不静默丢弃。
- **归并信号**：蓝图诊断新增 `trigger_overlap` 与 `blueprint[].overlap_hints`（同层触发词 Jaccard ≥ 0.5 只建议归并，
  不自动合并），审阅页可见。
- **面板**：`panel/library`、`panel/entry`、`panel/types` 载荷附四层 triggers（含 `trigger_maps.types`）；
  库/整理两视图逐层显示「触发词：…」与归并提示。
- **修复**：`core/store_sections.get_triggers` 把 id 列名当表名用（`SELECT ... FROM chapter_id`），
  `sqlite3.Error` 被吞成 `{}`，导致读路径恒空、召回加权与面板触发词全部失效；改为 `FROM <layer>` 后读回正常。
- 测试：新增 `tests/test_triggers.py`（7 项：迁移幂等与旧库 NULL 不崩、四层生成+落库读回、缺词降级计数、
  归并建议进诊断、召回加权正/零分、面板四层载荷、闸门逐原因码计数）。

## 2026-12-05 · 触发词加权接线 + 授权三字段口径收口（最后两处「假生效」）

- **触发词加权真正进入召回**：`core/recall.py:_lexical_recall` 现在调用
  `triggers.boost_scores(store, query, entries)`，把四层权重（条目 1.0 / 节 0.6 / 章 0.4 / 种类 0.3，
  归一 `min(1.0, score/3.0)`）加到字符 bigram 关键词分数上并以 `min(1.0, base+boost)` 封顶；
  候选池仍是 `_eligible_entries` 按窗口授权过滤后的条目——加权不扩大候选集，跨窗口隔离不被削弱。
- **面板授权口径统一**：`GET panel/windows` 的 `items[].binding` 与 `POST panel/targets` 响应在原字段上追加
  `allowed_types`（`store.resolve_grant` 解析后的生效 type_id）、`allowed_type_names`（名称快照）、
  `allowed_types_stale`（因改名/删除失效的名称）；空授权一律空数组、不以 `["*"]` 兜底；
  未登记窗口保持 `binding=null`。字段名不变、路由数仍 36。
- 测试：`tests/test_recall.py` +2（命中条目分数更高、未授权种类即便触发词命中也不进候选）；
  `tests/test_panel_api_read.py` +3（改名后 stale、名称未变 ids/names 一致、空授权非通配）。
- 文档：`docs/SPEC.md` §3 增加「存什么/判什么/返回什么」授权解析口径；`docs/DESIGN.md` §5.4 增授权口径行、
  §8 诚实清单把「召回加权未接线」改为已接线并保留未 A/B 的诚实说明。

## 2026-12-05 · 修「批量允许类型」下拉选择被重渲染冲掉的 UI 状态 bug
- 现象（用户报告）：在注入对象里先用下拉选好「批量允许类型」，再去勾选窗口，下拉显示立刻退回「保持原样（不改）」。
- 根因：`renderBatch()` 每次 `render()` 都会重建 `#tg-batch` 的 innerHTML（勾选行/筛选/刷新都会触发），
  `#tg-batch-type` 这个 `<select>` 随之新建、选中值回到默认 `__keep` —— 属于**前端状态没持久化**，
  但会造成真后果：重渲染后点「批量应用允许类型」读到的是 `__keep`，等于这一批静默不生效。
- 修法：新增模块级 `batchType` 记住选择；渲染时按它给 `__keep` / `*` / 具体种类加 `selected`；
  `root` 上委托 `change` 事件更新 `batchType`（节点每次重建，故不能绑在节点上）。
- 验证：`node --input-type=module --check` 通过；`pytest` 285 passed；`gate` 10/10；`docmap --check` exit 0；`targets.js` 仍 400 行。

## 2026-12-05 · 批量允许类型：点了必须有反馈 + 应用即注入 / 取消即不注入
- **修复「按钮点不动」**：用户报告「对已勾选的窗口应用允许类型按钮点不动」——原实现下拉停在「保持原样（不改）」时按钮仍可点，但 handler 只 toast 后 return，界面没有必现效果提示（按钮也未禁用），实际等于静默无反应。
- **前端 views/targets.js**：整块删除「批量注入状态」（含 batch-mode 按钮与 handler；行内注入状态下拉与列不动）；「批量允许类型」改为两个按钮：「对已勾选的 N 个窗口应用允许类型（注入）」与「对已勾选的 N 个窗口取消允许类型（不注入）」。下拉为「保持原样」时应用按钮 disabled 并给出一行原因说明，取消按钮不依赖下拉。两者都先确认（写清作用 N 个窗口、其中 H 个被筛选隐藏仍会被设置、允许类型与注入状态去向），成功清草稿并重载，失败 toast 报错，不再静默。文件 400 → 390 行。
- **后端 core/panel_actions.py**：action='types' 的空 value 不再 400，改为清除该批窗口授权（allowed_types=[] / allowed_type_names=[]，fail-closed）；新增可选字段 also_mode（off/recall_only/inject），在动作后同一次请求写注入状态（同步 enabled），缺省行为与旧版一致；先校验再写库，不会半成功。路由数仍 36。
- **测试**：tests/test_panel_types_smoke.py +2（空列表清空授权、also_mode 组合落库与非法值 400）；tests/test_isolation.py、tests/test_grants_rebuild.py 把「空列表 400」断言改为新正语义并补真实库名称快照断言；tests/test_panel_frontend_contract.py +1（无 batch-mode、两个新 data-act、__keep 时应用按钮 disabled、also_mode 契约）。
- **文档**：docs/SPEC.md 面板路由、docs/DESIGN.md §4.2/§5.4 同步新契约；docs/CODE-MAP.md 重新生成。
- **验证**：pytest 全绿（基线只多不少）、gate 10/10、docmap --check exit 0、node --input-type=module --check 通过。


## 2026-12-05 · 删除「只召回不注入（recall_only）」模式，注入模式收敛为 inject / off
- 现象：面板「注入状态」仍有三态（注入 / 只召回不注入 / 不注入），历史库存在 `mode='recall_only'` 行；该模式仅调试用，用户裁决删除。
- 根因：recall_only 是贯穿 models / pipeline / panel_api / panel_actions / injection_log / 前端 MODES 的独立分支，读路径无统一归一点，写入路径也接受它。
- 修法：新增 `core/modes.py`（`VALID_MODES=('off','inject')` + `normalize_mode()` 单一归一入口）；`models.model_from_dict` 对 TargetBinding 读时把 recall_only/未知值归一 off，store 读取与 pipeline 门禁统一走它（不迁移、不改历史行）；删除 pipeline 的 recall_only 分支（不再跳过渲染、不再写 recall_only 状态/reason）；删除 `injection_log` 的 recall_only 原因码（旧行归一 off 后走 skip → 既有 `no_grant`）；panel_api `_MODES` / panel_actions `_BATCH_MODES` 直接复用 `VALID_MODES`，写入遇 recall_only 一律 400 且不落库；前端 `meta.js` MODES 删项（回退改末项）、`targets.js` tip 文案改两态。
- 文档：`docs/SPEC.md` §2/§6/§8/§9（模式契约、400、原因码收敛）、`docs/DESIGN.md` 对应节、`README.md` 同步。
- 验证：pytest（原 289 基线只多不少；旧值归一并零注入 / 面板读归一 off / 写入 400 不落库 / 原因码无 recall_only / 前端契约各有测试）；gate 10/10；docmap --check exit 0（路由仍 36）；改动 JS 全部 `node --input-type=module --check` 通过；targets.js 行数不变。

## 2026-12-05 · 修 3 个导入/重建缺陷（扫描去重 · 机械降级重复 · 重建忽略 default_type）

- **B1 扫描无文件级去重**：`Importer._walk` 对 `source.import_dirs` 里每个 root 独立 `os.walk`、rel 按各自 root 计算，父目录+其子目录同时配置时同一文件被读多次（实测 12 个 .md 读 24 次），且同一文档从父根/子根得到两种 rel ⇒ 类型判定不稳（语言自然化 / intimate 两副面孔）。修法：`_walk` 内维护跨 root 的 `seen={os.path.realpath(full)}`，重复路径跳过，保留**首次出现 root** 的 rel；yield 契约不变（调用方零改动）。`core/rebuild_full.py:_read_docs`、`core/import_tidy.py` 复用同一入口，一并生效。
- **B2 机械降级产出重复条目**：`tidy.mechanical_plan` 的 `seen` 每个 doc 重置、跨 doc 不查重，而 `rebuild_full.run_full` 在无蓝图/降级时直接采用 mechanical ops ⇒ 落库重复条目/同名章。修法：改为**跨文档全局**按 `content_hash` 去重（保留 docs 顺序首份，与 `candidates()` 语义一致）；机械路径返回值新增 `diagnostics.mechanical_skipped_duplicate` 计数，`rebuild_full`/`import_tidy` 在机械 ops 参与方案时合并进诊断。
- **B3 全量重建忽略 `source.default_type`**：`panel_tidy._run_full` 调 `rebuild_full.run_full` 时未传 default_type，`run_full` 因此硬回落 `TYPE_INTIMATE`，与设置页「导入时默认落到哪个类型」承诺不符。修法：`_run_full` 读 `C.get_cfg(config,"source.default_type","") or C.TYPE_INTIMATE` 后传入 `run_full(default_type=...)`；空值仍回落 intimate（不传空串，避免非法 type_id）。
- 测试：`tests/test_importer.py` +1（父目录+子目录：`_walk`/scan 文件数=1、rel 取父根、类型 language）；`tests/test_tidy_full.py` +2（跨 doc 机械去重只产 1 条 + 诊断计数、`_run_full` 传 language 且空值回落 intimate）。
- 验证：`pytest tests/ -q` **297 passed / 0 failed**（基线 294，新增 3 条只增不减）；`tools/gate.py` 10/10 PASS；`tools/docmap.py --check` exit 0（运行期 40 文件、路由仍 36）；本批无 JS 改动（前端 ESM 检查不适用）。
- 文档：`docs/SPEC.md` §4/§5 与 `docs/DESIGN.md` §3.1/§3.3 补口径（realpath 去重、机械路径跨文档 content_hash 去重、重建尊重 `source.default_type`）；`docs/CODE-MAP.md` 由 `tools/docmap.py` 重新生成。


## 2026-12-05 · 导入目录名即种类名：类型推导重写 + 自动建种类（零授权）

- **废弃关键词判定**：`core/importer.py::_type_for`（按 rel 含「亲密」/「语言」猜类型）删除。新规则：种类名 = 文件相对白名单根的**首个目录分量**；文件直接位于该根目录下时取**根目录 basename**，因此「只填父目录」与「逐个填子目录」两种白名单写法等价（同一名称、同一 `type_id`）。
- **共享推导 helper**：新增 `core/type_resolve.py`（`name_for_file` / `root_name` / `type_id_for` / `TypeRegistry`）。`Importer.scan`（机械落库）、`rebuild_full._read_docs`（全量重建与增量语义导入共用入口）都走它，机械降级与语义路径不再有两套逻辑。
- **名称解析与自动新建**：按 `types.name` **精确匹配**复用已有种类；未命中则新建（`type_id` 由名称规范化生成且同名称稳定复现、enabled=1、description 空、sort_order=现有最大值+10、triggers 默认 '[]'），重复导入不会重复建。`_walk` 返回 `(rel, full, root)` 携带首个命中根；章 dict 新增 `type_id`，`_persist_structure` 不再靠 `chapter_id.split("-")[0]` 反推类型。
- **零授权 fail-closed**：新建种类**不写 targets、不写 "*"**，新种类默认无人授权 ⇒ 零注入。
- **default_type 降级为兜底**：仅当既无目录分量、根 basename 也为空时使用（空路径/空根名不崩；中文、空格、大小写差异各自稳定成不同名称与 id）。
- **诊断**：`Importer.scan` 的 `report` 与 `import_tidy.semantic_import` / `rebuild_full.run_full` 的 `diagnostics`/`summary` 都给 `types_created`（实际新建名称列表）与 `types_resolved`（名称→type_id 映射）；同一素材第二次扫描 `types_created` 为空。
- **文案**：`_conf_schema.json`（import_dirs/default_type hint）、设置页 `meta-settings.js`、导入页 `views/import.js` 明确「目录名决定种类、默认类型仅兜底、新种类零授权」；`docs/SPEC.md` §5、`docs/DESIGN.md` §3.1 同步。
- 测试：新增 `tests/test_type_from_dir.py` 7 条（命中已有类型 / 自动新建+零授权 / 父目录与子目录白名单等价 / 两次扫描幂等 / 机械与语义路径同 `type_id` / 空路径与名称边界 / 大小写）；`tests/test_import_semantic.py` 的 `_entry_ids` 改为按根目录名推导 `type_id`，`tests/test_integration_smoke.py` 的素材夹具改用真实素材目录名。旧素材 `示例种类 A`/`示例种类 B` 命中内置种类，行为不变。
- 验证：`pytest tests/ -q` **303 passed / 0 failed**（基线 297，+6 只增不减）；`tools/gate.py` **10/10 PASS**；`tools/docmap.py --check` exit 0（运行期文件 40→41：新增 type_resolve.py；面板路由仍 36）；前端 ESM 检查 `node --input-type=module --check` 两个改动文件均通过。

## 2026-12-05 · 导入目录名即种类名 v25 口径修正：散文件非法、默认类型分流/指定、内容 sha256 去重

> 本条修正同日上一条「目录名决定种类」的兜底口径（上一条保留作历史）。

- **散文件非法**：只有位于子文件夹内的素材才导入；直接放在白名单根目录下的文件没有种类可属，一律跳过并计入 `skipped_root_files`（清单，含相对路径）。删除「文件无目录分量 ⇒ 用根 basename 作种类名」旧规则。
- **default_type 语义改为分流开关**：空串（不指定）⇒ 每个文件按所属首层目录名成为种类（同名复用，缺失新建）；非空 ⇒ 整批文件（含根下散文件）都导入该名称的种类（名称精确匹配复用，旧配置 type_id 兼容）。不再回落到 intimate，`SETTING_DEFAULTS`/`_conf_schema.json` 默认值改为空串。
- **内容级去重由导入机制保证**：新增 `core/type_resolve.py:read_materials`，机械 `Importer.scan` 与语义 `rebuild_full._read_docs` 共用同一遍历/种类推导/去重口径；同一文件内容（sha256）在一次导入内只入一份，跨目录/跨白名单 root 亦然，诊断 `skipped_duplicate_content` 给 `{file, same_as}` 清单。与机械路径既有的 `content_hash` 跨文档去重同源（不新增第二套去重机制）。
- **面板/设置页（v25 补做）**：`panel/settings` 与 `panel/bootstrap` 载荷新增 `import_type_names`（扫描 `source.import_dirs` 各白名单根的一级子目录名，去重排序）；设置页「默认导入类型」下拉改为「不指定 + 这些目录名」，值存种类名或空串，旧 type_id 值在保存时由 `panel_guard.normalize_default_type` 归一化成对应种类名显示/落盘；`panel/import` 的 `default_type` 同样归一化。
- 测试：`tests/test_type_from_dir.py` 重写为 12 条（首层目录名 / 散文件被拒且计数 / 自动新建+零授权 / 不指定按目录分流 / 指定整批归一类 / 未知名称新建 / 跨 root 内容去重 / 两次扫描幂等 / 机械与语义同 type_id / 设置页下拉数据源 / 保存归一化）；`tests/test_import_semantic.py`、`tests/test_importer.py`、`tests/test_tidy_full.py` 夹具按「散文件非法」调整。
- 验证：`pytest tests/ -q` **309 passed / 0 failed**（基线 297）；`tools/gate.py` **10/10 PASS**；`tools/docmap.py --check` exit 0（运行期文件 41 个；面板路由仍 36）。



## 2026-12-05 · 素材导入登记表与改动后旧内容失效（v26）

- 新增 import_sources 登记表（realpath/sha256/size/chars/种类/批次/状态/产出条目数），store 层幂等迁移：建表 → 补列 → 建索引，旧库无表无列不崩。
- 散文件口径修正：**无论是否指定导入类型**，白名单根目录下的散文件一律不导入（skipped_root_files）。
- entries 新增 source_realpath/source_sha256 溯源列；旧条目空串视为无来源，重建/增量不误删。
- 素材 sha256 变化记为 modified：采纳/落库同一事务内先删该 realpath + 旧 sha 的条目（含向量/FTS）再写新条目；跨路径同内容按 skipped_duplicate 只入一份并记 same_as。
- 预览（dry-run）零写入：不建种类、不写登记表、不删条目。缺失素材只报告 missing，不自动删条目。
- 面板既有路由（bootstrap / import）载荷新增素材台账与「将跳过」预览；导入页渲染两块。

## 2026-12-05 · 全量重建失败/降级可见性

- **现象**：面板「全量重建 → 生成重建方案」长时间停在“正在生成”，无进度、无错误，`tidy_proposals` 为 0。
- **根因**：Jev（decision provider，`/v1/systemone`）返回 HTTP 422 后 tidy 降级 `mode=none`；请求随后进入 LLM 蓝图阶段且原实现无总时限、前端无 loading 状态与客户端超时，失败/降级信息只进后端日志，界面不可见。
- **修法**：`core/tidy.py` 记录异常类型/消息/HTTP 状态码/请求规模（`prompt_chars/prompt_bytes/questions/batches/pairs`）；`core/rebuild_full.py` 增加总时限（`_REBUILD_TIMEOUT_SECONDS`）、失败诊断落 kv `last_tidy_health`、统一 `ok:false` 错误信封（含 degraded/mode/provider/model/reason/建议）；`core/panel_tidy.py` 重建/诊断/待审路由下发 `degraded/mode/reason/health`；前端 full.js 有 loading（按钮禁用+已等待秒数）且 `finally` 必清除、错误横幅、Jev 降级横幅、「方案未生成」；tidy.js 顶部降级横幅；diagnostics.js 显示「上次整理失败原因」。
- **验证**：`tests/test_tidy_visibility.py`（8 项：异常详情/422 状态、失败信封、软降级标记、诊断持久化、超时诊断、visibility、前端契约）。

## 2026-12-05 · 修复面板时间显示为 UTC 的问题

- 现象：整理审阅里的待审方案显示「11:10」（看着像中午生成），实际是 19:10 生成的。
- 根因：后端时间戳统一按 UTC 存储（`core/models.py:now_iso()` 输出带 `Z`），前端 `pages/persona_completion/ui.js:fmtTime()` 只做字符串替换，未换算时区。
- 修法：`fmtTime()` 用 `Date` 解析后按本机时区格式化；解析失败退回原样截断。影响诊断、导入记录、重建记录等全部时间列。
- 验证：`node --input-type=module --check` 通过；pytest / gate / docmap 全绿。

## 2026-12-05 · 入库质量（生成侧）闸门：元话语 / 章级过滤 / 人称校验

- 新增 `meta_discourse` 原因码：素材里「这份指南怎么被整理出来」的过程性措辞（教材/学习目标/训练目标/本节你将学到/练习/本章小结/结语/参考资料/目录/更新日志/首先我们/接下来 等）命中即拒收，词表 `META_DISCOURSE_WORDS` 可运行期替换。
- 新增章级过滤：章名命中 总纲/前言/序/目录/说明/导论/免责/使用边界/学习路径/训练总纲/概述 ⇒ 整章不建、其下条目一律不落库；诊断 `chapters_rejected` + 被拒章名列表（例：「沟通训练总纲」不再导入）。
- 新增人称改写校验：主体=我（女方/她指自己→我），用户=你/他（男方/他→你），禁止 AI/AI 助手/模型/本助手 自称；不合格改写拒收保留原文，诊断 `person_rejected/person_reasons`。
- 提示词：`prompts/content_norms.md` 重写为面板可编辑的「内容规范」（人称口径/改写规则/元话语闸门/章级结构闸门/内容底线/A1–A8），`tidy_system.md` 与 `maintain_system.md` 删除与实现矛盾的旧人称口径并补两道闸门；提示词时间戳同步新增「插件默认更新接管未编辑副本」，面板改动不会被覆盖。
- 验证：`tests/test_ingest_quality.py` 15 项（元话语命中/不命中/可配置、章级过滤含「沟通训练总纲」/可配置/adopt 整章拒收、女方·她→我 + 男方·他→你、AI 自称拒收、提示词携带规则、默认模板时间戳两向）；pytest 344 passed / 0 failed，gate 10/10 PASS。

## 2026-12-05 · 四层触发词分层评分与泛词抑制（v30）

- **新增 `triggers.score_layers(store,query,type_ids=None,entries=None,config=None)`**：按种类/章/节/条目四层各自
  归一化到 0..1（中文 bigram、英文按词；同层 df 统计），**每层只用本层触发器、四层等权无深度衰减**；行带
  id/name(=标题)/depth/score/hits，供 v32 面板直接消费。
- **泛词抑制**：静态泛词表（每轮/决策/对话/聊天/用户/内容/相关/话题/日常/情况/情绪/沟通/互动/回应 …，
  可用 `retrieval.trigger_generic_words` 或 `triggers.configure()` 覆盖）整条剔除后不足 2 字即不参与命中、
  词元权重归零；动态 df/N ≥ 0.6 的词元按 1/(1+ln(1+df)) 平滑衰减。测试覆盖「泛词不误触发、具体词
  （她害羞/冷场/睡前）能触发」。
- **上层命中⇒下层全量候选**：新增 `core/recall_layers.py`（docmap 自动登记，运行期文件 41→42）：某层行
  score ≥ 阈值（默认 0.5，可配置）即命中，种类/章/节命中时其下属全部 eligible 条目进候选，章/节/条目
  分数只影响排序；全部未命中则退回既有召回，不产生空召回。
- **召回融合**：`RecallEngine.recall()` 候选分 = 原有向量/词法分 + 四层归一分数之和；候选带
  `layer_scores` 与 `trigger_hits`（重排路径由 `recall_layers.respawn` 保留）；有命中时传裁决的候选
  上界提升到 `max(recall_top_k, min(扩散条目数, recall_pool))`；`pipeline._recall_source` 认 `layer` 来源。
- **兼容层**：`triggers.boost_scores` 保留，内部转调 `score_layers` 并封顶 1.0；`core/recall.py` 词法路
  不再内联加权，避免与融合重复计分。
- **跨窗口隔离不变**：扩散只用 `_eligible_entries` 已授权条目 + type_ids 限定，触发词不扩大跨窗口候选。
- 文档：SPEC 增「四层触发词评分与泛词抑制」节，DESIGN 增设计小节与 v30 未验证清单。
- 测试：新增 `tests/test_recall_layers.py` 11 条（逐层独立/同词同分/泛词不触发/具体词触发/种类与章扩散/
  候选字段/无命中回退语义召回/跨窗口隔离/阈值与泛词可配置/type_ids 过滤+boost 兼容）。
## 2026-12-08 · 注入判定链三处硬伤与多标签诊断（v69）

- **A 链路效率优先（不抬总超时）**：总超时**保持 2.5s**；judge 预算改为**动态**——实际值 = 剩余墙钟 − render 预留，钳制 [0.3, 0.8]s（`StageBudget._judge_cap`），新增 `injection.judge_timeout_seconds` 仅作上限语义（默认 0.8，范围 0.3~0.8），消掉真机 28 行 `stage_timeout:judge`；各阶段 bounds 之和仍强制 ≤ 总超时×0.9，超出按比例缩放并记 `budget_clamped`。`retrieval.recall_pool` 默认 24→12（judge 题量线性下降）；同 query 45s 内复用查询向量、命中时跳过 embedding 请求并记 `embed_cache_hit`；rerank 分数直接沿用为降级直选分数，不二次打分。
- **B 降级不再只取 top1（零额外耗时）**：`core/judge.py` 的单一 `_FTS_THRESHOLD` 改为 `SOURCE_THRESHOLDS`（layer 0.30 / vector 0.55 / rerank 0.55 / fts 0.60）分档阈值，降级直选取至多 `judge.max_entries`（默认 2→3，schema/main/README 同步）；新增 `core/judge_fallback.py`：judge **阶段超时**（不只是异常）也用已召回候选按同一分档直选 top-k，reason 记 `judge_timeout_fallback`。只用已有分数做 O(n log n) 本地排序（n≤12），**不新增任何 embedding/rerank/LLM 请求**。
- **C 类型无候选回退**：`core/judge_choice.decide_two_step` 第一步选中的类型在召回池为空时，按第一步分数（`step1.probabilities`，choice/noul 两路都记）取下一个有候选的类型；全都没有才返回空并记 `type_no_candidates`（旧码为 `no_grant:该种类无候选条目`）。
- **D 来源多标签**：`PipelineResult.recall_source` 由单值（layer 优先掩盖 vector）改为多标签字符串，按 rerank/layer/vector/fts 顺序去重后以 `+` 连接（如 `layer+vector+fts`），字段类型仍为 str，turn_logs 兼容。
- 验证：新增/更新单测覆盖预算钳制与 0.9 边距、分档阈值多选、judge 超时仍产 top-k、类型回退、多标签来源；pytest 全量绿、gate 10/10、docmap --check exit 0。真机需 reload 后观察 judge 阶段耗时与 recall_source 标签（未验证）。
- **独立复审「中」级修复（v69 二次）**：① `core/embed_cache.py` 查询向量缓存过期项写时清理 + 硬上限 64 条 LRU 淘汰（原过期永不删、内存随 query 数无界增长）；诊断改为随调用返回 `(向量, {state, cache_hit})` 不写引擎共享属性，`model_key()` 抛错只跳过本条缓存、仍照常 embed。② `StageBudget._judge_cap` 语义统一为「剩余墙钟允许时下限 0.3s、上限 min(0.8, 剩余−render)；总预算不足/剩余<0.3s 时按剩余墙钟比例缩小且不小于 _MIN_CAP=0.01」，模块注释/SPEC/DESIGN 同步，总超时仍 2.5s。③ `core/judge.py` 启发式降级里 layer 候选除 0.30 分数外必须**节/条目级**命中分 ≥ `retrieval.trigger_threshold`（仅种类/章级触发词扩散来的弱条目不直选），降级仍只在超时/异常后生效。④ `judge_type.fallback_pool` 新增 `FALLBACK_MIN_PROBABILITY=0.15` 下限：回退种类第一步概率全部低于下限 ⇒ 空池 ⇒ 上层 `type_no_candidates` 不注入（fail-closed）。
- **复审测试**：新增 `tests/test_embed_cache.py`（写时清过期/64 条上限淘汰最旧/命中诊断/模型键异常不写缓存）；`tests/test_injection_budget.py` 增「总预算 2.5/1.5/0.8/0.4/0.1s 时 bounds 和 ≤ 总超时、有预算阶段均 >0、余量充足时 judge ≥0.3」并把旧 docstring 的「默认 1.2 / 0.3~2.0」改正为 0.8 / 0.3~0.8；`tests/test_judge.py` 增「仅类型级命中的 layer 候选降级不得直选（should_inject=False）」；`tests/test_judge_choice.py` 增「回退概率低于下限 ⇒ type_no_candidates」；`tests/test_judge_noul.py` 增 `fallback_pool` 概率下限单测。验证：pytest **613 passed**、gate 10/10、docmap --check exit 0。

## 2026-12-05 · 注入预算内两步 choice 裁决 + 机械思维链（v31）

- **新增配置 `injection.max_chars`**（默认 2000，范围 200~20000，面板「注入」组可编辑）：`core/judge_choice.budget_spec()` 优先读取；未配置回落旧键 `judge.max_chars`；因 AstrBot 会用 schema 默认值先补齐配置，「新键=默认 2000 且旧键≠默认」按迁移口径采用旧值并标 `budget_source=judge.max_chars(migrated)`。**修复点路径 bug**：schema 分组名是 `injection`，早期写成 `inject.max_chars` 会永远读不到面板值，本轮已改为 `injection.max_chars` 并补测试。
- **裁决改为两步 choice**（新增 `core/judge_choice.py`，391 行）：① 第一步选已授权且启用的种类（单种类免问；未知选项→`no_grant:choice_not_allowed`，概率<`judge.overall_threshold`→`no_grant:low_probability`；无授权→零 provider 调用）；② 第二步按 `chapter_id` 分批（每批 ≤255 个 option、总题数 ≤16，超限记 `batch_cap`；请求体 >1 MiB 裁题记 `payload_cap`）提交条目 choice；`state` 与 option 只含 id/标题/触发词/字数，**不含条目正文**（`test_payload_contains_no_entry_body` 对序列化请求体做子串断言）。
- **概率排序 + 预算贪心装填**（`fill_by_budget`）：跳过原因只有 `low_probability`/`over_budget`/`max_entries`/`batch_cap`/`payload_cap`；种类命中且存在可装下条目时**至少注入 1 条**（`forced_top1`），一条都装不下则 `should_inject=false` 并保留明确原因。
- **机械思维链**（新增 `core/cot_mech.py`，122 行）：注入块按 章→节→条目 堆积（章/节标题取目录 order），单条超预算截断加「…」且整块 ≤ 预算，正文做越窗标签转义；注入路径**零 LLM**（不 import 任何文本 provider）。`core/judge.py` 重写为调用两步裁决并保留启发式降级；`core/pipeline.py` 注入分支改用 `judge_choice.build_block`，不再调用 `core/cot_render.py`。
- **可观测**：`JudgeDecision.diagnostics` 与 turn_logs/INFO 判定日志记录 mode/type_id/step1/skipped/batches/questions/payload_bytes/budget_chars/budget_source/duration_ms/fill_ms/injected_chars/ask_calls；设置页预算项从 judge 组移到「注入」组，旧 `judge.max_chars` 保留兼容并加 hint。
- **测试**：新增 `tests/test_judge_choice.py` 17 项（预算四口径/种类选项/单种类免问/no_grant/两步选择/payload 无正文/分批 255 与 16 上限/forced_top1/over_budget/max_entries/章节序/预算截断/pipeline 零 LLM）；重写 `tests/test_judge.py`（choice 题契约/state 无正文/异常降级/阈值/空候选）；同步修 `tests/test_pipeline.py` 预算断言与 `tests/test_integration_smoke.py` 的 choice 应答。
- **验证（本机实跑）**：`pytest tests/ -q` **370 passed / 0 failed**（基线 355）；`tools/gate.py` **10/10 PASS**；`tools/docmap.py --check` **exit 0**（运行期文件 45 个、路由 36 条）；单文件行数 judge 100 / judge_choice 391 / cot_mech 122 / pipeline 373 / models 400 / injection_log 109 / meta-settings.js 144，全部 ≤400。
- **时延实测（本机，fake provider 就绪即返回，不含真实网络往返）**：24 候选/预算 2000：`duration_ms` 中位 0ms、wall 中位 0.33ms、最大 1.33ms、payload 2374 B、1 批 2 题 2 次 ask、注入 8 条/981 字；300 候选（2 批/3 题）`duration_ms` 7ms、payload 22504 B；600 候选（3 批/4 题）`duration_ms` 15ms、payload 44619 B。真实 Jev 端点网络耗时与 >255 候选的真实库分布仍未测（无宿主实例）。

## 2026-12-05 · 面板注入库四层树排版 + 重建四阶段进度条 + 空状态误报修复（v32b 前端）

- **先拆 `views/tidy.js`（399→230 行）**：蓝图详情/诊断/ops 渲染迁到新模块 `views/tidy/blueprint.js`（198 行），tidy.js 只保留方案列表、降级横幅、动作结果与采纳/驳回/回滚；两文件均 ≤400 行，`node --input-type=module --check` 通过。蓝图模块放子目录是刻意的：`views/*.js` 的既有契约要求每个文件都是「导出默认视图」，蓝图详情不是视图，不能占用面板路由/菜单。
- **注入库四层树（views/library.js）**：种类→章→节→条目，每层节点显示**该层自己的触发词 chips**（种类取 `/panel/library.trigger_maps.types`，章/节/条目取各自 `triggers`），层名小标签与标题视觉分离；章/节显示条目数与字数，种类显示章/条目计数；条目显示字数，候选若带 `layer_scores`（四层 0..1）或 `trigger_hits` 则追加「命中分」与命中词 chips；空种类/空章/空节/空层触发词都渲染占位文案。过滤框同时匹配标题/正文/触发词。
- **全量重建进度条（views/full.js）**：读取既有 GET `panel/tidy` 响应的 `data.progress`（`GET panel/tidy/diagnostics` 为同一份镜像），渲染 parse→blueprint→judge→persist 四阶段步骤条 + done/total + `elapsed_ms` 本地可读时长 + 当前阶段文字 + 降级/失败原因；运行中每 **2 秒**轮询（`POLL_MS=2000`，不新增路由），phase 进入 done/failed 立即 `clearInterval` 停止轮询并显示结果；POST 改为后台任务后兼容两种返回（`{started:true}` 立即轮询 / 旧版同步 `report` 直接渲染）。
- **空状态误报修复（v28 遗留）**：没有本次运行结果时只渲染「本次未发起重建」，**不再**渲染「方案未生成/未落库」；若既有待审方案 N>0 显示「已有 N 条待审阅方案」并给「去整理审阅」按钮（`goTab("tidy")` 切页，不新增路由）；「方案未生成」只保留在「本次运行真的产出 0 个操作」的分支。
- **诊断页（views/diagnostics.js）**：最近注入记录改为紧凑表格，逐列展示 v31 字段 judge_mode/type_id/budget/judge_ms/fill_ms/batches/questions/payload_bytes/skipped（列头 title 带字段名），外层 `.table-wrap` 横向滚动不撑破面板；新增「重建进度」摘要行。
- **样式**：style.css 追加 `.tree-triggers/.trig-chip/.hit-chip/.layer-tag/.empty-slot/.steps/.step/.progress-card/table.compact/.scroll-x`。
- **测试**：新增 `tests/test_panel_frontend_v32.py` 8 项（tidy 拆分行数/禁新视图、四层触发词源码+Node 真跑 HTML、进度契约字段/2s 轮询/空状态禁词、诊断 v31 字段、路由仍 36、既有一致性）；全量 `pytest tests/ -q` **387 passed / 2 failed**，失败的两项 `test_tidy_visibility.py::test_rebuild_route_*` 属并行后端 agent 正在改的 `POST /rebuild/full` 真后台信封（预期由 v32a 更新测试），与前端改动无关。


## 2026-12-05 · 面板「注入库备份」UI：列表 / 立即备份 / 一键回滚 / 删除（v33b）

- **后端动作（不新增路由，仍 36 条）**：`core/panel_actions.py` 新增 `backups_payload/backup_config/backup_create/backup_restore/backup_delete/is_backup_action/backup_action`（259 行）；三个动作复用既有写路由 `POST panel/settings` 的 body.action 分发，缺 action 时保持原配置保存语义。`backup_restore`/`backup_delete` **强制 confirm=true**（缺失 400 且引擎不被调用）；回滚前用 `core/tidy_progress.busy(store)` 判定全量重建是否在跑，在跑则 409 + 可读原因；`BackupRestoreError` 原文透出（409）；回滚成功返回引擎校验后的四层 counts 与 before_restore 快照 id。
- **GET 载荷追加（路由数不变）**：`GET panel/diagnostics` 追加 `backups`（id/created_at/reason/reason_label/label/size/counts/sha256 前 12 位/orphan）与 `backup_config`（enabled/keep_auto/dir/dir_actual）；`GET panel/settings` 追加 `backup_dir`。`core/panel_api.py` 仍为 399 行（≤400）。
- **前端（views/diagnostics.js 171→268 行）**：新增「注入库备份」区块——「立即备份」按钮、列表（时间走 `fmtTime` 本地时区、原因码中文、大小/条目数/sha256 前缀）、每行「回滚到此」「删除」；回滚与删除均为**按钮内两段式二次确认**（第一次变「确认回滚？」/「确认删除？」）；成功后 toast 并重载诊断数据，失败原样展示后端错误；orphan 项显示「快照文件缺失，无法回滚」并隐藏操作。`meta-settings.js`（144→158 行）新增 `backup` 配置组（enabled/keep_auto/dir，复用 v31 设置页渲染机制）。
- **测试**：新增 `tests/test_panel_backup.py` 9 项（GET 载荷字段与 sha256 前缀/orphan/create 分发/restore 与 delete 缺 confirm 400 且引擎未被调用/重建在跑拒绝/BackupRestoreError 原文透出+成功 counts/delete 分发/前端契约与无新 tab 无新路由/Node 真跑备份 HTML 与原因码映射）。
- **文档**：SPEC 增「面板接口（v33b，路由数不变）」小节；DESIGN 增「注入库备份面板 UI（v33b 设计取舍）」；CODE-MAP 由 `tools/docmap.py` 重生成。
- **验证**：见本次交付报告（pytest / gate / docmap / 路由 36 / 行数）。

## 2026-12-05 · 整理链路请求瘦身（根治 Jev 422）+ 蓝图按批进度 + 停滞看门狗（v34）

- **新增 `core/tidy_payload.py`（199 行）**：整理链路 decision 请求统一过瘦身/分批/体积闸门。`build_state` 只拼「规范摘要 + 统计数字」（候选槽位置空），候选正文不进 state；`pair_instructions/candidate_digest` 只给 `id｜标题｜章｜节｜字数` + 每侧 ≤160 字摘要；`plan_batches` 按 ≤16 题/批、≤24000 字符/批贪心分批；`fit_payload` 按 ≤256 KiB JSON 字节裁题；`verdicts` 保留「单批失败降级不阻塞」并新增 `state_chars/payload_bytes/payload_cap` 诊断。修复实测 `tokens=117182 candidates=400 ⇒ HTTP 422` 的必然超限。
- **`core/tidy.py` 399→302 行**：删除整份正文拼 state 的 `_questions_for/_verdicts/value_state/_merge_op/_exc_detail`，`semantic_plan` 改调 `tidy_payload`；`diag.batches/prompt_chars/prompt_bytes` 语义保留。
- **蓝图按批报进度**：`core/tidy_progress.begin_blueprint/blueprint_hook`；`core/rebuild_full.py` 蓝图期由固定 `done=0 total=1` 改为真实批数（`message="生成蓝图 d/t 批"`），字段名与前端契约不变；`core/tidy_blueprint.py` 增加 `on_batch` 回调（399→400 行）。
- **看门狗改为停滞检测（修复 v28 回归）**：`_REBUILD_TIMEOUT_SECONDS=300` 总时长 `wait_for` 会杀死正常但慢的蓝图（真机 21:31 重建被 300s 中止、历史蓝图 485/547s）。改为 `tidy_progress.guard`：`Progress.idle_seconds()` 连续 `_STALL_SECONDS=240` 无推进才中止（`stage=stall`，文案「连续 240s 无进度」），另设 `_REBUILD_MAX_SECONDS=3600` 总硬顶防死循环（`stage=timeout`）。
- **失败建议话术修正**：停滞/超时不再归因「Jev token 上限」、不再推荐「机械整理」；仅 decision provider 失败降级时给「仅影响候选合并判定，不影响出方案」限定说明。
- **测试**：新增 `tests/test_tidy_payload.py` 10 项（state 无正文/请求体无完整正文/超阈值分批且每批在限内/单批失败降级不抛/蓝图 done 单调推进到 total/看门狗放行长跑/停滞才中止/停滞建议无错误归因）；`tests/test_tidy_visibility.py` 超时用例改打 `_REBUILD_MAX_SECONDS`。
- **文档**：SPEC §6.4、DESIGN「整理链路请求瘦身与停滞看门狗（v34 设计取舍）」、CODE-MAP 由 `tools/docmap.py` 重生成。


## 2026-12-05 · v35 重建进度写库预算修复（蓝图批次不再冻结）

- **真机缺陷**：`core/tidy_progress.py` 单次运行 kv 写入预算 `MAX_WRITES=25` 被解析阶段（12 个文件逐条 update）吃光后，蓝图批次不再写库 ⇒ 面板进度冻结在 `done=5/11`（用户看到「进度不动」，误判卡死）。真机 21:42 重建实测停在 `done=5` 约 10 分钟，而蓝图实际仍在推进：13:58:06 正常产出方案 `tidy-6fccf1223dc8`，总耗时 913s。
- **修复**：`MAX_WRITES` 25→200；`_write(final=True)` 不再受写入预算限制（收尾 `done/failed` 必须落库，否则失败态会静默丢失）。
- **测试**：`tests/test_tidy_progress.py` 新增 2 项回归 —— 旧预算 25 确实冻结蓝图进度（基线）、预算提高后第 11 批必须写进 kv；收尾写在预算耗尽时仍必须落库。
## 2026-12-05 · 重建进度可见性：detail/updated_ts + 心跳 + 批开始回调 + 秒级重绘（v36）

- **payload 契约扩展（向后兼容）**：`core/tidy_progress.py` 的 progress 新增 `detail`（当前处理对象）与 `updated_ts`（最后推进/心跳 epoch 秒），既有 11 个字段全部保留；`MAX_WRITES` 200→600，新增 `TOUCH_MIN_INTERVAL=2.0`，收尾写仍不受预算限制。
- **新增 `core/tidy_watch.py`（65 行）**：`batch_hook`（judge：detail=「裁决第 k/m 批，候选对 n」）、`blueprint_hook`（blueprint：每批开始前写「第 k/N 批：候选条目 a–b（共 R）」，批结束写 done/「上一批用时 Xs」）。`tidy_blueprint.py` 仅把批循环的 `on_batch` 从 2 参改为 4 参（行数仍 399），接线逻辑全在新模块，避免 400 行上限。
- **心跳与看门狗解耦**：`guard` 每 `WATCH_TICK=5s` 调 `Progress.touch()` 刷新 `elapsed_ms/updated_ts`，但**不刷新停滞时钟**；`touch` 最小写库间隔 2s，测试锁住「同一时刻 1000 次心跳只写 1 次」「MAX_WRITES=5 时心跳写入有界且收尾必写」。
- **四阶段 detail**：parse「解析 <文件名>（i/n）」、judge「裁决第 k/m 批，候选对 n」、blueprint「第 k/N 批：候选条目 a–b（共 R）」、persist「落库操作 j/n」（`adopt` 新增 `progress=` 参数）。
- **前端**：`views/full/progress.js`（141 行）承接进度卡渲染——三段信息「已完成 done/total」「当前：<detail>」「已用 mm:ss（本步已 Xs）」+ `createMonitor`（以 phase+detail 为本步起点）+ `createTicker`（每秒重绘，done/failed 停）+ `liveElapsedMs`（用 `updated_ts` 外推、上限 30s）；`views/full.js` 386→354 行，保留挂载/2s 轮询/动作并 `export { fmtDuration, stepsHtml, progressHtml }` 兼容既有契约测试。
- **测试**：`tests/test_tidy_progress.py` 新增 4 项（detail/updated_ts 契约、心跳限流且不刷新停滞时钟、心跳写库有界+收尾必写、**假 provider 跑真实 `blueprint_plan` 3 批并断言第 2 批开始前 kv 已有「第 2/3 批」且 done=1**）；新增 `tests/test_progress_visible.py` 4 项（Node 注入时钟：同 payload 7s 后「本步已 7 秒」「已用 01:03→01:10」、done 停表、full.js 接线与路由仍 36）。
- **文档**：SPEC progress 契约新增 detail/updated_ts 与 v36 语义；DESIGN 增「重建进度可见性（v36 设计取舍）」；CODE-MAP 由 `tools/docmap.py` 统一重生成（Lead 执行）。

## 2026-12-05 · v36 重建进度真可见 + v36b Jev 请求安全规划（双预算 + 422 缩半重试）

- **进度可见性（v36）**：新增 `core/tidy_watch.py`（批级钩子：批开始前 force 写「第 k/N 批：候选条目 a–b（共 R）」，批末写 done + 上一批用时）；`core/tidy_progress.py` payload 增 `detail`/`updated_ts`，`MAX_WRITES=600`、`TOUCH_MIN_INTERVAL=2.0`、`touch()` 心跳不刷停滞时钟，guard 每 tick 心跳；`core/tidy_blueprint.py` 钩子 2→4 参；`core/rebuild_full.py` parse 逐文件 `detail`；`core/tidy_apply.py` 逐 op `detail`；前端拆出 `views/full/progress.js`（已完成 d/t、当前 detail、已用 mm:ss（本步已 Xs），1s 本地秒表，done/failed 停表）。
- **Jev 安全规划（v36b）**：`core/tidy_payload.py` 199→316 —— `estimate_tokens()`（中文 1 字≈1 token、英文 4 字符≈1 token，刻意高估）、`plan_batches` 升级为「题数 + 字符 + token」三重预算（`tidy.decision_max_tokens` 默认 6000，按问题正文计，state 作为每批固定开销另受字符/字节守卫）、新增 `send_batches`：遇 400/413/422 或超限类错误对**该批二分缩半重试**（最多 2 层，16→8→4），只有单题最小批仍失败才降级；`core/tidy.py` +6 行接线并在 `[tidy]` 日志与 `last_tidy_report.tidy` 增 `est_tokens/max_batch_tokens/attempts/shrunk` 四字段；`last_tidy_health` 同步透出（`rebuild_full.visibility()`）。
- **测试**：`tests/test_tidy_payload.py` 186→307（含「400 候选×长触发词每批估算 token ≤ 预算」「首批 422 二分后仍 semantic 且结果不丢」「缩到最小仍失败只降级不抛」「payload 不含候选正文」防 117k 回归）；`tests/test_tidy_progress.py` 新增批开始前 detail 可见性（假 provider 真跑 3 批，批开始瞬间 kv 已显示「第 2/3 批」）；`tests/test_progress_visible.py` 4 项前端 1s 秒表与停表。
- **配置**：`_conf_schema.json` 新增 `tidy.decision_max_tokens`（int，默认 6000，范围 500–12000）。
## v37 入库内容质量硬闸门（2026-12-05）

- 新增 `core/entry_normalize.py`：`normalize_person`（亲密互动类正文机械归一：女方/指自己的她→我，男方/指用户的他→你；不误伤她们/他们/其他人）、`person_residual`（归一后残留检测，fail-closed）、`material_header`/`meta_discourse`（素材头与元话语，词表复用 `core/entry_filter.py` 不复制）、`upstream_process_chapter`（上游过程章拒收）、`chapter_dedupe`/`merge_duplicate_chapters`（章名 bigram 相似度 ≥0.8 合并，幂等）。
- 落库闸门：`core/tidy_apply.py` 中 `gate_entry` 先于 `entry_filter.screen`，命中即拒收并计入 `rejected_person`/`rejected_material`/`rejected_reasons`；`core/tidy_blueprint.py` 章级先合并近似重复章、再拒收上游过程章；`core/rebuild_full.py` 的 `visibility()` 同行追加三个诊断字段。
- 提示词同口径：`prompts/content_norms.md`、`prompts/tidy_system.md` 写明人称机械归一后残留即不许输出、素材头/元话语不许输出、上游过程章不许输出、同义章必须合并，并声明代码会硬拒收。
- 测试：`tests/test_entry_normalize.py` 12 项（含真实缺陷 fixture：女方/男方/她、素材头整段、两对近似重复章、上游过程章、非亲密类不改写、幂等）。基线 pytest 437 → **449 passed / 0 failed**；gate 10/10；docmap --check exit 0。

## 2026-12-05 · v38 组装落库阶段进度可见（蓝图批次返回后的尾部不再冻结）

- **真机缺陷（2026-12-05 22:17 重建）**：11 批蓝图约 480s 返回后，还有约 160s（上一轮约 400s）的尾部 —— Jev 章/节名称复核（约 185 个名称按 8 个/批串行）、拆节判定、触发词重叠、组装 create 操作集（365 条逐条跑人称/素材闸门）、润色改写收口、第一人称改写（chat 逐批）—— 才出方案。这段全部在 `core/tidy_blueprint.py::blueprint_plan` 的批循环**之后**（行 327–382），此时 kv 仍是 `phase=blueprint done=11 total=11 detail="蓝图 11 批已全部返回"` ⇒ 用户视角卡死。
- **新增 persist 子步钩子（`core/tidy_watch.py` 65→94 行）**：`ASSEMBLY_STEPS`（合并蓝图章/节、Jev 复核章/节名称、拆节、触发词重叠、组装操作集、润色改写收口、第一人称改写、整理诊断，8 步，len 即 detail 里 k/n 的 n，唯一来源）+ `persist_hook(progress)`：首次调用先 `progress.begin("persist", 8, "组装落库（8 步）")`，之后每步开始前 `force=True` 写「组装落库 k/n：<在做什么>」，最后写 done=total。
- **接线**：`core/tidy_blueprint.py` 的 `blueprint_plan` 增 `on_stage` 参数，批循环后 8 个真实步骤前各调一次 `stage(i)`（397→400 行，仍 ≤400）；`core/rebuild_full.py` 调用处传 `on_stage=TP.persist_hook(progress)`（399 行不变）；`core/tidy_progress.py` 的 `Progress.begin` 增可选 `detail` 参数（默认空串，向后兼容），persist 起始即带「组装落库 0/N：序列化方案 JSON」。
- **phase_label 单一来源**：`core/tidy_progress.py::_LABELS["persist"]` 由「落库」改为「组装落库」；前端 `views/full/progress.js` 的静态四阶段条仍写「落库」，phase_label 由后端直显，未改前端。
- **落库 detail 统一**：`core/tidy_apply.py::adopt` 逐 op detail 由「落库操作 j/n」改为「组装落库 j/n：写入条目」（文件仍 400 行，仅同行改字符串）。
- **不变式**：蓝图批循环内仍 `phase=blueprint`；成功收尾仍 `running=false/phase=done/done=total=ops 总数`（真机 623/623）；失败仍 `phase=failed`；`MAX_WRITES=600` 与 2s 心跳节流复用（`guard` 每 5s `touch()` 刷新 elapsed_ms/updated_ts）。总步数 8 + adopt 623 op 的写入远低于预算（adopt 每 10% 一次）。
- **B 项排查（token 预算口径）**：`core/tidy_payload.py::plan_batches` 的单批 token cap **只累计问题正文**（`question_tokens`，行 141），state 不占问题预算 —— 不是「把固定 state 计入单批上限」的分批 bug。诊断字段 `est_tokens/max_batch_tokens` 用的是 `batch_tokens()=estimate_tokens(state)+question_tokens(chunk)`（行 113–115、313），是**整请求**估算；真机 `max_batch_tokens=11025` 中约 9k 是每批固定 state（整理提示词正文 + 章节目录 + 统计），问题部分仍 ≤6000。运行实例配置采样（`~/.astrbot/data/config/...json`）与默认值一并见交付报告。
- **测试**：新增 `tests/test_tidy_persist.py` 4 项（persist 标签单一来源；钩子逐步写 phase=persist/total>0/detail 含 k/n/done 到 total；tidy_blueprint 每步接 on_stage；fake blueprint 跑真实 `run_full` 断言尾部期间 kv 已是 phase=persist 且收尾 done=total）。

## 2026-12-05 · 面板左侧分栏固定（不随右侧内容滚动）

- `pages/persona_completion/style.css`：`.side` 增 `position: sticky; top: 0; align-self: flex-start; height: 100vh; overflow-y: auto`。
  原先 `.app{display:flex;min-height:100vh}` + `.main{overflow:auto}` 在页面整体滚动时会把左侧导航一起卷走；改为 sticky 后右侧内容再长、导航也钉在顶部（导航自身超高时可在内部滚动）。
- 新增 `tests/test_panel_layout.py`（1 条）：锁定 `.side` 的 sticky/top/align-self/height 四项，防止以后被改回。
- 验证：pytest 456 passed / gate 10/10 / docmap --check exit 0（运行期 51 文件）。

## 2026-12-05 · 面板确认框改为页内实现（修「点了没反应」）

- **真机缺陷**：`pages/persona_completion/ui.js` 的 `confirmDo` 原为 `window.confirm`。AstrBot 仪表盘把插件页嵌在无 `allow-modals` 的 iframe 里，浏览器自带的确认弹窗被拦截并**立即返回 false**，于是所有「先确认再执行」的按钮（全部采纳/采纳选中/驳回/删除/恢复默认/批量设置/全量重建/手动重建）点击后静默无任何反馈、后端零请求（用户实测「全部采纳」多次无反应、DB 无变化）。
- **改法**：`ui.js` 的 `confirmDo` 改成自绘页内确认框（`.confirm-mask` z-index 2000，高于 toast 的 999；按钮复用 `.btn`/`.btn.primary`；文案「确定」「取消」），返回 `Promise<boolean>`：确定=true；取消/点遮罩/Esc=false，关闭时移除覆盖层与 keydown 监听。10 处调用点全部改成 `await confirmDo(...)`（`tidy.js` 2、`prompt.js` 2、`full.js` 1、`targets.js` 3、`types.js` 1、`rebuild.js` 1，其中 rebuild 原是裸 `window.confirm`，一并收口）。
- **执行中反馈**：整理审阅页「全部采纳/采纳选中」在确认后立即 `toast("正在采纳，落库可能需要数十秒…")`，成功/失败仍沿用既有 toast，避免落库数十秒期间第二次「点了没反应」的误解。
- `style.css` 尾部追加 4 条确认框样式（161 → 166 行，仍 ≤400）。
- **测试**：新增 `tests/test_panel_confirm.py`（4 项）：① 源码不再出现 `window.confirm`；② 10 处调用全部 await/返回 Promise；③ 覆盖层样式存在且 z-index>1000；④ 最小 DOM 桩下 Node **真跑** `confirmDo` —— overlay 立即出现且含「确定」「取消」，点确定 resolve true、点取消 resolve false、Esc/遮罩 false、关闭后移除节点与监听。
- 验证：pytest 459 passed（新增 4 项全绿）；唯一失败为 `test_docs_current.py::test_docmap_check_passes` —— CODE-MAP 待统一跑 `tools/docmap.py` 刷新（本任务约束不跑），刷新后全量应为 460 passed / 0 failed。

## 2026-12-05 · 蓝图批超时改为对半重试（修「部分批次失败」静默丢候选）

- **真机故障**：用户全量重建后面板提示「部分批次失败（llm_timeout），已按成功批次出蓝图」。实测 `report.tidy` 为 `batches=11, batch_size=40, candidates_unique=439, errors=["6:timeout"]` —— **只有第 7 批（候选 241–280）超时**，但那 40 条候选被**整批丢弃且不重试**，库会永久缺一块。
- **根因**：`core/tidy_blueprint.py:297` 每批超时上限 `tidy.llm_timeout_seconds` 默认仅 **90s**，而真机 11 批共 642s（均摊 ~58s/批）；`:303-308` 捕获 `asyncio.TimeoutError` 后只记 `errors` 再 `continue`，既不重试也不告警。
- **改法**：新增 `core/blueprint_send.py`（111 行）——`MAX_DEPTH=2`，超时批对半拆成两批重试（40→20+20→10+10），只有最终仍超时的最小半批计入 `lost`；`send_batches` 汇总 `retried/recovered/lost/timeout_batches` 且不抛异常；`degrade_reason` 生成带数字的中文原因。`core/tidy_blueprint.py`（397 行）默认超时兜底 90→**180s**，发送循环收敛为一次 `BS.send_batches`，`[tidy]` 日志与 `report.tidy` 增 `retried/recovered/lost/llm_timeout_seconds`。
- `_conf_schema.json` 新增 `tidy.llm_timeout_seconds`（float，默认 180，范围 5–600）——该键此前**不存在**，属新增配置项。
- **测试**：`tests/test_tidy_blueprint.py`（237 行）新增假 provider 三场景：① 40 条一批超时→对半重试后 40/40 全部恢复；② 半批仍超时→恢复 30、只丢 10，`retried=2`；③ 正常批 `retried=0` 不触发重试。
- 验证（lead 亲跑）：pytest **467 passed / 0 failed**、gate **10/10 PASS**、`docmap --check` exit 0（运行期 52 文件、路由 36）。

## 2026-12-05 · 审阅页种类显示中文名 + 空库风险提示

- **用户反馈**：「为什么会有这么多 intimate？」——`types` 表只有 `intimate/示例种类 A`、`language/示例种类 B` 两行，前端渲染的是**种类 id** 而非中文名。
- `pages/persona_completion/views/tidy/blueprint.js`（234 行）种类列改用 `typeName(chapter.type_id)`（中文名 → 取不到时兜底 id → 空值显示「未分类」，不出现 `undefined`）；新增纯函数 `entryWarnHtml`：本方案含条目创建**且**当前勾选条目数为 0 时，在勾选区上方显示醒目警告「直接采纳会得到 0 条条目的空库，建议点『全部采纳』或手动勾上条目」。
- `pages/persona_completion/views/tidy.js`（288 行）新增 `updateEntryWarn`：勾选框 change 与「全选/清空」后实时重算，勾上任意条目即消失。
- **测试**：新增 `tests/test_review_type_labels.py`（242 行，4 项）：源码结构断言 + 最小 DOM 桩下 Node 真跑 `renderProposal` 与勾选事件（中文名/兜底 id/「未分类」；警告出现→勾条目消失→取消又出现；方案不含条目创建则永不提示）。
- 未新增路由（仍 36 条）。验证：pytest 467 passed、gate 10/10。

## 2026-12-05 · v43：蓝图后 Jev HTTP 422 根因修复（名称复核 state 体积）
- 根因（子代理 4 组对照直连 Jev 实测）：_review_names / _split_long 把 tidy_prompt.render 出的 base（含 439 条候选正文、约 11 万字符）当成 state 传给 AstrBot decision provider；每批都超上游编码后 input token 上限 ⇒ 每批 422。异常被 except Exception 吞掉，日志里只剩 AstrBot 核心那行 [System One Decision] HTTP 422。真机条数 = 名称批数（185 名÷8 → 23 条，0.5s 间隔），与「蓝图生成完后连发」一一对应。state 的类型不是原因（字符串 state 也能过网关协议校验）。
- 修复：新增 core/tidy_names.py(140) —— state=None、8 名/批、8→4→2 缩批重试（复用 core/tidy_payload.send_batches）、只有缩到最小批仍失败才计 failed、拆节题干修正为「是否应拆」；core/tidy_payload.py(322) 新增可选 question_factory；core/tidy_blueprint.py 397→343；core/rebuild_full.py(399) 仅在既有 visibility 行内追加 3 字段；tests/test_tidy_names.py(126，5 例)。
- 门槛：tools/docmap.py --check exit 0（运行期 53 文件 / 路由 36）、pytest 472 passed / 0 failed、gate 10/10 PASS、单文件全 ≤400。

## 2026-12-05 · v44：采纳数口径歧义（634 / 500 / 159）修正

- **用户反馈**：「点了全部采纳后提示 500 个操作，但是变更列表提示 634 个操作，勾选 159 个，这是为什么，有歧义」。
- **三数出处定证**：① **634** = 预览接口返回的 `preview.total`（真实 op 总数）—— 正确口径 ② **500** = `core/tidy_apply.py:55` `def preview(plan, max_rows: int = 500)` 的**列表行数上限**，只影响列表行、与落库操作数无关 ③ **159** = 列表前 500 行里默认勾选的章/节结构项数（条目创建/合并/改写默认不勾选）。三个数字本来互不冲突，但 `views/tidy.js` 的确认框错用截断后的 `rows.length`（=500）当「将落库的操作数」⇒ 与同一页 `views/tidy/blueprint.js:193` 已经正确使用的 `preview.total`（=634）**自相矛盾**。
- **改法（前端）**：`pages/persona_completion/views/tidy.js`（288→**305**）新增私有 `planTotal(preview, rows)`：优先 `preview.total`（缺失/非法才回落 `rows.length`）；`acceptAll()` 确认文案改为「全部采纳将落库共 **634** 个操作（列表可见的 159 个是当前默认勾选的章/节结构项；条目创建/合并/改写也会一并落库）；变更列表只显示前 500 条，采纳仍按全部 634 条执行」。`pages/persona_completion/views/tidy/blueprint.js`（234→**238**）变更列表标题在 `total > rows.length` 时补「（列表只显示前 500 条，采纳仍按全部 634 条执行）」，未截断时不显示。
- **口径诚实标注**：`preview` 只下发前 500 行，前端拿不到全量 634 行里的真实勾选总数 ⇒ 文案写「**列表可见的** 159 个」而非断言全量 159（要精确全量勾选数需后端 `preview()` 额外下发 `checked_total`，属 `core/` 变更，本次未动）。
- **测试**：`tests/test_review_type_labels.py`（242→**315**）新增 `TRUNC_ITEM`（500 行 / total 634 / 前 159 行默认勾选）复现真机形态，Node DOM 桩下切方案 + 真点 `accept-all` 捕获**实际拼出的确认文案**：断言含「落库共 634 个操作」、**不含**「500 个操作」、含「列表可见的 159 个」、含「只显示前 500 条/采纳仍按全部 634 条执行」；另断言未截断方案（`total == rows.length`）不出现「只显示前」噪音。
- 未新增路由（仍 36 条）；`pages/` 下 `window.confirm` 计数 **0**。验证（lead 亲跑）：`tools/docmap.py` 刷新后 `--check` exit 0、pytest **473 passed / 0 failed**、gate **10/10 PASS**、单文件全 ≤400。

## 2026-12-05 · v45：注入恒超时真因修复（向量冷启动）+ 两个「采纳」按钮去歧义

- **用户现象**：方案已采纳、库里有 51 章 / 128 节 / 330 条 / 12 源，但每轮注入仍 inject=0；turn_logs 六行全是 reason=注入超时（2.50s），ms 恒 2501；backend.log 对应行 types/candidates/chars 全 0。
- **真因链（本次定证）**：entries=330 而 entry_vectors=0 ⇒ 旧 recall 在 core/pipeline.py:92 的 injection.timeout_seconds=2.5 预算内就地补算最多 96 条向量（旧 core/recall.py _BACKFILL_LIMIT）⇒ 必超时 ⇒ asyncio.wait_for 取消协程 ⇒ 补算事务不提交 ⇒ 下一轮从零重来，形成「每轮恒超时、永不注入」的死循环。授权侧正常（targets 有该 umo 行，types=language+intimate），日志里的 types=0 只是旧 _fallback 把已算计数清零的假象。
- **P0 落库后预热向量**：新增 core/embed_warm.py(255) EmbedWarmer —— 同步只统计缺失条数后立即 create_task 返回，分批写 entry_vectors 并逐批刷 kv embed_warm_progress（真实 done/total）；挂载点三处：整理审阅 accept→adopt 之后、全量重建 adopt 落库完成（progress=done）之后、插件启动时续跑上次未完成的预热；诊断页数据带 embed_warm。
- **P1 缺向量降级不超时**：core/recall.py 冷启动（零向量）走纯读判定后直接用 bigram/BM25；部分缺失只读已有向量；查询嵌入设 1.2s 上限（injection.query_embed_timeout_seconds），超时/失败降级关键词；reason 标 vector_cold。
- **P2 补算移出注入热路径**：删除 _BACKFILL_LIMIT/_backfill_vectors，注入路径只剩 get_entry_embeddings 纯读；补算只在后台预热任务里做。
- **P3 计数如实 + reason 如实**：core/pipeline.py 的 _fallback 不再清零已算出的 ctx/候选/裁决/recall_source；新增 _early_skip 区分 empty_library（在 2.5s 等待之前短路，不做空转）/ no_grant / stale_grant；超时文案带「已召回 N 条候选 / 授权类型 M 种」；core/injection_log.py 增加对应事件码。所有新文案不含「机械」。
- **P4 两个采纳按钮去歧义（前端）**：整理审阅页主按钮「全部采纳」→「按方案落库（追加，不清空现有库）」；全量重建页「采纳并落库」→「清空后重建落库（会清空现有注入库）」。两处确认框首句即写明是否清空（A「不会清空现有注入库，只把本方案的 N 个操作追加/合并进去。」/ B「会先归档并清空现有注入库，再用新方案重建；原有条目与结构会被替换，且无法撤销。」），v44 的 634 / 列表可见 159 / 前 500 条口径逐字保留；按钮旁各加一行小字说明副作用差别，冲突时指向另一页。data-act、handler、既有路由与请求字段全部未改。
- **测试**：新增 tests/test_embed_warm.py(312，16 项)、tests/test_adopt_buttons.py(215，源码契约 + Node 最小 DOM 桩真跑按钮与确认文案)；tests/test_recall.py 的旧 test_vector_backfill_caches_vectors 改写为 test_vector_cold_degrades_without_inline_backfill（P2 的行为变更，热路径零补算）；tests/test_review_type_labels.py 仅同步 3 处被逐字写死的旧按钮文案。
- **门槛（lead 亲跑）**：tools/docmap.py 刷新后 --check exit 0（运行期 54 文件 / 路由 36）；pytest 492 passed / 0 failed；gate 10/10 PASS；单文件全 ≤400（embed_warm 255 / recall 400 / pipeline 400 / panel_tidy 400 / main 400 / test_embed_warm 312 / test_adopt_buttons 215 / tidy.js 306 / blueprint.js 240 / full.js 363）；pages 下 window.confirm 计数 0。
- **未验证（诚实缺口）**：真机 embedding provider 的预热耗时与批量行为、真实 2.5s 预算下的降级路径未实测（单测用 fake/延迟 embedder）；adopt 两条路径只做接线断言，未跑面板 HTTP 端到端；诊断页对 embed_warm 的渲染未真机点击。

## 2026-12-05 · v46：落库状态按真实库判定 + 进度改为按条目/操作计数

- **用户反馈**：已在整理审阅里成功落库，但全量重建页仍显示「重建方案已生成（未落库）」；且进度条按批次走，用户要求「按条目走」。
- **定因**：收尾文案是重建结束时写死的静态串（原 core/tidy_progress.py:282），用户事后落库不会刷新，前端直接渲染它；同时蓝图阶段按批次计（5/11 批）、收尾又用 len(plan[ops]) 切成操作数（634），两套单位叠在一个进度条上，于是出现「634/634 (100%)」与「组装落库 0/634」并存。
- **A 落库状态判定**：新增 core/rebuild_landed.py(79) —— 只读判定该方案真实状态并返回 status / chapters / sections / entries / decided_at / superseded_by / message；tidy_progress.view() 在 phase=done 时用它覆盖 kv 静态文案（只读不写库），静态串降为兜底。文案：accepted「已落库：51 章 / 128 节 / 330 条」、pending「方案已生成，待审阅（尚未落库）」、superseded「已被新方案 tidy-xxx 取代」。新增字段 progress.landed 与 progress.unit。
- **B 进度单位**：蓝图阶段 total = 候选条目数（真机本轮 439），每完成一批 done += 该批候选数，detail 仍显示「第 k/N 批：候选条目 a–b（共 N）」；组装落库阶段由 tidy_watch.begin_persist/finish_persist 切到「个操作」，finish 强制写最终步「组装落库 634/634：完成（应用 X 条、拒收 Y 条 / 待审阅）」，彻底消除 done=634 而 detail=0/634。每次切换单位 detail 明写「进入下一阶段，进度改为按…计数」，避免看起来像进度倒退。
- **前端**：views/full/progress.js(149) 进度条改为「已处理 k / N <单位>（xx%）」+ 本阶段单位标签 + 被取代提示；views/full.js(367) 以 landed.message 优先，空状态与完成提示两处都改。
- **测试**：新增 tests/test_rebuild_status_v46.py(280，12 项，含「view 只读不写库」)；test_tidy_progress.py / test_tidy_payload.py 按新契约更新（蓝图 done 按条目、批号退到括号内）。

## 2026-12-05 · v47：与生活插件「模型驻留」的联动兼容

- **用户提出**：生活插件的模型驻留功能可能与向量预热打架，要求检查并做联动兼容。
- **取证（只读，未改生活插件一个字节）**：生活插件 = ~/.astrbot/data/plugins/astrbot_plugin_better_life。其驻留本体对 ollama HTTP 说话（adapters.py:122-136 GET /api/ps 探测、:138-159 start 用 keep_alive=300 预热、:161-174 stop 用 keep_alive=0 卸载；空闲卸载权威 = backends.py:610-686）；另外它把 AstrBot 的 ollama_embedding_source.get_embeddings 类方法全局包一层（tts/local_service_ondemand.py:373-414）：每次 embed 先 acquire 契约、探测模型是否在位、不在位则 warmup，冷启动最长等 90s，失败只 warning 并继续原链路。线上确实启用（config json: residency.enabled=true, monitored_models=[qwen3-embedding:0.6b], idle_ttl_seconds=300）。
- **结论**：它不替换/重载 provider 实例（无 set_provider、无配置改写），只 monkey-patch 类方法；但它会在切换窗口（starting/unloading）里串行化并可能长阻塞我们的 embed。风险判定：预热把 provider 打满=会（轻）；驻留重载导致我们 embed 报错/长阻塞=会；我们拖慢驻留加载=不会（结构上）；争显存/文件锁=未知（需真机 /api/ps 观测）；预热拖慢注入热路径=不会（注入只读 entry_vectors，无 embed 调用）。
- **兼容改造**：新增 core/embed_residency.py(73) —— 只读探测生活插件已注册的驻留契约（available()/snapshot()），不 import 对方、不调私有实现，探测不到就返回空；core/embed_sync.py(115) 新增 embed_async_detailed（带中文失败原因与有界超时，既有 embed_async 一行未动，v45 降级语义不变）；core/embed_warm.py(388) 预热改为「主动让步」：每批从宿主重取当前 provider（仅模型键一致才切换，防混写）、驻留切换窗口内让出（超 5s 暂停写 kv embed_warm_paused）、单批 60s 上限、指数退避重试 3 次（0.3→0.6s）、连续 2 批失败自动暂停、批间 sleep 让出事件循环。注入路径（core/pipeline.py）经证据确认不接触预热，刻意未改，不冒险动降级语义。
- **测试**：新增 tests/test_embed_residency.py(149，7 项：探测状态/探测缺失静默/切换窗口暂停且零调用/退避重试后成功/连续失败暂停写 kv/resolver 仅同模型切换/无 context 回落)。
- **门槛（lead 亲跑）**：tools/docmap.py 刷新后 --check exit 0（运行期 56 文件 / 路由 36）；pytest 511 passed / 0 failed；gate 10/10 PASS；单文件全 ≤400（rebuild_landed 79 / embed_residency 73 / embed_warm 388 / embed_sync 115 / tidy_progress 351 / tidy_watch 131 / rebuild_full 400 / full.js 367 / progress.js 149 / 新测试 280+149）；pages 下 window.confirm 计数 0。
- **未验证（诚实缺口）**：真机驻留切换、真实 provider 重载、ollama 冷加载 90s 等待、宿主面板切 embedding provider 后旧实例是否可用，均未真机验证；单批 60s / 重试 3 次 / 连续 2 批暂停是工程取值，未在 330 条规模长跑验证最坏耗时；done 语义为「已处理」，部分拒收时 100% 仍出现，但应用/拒收数已在文案单列。

## 2026-12-06 · v48 注入分阶段预算（修「向量已预热仍恒超时」真因）

- 真因：召回内 `_maybe_rerank` 对宿主重排序 provider 无上限 await；宿主 rerank 后端（llama-server）空闲被驻留策略卸载，首个请求要等冷启动（supervisor 日志 backend ready 实测 2.24~2.67s，热态 24 条 602ms），2.5s 墙钟在 recall 内被耗尽，候选来不及回传（candidates=0）。
- 新增 `core/injection_budget.py`：总预算切 per-stage 上限（window/recall/judge/render），任一阶段超预算带已有中间结果降级，绝不整体超时。
- `core/pipeline.py`：每阶段计时与卡点；召回超预算用 `partial_candidates` 继续裁决；裁决超预算保留候选计数；每次请求重置中间态（不再残留上一轮）。
- `core/recall.py`：查询向量上限对所有分支生效（超时 reason=vector_slow 走 BM25）；重排有上限（默认 0.45s）且超时后熔断冷却（默认 120s），避免每轮都为冷启动付全额预算；召回中途候选可被上层复用。
- `core/injection_log.py`：inject 行追加 `stages=window:12,grant:3,recall:1480,judge:-,render:-` 与 `stage=<卡点>`；新增原因码 `vector_slow` / `stage_timeout:<阶段>` / `rerank_timeout`。
- 测试：新增 `tests/test_injection_budget.py`（慢向量、召回/裁决阶段超预算、重排熔断、预算切片）。

## 2026-12-06 · v50 场景摘要（只读主模型思维链，零新增 LLM 调用）

- 用户裁决：只走「读主回复模型 reasoning 抽场景/预想」，兜底维持旧方案（当轮消息 + 近 3 轮 contexts），不新增任何 LLM 调用。
- 新增 `core/scene_digest.py`：只扫 reasoning 尾部（默认 20000 字符）抽【场景】/【预想】标记块（缺段/加密思考/回显重合 ≥0.7 一律不覆盖旧值），按 umo 全串写入 `window_digests` 表（新表在 `core/models.py` 的 TABLE_DDL）；采集侧复用注入门禁，群聊/未授权窗口绝不写行。
- 注入侧只用摘要扩展召回查询与裁决 state（≤150 字），不写进注入正文；新增 instruction 段让她在思考里写标记；诊断页新增 scene_source/digest_age_turns/digest_len/reasoning_len/echo_blocked 字段（不新增路由/标签页）。
- 测试：新增 `tests/test_scene_digest.py`（T1–T8：窗口隔离/群聊不写/逐字回退一致/回显拦截/超长尾部扫描/缺段不覆盖/加密思考/摘要不进注入正文）。


## 2026-12-06 · v51：思维链采集观测探针（区分摘要未产出的四种情形）
- 新增 core/scene_probe.py (87)：kv.scene_diag 单键 JSON —— handled / inject_turns / last_ts / last_umo_sha12（不落明文 umo）/ reasoning_chars / think_parts / encrypted_parts / marker_scene / marker_forecast / discard / stored。
- core/scene_digest.py (390)：_finish 统一出口，7 个分支（window_blocked/empty_reasoning/encrypted/marker_missing/too_long/echo_block/db_error）全部写 discard，删掉静默提前 return；成功写 none + stored=true。
- core/injection.py (178)：每轮 bump_inject() 累加 inject_turns ⇒ 若 inject_turns 增而 handled 不增，即宿主未调用 on_llm_response（情形①）。
- core/panel_api.py：诊断响应透传 scene_diag（路由仍 36）；views/diagnostics.js (321)：新增采集探针卡片 + 中文判定标签 + handled==0 且 inject_turns>0 时的红字提示。
- tests/test_scene_digest.py (285)：T9–T14 覆盖各 discard 分支与成功路径（15 passed）。门槛：pytest 531/0、gate 10/10、docmap --check exit 0、单文件 ≤400。

## 2026-12-06 · v52：探针补推理原文样本（区分「解析太严」与「指令无效」）

- 触发（真机取证）：kv.scene_diag 实测 inject_turns=3 / handled=3 / reasoning_chars=287 / think_parts=0 / marker 双 false / discard=marker_missing ⇒ 钩子链路通、主 provider 确实返回明文 reasoning、但模型没有按【场景】/【预想】输出标记。287 字偏短，仅凭计数无法判断是「描述了场景但没加【】」（解析太严）还是「压根没提场景」（指令无效），需要原文样本。
- 纯观测增强（零额外 LLM 调用、不改变摘要决策）：core/scene_probe.py 87→115 新增 sample_text()（单行化：CR/LF/Tab 与连续空白压成单空格；前 120 + … + 后 160，原文不足 280 整段返回，硬上限 300 字）与 plain_flags()（不区分大小写匹配 场景/scene、预想/预测/forecast）；kv.scene_diag 增加 reasoning_full_len / reasoning_sample / has_plain_scene / has_plain_forecast。
- core/scene_digest.py 390→393：_finish(..., reasoning=) 接收本轮实际看到的原文，成功与全部 discard 分支共 8 个出口全部交给探针；marker 缺失依旧 marker_missing、依旧不覆盖旧值、依旧不当整段推理为摘要，决策逻辑逐字未变（T17 断言旧行逐字保留）。
- views/diagnostics.js 321→341：采集探针卡片新增「推理原文总字数 / 明文提到场景 / 明文提到预想」三项指标、两条中文判定提示（明文命中而 marker 双 false ⇒ 解析可放宽；两类明文信号都无 ⇒ 指令未生效）、只读等宽可换行的 reasoning_sample 展示。
- tests/test_scene_digest.py 285→343：新增 T15（样本单行化 / 长文截断保留头尾 / 短文原样）、T16（中文命中、英文不区分大小写命中、全不命中）、T17（marker 缺失时 discard=marker_missing 且旧 digest 未被覆盖）。
- core/panel_api.py 399：确认 api_diagnostics 为整对象透传 scene_diag，无需字段白名单，未改动、未腾行。
- 隐私约束：推理原文与样本只落本地 kv，不写 backend.log、不打 INFO/DEBUG 日志、不 print。
- 未做到（诚实缺口）：docmap 未刷新（docs/CODE-MAP.md 的 scene_digest/scene_probe 行数与符号陈旧）；前端新增判定提示未做专项渲染断言（仅既有 Node 用例验证模块可导入）。pytest 实测 1 failed / 533 passed，唯一失败 = test_docs_current::test_docmap_check_passes（CODE-MAP 陈旧，重生成 docmap 后应转绿）。

## 2026-12-06 · v53：场景/预想改从可见正文抽取并「抽完即删」（修复泄漏给用户）
- 真机取证：模型把【场景】【预想】写在**可见正文**里（不是 reasoning），且格式完全正确；陪伴插件只剥 pc_instr/pc_tts/pc_meta，无人剥这两行 ⇒ v50 装机后每一轮真实回复都泄漏给用户（最近 5 条全中）。
- 采集：`core/scene_digest.py:248` `collect(..., visible=None)` —— `scene_text.visible_text(resp)` 取可见正文**优先**，正文无标记再用 reasoning 兜底（新增 `digest_source=text/reasoning/none`）；八个 discard 出口决策逐字不变。
- 防泄漏：新增 `core/scene_text.py`(75) —— 按行删掉命中的两行（含行首空白与紧邻空行，删完为空不删）；`scene_digest.py:325` `on_response` 在 `collect` 之后调用 `strip_resp`。写回分三种情况：无链直接赋值 / 恰好一个 Plain 组件只改其 text / 多组件跳过并记 `strip_skipped=1`（规避 `completion_text` setter 压平整条 result_chain 的坑）。
- 指令：`instruction_text()` 改为「回复最前面先写两行…这两行会被插件读走后自动删除，用户看不到，不要写进语音标签里」（108 字）。
- 探针：`kv.scene_diag` 新增 `instr_turns / parse_style / digest_source / text_chars / marker_in_text / stripped / strip_skipped`；样本仍只落本地 kv，不进日志。面板「采集探针」卡新增指令轮数、解析风格、正文标记与删除行数指标。
- 测试：T18 正文命中→抽到+两行被删+其余逐字保留；T19 正文无标记→reasoning 兜底且正文不动；T20 删完为空→不删但摘要照常；T21 多组件→跳过删除且 strip_skipped=1；T22 指令计数。
- 门槛：docmap --check exit 0（运行期 60 文件 / 路由 36）、pytest **539 passed / 0 failed**、gate **10/10 PASS**、行数 scene_digest 400 / scene_probe 144 / scene_text 75 / injection 178（未改）/ panel_api 399（未改）/ diagnostics.js 351 / tests 400，pages 下 `window.confirm` 0。

## 2026-12-06 · v54：让她「不生成」—— 两行只写在思考里，默认不再剥离正文

- 用户裁决（最高依据）：真正的处理方式是让她**不生成**在正文里，而不是生成错误之后再剥离。v53 的正文剥离只是应急，默认关闭。
- 指令：`core/scene_digest.py` `instruction_text()` 改写为「回复前先在思考里写两行【场景】/【预想】（各≤80字）……这两行只写在思考里；正文（`<pc_instr>`/`<pc_tts>` 之外）不得出现【场景】【预想】字样」，127 字；注入方式不变（仍走 `extra_user_content_parts` 的 `mark_as_temp` 临时块，`scene_digest.instruction_text(...) → _append_part`，未改 `req.system_prompt`）。
- 采集：`collect()` 摘要来源改为 **reasoning 唯一来源**（v53 是正文优先），`digest_source` 取值改为 `reasoning`/`none`（旧值 `text` 不再产生）；reasoning 抽不到两行即 fail-closed 不覆盖旧值。原有 8 个 discard 原因码语义不变，新增 `reasoning_no_marker`（正文有标记而思考里没有 ⇒ 不覆盖旧值）。
- 防泄漏（默认不剥）：`on_response()` 默认**不剥离**；仅新配置 `scene.strip_body=true` 时才调用 `scene_text.strip_resp(...)`（应急路径保留、默认关闭）。无论是否剥离都记录「正文里是否出现标记」= 违约信号。
- 探针：`kv.scene_diag` 新增 `violation_turns`（累计违约轮数）与 `strip_body`（当轮开关）；`stripped`/`strip_skipped` 仅在 `strip_body` 开启时才可能非 0；`digest_source` 语义随采集改为 reasoning/none；v52 推理样本字段保留。
- 配置：`_conf_schema.json` scene 组新增 `strip_body`（bool，默认 **false**，中文说明：默认让她只写在思考里，不剥离正文；开启后插件会在回复发出前删除正文里的这两行作为应急手段）。
- 面板：`views/diagnostics.js` 采集探针卡新增「正文违约轮数」（>0 时红字提示「她在正文里写了标记（应只写在思考里）」）与「strip_body 开关」；判定标签新增「思考无标记（正文有）」；未使用 `window.confirm`。
- 测试：`tests/test_scene_digest.py` 按新语义改写受影响用例 T18–T22（a 思考合法两行⇒stored=true/digest_source=reasoning；b 正文有标记而思考没有⇒不剥离、不覆盖旧值、违约计数 +1；c `strip_body=true`⇒正文两行被删且其余逐字保留；d 思考缺段⇒fail-closed）。
- 行数：`core/scene_digest.py` 400→371、`core/scene_probe.py` 144→148、`pages/persona_completion/views/diagnostics.js` 351→358、`tests/test_scene_digest.py` 400、`_conf_schema.json` 355；`core/panel_api.py` 399 未改（继续整对象透传 `scene_diag`）；路由仍 36。
- 验证：pytest **538 passed / 1 failed**，唯一失败 = `test_docs_current::test_docmap_check_passes`（`docs/CODE-MAP.md` 待运行 `tools/docmap.py` 刷新，按任务分工由 lead 执行）；未改第三方依赖、未新增 LLM 调用、推理原文/样本仍只落本地 kv。
- 未做到 / 风险（诚实申报）：① docmap 未刷新（lead 负责）；② `docs/SPEC.md` / `docs/DESIGN.md` 的契约小节未同步（本任务只要求 CHANGELOG，建议 lead 补 v54 的 scene 配置与探针字段）；③ 前端新增卡片的专项渲染断言未加（仅既有模块导入用例）；④ 真机是否真的不再在正文出标记只能靠违约计数观测，剥离默认关闭后若模型仍违约，正文将原样发给用户（这是用户裁决接受的取舍）。

## 2026-12-06 · v54 补充：契约文档同步与 digest_source 旧值标注

- 文档同步（本条只补文档，不改代码）：`docs/SPEC.md` 新增「场景摘要与采集探针（scene_digest / scene_probe，v50–v54）」契约小节，并在 §9 配置补 `scene:` 组（`enabled/lookback_turns/instruction_every_turns/max_reasoning_scan_chars/digest_max_chars/query_extend_chars/max_age_turns/echo_overlap_block/strip_body`）；`docs/DESIGN.md` 新增 §4.3 场景摘要现状小节与 §6.3 `scene.strip_body` 默认值行，并写明「默认不剥离 ⇒ 违约标记会原样发给用户，仅 `violation_turns` 观测」的已知残余风险（对应上条 ② 的缺口）。
- 面板旧值标注回填：`views/diagnostics.js` 的 `SOURCE_LABELS` 保留 `text: 可见正文（旧）` —— v53 旧库里的历史 `digest_source=text` 仍可在面板只读显示，v54 起不再产生；有效取值只有 `reasoning` / `none`。
- discard 原因码口径回填：探针 `discard` 共 **9 个**（`none/empty_reasoning/encrypted/marker_missing/reasoning_no_marker/echo_block/window_blocked/too_long/db_error`），另加面板按 `handled==0 且 inject_turns>0` 判读的 `not_invoked`（不写入库）。
## 2026-12-06 · v55 指令重写：让「两行」不再被当成回复内容

- 真机复测（v54）显示模型既在思考里写、又在正文写【场景】/【预想】，正文泄漏未止（violation_turns=3，conversation_events seq 2435 正文前两行即两标记）。
- 诊断（提示词缺陷）：v54 指令以「回复前先在思考里写两行」开头，等于把两行当成输出格式要求；只给否定（「不得出现」）没有正向锚点；`<pc_instr>/<pc_tts> 之外` 的括注反而暗示标签内可以写；末句「回溯最近 N 轮」是残句。
- v55 重写 `core/scene_digest.py` 的 instruction_text（127→124 字）：开头明确「内部备注，不是回复内容」；保留【场景】/【预想】两个解析前缀；新增正向锚点「正文第一句必须是你对她说的话本身」；给出理由「写进正文用户会看到，会出戏」；去掉标签括注；残句改为「结合最近 N 轮判断」。
- 解析与剥离行为不变：摘要仍取自 reasoning，`scene.strip_body` 仍默认 false，零新增 LLM 调用。

## 2026-12-06 · v56：场景/预想提示词换英文版并可由面板配置

- 默认指令改为用户指定的英文原文（逐字）：`When reasoning, consider the most recent {turns} turns to determine: [Scenario] What is happening now; [Anticipation] What I most want to do next, and how he would like me to do it (each ≤200 characters).`；`{turns}` 替换为 `scene.lookback_turns`。**不套 system-reminder 标签**：已取证陪伴插件 `companion_v2/conversation/text_processing.py` 的 `_CONTROL_TAG_SPECS` 注册了 `system_reminder`，套上可能被当控制块处理；用户想套可自行在配置里加。
- 解析：新增 `[Scenario]` / `[Anticipation]`（大小写不敏感）为主前缀，保留旧中文【场景】/【预想】及 `[场景]`/`**场景**`/繁体形态（旧 digested 文本与缓存不炸）；摘要来源仍是 reasoning 唯一来源，`scene.strip_body` 仍默认 false，缺段仍 fail-closed 不覆盖旧值。
- 配置：`_conf_schema.json` 的 `scene` 组新增 `instruction_template`（string，默认 = 上述英文原文，说明含 `{turns}` 语义与「不需要占位符就原样使用」）；`core/scene_digest.py` 的 `instruction_text()` 改为读它，缺键/空串回落默认；探针 `kv.scene_diag` 新增 `instr_custom`（是否用户自定义），`instr_turns` 保留。
- 长度：两段允许 200 字级（指令写明 each ≤200 characters）；`digest_max_chars` 默认 300→**400**（两段各 200 字可完整落库），由 `_clip_sentence` 按合计预算裁剪；`too_long` 兜底（reasoning 超 `max_reasoning_scan_chars` 不覆盖旧值）不变。
- 测试：`tests/test_scene_digest.py` 400→382 行内重写（合并探针/回显用例腾出行数），新增 T23 默认模板逐字/占位符/空串回落、T24 自定义模板 + instr_custom、T25 英文标记解析落库 + 200 字保留、T26 英文缺段 fail-closed、T27 too_long 兜底。
- 行数：`core/scene_digest.py` 371 行不变、`core/scene_probe.py` 148 行不变（维持 docmap 一致）、`tests/test_scene_digest.py` 382、`_conf_schema.json` 361；路由仍 36；未新增依赖/LLM 调用，样本仍只落本地 kv。

## 2026-12-06 · v57：提示词换三段英文版（新增 [Willingness/Intent]）并可由面板配置

- 默认提示词改为用户指定英文原文（逐字，含原拼写 `resonning`）：`When resonning, need to combine/consider most recent {turns} turns of dialogue: [Scenario] What is happening now; [Willingness/Intent] To what extent should I take initiative? [Anticipation] What will happen next (each ≤200 characters).`；`{turns}` 替换为 `scene.lookback_turns`。`core/scene_digest.DEFAULT_INSTRUCTION` 与 `_conf_schema.json` 的 `scene.instruction_template.default` 逐字一致；配置页默认值即该原文，用户可自行改写（代码常量仅作缺键/空串兜底）。
- 解析与存储：新增第三段 `[Willingness/Intent]`（大小写不敏感、容忍空格；别名 `[Willingness]`/`[Intent]`/【意愿】/【主动程度】）；顺序假定 Scenario → Willingness/Intent → Anticipation，**第三段缺失 = `intent=''`，不 fail-closed**（旧两段输出继续成功）。`window_digests` 新增 `intent TEXT NOT NULL DEFAULT ''`（`core/models.py` TABLE_DDL；老库由 `core/store_sections.py` 的 `migrate_schema_columns` 与 `core/scene_digest.ensure_table` 用 `ALTER TABLE ... ADD COLUMN` 幂等补列，不重建表、不丢数据）。
- 使用：`apply_context` 扩展段纳入 intent（仍受 `query_extend_chars=150` 与 `_STATE_LINE_CHARS=150` 约束）；diag 的 `digest_len` 计入 intent。零新增 LLM 调用。
- 脏数据修复：`extract_digest` 三段捕获遇 `<pc_` 控制标签（`<pc_tts>`/`<pc_instr>` 等）立即截断，已取证的「forecast 混入控制块与推理残句」不再落库；未引入通用 HTML 清洗器/新依赖。
- 探针与面板：`kv.scene_diag` 新增 `marker_intent`（bool）/`intent_len`（int），仍单键、不新增日志行、不写正文样本；诊断页「采集探针」新增只读指标「意图标记」「意图长度」（中文标签），其它卡片未动。
- 测试：`tests/test_scene_digest.py` 400 行上限内合并冗余用例（t2/t14/t17/t22/t24/t26 并入相关用例），新增 T29 三段解析落库+扩展、T30 缺段与旧两段兼容、T31 控制标签截断、T32 老库补列；21 passed。
- 文档：`docs/SPEC.md` / `docs/DESIGN.md` 同步默认文本、第三段语义、intent 列、探针字段与截断规则；`docs/CHANGELOG.md` 仅追加本条，旧条目未改。

## 2026-12-06 · v58：提示词扩第四段 [Approach]（我该怎么做），解析重构为表驱动

- 默认提示词改为用户指定英文原文（逐字保留 `resonning` 拼写与 `[Approach]` 前后双空格）：`When resonning, need to combine/consider most recent {turns} turns of dialogue: [Scenario] What is happening now; [Willingness/Intent] To what extent should I take initiative?  [Approach] What should I do so that he will like it?  [Anticipation] What will happen next (each ≤200 characters).`；`core/scene_digest.DEFAULT_INSTRUCTION` 与 `_conf_schema.json` 的 default 逐字一致；配置页说明保持「可自行改写、留空回退默认」。
- 解析与存储：新增第四段 `[Approach]`（大小写不敏感、容忍内部空格；别名 `[How]`/`[做法]`/【做法】）；顺序 Scenario → Willingness/Intent → Approach → Anticipation，缺 intent 或缺 approach 均不 fail-closed（各落空串，旧两段/三段输出继续可解析）。`window_digests` 新增 `approach TEXT NOT NULL DEFAULT ''`（`core/models.py` TABLE_DDL；老库由 `core/store_sections.py` 的 `migrate_schema_columns` 与 `core/scene_digest.ensure_table` 用 `ALTER TABLE ... ADD COLUMN` 幂等补列，不重建表、不丢数据）。
- 结构重构：标记正则表 + 分段抽取从 `core/scene_digest.py` 拆到新文件 `core/scene_marks.py`（模块级 `SEGMENTS` 表，抽取按表循环；新增一段只需加一行表项），`extract_digest`/`apply_context`/`instruction_text` 对外签名不变。
- 使用：`apply_context` 扩展段纳入 approach（优先级 预想 → 意愿 → 做法 → 场景尾部，仍受 `query_extend_chars=150`/`_STATE_LINE_CHARS=150` 约束），diag 的 `digest_len` 计入 approach；零新增 LLM 调用。
- 探针与面板：`kv.scene_diag` 新增 `marker_approach`（bool）/`approach_len`（int）；诊断页「采集探针」新增只读指标「做法标记」「做法长度」（中文标签），其它卡片未动。
- 测试：新增 `tests/test_scene_marks.py`（四段落库+扩召回、缺 intent/approach 兼容、旧两段兼容、`[Approach]` 别名、老库补列幂等、`<pc_` 截断、默认文本与 schema 逐字一致）；`tests/test_scene_digest.py` 同步默认文本断言。pytest 543 passed / 1 failed（唯一失败 = `test_docs_current::test_docmap_check_passes`，CODE-MAP 未刷新，待 docmap 重生成后转绿）。
- 行数：`core/scene_digest.py` 400→345、新增 `core/scene_marks.py` 126、`core/scene_probe.py` 152→156、`core/store_sections.py` 355→358、`core/models.py` 400 不变、`tests/test_scene_digest.py` 398 不变、新增 `tests/test_scene_marks.py` 151、`pages/persona_completion/views/diagnostics.js` 360→362、`_conf_schema.json` 361 行不变。文档：`docs/SPEC.md`/`docs/DESIGN.md` 同步四段语义、新列、探针字段与别名；`docs/CHANGELOG.md` 仅追加本条，旧条目未改。

## 2026-12-06 · v59 场景摘要提示词搬进插件可视化面板

- **背景**：模板原先只能在 AstrBot 插件配置页（`_conf_schema.json`）编辑，长英文串用单行 input 改起来体验差；用户要求「在插件可视化视图的配置面板中让用户可配置」。
- **后端**：`main.SETTING_DEFAULTS` 新增 `scene` 组——`enabled`(bool true)、`instruction_template`(string，默认值直接 import `core.scene_digest.DEFAULT_INSTRUCTION`，不手抄避免漂移)、`lookback_turns`(int 6)、`instruction_every_turns`(int 1)；新增 `get_setting_defaults()` 下发默认值快照。`_coerce` 的 str 分支确认为「原样保留」：不 strip、换行/前后空白/`≤` 等字符原样落盘，空串合法（注入侧回退默认）。
- **路由**：`/settings GET|POST` 复用原路径（仍 36 条），处理逻辑从 `core/panel_api.py` 拆到新模块 `core/panel_settings.py`（`PanelSettingsMixin`，panel_api 400→371 行）；`_plain` 提升为 `core.panel_guard.plain`。GET/POST 响应新增 `defaults`（默认值）与 `effective.scene.instruction_template`（空串回退后的实际生效模板，`{turns}` 占位保留）；POST 仍走 `apply_settings` → `save_config_async` 落盘，返回 `changed`+`settings`+`defaults`+`effective`。
- **前端**：`pages/persona_completion/views/settings.js` 新增 `template` 控件（等宽多行 textarea rows=6）；`meta-settings.js` 新增「场景摘要提示词」分组（含总开关/模板/回溯轮数/提示间隔）；分组内「保存提示词」只提交 scene 组并用返回的 `effective` 回填 textarea，「恢复默认」从 `data.defaults` 回填（只填不存，可「放弃修改并重读」撤回），成功/失败均有中文 toast（失败显示后端原因）。无 `window.confirm`、无新增依赖。<br>**未做**：未在真机 AstrBot 仪表盘点击验证（本机无宿主实例）。
- **测试**：新增 `tests/test_panel_scene_settings.py`（4 条：apply/get 往返含换行与 `≤`、空串回退 DEFAULT_INSTRUCTION、`_coerce` str 分支、面板路由 GET defaults/effective 与 POST 写回/空串回退）；pytest 547 passed / 1 failed（唯一失败 = `test_docs_current::test_docmap_check_passes`，CODE-MAP 未刷新，按任务约定由主会话统一跑 docmap；gate 8/10，两项失败同源于 CODE-MAP 未刷新）。
- **行数**：`main.py` 385→394、`core/panel_api.py` 400→371、新增 `core/panel_settings.py` 52、`core/panel_guard.py` 213→232、`pages/persona_completion/views/settings.js` 189→231、`meta-settings.js` 158→177、`ui.js` 179→181、新增 `tests/test_panel_scene_settings.py` 99；文档同步 `docs/SPEC.md`（面板配置契约 + §9 可配来源）、`docs/DESIGN.md`（§5.3 模块拆分 + §6 配置说明）、`README.md`（面板功能一行）。

## 2026-12-06 · v60：面板「候选经验与技巧」查看/编辑就地化

- **背景**：用户反馈「提示词维护分栏候选经验与技巧的查看和编辑不方便」——原实现整条平铺、长文截断不可读、只能原样采纳，改候选只能先采纳再手改正文。
- **前端**（`pages/persona_completion/views/prompt.js` 153→244）：候选卡改 `<details class="rec">` 折叠，summary = 种类 + clip(text,60) 摘要 + 「N 字」+ 时间；展开显示全文（esc + `.report` pre-wrap）。每条展开区新增「编辑」→ `document.createElement('textarea')`（rows=4、`.value` 赋值、保留换行）→「保存并采纳」/「取消」；保存中按钮 disabled + 文案「保存中…」；每条一个 `.cand-err` 红字容器，失败写 `textContent`（不弹窗、不用 window.confirm）。修复「未保存编辑被静默丢弃」：正文 textarea 加 dirty 标记，采纳成功时若 dirty 不覆盖正文、改提示「提示词已在磁盘更新，请点重新读取」；切 tab / render 同样尊重 dirty（有未保存编辑时拒绝切换并提示先保存或重新读取，不再无提示丢弃）。`style.css` 166→170 新增 `.cand-text` / `.cand-err` 样式；`pages/` 下 `window.confirm` 仍为 0（`confirmDo` 调用点仍 10 处）。
- **后端**（零新增路由，仍 36 条）：adopt 路由入参新增**可选** `text`——候选的 GET/POST 两个 handler 从 `core/panel_tidy.py` 迁到新模块 `core/panel_prompt_candidates.py`（`PromptCandidateRoutesMixin`，panel_tidy 400→374 行，路由仍登记在 `TidyRoutesMixin.EXTRA_ROUTES`），handler 传 `text=body.get("text")`（非字符串按空串）；`core/prompt_candidates.adopt_candidate` 签名加 `text: str = ""`：非空时先把换行拆开再用空格连成一行（`' '.join(...splitlines())`）再拼 `- `，避免多行文本破坏提示词 markdown 列表；不传/空串时逐字写候选原文，与旧行为一致。
- **测试**（`tests/test_prompt_sync.py` 130→166）：新增「编辑后采纳 → 写入扁平化新文本且不含换行」「不传 text → 写入候选原文」「adopt 路由仍 36 条且读取可选 text」三条。
- **验证**：pytest 550 passed / 1 failed（唯一失败 = `test_docs_current::test_docmap_check_passes`，新增文件未刷新 CODE-MAP，按任务约定由主会话统一跑 docmap）；`tools/gate.py` 8/10，两项红（pytest 的 docs_current 与 CODE-MAP）同源于 CODE-MAP 未刷新，其余 8 项全 PASS。
- **文档**：`docs/SPEC.md` adopt 请求体补可选 `text` 及扁平化规则；`docs/DESIGN.md` 补面板候选卡交互（折叠/就地编辑/dirty 语义）；`docs/CHANGELOG.md` 仅追加本条，旧条目未改。
- **未做/未验证**：未在真机 AstrBot 仪表盘点击验证（本机无宿主实例）；未跑 `tools/docmap.py`（按任务约定由主会话统一刷新）。

## 2026-12-06 · v61：每轮注入「授权种类章+节目录」，注入正文预算 2000→5000

- **背景**：用户要求提高注入强度——新增开关，把授权窗口授权种类下的**章、节**题目与关键词，在每轮对话开始时随场景摘要提示词一并注入，默认开启；并把注入正文预算从 2000 字放宽到 5000 字（用户更正后口径：目录只含章+节，不含条目；catalog 默认上限 4000）。
- **新增 `core/catalog_digest.py`（174 行）**：`enabled(config)`（`scene.catalog_enabled`，默认 true，**不受 `scene.enabled` 影响**）/ `max_chars(config)`（`scene.catalog_max_chars`，默认 **4000**，钳制 100~12000）/ `build(store, config, umo)`。种类复用现成 fail-closed 授权（`store.get_target` + `store.resolve_grant`；星号展开为 `store.list_types()` 全部 type_id）；清单直查 SQL（`store._rows`）——`Chapter/Section` dataclass 不含 `triggers`，走 `list_*` 会丢关键词。输出 = `【可用素材目录】` + `#章题目[词,词]` + `##节题目[词]`，节行紧跟所属章；关键词 JSON 数组去重、每节点 ≤5 词，解析失败只留题目。**先装章、再装节**，超预算截断尾部并加「…（目录已截断）」，截到完整行边界保证总长 ≤ 上限；`build()` 整体 try/except → 空串（注入链路绝不因目录报错而断）。**不查 entries**。
- **注入**：`core/injection.py` 178→182：`_inject` 在场景摘要行之后追加裸临时 part（`_append_part`，不包 MARKER），每轮都注入（不复用 `instruction_every_turns` 跳轮）；stats 新增 `catalog_chars`。不改 `req.system_prompt`、零额外 LLM 调用、独立预算不占 `injection.max_chars`。
- **预算**：`injection.max_chars` 默认 **2000→5000**（`_conf_schema.json` 该键 default、`core/judge_choice.BUDGET_DEFAULT`、`main.SETTING_DEFAULTS.judge.max_chars` 旧键兜底同步；`judge_choice.budget_spec` 的「新键=默认值」迁移口径随之改为 5000）。
- **配置/面板**：`_conf_schema.json` scene 组新增 `catalog_enabled`(bool true)/`catalog_max_chars`(int 4000)；`main.SETTING_DEFAULTS["scene"]` 加同名两项（面板保存白名单）；`meta-settings.js` 177→183 新增「每轮注入可用素材目录」「目录字数上限」两字段，面板设置页可直接改并热更新。
- **测试**：新增 `tests/test_catalog_digest.py`（197 行，14 条：默认开/默认 4000、关闭/无 target/无授权返回空串、章+节分组与关键词、条目不被查询也不出现在输出、关键词去重≤5、坏 JSON、预算截断与标记、章先于节装填、独立门控、星号展开、异常返回空串、注入器追加且不动 system_prompt）；`tests/test_judge_choice.py` 两条迁移断言 2000→5000；`tests/test_integration_smoke.py` 注入链改为期望「MARKER 条目块 + 素材目录裸 part」两块。pytest 564 passed / 1 failed（唯一失败 = `test_docs_current::test_docmap_check_passes`，CODE-MAP 未刷新，按任务约定由主会话统一跑 docmap）；`tools/gate.py` 8/10（两项红同源于 CODE-MAP 未刷新，其余 8 项 PASS）。
- **行数**：新增 `core/catalog_digest.py` 174、`tests/test_catalog_digest.py` 197；`core/injection.py` 178→182、`core/judge_choice.py` 392 不变、`main.py` 394→395、`_conf_schema.json` 361→368、`pages/persona_completion/meta-settings.js` 177→183；全部 ≤400 行。
- **文档**：`docs/SPEC.md` §9 配置表补两个新键并改 `judge/injection.max_chars` 默认 5000，新增「可用素材目录（catalog_digest，v61）」契约小节；`docs/DESIGN.md` 新增 §4.4（范围/两段装填/独立门控/取舍）与 §6.3 默认值行；`docs/CHANGELOG.md` 仅追加本条，旧条目未改。
- **未做**：未跑 `tools/docmap.py`（按任务约定由主会话统一刷新）；未在真机 AstrBot 仪表盘点击验证。
- **主会话收尾复核（补记，不改上面条目）**：`tools/docmap.py` 刷新后 `--check` 退出码 **0**（运行期 64 文件）、pytest **565 passed / 0 failed**、`tools/gate.py` **10/10 PASS** —— 上条记录的 564 passed / 1 failed 与 8/10 是 CODE-MAP 未刷新造成的中间态，**已不成立**。另修掉两处收尾问题：① 本条目原有的反引号被写成 `\` + 反引号（转义残留，共 8 行），已还原为正常行内代码；② 既有缺口 `main.SETTING_DEFAULTS["injection"]` 缺 `max_chars`，而 `apply_settings` 走白名单 ⇒ 面板「每轮注入字符预算」**既读不到也存不上**（v61 改默认值 5000 后更关键），已补该键并在 `tests/test_panel_scene_settings.py` 加断言锁住 v61 三个默认值都在白名单内。

## 2026-12-06 · v62：四段默认指令改中文固定标记 + 缺段显性化 + 配置漂移迁移

- **背景**：用户反馈「推理样本现在没能准确抓全思考链中的场景、意愿、方法、预测这四点内容」。真机取证：指令确实到达模型（组装后的 user 消息里逐字持久化 7 份模板副本），失败原因是模型只写中文【场景】【预想】两段、历史上从未产出过 intent/approach，且它自己的 19 条旧两段输出在上下文里自我模仿强化（strip_body 默认 false，旧格式从未被清掉）；**解析器本就认中文标记**，缺的不是别名。
- **默认指令（`core/scene_digest.py`）**：`DEFAULT_INSTRUCTION` 改为中文四段固定标记 + 英文别名 + 硬约束（四段必须齐全、每行 ≤200 字、只写思考里、正文不得出现标记、不可沿用两段旧格式），{turns} 占位保留；`_conf_schema.json` 的 `scene.instruction_template.default` 与代码常量逐字一致（JSON 内换行转义），`tests/test_scene_marks.py` 断言双向精确相等（不是包含）。
- **配置漂移迁移（新增 `core/config_migrate.py`）**：历史默认值取自 git（v56=e2c7ec4 204 字 / v57=b7c03a2 236 字 / v58=8a99357 291 字），比较前剥 `<system-reminder>`/`<system_reminder>` 包裹与首尾空白；命中才改写，用户自改值一律不动。命中后 `scene.instruction_template` 改为新默认（**去掉连字符 system-reminder 包裹**：该标签不是宿主规范通道，只会每轮作为普通正文持久化进历史、白占上下文）；`scene.digest_max_chars` 300→400、`injection.max_chars` 2000→5000 同规则。`main.initialize` 调一次 `run(plugin)` → `save_config_async` 落盘，逐条 warning 记「旧值 → 新值」，幂等。
- **缺段显性化（`core/scene_probe.py`）**：保留 `marker_intent`/`marker_approach`/`intent_len`/`approach_len`，新增 `missing_segments`（本轮缺的段名，逗号连接；齐全时空串）、`turns_missing_intent` / `turns_missing_approach` 累计计数、`scene_len` / `forecast_len`；`scene_digest.collect` 的诊断补 `scene_len`/`forecast_len`。**不把 intent/approach 改成 fail-closed**（会令摘要整体作废、注入消失，比缺段更糟）。
- **面板（`pages/persona_completion/views/diagnostics.js`）**：诊断页新增「本轮缺段」「缺意愿累计轮数」「缺做法累计轮数」「场景/预想字数」四张卡；累计缺意愿/做法 >0 时红字「四段没抓全：模型未按模板写意愿/做法」（warning 节点用 `createElement` + `textContent` 追加，不把诊断值拼进 innerHTML）；`pages/` 下 `window.confirm` 仍为 0。
- **测试**：新增 `tests/test_config_migrate.py`（7 条：三个历史默认与 system-reminder 包裹命中、用户自定义值不动、包裹内自定义不误判、幂等、缺分组/空模板不动、初始化入口落盘与无改动不落盘、历史长度 204/236/291）；`tests/test_scene_digest.py` 增 T29（只写两段 → `missing_segments` 为「意愿,做法」、累计 +1、摘要照旧落库）并更新默认文本断言；`tests/test_scene_marks.py` 的 schema 一致断言改为 v62 双向精确。
- **文档**：`docs/SPEC.md`（§9 scene 配置项、默认指令、v62 缺段探针与迁移规则小节）、`docs/DESIGN.md`（§4.3 v62 现状、配置表两行）、`docs/CHANGELOG.md` 仅追加本条。
- **验证**：pytest 574 passed / 1 failed（唯一失败 = `test_docs_current::test_docmap_check_passes`，新增 `core/config_migrate.py` 未刷新 CODE-MAP，按任务约定由主会话统一跑 docmap）；`tools/gate.py` 8/10（两项红同源于 CODE-MAP 未刷新，其余 8 项 PASS）。
- **行数**：`core/scene_digest.py` 345→353、`core/scene_probe.py` 156→179、新增 `core/config_migrate.py` 90、`main.py` 396→398、`pages/persona_completion/views/diagnostics.js` 362→383；新增 `tests/test_config_migrate.py` 85、`tests/test_scene_probe.py` 44；全部 ≤400 行。
- **未做**：未跑 `tools/docmap.py` / `tools/package.sh` / `tools/install.sh` / 任何 git 写操作（按任务约定由主会话统一执行）；未在真机 AstrBot 仪表盘点击验证，模型是否照四段写需真机复测。

## 2026-12-06 · v63：场景摘要预算 400→1000（四段各自独立上限）+ 探针采样 2000

- **背景**：用户判据「也有可能是截断到 400 字导致的，需要留足预算」。v62 默认指令要求四段各 ≤200 字（合计约 800），而真机迁移后 `scene.digest_max_chars=400`；`core/scene_marks.extract` 旧语义里 forecast 上限 = `budget - len(scene)`，靠后的段会被前面的段挤占。
- **预算**：`DIGEST_MAX_CHARS` 400→**1000**（`core/scene_digest.py`）；`_conf_schema.json` 的 `scene.digest_max_chars` default 同步 1000、max 1000→**4000**，hint 说明「场景/意愿/做法/预想四段各自预算，四段各 200 字合计约 800，故默认留到 1000」。四段改为**各自独立上限**（`core/scene_marks.extract`）：budget≥800 时每段 ≤budget//4（默认 1000 ⇒ 每段 250，四段合计 ≤budget），<800 沿用每段 ≤budget//2（400 旧预算仍每段 200，向后兼容）；forecast 不再依赖 scene 长度。
- **配置迁移**：`core/config_migrate.BUDGET_MIGRATIONS` 新增 `scene.digest_max_chars` 400→1000，与既有 300→400 并存、同键链式（300→400→1000 一次迁移完成；真机 v62 保存值 400 直接迁到 1000）；仍只改写等于历史默认的值，用户自改值不动，幂等。
- **可观测性**：`core/scene_probe.reasoning_sample` 采样上限 300→**2000**（原文 ≤2000 整段返回，超长取前 800 + … + 后 1199），确保面板能看到四段原文；`marker_*` / `missing_segments` 仍基于完整 reasoning 判定，不受采样上限影响。
- **落库核对**：`window_digests` 的 `scene/intent/approach/forecast` 均为 `TEXT NOT NULL DEFAULT ''`，无 400 字级硬截断；新增单测锁「四段各 200 字（合计 800+）完整落库、逐段长度不被截到 200 以下」。
- **测试**：新增 `tests/test_scene_budget.py`（3 条：默认 1000 与 250/段、旧 400 仍 200/段；四段各 200 完整落库；schema 默认/范围与代码一致）；`tests/test_config_migrate.py` 增 400→1000 链式迁移断言并把旧断言更新到 1000；`tests/test_scene_probe.py` 增「超 2000 字时 marker/missing_segments 仍按完整 reasoning 判定」；`tests/test_scene_digest.py` 的样本规则断言更新为 2000、T25 显式用 400 预算验证旧语义。
- **行数**：`core/scene_digest.py` 353→354、`core/scene_marks.py` 126→131、`core/scene_probe.py` 179→181、`core/config_migrate.py` 90→92、`_conf_schema.json` 368→368；新增 `tests/test_scene_budget.py` 63；全部 ≤400 行。
- **验证**：pytest **579 passed / 1 failed**（唯一失败 = `test_docs_current::test_docmap_check_passes`：本次改动的行数与新测试文件未刷新 CODE-MAP，按任务约定由主会话统一跑 docmap）；`tools/gate.py` **8/10**（两项红同源于 CODE-MAP 未刷新，其余 8 项 PASS）。
- **未做**：未跑 `tools/docmap.py` / `tools/package.sh` / `tools/install.sh` / 任何 git 写操作（按任务约定由主会话统一执行）；未在真机 AstrBot 仪表盘验证四段是否因预算放宽而写得更长。

## 2026-12-06 · v64：清空提示词模板后被刷回默认（显式空 vs 缺键分流）

- **背景**：用户反馈「清空提示词模板并保存后，面板上依旧会刷出来之前的提示词模板」。根因：保存空串后，注入侧 `core/scene_digest.py` 与面板 `core/panel_settings.py` 都把 `template or DEFAULT_INSTRUCTION` 当生效值（空串与缺键无法区分），`pages/persona_completion/views/settings.js` 保存后又用 `effective` 回填 textarea，于是刚清空即被刷回默认模板。
- **语义裁决（v64）**：「用户显式清空」≠「配置键缺失」。键缺失 ⇒ 注入与 `effective` 仍回落 `DEFAULT_INSTRUCTION`（老配置向后兼容）；键存在但值为空/纯空白 ⇒ 视为用户主动不用模板：`instruction_text()` 返回空串（注入侧 `core/injection.py:131-133` 本就按空串跳过该 part）、`effective.scene.instruction_template` 同样返回空串，前端 textarea 保持为空；「恢复默认」按钮仍从 `defaults` 回填默认真值（显式动作不受影响）。
- **实现**：`core/scene_digest.py` 新增哨兵 `_TEMPLATE_MISSING = object()` 与单一真源 `template_setting(config)`（None=键缺失 / str=显式值），`instruction_text()` 据此分流并更新 docstring；`core/panel_settings._scene_effective()` 复用同一 helper；`_conf_schema.json` 的 `scene.instruction_template.hint` 改为「留空 = 不注入该提示词模板（要恢复默认请点设置页『恢复默认』）」，default 不变且仍与 `DEFAULT_INSTRUCTION` 逐字相等；`pages/persona_completion/views/settings.js` 在模板 textarea 旁加一行「留空 = 不注入该提示词模板」，`meta-settings.js` 字段说明同步；未使用 `window.confirm`（`pages/` 计数仍 0）。零新增路由、零新增依赖、未改 `req.system_prompt`。
- **测试**：`tests/test_scene_digest.py` 的 T23 改为「缺键 ⇒ 默认 / 显式空与纯空白 ⇒ 空串」；`tests/test_panel_scene_settings.py` 的 ②④ 改为显式空 ⇒ `instruction_text()`/`effective` 均空串，并保留「键缺失 ⇒ 默认」与「恢复默认走 defaults」路径。
- **文档**：`docs/SPEC.md`（§9 配置行、指令与注入、面板配置小节）、`docs/DESIGN.md`（v56/v59 段落补 v64 语义修订、配置表行）、`README.md` 设置小节同步；`docs/CHANGELOG.md` 仅追加本条，旧条目未改。
- **行数**：`core/scene_digest.py` 354→366、`core/panel_settings.py` 52→51、`tests/test_scene_digest.py` 398→399、`tests/test_panel_scene_settings.py` 112→115、`pages/persona_completion/views/settings.js` 231→232、`pages/persona_completion/meta-settings.js` 183 不变（仅改说明文字）；全部 ≤400 行。
- **验证**：pytest **579 passed / 1 failed**（唯一失败 = `test_docs_current::test_docmap_check_passes`：改动未刷新 CODE-MAP，按任务约定由主会话统一跑 docmap）；`tools/gate.py` **8/10 PASS**（两项红同源于 CODE-MAP 未刷新，其余 8 项 PASS）。
- **未做**：未跑 `tools/docmap.py` / `tools/package.sh` / `tools/install.sh` / 任何 git 写操作（按任务约定由主会话统一执行）；未在真机 AstrBot 仪表盘点击验证「清空后不再刷回」。



## 2026-12-07 · v65：对照陪伴插件第三方契约的审计与文档对齐

- **本版无运行期代码改动**：main.py、core/**、pages/**、_conf_schema.json、tests/** 全部未动；只改 docs/ 与新增审计报告。
- **依据**：对方 dev 文档 5 份（README、extension-development、external-memory-provider、V2_CORE_REPLY_PATH_DESIGN、REPOSITORY_LAYOUT）与 pages/陪伴小屋/README.md，2026-12-07 抓取 main 分支，全部 HTTP 200。
- **审计报告**：内部审计报告（A 文档要点 / B 契约对照 / C 发现清单 / D 后续动作 / E 诚实缺口）。
- **发现摘要**：P0 0 条；P1 6 条（自动导入导入路径错误 main.py:375；每轮 4 条聚合 SQL 判空 pipeline.py:354-361；turn_logs 13 传 8 落 pipeline.py:378-391 vs store.py:363-370；身份桥依赖对方未公开 sqlite/实例入口 identity.py:44,76-80；无 MARKER 临时块不可清理 injection.py:129-136；每轮至多 4000 字静态目录 + 2 条 SQL 无缓存 catalog_digest.py:81,90）；P2 6 条（路由数失实、配置默认值三写、sys.modules 判测试环境、main.py 398 行贴阈值、contexts 每轮规范化两遍、优先级常数不可核实）。
- **文档对齐**：docs/ARCHITECTURE.md 路由 33→36 并新增「与陪伴插件（astrbot_plugin_private_companion）的第三方契约对照」一节；docs/SPEC.md 第 0 节第 4 条与第 7 节身份桥段标注「非对方公开契约、best-effort」（P1-4）；docs/DESIGN.md 第 4.1 节可观测段改正 turn_logs 落库事实（P1-3）。
- **验证**：pytest -q tests/test_docs_current.py 结果见本次回报；未跑 tools/docmap.py / gate.py / git / package.sh / install.sh（按任务约束由主会话执行）。
- **未做**：未接真机验证工具续轮是否复用同一 ProviderRequest（P1-5 触发条件）；未做运行时 profile（P1-2/P1-6 为静态计数）。

## 2026-12-07 · v66：修复 v65 审计 4 条 P1（导入路径 / 判空 SQL / turn_logs 落库 / 裸临时块叠加）

- **背景**：依 内部审计报告，用户裁决修复 P1-1/2/3/5；P1-4（对方非契约面）与 P1-6（catalog 无缓存是为守窗口隔离）本轮不改。
- **P1-1 自动导入必失败**：main.py 的 `_auto_import_plan` 把裸 `from . import import_tidy`（包根无该模块）改为统一懒加载 `self._import_core("import_tidy")`，与同文件其它 60+ 处一致，行数净增 0（main.py 仍 398 行）。
- **P1-2 每轮 4 条聚合 SQL 判空**：新增 `store.has_active_entries()`（core/store_sections.py，`SELECT 1 FROM entries WHERE status='active' LIMIT 1`，异常返回 False）；`core/pipeline._library_empty` 优先用它，假 store 仍回落 `stats()` 便于既有单测。语义等价（空库/只有归档条目 ⇒ 空；有 active 条目 ⇒ 非空）。
- **P1-3 turn_logs 13 项只落 8 列**：新增分区模块 `core/store_turns.py`（`TurnLogsMixin.record_turn/list_turns`），写入 status/candidate_ids/recall_source/should_inject/overall/confidences/selected/block_chars（JSON 列 ensure_ascii=False），读取侧对老行 NULL/空串回退默认值不抛；`ts` 与 created_at 语义重叠，只落 created_at（写入侧优先取 ts）。老库补列走 `core/store_sections.migrate_turn_columns` 幂等 `PRAGMA table_info → ALTER … ADD COLUMN … DEFAULT`，不重建、不丢数据。core/store.py 移除原 8 列实现（400→390 行）、core/store_sections.py 358→391 行。
- **P1-5 裸临时块叠加**：`core/injection._append_part` 追加前按文本相等去重（`extra_user_content_parts` 已有完全相同文本就跳过），scene 指令与 catalog 仍是裸 part、不加 MARKER/HTML 注释，未新增块类型、未改 `req.system_prompt`。
- **测试**：新增 tests/test_auto_import.py（AST 断言无裸包根导入 + 子进程真实 import 探针）；tests/test_store.py 增 3 项（单条 SQL 计数与语义、13 项落库回读、老 schema 建库→补列→读写）；tests/test_injection.py 增 1 项（同一 req 两次注入 scene/catalog 各只出现一次且不含 MARKER）。
- **验证**：见本次回报的 pytest / tools/gate.py 原始结论行；按任务约束未跑 tools/docmap.py，CODE-MAP 由主会话刷新（docmap 相关 1 项预期红）。
- **未做**：未运行 docmap/package.sh/install.sh、未 git add/commit；未真机复验「工具续轮是否复用同一 ProviderRequest」（P1-5 触发条件仍为推断，修法是防御性的）。

## 2026-12-08 · v67：裁决第一步 noul 通道 + 单候选直采 + 降级多选

- **背景**：真机取证（2026-12-08）显示宿主 System One 端点按 float32 出概率，choice 题概率和无法通过宿主 system_one_decision_source.py 的 math.isclose(sum, 1.0) 校验 ⇒ 两类 choice 题易被判非法、裁决落进启发式。第一步改走 noul 是/否题（宿主该分支只校验单值概率 ∈[0,1]、无求和约束）。
- **第一步 noul（新增 core/judge_type.py，160 行）**：已授权且启用的种类每种类一问「是否适合」，criteria 固定 true/false 两项，同一次 ask 批量提交（**不增加每轮请求数**），按概率取 top-2（NOUL_TOP_K）且 ≥ judge.overall_threshold（pick_types）；仅当调用方是宿主 DecisionService/DecisionProvider 且实体层有 noul 题类（supports_noul）才启用。
- **回退链（fail-closed）**：测试桩/老宿主/ask 抛错/答案缺概率 ⇒ core/judge_choice.decide_two_step 整体回退原 choice 种类题，step1.noul_fallback 记异常类名并 warning，不吞成静默降级；回退后 choice 仍失败按原口径 no_grant:*。
- **单候选直采（core/judge_choice.build_questions）**：第二步单候选批次不发问，返回直采 id 列表，skipped 记 single_candidate，概率记 1.0 以免被 judge.entry_threshold 挡掉；core/judge_choice.py 392→366 行（另抽出 _step_one 辅助函数，保持函数 ≤60 行）。
- **降级多选（core/judge.py）**：启发式降级从「阈值内只取 top1」改为「按阈值过滤后分数降序取至多 judge.max_entries 条」（默认 2），degraded=True 时不再只注入一条；无达到阈值仍返回空并给跳过原因。
- **种类目录拆分**：新增 core/judge_catalog.py（84 行）承接种类/章/节目录与触发词读取，供 judge_choice.py 复用。
- **测试**：新增 tests/test_judge_noul.py（9 条：noul 题形态/每种类一问/top-2/低概率 no_grant/回退链/单候选直采/单种类免问/plain provider 仍走 choice）；tests/test_judge.py、tests/test_judge_choice.py、tests/test_integration_smoke.py 共 6 处既有断言或用例输入按新语义调整（单候选批次不再发问、降级返回多条），未削弱断言。
- **文档**：docs/SPEC.md §6 与 §6.3、docs/DESIGN.md §1.2/§4.1/§8（新增第 17 条未验证）同步；docs/CODE-MAP.md 由 tools/docmap.py 刷新；本条目追加于 CHANGELOG 末尾，旧条目未改。
- **行数**：core/judge_choice.py 366、core/judge_type.py 160、core/judge.py 115、core/judge_catalog.py 84、tests/test_judge_noul.py 202，全部 ≤400 行；未新增第三方依赖、未改 req.system_prompt。
- **验证**：pytest **595 passed**；tools/gate.py **10/10 PASS**（退出码 0）；tools/docmap.py --check 退出码 0。
- **未做/未验证**：noul 题在真实 tokenrhythm 端点能否被正确回答离线无法验证（宿主源码有 noul 分支且只校验单值概率，但未真机发请求）；未执行 tools/package.sh/install.sh、未 git add/commit。



## 2026-12-08 · v68：默认不再注入场景提示词模板（避免模型混乱 / 漏思维链）+ 老配置自动迁移

- **背景**：用户原话「强行注入默认的提示词模板会导致模型混乱，漏出思维链内容，不要注入那种提示词了」。此前每轮把 `scene.instruction_template`（默认四段中文指令）拼进 `extra_user_content_parts`，要求模型在思考里写【场景】/【意愿】/【做法】/【预想】供 `core/scene_digest` 解析；代价是干扰语气、并可能把思维链带进正文。
- **默认关闭**：`scene.enabled` 默认 `true`→`false`（`_conf_schema.json` default / `main.SETTING_DEFAULTS` / `core/scene_digest.DEFAULT_ENABLED` 三处一致，缺键也按关闭）。关闭时 `instruction_text()` 返回空串（`core/injection.py` 不发该 part），`collect()` 现有短路直接不采集摘要。**保留可配置**：模板与开关都留着，面板可编辑/开启；`catalog_digest` 注入未动，仍与 `scene.enabled` 解耦。
- **老配置迁移（`core/config_migrate.py`，92→109 行）**：新增一步——`scene.instruction_template` 未被自定义（缺键 / 等于历史默认 / 等于当前 `DEFAULT_INSTRUCTION`，比较前仍剥 `<system-reminder>` 包裹并压空白）⇒ `scene["enabled"]=False` 并记一条 change；用户自定义过模板的**一律不动**；已是 `False` 不重复记（幂等）。模板「历史默认→当前默认」的既有改写逻辑不变。
- **面板 / 诊断文案**：`pages/persona_completion/meta-settings.js` 的 `enabled` 推荐值与说明改为「默认关闭；开启后模型会在思考里写四段标记，可能漏出思维链、干扰语气」；`views/diagnostics.js` 的「指令未追加」由红色告警改为中性说明（默认关闭属预期，开启后仍为 0 再查 `instruction_every_turns`）。
- **测试**：新增 `tests/test_scene_default_off.py`（2 条：三处默认值一致且默认配置 `instruction_text()` 返回空串；显式 `enabled=True` 仍注入默认模板）；`tests/test_config_migrate.py` 既有断言更新为 5 条 change，并新增 2 条（未自定义⇒置 False；已 False 幂等 / 自定义模板不动）。
- **文档**：`docs/SPEC.md` §9 配置行与「指令与注入」、`docs/DESIGN.md` §4.3 与 §6 配置表、`README.md` 配置表与流程说明同步；`docs/CODE-MAP.md` 由 `tools/docmap.py` 刷新。
- **行数**：`core/config_migrate.py` 92→109、`tests/test_config_migrate.py` 99→127、新增 `tests/test_scene_default_off.py` 49；`main.py` / `core/scene_digest.py` / `_conf_schema.json` / `meta-settings.js` / `diagnostics.js` 行数不变（仅改默认值与文案）。全部 ≤400 行、函数 ≤60 行。
- **验证**：pytest **599 passed**；`tools/gate.py` **10/10 PASS**（退出码 0）；`tools/docmap.py --check` 退出码 0。
- **真机配置核对（只读，未写）**：本机 `~/.astrbot/data/config/astrbot_plugin_persona_completion_config.json` 为 `scene.enabled=true` + `instruction_template=""`（v64 显式留空）⇒ 生效值为空串、本就未注入；迁移按语义**不改**显式留空的配置（空串 ≠ 历史/当前默认，属用户显式选择），升级后行为不变（仍不注入）。
- **未做/未验证**：未在真机 AstrBot 复测「显式开启后是否仍漏思维链」；未执行 `tools/package.sh` / `install.sh` / 任何 git 写操作。


## 2026-12-08 · v70：裁决第二步条目选择改走 noul 是/否题，根治真机 Illegal choice

- **背景**：v67 只修了第一步种类；真机取证（backend.log 19:04:27）第二步 `DecisionChoiceQuestion` 仍被宿主判非法——`[System One Decision] Invalid choice answer for q0`（float32 概率和 0.9999999701976776 过不了 `math.isclose(sum, 1.0)`，rel_tol=1e-9），整轮裁决落进启发式（turn_logs #205 degraded=1，judge 阶段 602ms 白花）。
- **新增 `core/judge_entry.py`（88 行）**：第二步条目选择走 noul——每个可问候选一问「这条候选是否贴合当前语境」，复用 `judge_type.noul_question/build_noul_questions/parse_noul_answers`（新增可选 `head_prefix`/`template`/`true_text`/`false_text` 参数，第一步调用保持默认行为），**同一次 ask 批量提交全部题头（不增加每轮请求次数）**；题头上限 `NOUL_MAX_ENTRIES=255`，召回池（默认 12、实测 24）远低于它故正常单请求覆盖全池、不按章分批，超限按批次截断记 `batch_cap`；按返回概率排序后交回原有 `fill_by_budget`/阈值/`max_entries` 逻辑；单候选批次仍不发问、直采 1.0；缺题头/未获答案按概率 0（不抛错），同分按召回分降序兜底。
- **回退链（fail-closed）**：`judge_type.supports_noul(decision)` 为 False（老宿主/测试桩/非宿主门面）或 noul ask 抛错 ⇒ 第二步整体回退原 choice 路径（行为与 v69 完全一致），`step2.noul_fallback` 记异常类名 + warning；choice 路径仍受 ≤255 option/题、≤16 题、≤1 MiB 约束。
- **诊断**：`JudgeDecision.diagnostics` 新增 `step2={mode: "noul"|"choice", heads, noul_fallback}`，保留 `step1` 全部字段；`questions`/reason 的题数改取 `step2.heads`。
- **测试**：`tests/test_judge_noul.py` 扩展（NoulService 支持条目概率/失败/丢题头）+4 条新用例：第二步 noul 按概率排序取 top-k、部分题头缺失按 0 仍定案、noul ask 抛错回退 choice 不抛上层、单候选不发问；plain provider 用例补 `step2.mode=choice` 断言。pytest 全绿见验证行。
- **行数**：新增 `core/judge_entry.py` 88；`core/judge_choice.py` 374→376（`_entry_meta`/常量移入新模块，新增 `_entry_ranks` 与回退分支）；`core/judge_type.py` 206→221；`tests/test_judge_noul.py` 215→300。全部 ≤400 行，未新增依赖、未改注入路径、未增加请求次数。
- **文档**：`docs/SPEC.md` §6.3、`docs/DESIGN.md` 模块表与 §4.1、`docs/CHANGELOG.md` 本条；`docs/CODE-MAP.md` 由 `tools/docmap.py` 刷新。
- **未做/未验证**：未真机复测 tokenrhythm 端点是否接受 24 题 noul 单请求（宿主源码有 noul 分支、只校验单值概率，属推断）；未执行 package.sh/install.sh、未 git add/commit。
## 2026-12-08 · v71 第二步 noul 按端点 16 题上限分片并发

- 真机取证（backend.log 19:22:21 / 19:23:56）：宿主 System One 端点对**单请求题数 >16** 一律返回
  HTTP 422 JEV_INVALID_REQUEST，与 payload 字节数无关（16 题配 11KB 级指令仍 200，17 题即 422）。
  v70 一次提交 24 题 ⇒ 整批被拒 → 回退 choice → 再落「Invalid choice answer」⇒ 两轮都进启发式。
- core/judge_entry.py：新增 NOUL_MAX_QUESTIONS=16、chunk_questions()、ask_chunks()；
  题表按 16 分片、asyncio.gather **并发**提交（实测 16+8 并发 359–490ms，与单请求 204–503ms 同量级）。
  单片失败按 0 容错（fail-closed），**全部失败才上抛**交 choice 回退；step2.asks 记录实际请求片数。
- tests/test_judge_noul.py：+3 用例（24 候选分 16+8 且全池都问到 / 第二片抛错按 0 容错 / 全部抛错回退 choice）。

## 2026-12-08 · v72 预算分配改为「裁决优先」，judge 上限用满 0.8s
- 真机证据（#208–#210）：第二步 noul 一次取证 490–611ms，而各阶段等比例缩放后 judge 只剩 0.61s ⇒ 三取一 `stage_timeout:judge`（33%），降级走启发式。
- `core/injection_budget.py` 新增 `_allocate`/`RECALL_KEEP_SHARE`：窗口与渲染仍按等比例缩放（真机实耗 ms 级），judge 先抬到自身上限（默认 0.8s），剩余额度全给召回；各阶段上限之和仍 ≤ 总超时×0.9，**总超时保持 2.5s**。诊断新增 `budget_priority="judge"`。
- 召回残余须 ≥ 等比例额度的一半才生效；总预算本身太小（如 total=1.5/0.8s）时退回等比例缩放，不牺牲召回去抬裁决。
- 实测边界：total=2.5s ⇒ window 0.229 / render 0.191 / judge **0.800** / recall **1.031**（和 2.250）；total=1.5s 仍为等比例。
- 新增测试 `test_judge_bound_keeps_full_cap_by_taking_recall_slack`；SPEC §6.3 配置口径同步。

## 2026-12-08 · v73 取消单例钉 1.0 + 相关性约束发散

- **背景**：真机 `turn_logs` #211–#215 连续五轮注入完全相同的两条（章 b25「手、足与胸部的刺激」/条「用手指刺激阴道/阴蒂」+ 章 b36「自拍与身体展示」/条「镜子自拍」）——因为被钉 1.0 后必然排在最前，而真机 `judge.max_entries=2` 正好被占满；只有 #216 judge 超时降级才换条目。
- **取消「同章单候选免问直采 1.0」**（`core/judge_entry.py::noul_entry_step`）：noul 一题只问一个候选、与分批无关 ⇒ **单例照常发问**，概率由裁决给出；缺题头/未获答案仍按 0（fail-closed，靠召回分兜底排序）。choice 回退路径（`core/judge_choice.py::build_questions/_collect_probabilities`）不再钉 1.0，未发问的候选统一按「召回分×0.4」保守先验（可被 `judge.entry_threshold` 过滤）。`diagnostics.skipped` 的 `single_candidate` 在 noul 主路径下不再出现（choice 回退路径仍记，仅作信息）。代价：题数可能 +1 分片（每分片 ≤16 题、并发提交），墙钟基本不变。
- **新增 `core/selection.py`（相关性约束发散）**：`core/judge_choice.py::decide_two_step` 在 `fill_by_budget` 之前调用 `selection.diversify(ranked, pool, config)`，**只改排序**，不改概率、阈值、条数、字数预算。规则：① 概率带 `judge.diversity.band`（每步只在「与当轮最高概率相差 ≤ band」的候选里挑）+ ② 章节去重 `judge.diversity.chapter_penalty`（已入选 chapter 的候选减分，促跨章轮换）+ ③ Gumbel 噪声 `judge.diversity.temperature`（带内加噪制造逐轮变化，0=确定性排序）。保护：只发散**已过 `judge.entry_threshold`** 的候选，低于阈值的保持原序（`forced_top1` 等降级路径不被随机化）。可复现：`judge.diversity.seed`，0=每轮重新随机，非 0=固定序列。
- **新增配置 `judge.diversity`（object）**：`temperature` float 默认 0.12（0~1，0=确定性排序）、`band` float 默认 0.12（0~1）、`chapter_penalty` float 默认 0.20（0~1）、`seed` int 默认 0（0~2147483647，0=每轮重新随机、非 0=固定序列）。
- **文档**：`docs/SPEC.md` §6/§6.3/§9、`docs/DESIGN.md` §1.2/§4.1/§4.5/§6.3/§8 同步；`docs/CODE-MAP.md` 未改（由主会话用 `tools/docmap.py` 刷新）。
- **未验证**：发散参数（band/temperature 0.12、chapter_penalty 0.20）在真实库上的轮换效果与重复率下降未做真机统计；单测只锁「只改排序 / 只作用于过阈值候选 / 同 seed 可复现」。

## 2026-12-08 · v74 推理增强：放弃场景标记协议，改为被动读取推理

- **背景**：旧 scene_digest 要求模型在思考里写【场景】/【意愿】/【做法】/【预想】四段标记；真机 207 轮里 206 轮因 marker_missing 被丢弃，摘要恒为空；scene_probe 还把 reasoning 原文样本写进 kv.scene_diag（隐私泄漏）。用户裁决：放弃标记协议，改被动、无标记、fail-open，旧模块暂留待清理。
- **新增 core/reasoning_ctx.py**：capture 在 on_llm_response 读 resp.reasoning_content，同一用户轮内（工具轮 + 最终轮多次触发）只保留最长的一次；begin_turn 在 on_llm_request 开始把上一轮冻结后清空本轮（单轮 TTL）；仅内存，不落库、不写 kv、不写 reasoning 正文日志。
- **读侧**：尾部 ≤240 字单行化后，与上一轮注入正文做 bigram 重合检查（≥0.7 丢弃，复用 scene_digest.echo_overlap 防自我强化）；query_suffix ≤200 字追加召回 query，her_state ≤120 字进裁决 state。空串时 query 与 state 逐字同 v73，query 仍受 2000 字上限。
- **接线**：main.py on_llm_response 改调 reasoning_ctx.capture（不再调 scene_digest.on_response）；on_llm_request 开始时 reasoning_ctx.begin_turn；pipeline._build_ctx 只设空 scene_state 键、scene_diagnostics={}；judge_choice.build_state 新增 her_state。
- **配置**：_conf_schema.json 删除整个 scene 组，新增 reasoning 组（唯一字段 enabled:bool，默认 false，描述「推理增强（实验）」）；main.SETTING_DEFAULTS 同步为 reasoning.enabled=false。
- **旧链停用**：core/scene_digest.py、scene_marks.py、scene_probe.py、scene_text.py 保留源码树但不再被 main.py 调用；scene_digest 仅剩 binding_gate_reason/window_kind_reason/remember_injection/last_injected/echo_overlap 等无副作用 helper 被复用；清理待后续版本。
- **测试**：新增 tests/test_reasoning_ctx.py（10 条：关闭短路/空推理/同轮最长胜出/截断上限/回显 ≥0.7 丢弃/异常 fail-open/build_state her_state/关闭时 query 逐字不变/开启时 query 不超上限/单轮 TTL）；旧 tests/test_scene_*.py 只改断言（不删文件），适配 scene 组删除与旧读侧停用。
- **文档**：SPEC §9 配置契约换为 reasoning、§6.3 增加可选推理分支、旧场景摘要小节标注停用；DESIGN 新增 §4.6 与 §8 未验证项「推理增强实际增益未做真机 A/B」。
- **未验证**：真实模型下「她这一侧」信息是否提升条目判定贴合度、240/200/120 字上限是否够用，未做真机统计。

## 2026-12-08 · v75 修复重启后召回候选归零（query 扩展恢复 + bigram 滑窗 + forced_top1 下限 + 向量跳过原因码）

- **根因**：v74 把 150 字场景摘要扩展换成 reasoning 后缀，reasoning.enabled=false（默认）时后缀恒空；候选池几乎全靠四层触发词扩散供应，扩散触发词主要来自扩展段，重启后 query_len 374~413→239/250、候选池 24→0/1。v74 schema 删 scene 组、宿主整组删配置，apply_context 又受 scene.enabled 门控，简单恢复无效。
- **query 扩展恢复（与 scene.enabled 解耦）**：scene_digest 新增只读 `stored_extension`（只读 window_digests + 原 age 判断，不写库、不产 marker、不看 scene.enabled）；query 组串拆到新 `core/query_build.py`，reasoning 后缀优先、否则 digest 扩展，总长 ≤150 字，皆空时 query 逐字不变。pipeline.py 因 400 行上限同步拆分（400→372 行），main.py 未改。
- **bigram 滑窗归一**：新增 `core/recall_lexical.py`，长 query 按 24 字窗口/12 字步长逐窗归一取最高分，短 query 行为不变；长文本不再恒零命中。
- **forced_top1 最低分下限**：`fill_by_budget` 仅在最高概率 ≥ `max(0.30, entry_threshold*0.6)` 时强选，否则本轮不注入并在 reason/turn_logs 记 `forced_top1_floor`。
- **可观测性**：RecallEngine 新增 vector_skip/vector_dim_mismatch；no_embedder 与维度不一致各打一条 WARN（进程级按码去重、同码后续只计数，不含 query 正文），pipeline reason 翻译为 `recall_skip:no_embedder` / `recall_skip:dim_mismatch`。
- **测试**：新增 tests/test_recall_fix.py（9 条：digest 扩展进 query / 无扩展长文本召回 / forced_top1 下限 / 跳过原因码与日志不含 query 且同码只记一次 / 只读扩展零写事务与表缺失 fail-open / 超龄不产出扩展 / compose_extension 异常 fail-open / reasoning 后缀优先于 digest）；test_scene_digest、test_judge_choice、test_judge_noul 相应断言更新。
- **文档**：SPEC §6.6、DESIGN v75 节、本 CHANGELOG 条目、CODE-MAP 由 docmap 刷新。
- **未验证**：真机重启后的 query_len/候选池恢复与误召回率未复测（本任务禁止同步真机/重启）；滑窗参数与 reason 文案待真机日志核对。

## 2026-12-08 · v76 面板设置页与 schema 对齐（删 scene 组、补 12 个字段、支持三级路径）

- **背景**：插件自带「可视化视图」的设置页与 `_conf_schema.json` 漂移——面板还留着 v74 已整组删除的 scene 摘要 6 项与 injection.cot_llm_timeout（写进不存在的配置段、重启被 config_migrate 清掉），同时缺 reasoning.enabled、judge.diversity 4 项、judge.max_chars、injection.judge_timeout_seconds/allow_unknown_kind、tidy 4 项共 12 个 schema 叶子；保存链路还会静默丢弃不在白名单里的键。
- **面板字段校准（pages/persona_completion/meta-settings.js）**：删除 scene 整组（含 instruction_template/lookback_turns/instruction_every_turns/catalog_enabled/catalog_max_chars/cot_llm_timeout）与 injection.cot_llm_timeout；新增「推理增强」组（reasoning.enabled，说明写清仅主回复模型支持推理时有效、只做召回后缀 ≤200 字与判官 her_state ≤120 字两件事、不读写历史不改可见回复）；judge 组补 max_chars（旧键兼容说明）与 diversity 四项（发散温度/发散带宽/同章惩罚/随机种子，写明 temperature=0 关闭随机、seed=0 每轮重随机）；injection 组补 judge_timeout_seconds/allow_unknown_kind；tidy 组补第一人称过滤/批大小/蓝图超时/裁决 token 预算。
- **三级路径（views/settings.js）**：字段 `key` 可为 `diversity.temperature` 这类点分路径；新增 `readPath`/`writePath`，渲染取值按点下钻、保存时深拷贝建节点写入 patch（`{judge:{diversity:{temperature:0.3}}}`），单级字段行为不变；「一键填入推荐配置」用同一 data-path 选择器定位，无需改动。与 scene 组绑定的 sceneActions/saveScene/resetScene 及 template 控件一并删除。
- **后端白名单与嵌套写入（新增 core/setting_store.py，main.py 400→344 行）**：`SETTING_DEFAULTS` 与 `apply_settings`/`_coerce`/`get_settings` 从 main.py 拆出，`SETTING_DEFAULTS` 补齐 judge.diversity、rebuild.split_in_sim_min、backup 组、tidy 四项并去掉 injection.cot_llm_timeout，叶子键与默认值均镜像 schema；`apply_settings` 对二级对象按子键合并写入（只改一项不覆盖同组其它子项），不在白名单的键仍静默丢弃但不再有字段落在这里。`core/panel_settings.py` 移除 `effective.scene`（GET/POST 只返回 settings/defaults）。
- **门禁测试**：`tests/test_panel_frontend_contract.py` 新增 schema 叶子键 ↔ 面板 SETTINGS_GROUPS 字段（group+key 拼点分路径）双向集合相等断言，并显式锁死不得出现 scene.* / cot_llm_timeout、每个字段必须有 desc；`tests/test_panel_scene_settings.py` 新增 SETTING_DEFAULTS 叶子键与默认值镜像 schema、judge.diversity 子键合并落库两条。
- **文档**：SPEC §9 配置清单与面板配置段、DESIGN v59 节、本 CHANGELOG；CODE-MAP 由 docmap 刷新。
- **未验证**：真机面板点击保存与宿主 config 落盘未复测（本任务禁止同步真机/重启）；14 个「代码读但 schema/面板都没有」的键列在交付报告二阶段候选，未加进 schema。

## 2026-12-08 · v77 修复重启后向量召回与重排永久失效（依赖懒补齐 late binding）

- **根因（真机取证）**：宿主启动顺序是「先加载插件 → 后加载 provider」。backend.log 13/13 次重启里 `Loading plugin astrbot_plugin_persona_completion` 都比 `provider.manager Loading model openai_embedding(Qwen3-Embedding-0.6B)` 早 76~223ms（最近 21:12:54.921 vs 21:12:55.144）；`initialize()` 里同步执行 `_build_runtime()`，枚举 `context.get_all_embedding_providers()` 拿到**空列表** ⇒ `Embedder(None)` → `_embedder=None`，同一时序 `make_reranker()` 也拿 None，二者被构造时固化；`_build_runtime` 的 `if self.injector is not None: return` 使重启后永不重建 ⇒ 每轮 `core/recall.py` 判 `no_embedder`（`recall_skip:no_embedder` 逐轮写进 turn_logs.reason），rerank 全程关。库内 660 条向量是 importer/rebuild 走 `_make_embedder()` 重试成功的，证明 provider 本身完全正常。
- **修法（`main.py:_ensure_live_deps`）**：`on_llm_request` 在 injector 就绪后、真正注入之前调用一次——`recall.embedder is None` 时强制重试 `_make_embedder()`，非 None 写回；`recall.reranker is None` 时重试 `recall.make_reranker(context, config)`，非 None 写回；两段各自 try/except fail-open。**只在缺失时枚举 provider**，补齐成功后每轮仅 2 次属性判断、零额外 await、零库写（稳态零额外开销）。
- **测试**：新增 `tests/test_lazy_deps.py`（5 条：启动期空列表时 embedder 为 None / 晚注册 provider 补齐且 available / 幂等（getter 计数只增 1）/ reranker 同口径补齐 / 补齐后 turn_logs.reason 不含 recall_skip:no_embedder）。
- **文档**：`docs/DESIGN.md` 新增「依赖懒补齐（late binding，v77 设计）」小节（含为何必须在首次请求补齐、embed_warm 遗留）；`docs/CODE-MAP.md` 由 `tools/docmap.py` 刷新。
- **遗留**：`embed_warm` 启动预热与 `EmbedWarmer._refresh_embedder` 不会在补齐后自动触发（预热任务根本没起来），本轮未改，记为遗留；补齐只恢复注入侧向量召回与重排，缺向量条目的后台预热仍需下次启动或面板手动预热。
- **行数**：`main.py` 344→371（`_ensure_live_deps` 25 行）；新增 `tests/test_lazy_deps.py`（约 190 行）；均 ≤400 行、函数 ≤60 行、嵌套 ≤4。
- **验证**：pytest **653 passed**；`tools/gate.py` **10/10 PASS**（退出码 0）；`tools/docmap.py --check` 退出码 0。
- **未做/未验证**：未同步真机安装树、未重启、未 commit、未写库、未联网；未在真机复测重启后向量召回/重排的实际生效（本轮禁止真机操作）。

## 2026-12-08 · v78 裁决超时与单条阈值的证据优先标定（A/B）

- **取证 A（judge 超时）**：真机 turn_logs #224（2026-12-08T21:50:58）命中 `stage_timeout:judge`：judge 阶段 0.80s 预算耗尽、整轮 1572ms、degraded=1、0 注入，降级直选 24 条全部不过分档阈值；同窗口 #225/#226/#227 三轮 24 题成功，整轮 1150/1223/1241ms。判官墙钟模型（`core/judge_entry.py`）：每个候选一问、题数上限 `NOUL_MAX_QUESTIONS=16`、分片间 `asyncio.gather` **并发**，故 24 候选 = 16+8 两片并发、墙钟≈较长片（源码实测 359~490ms，单请求 204~503ms），不是题数线性叠加。
- **A 取值**：`injection.judge_timeout_seconds` 默认 0.8→1.2（`core/injection_budget.py` 钳制上限同步 0.8→1.2，否则配置被钳回）；`retrieval.recall_pool` 默认 12→16（16 = 判官单请求题数硬上限 ⇒ 恰好 1 个判官分片）。总超时仍 2.5s：各阶段原始上限 0.3+1.6+1.2+0.25=3.35s，由 `StageBudget` 按 0.9×总超时=2.25s 重分配（v72 裁决优先）：judge 用满 1.2s、recall 0.68s、window 0.20s、render 0.17s，有效和 2.25s ≤ 2.5s。
- **取证 B（概率偏低）**：noul 概率是宿主 `DecisionBooleanQuestion` 的单值概率，语义为「该候选贴合当前语境」为真的概率（`core/judge_type.py` 取 `answer.probability`；宿主 `entities.py` 文档写明 probability of a statement being true，`decision.py` 以 `answer.probability >= threshold` 判真），不是压缩/相对分数。真机 21:50~21:56 单条概率 0.24~0.63，`entry_threshold=0.55` 使正常轮 0 条过阈、只能靠 forced_top1；21:54:06 最高 0.24 低于下限 0.33 时 0 注入是**正确语义**（判官判定不贴合），不压低下限去救。
- **B 取值**：`judge.entry_threshold` 默认 0.55→0.45（三处：schema / `core/setting_store.py` / 面板 meta）；forced_top1 下限公式**不变** `max(0.30, entry_threshold*0.6)`（0.45 ⇒ 0.30，旧 0.55 ⇒ 0.33）。
- **取证 C（降级直选落空）**：v77 首次生效的 rerank relevance 量纲很小（#224 降级 confidences 仅 0.001~0.002），而 `core/judge.py::SOURCE_THRESHOLDS['rerank']=0.55` 沿用向量/词法量纲，故超时降级时 24 条全被挡。该项属分档阈值标定，本轮未改，记遗留。
- **实现口径**：schema 默认值 + `SETTING_DEFAULTS` + 面板 meta 推荐/填入值三处一致（`tests/test_injection_budget.py::test_v78_calibration_defaults_single_shard` 锁死）；`core/judge_choice.py`、`core/selection.py`、`core/pipeline.py` 的 `get_cfg` 回落默认同步。
- **测试**：`test_v78_forced_top1_floor_formula_at_entry_threshold_045`（0.29 不注入 / 0.30 保底）、`test_v78_entry_threshold_045_fills_two_of_three`（[0.49,0.46,0.24] 选前两条、0.24 记 low_probability）、`test_recall_pool_16_yields_single_judge_shard`（16 题 1 片 / 17 题 2 片）、`test_v78_calibration_defaults_single_shard`（三默认值与 1.2 钳制）；既有 forced_top1_floor 0 注入用例保留。
- **验证**：门禁三行原始输出见 `本地门禁记录（未随库发布）`（pytest / gate / docmap）。
- **未做/未验证**：未写真机安装树、未改真机 config.json（其 recall_pool 仍为 24，需用户下次在面板改 16 或恢复默认）、未重启/重载 AstrBot、未 commit/push；rerank 分档阈值未改；1.2s 与 16 候选在真机上的实际注入率未复测（本轮禁止真机操作）。

## 2026-12-08 · v1.1.0：判定链重构与默认值标定（首个公开补丁版）

- **裁决链拆分**：新增 core/judge_entry.py（单请求 16 题上限、分片 asyncio.gather 并发）、core/judge_type.py（第一步种类判定 noul 通道，概率为 P(陈述为真) 单值）、core/judge_catalog.py、core/judge_fallback.py（provider 缺失时启发式降级）。
- **召回补强**：新增 core/recall_lexical.py（bigram 滑窗 idf 归一）、core/query_build.py（查询扩展）、core/embed_cache.py（向量缓存）、core/selection.py（相关性约束发散）；修复重启后召回候选归零与向量/重排永久失效（main.py _ensure_live_deps 懒补齐 embedder/reranker）。
- **默认值标定**（证据优先）：injection.judge_timeout_seconds 0.8 → 1.2（JUDGE_TIMEOUT_MAX 同步，总预算仍 2.5s）；retrieval.recall_pool 24/12 → 16；judge.entry_threshold 0.55 → 0.45（forced_top1 下限公式不变，实际 0.30）。
- **面板与 schema 对齐**：拆出 core/setting_store.py，设置页补齐 12 个字段、删除失效 scene.* 组、改 reasoning.enabled 单开关；meta-settings.js 与 schema 默认值三处一致。
- **场景摘要**：core/reasoning_ctx.py 改为被动读取主回复推理尾部（不新增 LLM 调用），默认不再注入场景提示词模板。
- **验证**：657 例离线单测通过；tools/gate.py 10/10 PASS；tools/docmap.py --check 退出码 0。

## 2026-12-08 · v1.2.0：库导出 / 导入（分享库）

- **新增 `core/library_transfer.py`**：把整库业务数据（types / chapters / entries 三层，含触发词）导出成 JSON 分享包 —— `{format, format_version, plugin_version, exported_at, counts, sha256, payload}`；不含本机路径、配置、凭据、UMO 与 turn_logs。
- **导入三段式**：`validate_bundle`（format/版本/必填键/counts 一致性/sha256/条目结构逐项校验，不一致直接拒并说清哪一项）→ `plan_import`（只读试运行，按业务自然键判重：type 按 type_id、chapter 按 (type, 标题)、entry 按 (章节, content_hash)，分 new / duplicate / conflict）→ `apply_import`（先走 `core/backup.py` 快照，reason=`before_library_import`，再只写 new；duplicate 跳过、conflict 不覆盖）。
- **安全网**：sha256 覆盖 payload 规范化 JSON；试运行不写库；预览与落库之间用计划指纹比对，库变了返回 409 要求重新试运行；第二次导入同一包全 skipped（幂等）；无新增内容时不建快照。
- **面板路由 +3**（总数 36 → 39）：`GET /panel/library/export`（返回分享包）、`POST /panel/library/import/preview`（校验 + 试运行计划）、`POST /panel/library/import/apply`（confirm 后落库，`@write` fail-closed）。前端「导入」页新增导出下载与导入试运行/确认落库两块，下载用 Blob，不上传表单、不新增 fetch。
- **备份原因码**：`core/backup.py::REASONS` 与 `core/panel_actions.py` 展示标签同步新增 `before_library_import`（分享库导入前快照）。
- **测试**：新增 `tests/test_library_transfer.py`（导出 counts/sha256 自洽、篡改拒绝、counts 不符拒绝、试运行不写库且判重、apply 幂等且落库前新增一份快照、计划指纹过期拒绝、冲突不覆盖）；既有路由数守卫断言由 36 更新为 39。
- **验证**：本机门禁 pytest 661 passed / 2 skipped、tools/gate.py 10/10 PASS、tools/docmap.py --check 退出码 0（原始输出见汇报）。
- **未做/未验证**：未在真机 AstrBot 面板点击「导出/导入」全流程（只做真机热更与离线单测）；大库（数千条目）导出包经宿主 bridge 的体积与时延未实测。

## 2026-12-08 · 修复：面板「导入」页签缺标题导致入口不可见（1.2.1）

- **现象**：插件面板侧栏的「导入」页签渲染成空白按钮，用户看不到文字、难以发现素材导入入口；其余 9 个视图正常显示。
- **根因**：`pages/persona_completion/views/import.js` 的 `view` 对象缺少 `title` 字段，而 `pages/persona_completion/app.js` 用 `esc(view.title)` 渲染侧栏 tab，`undefined` 被转成空字符串。
- **修法**：为「导入」视图补上 `title: "导入"` 与 `desc: "素材导入、分享库导出/导入"`，与其他视图字段对齐（`desc` 作为 tab 悬浮提示）；无业务逻辑改动。
- **影响面**：仅前端面板文案与侧栏渲染，不涉及接口、数据与存储；升级后刷新面板即可见，无需迁移。

## 2026-12-08 · 文档：README 重写为傻瓜式教学（上手 / 导入导出 / 配置 / FAQ）（1.3.0）

- **三分钟上手（新增）**：面向不懂代码的普通用户，编号步骤写清「点哪里 / 填什么 / 看到什么算成功」——安装并启用插件（含面板写操作白名单必做项）→ 按「种类/章/节」建素材目录（含目录树示例）→ 设置·素材来源填导入目录白名单 → 导入页先 dry-run 看报告再落库 → 注入对象页授权会话 → 聊天后在诊断页核对。
- **导入 / 导出分享库（新增）**：导出生成 `library-*.json`（仅类型/章节/条目业务数据与触发词，含 sha256，不含本机路径/配置/账号）；导入走「选包 → 试运行清单（新增/重复跳过/冲突不覆盖）→ 确认落库」，落库前自动快照、重复导入幂等；补齐「导入后看不到条目 / 冲突为何不覆盖」等常见问题。
- **配置说明按面板实际分组重写（9 组 46 项）**：素材来源、召回、注入判定（含 diversity 四项）、注入、推理增强、重建、语义整理（改写）、注入库备份、高级；逐项给人话解释、默认值与「什么时候该改」，默认值以 `_conf_schema.json` 为准；新增「备份与回滚」「诊断怎么用」两节。
- **FAQ（新增 10 条）**：页签不可见/白屏、不注入、向量召回降级、导入被拒 400、重建是否毁库、如何回滚、开销、隐私（不联网/不改系统提示词）、换机迁移、数据位置。
- **保留与压缩**：保留品牌句、问题对照表与 6 条优势（零额外模型调用 / fail-closed / 每层可降级 / 可复现可审计可回滚 / 素材自持 / 导入建库傻瓜式）；开发者段落压缩为门禁命令、贡献入口与 License。
- **版本号**：1.2.1 → 1.3.0（`core/constants.py`、`metadata.yaml`、README 当前版本与包名）；`docs/CODE-MAP.md` 由 `tools/docmap.py` 刷新。
- **验证**：pytest 661 passed / 2 skipped / 0 failed；`tools/gate.py` 10/10 PASS；`tools/docmap.py --check` 退出码 0。

## 2026-12-08 · 安全修复：清除私有素材分类名并加防复发门禁（1.3.1）

- **问题**：历史版本的默认种类名与 README/CHANGELOG/测试夹具写入了本机私有素材库的真实分类名；已确认只涉及分类名的示例文案，不含条目正文、数据库文件或本机路径。
- **修法**：默认种类名改为中性示例「示例种类 A / 示例种类 B」（type_id 不变、行为不变），README/CHANGELOG/测试夹具同步替换；测试夹具为合成文本，无真实条目正文。
- **历史**：对公开分支全部历史提交做等价内容替换并重写，保留提交顺序、提交消息、时间与目录结构；重打 v1.1.0 / v1.2.0 / v1.2.1 / v1.3.0 附注标签，作者与提交者统一为仓库账号 noreply 身份。
- **防复发**：新增 tools/leakcheck.py（私有词黑名单扫描工作树文本文件与暂存区，命中打印 file:line 并非零退出）与 tests/test_leakcheck.py；tools/gate.py 新增一道检查（10 项变 11 项）。
- **版本号**：1.3.0 -> 1.3.1（core/constants.py、metadata.yaml、README 当前版本与包名）。
- **验证**：pytest 通过；tools/gate.py 11/11 PASS；tools/docmap.py --check 退出码 0；改写后全历史私有词 0 命中。
