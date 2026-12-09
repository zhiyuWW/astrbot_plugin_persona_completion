# 第三方组件与许可说明

本文件说明本仓库（`astrbot_plugin_persona_completion`）中第三方代码与依赖的来源。核查日期：2026-12-08。

## 结论

- **本仓库不包含任何 vendored（随源码复制）的第三方源码。**
- **运行时没有第三方 Python 依赖**：`core/` 与 `main.py` 只使用 Python 标准库（`sqlite3`、`asyncio`、`json`、`hashlib`、`pathlib` 等），以及宿主 AstrBot 提供的接口。
- **`numpy` 为可选加速**：`core/recall.py` 尝试导入 `numpy` 计算余弦相似度；缺失时自动退回纯 Python 实现，插件照常工作。本仓库不分发 `numpy`。
- **前端无第三方库**：`pages/persona_completion/` 为原生 HTML + ES Module + CSS，不引用 CDN、npm 包或第三方 UI 框架。
- **模型与 provider 由宿主提供**：embedding / rerank / decision / 文本生成能力均来自用户在 AstrBot 中配置的 provider，本仓库不捆绑模型、不下载模型、不调用外部网络。

## 与其它 AstrBot 插件的协作

- 本插件可从已安装的陪伴插件（`astrbot_plugin_private_companion`）**只读**获取窗口清单：优先使用其运行期实例接口，失败时以 SQLite `mode=ro` 读取，再失败则退回面板手动列表。读取的是对方数据，不复制对方代码，也不写入对方数据库。
- 该协作属于努力兼容（best-effort），不构成对第三方插件内部结构或接口的兼容承诺。

## 素材内容

- 用户导入的提示词素材由使用者自行提供，**不随本仓库分发**。仓库与安装包中不包含任何用户素材正文。

## 本项目的许可

本仓库以 [MIT](LICENSE) 许可发布，版权人：知鱼。
