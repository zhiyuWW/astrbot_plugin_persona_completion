# 贡献指南

感谢你愿意改进「我来教你怎样开口」。提交代码前请先读 [docs/README.md](docs/README.md)（文档权威范围）与 [docs/SPEC.md](docs/SPEC.md)（冻结接口契约）。

## 开发环境

- **宿主**：AstrBot >= 4.29.0，插件目录通常位于 `<AstrBot>/data/plugins/`。
- **Python**：3.10+。macOS 上 AstrBot 自带解释器，路径示例：

  ```bash
  <AstrBot 安装目录>/Contents/Resources/backend/python/bin/python3 -V
  ```

  Linux / Windows 请用你安装 AstrBot 时的后端 Python 解释器替换。
- **pytest**：部分发行版的后端 Python 自带 pytest；若没有，任选一种安装方式后重跑：

  ```bash
  # 直接装进宿主解释器（可能需要写权限）
  <AstrBot 安装目录>/Contents/Resources/backend/python/bin/python3 -m pip install pytest

  # 或装到独立目录，用 PYTHONPATH 挂载，避免污染宿主环境
  python3 -m pip install --target <临时目录>/pytest-deps pytest
  PYTHONPATH=<临时目录>/pytest-deps <AstrBot 安装目录>/Contents/Resources/backend/python/bin/python3 -m pytest tests/ -q
  ```

- **离线测试**：测试使用 fake event / request / store，不联网、不读写宿主真实的 `plugin_data` 目录，请在联网受限环境下也能跑通。

## 门禁脚本（tools/）

按以下顺序跑，全绿才算完成：

1. `python3 tools/docmap.py` —— 刷新 `docs/CODE-MAP.md` 的生成区（改过代码后必须跑）。
2. `<宿主 python> -m pytest tests/ -q` —— 全量单测。
3. `<宿主 python> tools/gate.py` —— 项目门禁，依次检查：全量 `py_compile` → pytest → `metadata.yaml` / `_conf_schema.json` 合法 → 单文件 ≤400 行 → 无禁用命名 → 无 `system_prompt` 赋值 → 直连 sqlite 仅限存储/身份模块 → `tools/docmap.py --check` 一致。退出码 0 = PASS。
4. `bash tools/package.sh` —— 需要验证打包时再跑，产物在 `dist/`。
5. `python3 tools/build_initial_library.py [--src <素材目录>] [--db <文件>]` —— 仅在需要重建随包初始库时使用；普通 PR 不需要。

## 代码规范

- **中文**用于注释、日志、面板文案与文档；标识符、路由、字段名用英文。
- **单文件 ≤400 行**；函数建议 ≤60 行、嵌套 ≤4 层。
- 禁用命名（文件名/模块名子串，不区分大小写）：`legacy`、`old`、`v2`、`copy`、`tmp`、`backup`、`test1`、`_bak`。备份模块 `core/backup.py` 与 `core/backup_store.py` 是唯一豁免。
- **分层单向依赖**：`main.py` → `core/*`；`core/` 不得反向 import `main` 或 `panel_api`；`pages/` 只通过 REST API 访问数据。
- **注入硬约束**：只追加 `req.extra_user_content_parts` 中带 `persona_completion_v1` 标记的临时块（`mark_as_temp()`），**禁止赋值或修改 `req.system_prompt`**，只能删除自己标记的 part。
- **注入路径零额外 LLM 调用**：默认 `injection.cot_mode=template`，注入链路不调用任何文本 provider；新增模型调用必须显式开关、可降级、失败不影响主回复。
- **面板不使用 `window.confirm` / `window.alert`**：确认与提示一律走页面内的确认 UI 与 toast，避免被宿主 iframe 拦截。
- 外部 SQLite 一律 `mode=ro` + TTL 缓存 + 失败降级并记录原因；不写对方数据库。
- 任何核心模块异常只降级、写日志，**不得让插件加载失败或打断主回复**。
- 改代码后同步文档：行为变化写 `docs/CHANGELOG.md`（只追加），契约变化同步 `docs/SPEC.md`。

## 提交 PR

1. Fork 本仓库，从 `main` 切出语义化分支（如 `fix/import-dedupe`）。
2. 小步提交，提交信息说明「为什么改」；不要提交 `dist/`、`devdata/*.db`、`__pycache__`、本机数据目录。
3. 提交前跑完上面第 1-3 步，并在 PR 描述里贴出门禁结果。
4. PR 描述请包含：改动目的、影响面（是否改配置 / 路由 / 数据表）、验证方式（命令与结果）、截图（涉及面板时）。
5. 涉及注入通道、鉴权、数据迁移、外部插件联动的改动请单独 PR，并说明回滚方式。

## 反馈问题

请提供四要素，缺少时很难定位：

1. **插件版本**（面板左下角或 `metadata.yaml` 中的 `version`）。
2. **发生时间**（尽量精确到分钟，便于对齐日志）。
3. **相关页面 / 操作**（哪个标签页、点了什么、期望与实际结果）。
4. **脱敏日志**（诊断页导出的最近 turn_logs、AstrBot 插件日志）；请先删除账号 ID、昵称、本机路径、素材正文等隐私信息，**不要上传完整数据库**。
