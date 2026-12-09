# 架构（我来教你怎样开口）

## 分层与依赖方向

| 层 | 目录/文件 | 允许依赖 | 禁止 |
|---|---|---|---|
| L3 装配 | main.py | core/*、宿主 astrbot API | 被 core 反向 import |
| L3 适配 | core/panel_api.py | core/constants、插件对象工厂 | 直接连 sqlite、直接 import astrbot 业务模块 |
| L2 业务 | core/{store,importer,rebuild,recall,judge,pipeline,identity,injection}.py | core/constants、core/models | import main / panel_api；网络 |
| 非运行时 | pages/、tests/、tools/、docs/ | 不被运行时 import | 反向被 import |

```layers
L3: main.py
L3: core/panel_api.py
L2: core/store.py core/importer.py core/rebuild.py core/recall.py core/judge.py core/pipeline.py core/identity.py core/injection.py
L2: core/models.py core/constants.py
nonruntime: pages/ tests/ tools/ docs/
```

## 规则

- core 层 stdlib_only（numpy 可选）；不依赖插件外壳，便于单测与离线脚本加载。
- 注入唯一落点：`req.extra_user_content_parts` 临时块；禁止赋值/修改 `req.system_prompt`。
- 外部 sqlite（陪伴插件）一律 `mode=ro` + TTL 缓存 + degraded 原因（core/identity.py）。
- 面板只通过 `context.register_web_api` 暴露 REST；页面只通过 API 读写，不直连数据库。
- 任何核心模块缺失/异常：try/except 降级，面板显示 diag 原因，不崩溃。
- 数据目录：AstrBot `plugin_data/<name>/`，取不到退回插件目录 `data/`。

## 阈值

| 指标 | 值 | 说明 |
|---|---|---|
| 单文件行数 | 400 | Python 文件（门禁检查） |
| 单函数行数 | 60（软） | 超过即拆分信号 |
| 函数嵌套 | 4 | if+for+try+with 之后不再加深 |
| 注入优先级 | 100000 | 陪伴 250000 之后、记忆 -20 之前 |
| 注入块上限 | max_chars=5000（v61 由 2000 放宽） | 可配置 |
| 单轮总超时 | 2.5s | 可配置，超时降级 |

## 命名禁令

```naming-ban
legacy
old
v2
copy
tmp
backup
test1
_bak
```

模块名/文件名子串匹配、不区分大小写；命中即违规。

## 面板契约

- 路由 36 条（25 条 _ROUTE_SPEC + 11 条 TidyRoutesMixin.EXTRA_ROUTES，见 core/panel_api.py `routes()`），统一 `{ok, data, error, status}` 信封。
- 面板网络层（pages/persona_completion/api.js）优先走宿主 bridge `AstrBotPluginView.apiGet/apiPost`：插件页是 `sandbox` 且无 `allow-same-origin` 的 iframe（不透明源），页内直连 `/api/v1` 拿不到 dashboard 凭据；bridge 由宿主代发并自动带上插件名前缀，直连 fetch 仅作独立打开时的兜底。
- 前端 `API_BASES` 两套前缀（`/api/v1/plugins/extensions/` 与 `/api/plug/`），插件名从当前页面路径推导，不写死端口。
- 写操作必须过 `_check_admin`（fail-closed）：未配置 `advanced.panel_user_ids` 时写操作 403，只读放行并标记 `weak_auth`。
- 导入只用 `source.import_dirs` 白名单（realpath 前缀比较）；500 响应不回显内部异常文本。

## 测试与门禁

- 单测：`python3 -m pytest tests/ -q`（tests/test_panel_smoke.py 用 fake request/store，不联网、不读写 ~/.astrbot）。
- 门禁（tools/gate.py）：py_compile 全量 → pytest → metadata/_conf_schema JSON 合法 → 单文件行数≤400 → 禁用命名 → 无 system_prompt 赋值 → 外部 sqlite 只读。
- 改完必跑：`python3 -m pytest tests/ -q` + 门禁脚本。
## 与陪伴插件（astrbot_plugin_private_companion）的第三方契约对照

> 依据：对方 dev 文档索引 README、扩展开发规范、外部记忆 Provider 接口、V2 核心回复路径设计、仓库布局，
> 及 pages/陪伴小屋/README.md（抓取于 2026-12-07，main 分支）。逐条结论与 file:line 见
> v65 契约审计（内部过程材料，未随仓库发布）。

### 1. 我们的集成面（只读对方 + 自有数据）

| 面 | 实现 | 说明 |
|---|---|---|
| 注入通道 | `@filter.on_llm_request` + `req.extra_user_content_parts` 的 `mark_as_temp()` 临时块（core/injection.py:49-51,97-147） | 不改 `req.system_prompt`、不改 `req.prompt`；与对方 V2 设计「动态事实不改写系统提示词、上下文块不进入会话历史」一致 |
| 身份/窗口 | core/identity.py：① 探测 `get_private_companion_api`（未文档化）② 只读 sqlite `companion-v2.sqlite3`（mode=ro + TTL 60s）③ 手动列表 | **非对方契约面**：对方文档明确「未列出的数据库结构/HTTP 路由不构成兼容承诺」；失败一律降级 |
| 自有数据 | 只写 AstrBot `plugin_data/persona_completion/library.db`（core/store.py:19） | 不写对方表、不共享对方库；外部 sqlite 只读 |
| 面板 | 自有 plugin_page 视图（metadata.yaml `views.target: plugin_page`）+ 36 条 REST；页面零构建、相对资源路径 | 不注册进对方页面，不依赖其 sync_framework_page.py 构建链 |
| 网络/依赖 | stdlib only（numpy 可选），不联网 | 无第三方运行时依赖 |

### 2. 对我们有约束力的条款（对方原文要点 + URL）

1. 扩展以独立 AstrBot 插件运行，使用宿主 Star 生命周期与宿主 API；不要求继承其内部类或写其 SQLite 表。
   https://github.com/menglimi/astrbot_plugin_private_companion/blob/main/docs/extension-development.md
2. 未在文档列出的内部模块、注册表、HTTP 路由和数据库结构均不构成兼容承诺；稳定第三方接口目前只有 `companion.external-memory.v1`。
   https://github.com/menglimi/astrbot_plugin_private_companion/blob/main/docs/extension-development.md
3. 自动召回只针对已授权私聊，不得把私聊资料返回群聊；读取必须按完整身份（scope/role/principal/audience）过滤。
   https://github.com/menglimi/astrbot_plugin_private_companion/blob/main/docs/external-memory-provider.md
4. 普通回复由 AstrBot 核心管线负责；插件在 `on_llm_request` 只注入本轮临时内容块，不改写系统提示词，且不进入会话历史。
   https://github.com/menglimi/astrbot_plugin_private_companion/blob/main/docs/V2_CORE_REPLY_PATH_DESIGN.md
5. 跨领域不得直接读写别的领域持久表；页面规范源与构建清单属于各自仓库，不侵入对方页面目录。
   https://github.com/menglimi/astrbot_plugin_private_companion/blob/main/docs/REPOSITORY_LAYOUT.md 与 https://github.com/menglimi/astrbot_plugin_private_companion/blob/main/pages/%E9%99%AA%E4%BC%B4%E5%B0%8F%E5%B1%8B/README.md

### 3. 当前符合 / 不符合项

| 条款 | 现状 | 结论 |
|---|---|---|
| 独立插件 + 宿主 API | main.py:67,303 | 符合 |
| 不写对方数据 | 对陪伴库只 `mode=ro`（identity.py:76-80） | 符合（只读） |
| 不改 system_prompt / 上下文块仅本轮 | core/injection.py:49-51 | 符合 |
| 默认只私聊、群聊显式开放 | constants.py:18、main.py:56 | 符合（默认私聊） |
| 不依赖非契约面 | identity.py:44 + SPEC.md:124 固定 sqlite 路径与表名；`get_private_companion_api` 未文档化 | **不符合**（审计 P1-4）：只能声明 best-effort，不承诺兼容 |
| 未知接口版本不猜测/不回退 | 未做 `extension_api` 版本探测（我们不用 provider 接口） | 不适用（未接入 memory provider） |

### 4. 维护规则（改动注入面时）

- 任何注入相关改动必须保持「只 append 临时 part、不改 system_prompt」；新增 part 应带可识别标记，便于幂等清理（审计 P1-5）。
- 不得把对陪伴插件的只读 sqlite 探测升级为必需依赖；对方改表时只允许降级到手动窗口列表。
- 若未来接入外部记忆 Provider：必须按 `companion.external-memory.v1` 做启动探测、`initialize` 注册、`terminate` 注销，默认 `handles_model_memory=False`，并按对方文档的幂等/超时/身份语义实现。
- 文档修改后跑：`python3 -m pytest -q tests/test_docs_current.py`（纯文档测试、无 sqlmodel 依赖，系统 python3 即可；宿主 AstrBot python 目前未装 pytest，全量 pytest/gate 需 `pip install --target <临时目录>/pytest-deps pytest` 后用 `PYTHONPATH=<临时目录>/pytest-deps <宿主python> -m pytest -q`）。

