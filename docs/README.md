# 文档索引（docs/README.md）

> 本文件是**文档体系入口**：说明每份文档的权威范围、阅读顺序与维护规则。
> 开工顺序固定为：本文件 → `docs/DESIGN.md` → `docs/CODE-MAP.md`。

## 1. 文档清单与权威范围

| 文档 | 权威范围（以它为准的部分） | 维护方式 |
|---|---|---|
| `docs/SPEC.md` | **冻结接口契约**：目标接口、数据模型、表结构、导入/重建/流水线规格、配置项、路由清单、验收口径 | 手写；契约变更时同步，改前先确认影响面 |
| `docs/ARCHITECTURE.md` | **结构约束**：分层与依赖方向、门禁阈值、命名禁令、面板契约、测试与门禁说明 | 手写；分层/依赖变化时更新 |
| `docs/DESIGN.md` | **现阶段实现（as-built）**：模块现状、存储实现细节、导入/重建/流水线实际行为、面板双通道、安全默认值、维护规程、未验证清单 | 手写；代码行为变化时同步（见该文 §7） |
| `docs/CODE-MAP.md` | **自动生成代码地图**：统计、运行期模块表、目录树、面板路由清单 | 由 `tools/docmap.py` 生成；**地图区禁止手改**，区外说明可手改 |
| `docs/STANDARDS.md` | **规范**：命名禁令、行数/函数/嵌套阈值、分层依赖、硬规则、测试要求 | 手写；规范调整时更新（注意与 gate 联动） |
| `docs/CHANGELOG.md` | **变更日志**：按日期记录用户可见/行为变化 | **只追加，不改旧条目** |
| `docs/README.md` | 本文件：文档索引、阅读顺序、权威边界、维护规则 | 手写；新增/删除文档时更新 |

## 2. 阅读顺序（新人 / 新会话开工）

1. `docs/README.md`（本文件，先知道「哪份文档说了算」）
2. `docs/DESIGN.md`（现阶段代码怎么设计、现状与坑在哪）
3. `docs/CODE-MAP.md`（文件/行数/符号/路由分布，快速定位）
4. `docs/SPEC.md`（要做接口级改动时读对应小节）
5. `docs/ARCHITECTURE.md`（分层约束与门禁规则）
6. `docs/STANDARDS.md`（写代码前确认规范）
7. `docs/CHANGELOG.md`（了解最近改了什么、为何改）

> 只读代码、不做契约变更时，1–3 步足够；要改接口/配置/存储时必须补 4–7 步。

## 3. 冲突时谁说了算

1. **已实现的运行时行为**与测试：以 `core/` 代码 + `tests/` 通过结果为准；
2. 文档之间：`docs/SPEC.md`（契约）> `docs/DESIGN.md`（现状）> 其余说明性文档；
3. 发现文档与代码不一致时：**不猜**，先按代码修正 `DESIGN.md` 并标注差异，再决定是改代码还是改契约（契约变更需同步 `SPEC.md`）。

## 4. 维护规则

- **改代码后**：运行 `python3 tools/docmap.py` 刷新 `docs/CODE-MAP.md`，且 `python3 tools/docmap.py --check` 必须退出码 0（门禁已包含该项）。
- **契约/接口变更**（路由、字段、数据表、配置项）：同步 `docs/SPEC.md` 与 `docs/DESIGN.md` 对应小节；路由清单由 docmap 自动更新，无需手写。
- **docmap 路由解析口径**：同时解析 `PanelApi._ROUTE_SPEC` 与 `TidyRoutesMixin.EXTRA_ROUTES` 的字符串拼接；解析出的路由少于 33 条时 docmap 直接失败（防止只读到一段却「自洽通过」）。新增路由无需改下限，删除路由须同步下调。
- **功能变更**：在 `docs/CHANGELOG.md` **追加**新条目（`## 日期 · 标题` + 要点），不修改历史条目。
- **新增文档**：必须在本文件 §1 表格登记，并同步本文件 §1 表格的阅读顺序（如涉及）。
- **禁止**手改 `docs/CODE-MAP.md` 地图区（`docmap:begin` 与 `docmap:end` 之间）。
- 文档一律简体中文；篇幅上限参照 `docs/STANDARDS.md`（单文件 ≤ 400 行）。

## 5. 常用命令

~~~bash
python3 tools/docmap.py            # 刷新 CODE-MAP 地图区
python3 tools/docmap.py --check    # 校验地图区与源码一致（不一致 → 退出码 1）
python3 tools/docmap.py --stdout   # 只打印生成区，不写文件
python3 -m pytest tests/ -q        # 全量单测
python3 tools/gate.py             # 项目门禁（PASS 才算完成）
~~~
