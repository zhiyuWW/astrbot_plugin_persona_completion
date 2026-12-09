# 规范（我来教你怎样开口 · 新插件最小规范）

依据插件通用规范实践，并按本插件实际情况简化。**规范即配置**：下面的 fenced 块是门禁的数据源。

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

## 阈值

```limits
max_file_lines = 400
max_function_lines = 60
max_nesting = 4
```

## 分层依赖

```layers
L3: main.py
L3: core/panel_api.py
L2: core/*.py
nonruntime: pages/ tests/ tools/ docs/
```

## 硬规则

1. 只改自己名下文件；跨文件接口以 docs/SPEC.md 冻结契约为准。
2. core 模块缺失/异常必须 try/except 降级并写 degraded 原因，禁止让插件加载失败。
3. 注入只走 `extra_user_content_parts` 的 `mark_as_temp()` 临时块；禁止改 `req.system_prompt`；只删含 MARKER 的自有块。
4. 外部 sqlite 只读（`mode=ro`）+ TTL 缓存；不新增第三方依赖（numpy 可选）。
5. 禁止反向依赖：core/ 不得 import main 或 panel_api；pages/ 只通过 REST API 访问数据。
6. 注释、日志、UI、文档用简体中文；标识符英文。
7. 素材目录只读、导入无损（覆盖校验必须通过）；不得净化、删减、改写原文。
8. 面板写操作必须鉴权；异常返回 JSON 信封并带状态码，不抛、不崩。

## 测试要求

- 面板 18 条路由中至少覆盖 bootstrap / windows / library / entry 读改 / batch-delete / rebuild score / 异常 500 信封。
- 单测不联网、不读写 `~/.astrbot`，用 fake request/store。
- 命令：`python3 -m pytest tests/ -q`；门禁：`python3 tools/gate.py`（exit 0 = PASS）。
- 门禁 fail-closed：缺配置块/文件不合法即失败，不静默通过。

## 明确不做

- 不引入前端构建链/第三方 UI 框架；不新增路由别名双前缀以外的历史机制。
- 不做面板字段声明式生成器、不做契约计数冻结、不做 219 字段大表。
