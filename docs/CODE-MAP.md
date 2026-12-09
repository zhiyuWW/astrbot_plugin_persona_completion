# 代码地图（CODE-MAP）

> 本文件由 `tools/docmap.py` 自动生成，**勿手改地图区**。
> 地图区由 docmap:begin 与 docmap:end 两个 HTML 注释标记界定；区外说明文字可手工编辑。
> 刷新：`python3 tools/docmap.py`；一致性校验：`python3 tools/docmap.py --check`（门禁同款）。
> 地图内容不含时间戳，--check 只比较生成区，因此可在门禁中稳定复现。

<!-- docmap:begin -->
## 1. 统计

- 运行期文件：78 个（main.py + core/*.py），共 16753 行。
- 面板文件：7 个（pages/persona_completion/），共 826 行。
- 目录行数（docs/ 为文档目录，不计入代码行数，避免 CODE-MAP.md 自引用）：

| 目录 | 文件数 | 行数 |
| --- | ---: | ---: |
| main.py | 1 | 371 |
| core/ | 77 | 16382 |
| pages/persona_completion/ | 7 | 826 |
| tools/ | 6 | 725 |
| tests/ | 74 | 14346 |

## 2. 模块表（运行期文件）

| 路径 | 行数 | 职责一句话 | 关键公开符号（≤6） |
| --- | ---: | --- | --- |
| `main.py` | 371 | 我来教你怎样开口插件入口：装配存储、运行时流水线、Web API 与启动自检。 | PersonaCompletionPlugin、PersonaCompletionPlugin.diag、PersonaCompletionPlugin.get_settings、PersonaCompletionPlugin.get_setting_defaults、PersonaCompletionPlugin.apply_settings、PersonaCompletionPlugin.make_importer |
| `core/__init__.py` | 2 | 我来教你怎样开口插件核心包。 | — |
| `core/backup.py` | 214 | 注入库备份引擎（v33）：手动/自动快照 + 一键回滚 + 保留策略。 | configure、reset_context、backup_dir、safe_create、create_backup、list_backups |
| `core/backup_store.py` | 264 | 注入库备份底层（v33）：一致性快照 / manifest / 原子替换 / 回滚还原。 | BackupRestoreError |
| `core/blueprint_send.py` | 111 | 蓝图单批发送：某批超时后对半拆分重试（与决策通道 422 二分缩半同风格）。 | send_batches、degrade_reason |
| `core/bootstrap.py` | 210 | 随包初始库引导：首次播种 + 随包库换版本时备份后重播。 | bundle_version、should_seed、plan、seed、mark_seeded、apply |
| `core/catalog_digest.py` | 174 | 可用素材目录（v61，用户更正版）：每轮把授权种类下的「章 + 节」题目与关键词注入。 | enabled、max_chars、keywords、build |
| `core/config_migrate.py` | 109 | 配置漂移迁移（v62）：只把「等于历史已知默认值」的保存配置改写为新默认，用户自改值一律不动。 | normalize_instruction、migrate、run |
| `core/constants.py` | 98 | 全局常量与配置读取（我来教你怎样开口插件）。 | get_cfg、allowed_window_kinds |
| `core/cot_mech.py` | 122 | 机械化思维链拼块：按 章→节→条目 堆积选中条目，注入路径零 LLM。 | clip、get、escape_absorb_tags、entry_text、block_shell、order_rows |
| `core/cot_render.py` | 195 | 出库思维链渲染：注入前把条目正文渲成步骤提示，库内正文与 DB 一律不动。 | configured、entry_sha、numbered_pieces、render_template、render_async、apply_to_selected |
| `core/embed_cache.py` | 117 | 查询向量短 TTL 复用（v69）：同一 (model, query) 45s 内跳过重复 embedding 请求。 | query_vector |
| `core/embed_residency.py` | 73 | 只读探测生活插件（astrbot_plugin_better_life）的模型驻留状态。 | find_contract、snapshot、backend_state、switching、pause_reason |
| `core/embed_sync.py` | 115 | 同步/异步桥接宿主 async embedder（AstrBot 是 asyncio 宿主，重建是同步代码）。 | embed_sync、embed_async、embed_async_detailed、rebuild_run |
| `core/embed_warm.py` | 388 | 向量预热：落库/启动后异步补齐 entry_vectors，注入热路径只做纯读。 | EmbedWarmer、model_of、usable、pending_ids、counts、start |
| `core/entry_filter.py` | 167 | 入库/重建的「有效信息」闸门（A1~A8 + 元话语/章级/人称闸门）：不合格内容不得落库，返回原因码。 | words、configure、meta_discourse_hit、chapter_blocked、person_ok、filter_person_ops |
| `core/entry_normalize.py` | 262 | 入库内容质量硬闸门（v37）：人称机械归一 + 素材头/元话语 + 章级近似去重 + 上游过程章。 | configure、first_person_applies、normalize_person、person_residual、meta_discourse、material_header |
| `core/identity.py` | 398 | 身份桥接：从陪伴插件读取可注入窗口（只读，任何失败都降级不抛异常）。 | CompanionBridge、parse_umo、window_access |
| `core/import_registry.py` | 244 | 素材导入登记表（import_sources）：sha256 去重、条目来源溯源、素材改动后旧内容失效。 | sha256_text、list_sources、count_sources、rows_by_realpath、rows_by_sha、summary_of |
| `core/import_tidy.py` | 288 | 增量导入的语义整理通道：解析 -> 增量候选 -> Jev 判定 + LLM 蓝图 -> 整理方案（不落库）。 | resolve_chat_provider、semantic_import |
| `core/importer.py` | 370 | 素材导入（Importer）：扫描 -> 结构解析（章/节/条目）-> 去重合并 -> 落库 + 报告。 | ImportResult、Importer |
| `core/importer_parse.py` | 267 | 素材解析内核：Markdown 结构 -> 章/节/条目三层（纯文本，无数据库）。 | parse_document |
| `core/importer_verify.py` | 272 | 无损校验与残留结构记号清理（从 core/importer_parse.py 拆出，保持单文件 ≤400 行）。 | clean_source、strip_toc_blocks、verify_mechanical、verify_document |
| `core/injection.py` | 184 | 每轮 LLM 请求注入：只走 extra_user_content_parts 临时块，MARKER 幂等。 | PersonaInjector、format_block |
| `core/injection_budget.py` | 204 | 注入预算与分阶段执行（v48）。 | StageBudget、StageBudget.remaining、StageBudget.cap_for、StageBudget.time_sync、StageBudget.run、StageBudget.stages_text |
| `core/injection_log.py` | 123 | 注入判定可见性：每次 LLM 请求的注入判定都留一条可判读记录（注入/不注入都要有原因码）。 | reset、recent、record_decision |
| `core/judge.py` | 157 | 裁决引擎：两步 choice（种类→条目）+ 预算装填；provider 不可用时启发式降级。 | JudgeEngine、judge_timeout_prefix、layer_direct_allowed、heuristic_decision |
| `core/judge_catalog.py` | 84 | 种类目录读取（第一步选项来源）：从库读种类/章/节目录与触发词。 | type_allowed、build_catalog、type_options |
| `core/judge_choice.py` | 390 | 两步裁决 + 预算装填（Jev DecisionProvider，契约见 SPEC §6.3）。 | budget_spec、budget_chars、build_state、serialize_payload、payload_bytes、plan_batches |
| `core/judge_entry.py` | 120 | 第二步「选条目」的 noul 是/否题通道（v70）：规避宿主 choice 概率和校验。 | entry_meta、entry_label、chunk_questions、ask_chunks、noul_entry_step |
| `core/judge_fallback.py` | 32 | judge 阶段降级直选与召回来源多标签（v69）。 | recall_source、judge_fallback |
| `core/judge_type.py` | 221 | noul 是/否题方案（第一步「选种类」/第二步「选条目」共用），失败整体回退 choice。 | choice_question、choice_answer、supports_noul、noul_question、build_noul_questions、parse_noul_answers |
| `core/library_transfer.py` | 396 | 库导出/导入（分享库）：业务数据 JSON 包 + sha256 校验 + 只读试运行 + 快照后落库。 | BundleError、export_bundle、bundle_summary、validate_bundle、plan_import、plan_fingerprint |
| `core/models.py` | 400 | 数据模型（我来教你怎样开口）：全部 dataclass（frozen=False 便于序列化/编辑）。 | Entry、Chapter、Section、PromptType、WindowInfo、TargetBinding |
| `core/modes.py` | 16 | 注入模式唯一入口：对外只有 off / inject 两种。 | normalize_mode |
| `core/panel_actions.py` | 260 | 面板动作后端（类型管理 + 注入对象批量设置），供 core/panel_api.py 的薄处理函数调用。 | types_payload、type_save、type_delete、targets_batch、backup_config、backups_payload |
| `core/panel_api.py` | 377 | 面板 Web API（SPEC §8，27 条路由）：统一信封 {ok,data,error,status}，异常不外抛。 | PanelApi、PanelApi.routes、PanelApi.register、PanelApi.api_bootstrap、PanelApi.api_windows、PanelApi.api_library |
| `core/panel_guard.py` | 232 | 面板 Web API 公共工具（SPEC §8）：统一信封、异常兜底、写权限门禁与导入目录白名单。 | PanelError、ok、plain、err、as_int、safe |
| `core/panel_import.py` | 103 | 面板导入路由（mixin）：目录预览与语义整理方案生成；路由注册仍由 PanelApi 统一完成。 | PanelImportMixin、PanelImportMixin.api_import_history、PanelImportMixin.api_import |
| `core/panel_library.py` | 54 | 库导出/导入路由（mixin）：导出分享包、试运行计划、确认落库。 | PanelLibraryMixin、PanelLibraryMixin.api_library_export、PanelLibraryMixin.api_library_import_preview、PanelLibraryMixin.api_library_import_apply |
| `core/panel_prompt_candidates.py` | 44 | 面板「提示词候选经验/技巧」路由处理器（mixin，由 TidyRoutesMixin 继承）。 | PromptCandidateRoutesMixin、PromptCandidateRoutesMixin.api_tidy_prompt_candidates、PromptCandidateRoutesMixin.api_tidy_prompt_adopt |
| `core/panel_proposals.py` | 160 | 拆分提议面板后端（SPEC §8）：列出 pending 提议、触发生成、人工决定采纳/忽略。 | proposals_payload、generate、decide |
| `core/panel_settings.py` | 42 | 面板设置路由（v59 从 core/panel_api.py 拆出，控单文件行数）。 | PanelSettingsMixin、PanelSettingsMixin.api_settings_get、PanelSettingsMixin.api_settings_save |
| `core/panel_tidy.py` | 374 | 面板「全量重建 / 语义整理审阅 / 整理提示词 / 诊断」路由处理器（mixin，由 PanelApi 继承）。 | TidyRoutesMixin、TidyRoutesMixin.api_tidy_list、TidyRoutesMixin.api_tidy_decide、TidyRoutesMixin.api_tidy_prompt、TidyRoutesMixin.api_tidy_prompt_save、TidyRoutesMixin.api_tidy_prompt_reset |
| `core/pipeline.py` | 372 | 注入流水线：binding 门禁 → query 组装 → 召回 → 裁决 → 权限过滤 → 拼 block → turn_logs。 | InjectionPipeline、escape_absorb_tags、type_allowed |
| `core/prompt_candidates.py` | 77 | 候选经验/技巧：整理/重建只登记候选，用户在面板采纳后才写入提示词（不自动漂移）。 | record_candidates、list_candidates、drop_candidate、adopt_candidate |
| `core/prompt_store.py` | 370 | 三类提示词统一存取：数据目录真源 + 随包默认 + 时间戳双向同步 + 乐观锁 + 候选经验。 | names、spec、default_path、prompt_path、default_text、iso_now |
| `core/proposals_store.py` | 92 | 拆分提议存储（表 type_proposals，SPEC §8）：提议的增删查，不动条目数据本身。 | proposal_id_for、save_proposal、list_proposals、get_proposal、decide_proposal、move_entries |
| `core/query_build.py` | 104 | 召回查询组装（v75 自 core/pipeline.py 拆出）：用户原话 + 近轮尾部 + 场景/推理扩展段。 | current_text、recent_dialog、build_query、compose_extension、decorate_query、build_ctx |
| `core/reasoning_ctx.py` | 125 | 推理增强（v74）：被动读取主回复的 reasoning_content，为下一轮召回查询与裁决上下文各补一段她这一侧的语境。 | reset_state、configure、enabled、begin_turn、capture、query_suffix |
| `core/rebuild.py` | 396 | 重建需求度与重建引擎（SPEC §5）：五指标评分 + 硬触发 + 确定性 k-means 聚章。 | RebuildEngine、RebuildEngine.aprecompute_vectors、RebuildEngine.compute_score、RebuildEngine.need_rebuild、RebuildEngine.auto_rebuild_if_needed、RebuildEngine.rebuild |
| `core/rebuild_full.py` | 400 | 全量重建：扫描素材原目录 -> 结构解析 -> 语义整理（可降级机械）-> 预览提议 -> 确认落库 -> 报告。 | failure_info、record_diag、load_health、visibility、error_envelope、run_full |
| `core/rebuild_landed.py` | 79 | 落库状态校正（v46）：GET 进度时用真实 tidy_proposals + 真实四层计数校正文案。 | landed |
| `core/rebuild_split.py` | 362 | 类型拆分提议算法（SPEC §8 / DESIGN §5.5）：纯计算 + 只读库，绝不写库。 | resolve_in_sim_min、propose_splits |
| `core/recall.py` | 398 | 召回引擎：向量余弦召回 + 字符 bigram 倒排降级（我来教你怎样开口插件）。 | Embedder、Reranker、RecallEngine、reset_warn_codes、entry_embed_text、provider_pid |
| `core/recall_layers.py` | 183 | 四层触发词评分的召回接线（v30）：上层命中⇒下层全量候选 + 逐层分数融合。 | collect_layer_rows、build_layer_bundle、layer_merge、respawn |
| `core/recall_lexical.py` | 81 | 字符 bigram 倒排召回与滑窗归一（v75）：长 query 不再被整段权重和压到阈值以下。 | clean_text、char_bigrams、query_windows、rank_entries |
| `core/scene_digest.py` | 399 | 场景摘要（v62）：只从主回复思考（reasoning）抽「场景/意愿/做法/预想」，扩展召回查询与裁决 state。 | reset_state、enabled、binding_gate_reason、window_kind_reason、extract_digest、echo_overlap |
| `core/scene_marks.py` | 131 | 场景摘要标记表与分段抽取（v58）：把「标记正则表 + 按表切段」从 core/scene_digest.py 拆出来。 | clean、clip_sentence、has_marker、extract |
| `core/scene_probe.py` | 181 | 场景摘要探针（v51，v54 语义）：把每次采集判定写入 kv 单键 scene_diag，供真机运行定位失败原因。 | sample_text、plain_flags、load、write、note_strip、bump_inject |
| `core/scene_text.py` | 75 | 可见正文里的场景两行：按行删除 + 安全写回（v53）。 | visible_text、strip_lines、strip_resp |
| `core/selection.py` | 98 | 装填前的「相关性约束发散」排序（v73）。 | settings、chapter_map、diversify |
| `core/setting_store.py` | 150 | 面板设置白名单、默认值与热更新落盘（v75 从 main.py 拆出，控单文件行数）。 | get_settings、get_setting_defaults、apply_settings |
| `core/store.py` | 390 | SQLite 存储层（LibraryStore）：SPEC §3 —— 连接复用 + 写锁 + 事务 + FTS5/LIKE 兜底。 | LibraryStore、LibraryStore.close、LibraryStore.transaction、LibraryStore.init_schema、LibraryStore.list_types、LibraryStore.get_type |
| `core/store_sections.py` | 391 | 四层结构（类型→章→节→条目）的节存储 + 老库幂等迁移。 | SectionsMixin、SectionsMixin.list_sections、SectionsMixin.get_section、SectionsMixin.upsert_section、SectionsMixin.delete_section、SectionsMixin.move_entry_to_section |
| `core/store_turns.py` | 43 | turn_logs 读写（v66 审计 P1-3）：独立分区模块，避免 core/store.py 超过 400 行。 | TurnLogsMixin、TurnLogsMixin.record_turn、TurnLogsMixin.list_turns |
| `core/text_normalize.py` | 56 | 正文结构字样归一化（供导入与后续语义整理复用，纯文本、无数据库依赖）。 | normalize_heading、strip_structure_markers、stripped_marker_chars、marker_char_set |
| `core/tidy.py` | 308 | 语义整理引擎（tidy）：纯读 -> 严格 JSON 操作集 -> 预览 -> 用户确认后单事务落盘。 | dedupe_ops、mechanical_plan、candidates、semantic_plan |
| `core/tidy_apply.py` | 400 | 语义整理方案的预览 / 落盘 / 回滚（从 core/tidy.py 拆出，保持单文件 ≤400 行）。 | preview、save_proposal、list_proposals、get_proposal、adopt、rollback_proposal |
| `core/tidy_blueprint.py` | 343 | 语义整理·两步互补：Jev 判定（decision 通道）+ LLM 生成（chat 通道）。 | blueprint_plan |
| `core/tidy_first_person.py` | 278 | 视角归一改写：硬校验 + 预览/回滚数据。用户裁决：入库只做视角归一，思维链移到出库（注入前渲染）。 | mask_quotes、fact_grounded、first_person_ok、needs_first_person、extract_json、chat_text |
| `core/tidy_names.py` | 140 | Jev 名称复核 / 长节拆分：小 state、分批、422 缩批重试与可见诊断。 | review_names、split_long |
| `core/tidy_payload.py` | 322 | 整理链路 decision 请求瘦身：state 只放规范+统计，候选按预算分批（v34，契约见 SPEC §6.4）。 | build_state、candidate_digest、pair_instructions、questions_for、payload_chars、serialize_payload |
| `core/tidy_progress.py` | 351 | 全量重建四阶段进度（kv `last_tidy_progress`）与后台任务单飞。 | Progress、WatchdogAbort、phase_unit、phase_label、busy、start |
| `core/tidy_prompt.py` | 99 | 入库整理提示词门面：复用 core.prompt_store 的三文件能力，保留既有公开 API。 | default_path、prompt_path、digest、section_sizes、missing_sections、missing_keywords |
| `core/tidy_watch.py` | 131 | 重建进度的细粒度回调（v46）：主进度按条目/操作计数，detail 报当前具体对象。 | batch_hook、blueprint_hook、persist_hook、begin_persist、finish_persist |
| `core/triggers.py` | 380 | 四层触发词（种类/章/节/条目）：规范化、机械降级抽取、层内重叠归并建议。 | normalize、fallback_triggers、ensure_layer、layer_triggers、raw_entry_triggers、pick |
| `core/type_resolve.py` | 244 | 导入期种类推导与统一素材读取（机械 scan 与全量/语义重建共用一套口径）。 | TypeRegistry、name_for_file、type_id_for、walk_files、read_materials |

## 3. 目录树

~~~text
astrbot_plugin_persona_completion/
├── main.py
├── metadata.yaml
├── _conf_schema.json
├── core/
│   ├── __init__.py
│   ├── backup.py
│   ├── backup_store.py
│   ├── blueprint_send.py
│   ├── bootstrap.py
│   ├── catalog_digest.py
│   ├── config_migrate.py
│   ├── constants.py
│   ├── cot_mech.py
│   ├── cot_render.py
│   ├── embed_cache.py
│   ├── embed_residency.py
│   ├── embed_sync.py
│   ├── embed_warm.py
│   ├── entry_filter.py
│   ├── entry_normalize.py
│   ├── identity.py
│   ├── import_registry.py
│   ├── import_tidy.py
│   ├── importer.py
│   ├── importer_parse.py
│   ├── importer_verify.py
│   ├── injection.py
│   ├── injection_budget.py
│   ├── injection_log.py
│   ├── judge.py
│   ├── judge_catalog.py
│   ├── judge_choice.py
│   ├── judge_entry.py
│   ├── judge_fallback.py
│   ├── judge_type.py
│   ├── library_transfer.py
│   ├── models.py
│   ├── modes.py
│   ├── panel_actions.py
│   ├── panel_api.py
│   ├── panel_guard.py
│   ├── panel_import.py
│   ├── panel_library.py
│   ├── panel_prompt_candidates.py
│   ├── panel_proposals.py
│   ├── panel_settings.py
│   ├── panel_tidy.py
│   ├── pipeline.py
│   ├── prompt_candidates.py
│   ├── prompt_store.py
│   ├── proposals_store.py
│   ├── query_build.py
│   ├── reasoning_ctx.py
│   ├── rebuild.py
│   ├── rebuild_full.py
│   ├── rebuild_landed.py
│   ├── rebuild_split.py
│   ├── recall.py
│   ├── recall_layers.py
│   ├── recall_lexical.py
│   ├── scene_digest.py
│   ├── scene_marks.py
│   ├── scene_probe.py
│   ├── scene_text.py
│   ├── selection.py
│   ├── setting_store.py
│   ├── store.py
│   ├── store_sections.py
│   ├── store_turns.py
│   ├── text_normalize.py
│   ├── tidy.py
│   ├── tidy_apply.py
│   ├── tidy_blueprint.py
│   ├── tidy_first_person.py
│   ├── tidy_names.py
│   ├── tidy_payload.py
│   ├── tidy_progress.py
│   ├── tidy_prompt.py
│   ├── tidy_watch.py
│   ├── triggers.py
│   └── type_resolve.py
├── pages/
│   └── persona_completion/
│       ├── api.js
│       ├── app.js
│       ├── index.html
│       ├── meta-settings.js
│       ├── meta.js
│       ├── style.css
│       └── ui.js
├── tools/
│   ├── build_initial_library.py
│   ├── docmap.py
│   ├── gate.py
│   ├── install.sh
│   ├── leakcheck.py
│   └── package.sh
└── docs/
    ├── ARCHITECTURE.md
    ├── CHANGELOG.md
    ├── CODE-MAP.md
    ├── DESIGN.md
    ├── README.md
    ├── SPEC.md
    └── STANDARDS.md
~~~

## 4. 面板路由清单（自动解析 _ROUTE_SPEC + TidyRoutesMixin.EXTRA_ROUTES，共 39 条）

注册路径 = ROUTE_PREFIX + 后缀；宿主实际挂载前缀为
/api/v1/plugins/extensions/<插件名>（新）或 /api/plug/<插件名>（旧前缀兼容）。

| 方法 | 注册路径 | 处理函数 | 说明 |
| --- | --- | --- | --- |
| GET | `/astrbot_plugin_persona_completion/panel/bootstrap` | `api_bootstrap` | 面板启动数据 |
| GET | `/astrbot_plugin_persona_completion/panel/windows` | `api_windows` | 注入对象窗口清单 |
| POST | `/astrbot_plugin_persona_completion/panel/targets` | `api_target_upsert` | 保存注入对象 |
| DELETE | `/astrbot_plugin_persona_completion/panel/targets` | `api_target_delete` | 删除注入对象 |
| POST | `/astrbot_plugin_persona_completion/panel/targets/delete` | `api_target_delete` | 删除注入对象bridge通道 |
| POST | `/astrbot_plugin_persona_completion/panel/targets/batch` | `api_targets_batch` | 批量设置注入对象 |
| GET | `/astrbot_plugin_persona_completion/panel/types` | `api_types_get` | 类型清单与统计 |
| POST | `/astrbot_plugin_persona_completion/panel/types` | `api_types_save` | 新增或更新类型 |
| POST | `/astrbot_plugin_persona_completion/panel/types/delete` | `api_types_delete` | 删除类型bridge通道 |
| GET | `/astrbot_plugin_persona_completion/panel/library` | `api_library` | 注入库树 |
| GET | `/astrbot_plugin_persona_completion/panel/entry` | `api_entry_get` | 条目全文 |
| POST | `/astrbot_plugin_persona_completion/panel/entry` | `api_entry_save` | 新建/更新条目 |
| POST | `/astrbot_plugin_persona_completion/panel/entries/batch-delete` | `api_entries_delete` | 批量删除条目 |
| POST | `/astrbot_plugin_persona_completion/panel/entries/move` | `api_entries_move` | 移动条目到章节 |
| POST | `/astrbot_plugin_persona_completion/panel/import` | `api_import` | 扫描导入 |
| GET | `/astrbot_plugin_persona_completion/panel/import/history` | `api_import_history` | 导入历史 |
| GET | `/astrbot_plugin_persona_completion/panel/rebuild/score` | `api_rebuild_score` | 重建需求度 |
| POST | `/astrbot_plugin_persona_completion/panel/rebuild` | `api_rebuild_run` | 手动重建 |
| GET | `/astrbot_plugin_persona_completion/panel/rebuild/history` | `api_rebuild_history` | 重建历史 |
| GET | `/astrbot_plugin_persona_completion/panel/settings` | `api_settings_get` | 读取配置 |
| POST | `/astrbot_plugin_persona_completion/panel/settings` | `api_settings_save` | 保存配置 |
| GET | `/astrbot_plugin_persona_completion/panel/diagnostics` | `api_diagnostics` | 运行诊断 |
| GET | `/astrbot_plugin_persona_completion/panel/proposals` | `api_proposals_get` | 待审拆分提议 |
| POST | `/astrbot_plugin_persona_completion/panel/proposals/generate` | `api_proposals_generate` | 生成拆分提议 |
| POST | `/astrbot_plugin_persona_completion/panel/proposals/decide` | `api_proposals_decide` | 采纳或忽略提议 |
| GET | `/astrbot_plugin_persona_completion/panel/library/export` | `api_library_export` | 导出分享库JSON包 |
| POST | `/astrbot_plugin_persona_completion/panel/library/import/preview` | `api_library_import_preview` | 试运行分享库导入 |
| POST | `/astrbot_plugin_persona_completion/panel/library/import/apply` | `api_library_import_apply` | 确认落库分享库 |
| POST | `/astrbot_plugin_persona_completion/panel/rebuild/full` | `api_rebuild_full` | 全量重建（解析+整理+预览，只产方案） |
| POST | `/astrbot_plugin_persona_completion/panel/rebuild/full/adopt` | `api_rebuild_full_adopt` | 采纳全量重建方案并落库 |
| GET | `/astrbot_plugin_persona_completion/panel/tidy` | `api_tidy_list` | 待审语义整理方案 |
| POST | `/astrbot_plugin_persona_completion/panel/tidy/decide` | `api_tidy_decide` | 采纳或丢弃语义整理方案 |
| GET | `/astrbot_plugin_persona_completion/panel/tidy/prompt` | `api_tidy_prompt` | 读取三类提示词与版本 |
| POST | `/astrbot_plugin_persona_completion/panel/tidy/prompt/save` | `api_tidy_prompt_save` | 保存指定提示词（乐观锁） |
| POST | `/astrbot_plugin_persona_completion/panel/tidy/prompt/reset` | `api_tidy_prompt_reset` | 恢复指定提示词默认 |
| GET | `/astrbot_plugin_persona_completion/panel/tidy/prompt/candidates` | `api_tidy_prompt_candidates` | 读取候选经验与技巧 |
| POST | `/astrbot_plugin_persona_completion/panel/tidy/prompt/adopt` | `api_tidy_prompt_adopt` | 采纳候选经验或技巧写入提示词 |
| GET | `/astrbot_plugin_persona_completion/panel/tidy/diagnostics` | `api_tidy_diagnostics` | 上次整理诊断 |
| POST | `/astrbot_plugin_persona_completion/panel/tidy/rollback` | `api_tidy_rollback` | 回滚已采纳的整理方案 |
<!-- docmap:end -->
