#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""代码地图生成器（docmap）：扫描运行期源码，刷新 docs/CODE-MAP.md 的地图区。

用法：
  python3 tools/docmap.py            # 重新生成地图区（区外文字保留）
  python3 tools/docmap.py --check    # 只校验；与磁盘不一致时打印差异并以 1 退出
  python3 tools/docmap.py --stdout   # 只把生成的地图区打印到标准输出，不写文件

仅标准库；地图区内容完全确定性（不含时间戳/绝对路径），可直接用于门禁。
职责文案只取自模块 docstring 或首个注释，取不到写「（未标注）」，不编造。
路由清单解析 PanelApi._ROUTE_SPEC（含与 TidyRoutesMixin.EXTRA_ROUTES 的字符串拼接），
解析数少于 MIN_ROUTES 时直接失败，避免「生成与校验同源」造成的自洽假绿。
"""
from __future__ import annotations

import ast
import difflib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 目录树根标签固定为插件目录名，不随 checkout 目录名变化（否则换个目录名 docmap --check 必失败）。
ROOT_LABEL = "astrbot_plugin_persona_completion"
MAP_PATH = os.path.join(ROOT, "docs", "CODE-MAP.md")
BEGIN = "<!-- docmap:begin -->"
END = "<!-- docmap:end -->"
CORE_DIR = "core"
PANEL_API_PATH = os.path.join(ROOT, CORE_DIR, "panel_api.py")
PANEL_TIDY_PATH = os.path.join(ROOT, CORE_DIR, "panel_tidy.py")
# 路由解析下限：_ROUTE_SPEC 27 条 + TidyRoutesMixin.EXTRA_ROUTES 9 条 = 36 条。
# 新增路由无需改这里；删除路由时必须同步下调，否则 docmap 会失败提醒。
MIN_ROUTES = 36
PAGES_DIR = os.path.join("pages", "persona_completion")
TREE_ENTRIES = ("main.py", "metadata.yaml", "_conf_schema.json", "core", "pages", "tools", "docs")
MAX_DIFF_LINES = 80


def _read(path):
    """读 UTF-8 文本；失败返回空串（不抛）。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _count_lines(text):
    return 0 if not text else text.count("\n") + (0 if text.endswith("\n") else 1)


def _rel(path):
    return os.path.relpath(path, ROOT).replace(os.sep, "/")


def _files_in(rel_dir, suffix=""):
    """目录下的直接子文件（按名排序，不递归）。"""
    full = os.path.join(ROOT, rel_dir)
    try:
        names = sorted(os.listdir(full))
    except OSError:
        return []
    return [os.path.join(full, name) for name in names
            if os.path.isfile(os.path.join(full, name)) and name.endswith(suffix)]


def _runtime_files():
    """运行期文件：main.py + core/*.py。"""
    files = [os.path.join(ROOT, "main.py")] if os.path.isfile(os.path.join(ROOT, "main.py")) else []
    return files + _files_in(CORE_DIR, ".py")


def _page_children():
    return [(os.path.basename(path), []) for path in _files_in(PAGES_DIR)]


def _tree_children(rel_dir):
    """目录树子节点；pages/ 只展开 persona_completion/。"""
    if rel_dir == "pages":
        return [("persona_completion/", _page_children())]
    names = [os.path.basename(path) for path in _files_in(rel_dir)]
    if rel_dir == "docs" and "CODE-MAP.md" not in names:
        names = sorted(names + ["CODE-MAP.md"])
    return [(name, []) for name in names]


def _tree_lines():
    """生成目录树（仅结构，不含行数，避免 CODE-MAP 自引用）。"""
    out = [ROOT_LABEL + "/"]
    entries = []
    for name in TREE_ENTRIES:
        full = os.path.join(ROOT, name)
        if os.path.isfile(full):
            entries.append((name, []))
        elif os.path.isdir(full):
            entries.append((name + "/", _tree_children(name)))
    for idx, (name, children) in enumerate(entries):
        last = idx == len(entries) - 1
        out.append(("└── " if last else "├── ") + name)
        prefix = "    " if last else "│   "
        for sub_idx, (child, grand) in enumerate(children):
            sub_last = sub_idx == len(children) - 1
            out.append(prefix + ("└── " if sub_last else "├── ") + child)
            if grand:
                sub_prefix = prefix + ("    " if sub_last else "│   ")
                for g_idx, (gname, _kind) in enumerate(grand):
                    g_last = g_idx == len(grand) - 1
                    out.append(sub_prefix + ("└── " if g_last else "├── ") + gname)
    return out


def _module_symbols(tree):
    """顶层公开符号 ≤6；唯一类时补充其公开方法（形如 Class.method）。"""
    classes = [n for n in tree.body
               if isinstance(n, ast.ClassDef) and not n.name.startswith("_")]
    funcs = [n for n in tree.body
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
             and not n.name.startswith("_")]
    names = [n.name for n in classes] + [n.name for n in funcs]
    if len(names) == 1 and classes:
        owner = classes[0].name
        methods = [m.name for m in classes[0].body
                   if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and not m.name.startswith("_")]
        names = names + ["%s.%s" % (owner, name) for name in methods]
    return names[:6] or ["—"]


def _responsibility(path, tree):
    """职责一句话：模块 docstring 首个非空行 → 首个注释行 → （未标注）。"""
    doc = ast.get_docstring(tree, clean=True) or ""
    for line in doc.splitlines():
        line = line.strip()
        if line:
            return line
    for line in _read(path).splitlines()[:40]:
        line = line.strip()
        if line.startswith("#") and "coding" not in line and not line.startswith("#!"):
            return line.lstrip("#").strip() or "（未标注）"
    return "（未标注）"


def _module_row(path):
    """单个运行期文件一行（解析失败时只报行数，不编造符号）。"""
    rel = _rel(path)
    text = _read(path)
    try:
        tree = ast.parse(text, filename=rel)
        duty = _responsibility(path, tree)
        symbols = "、".join(_module_symbols(tree))
    except (SyntaxError, ValueError):
        duty, symbols = "（解析失败）", "—"
    return "| `%s` | %d | %s | %s |" % (rel, _count_lines(text),
                                                duty.replace("|", "\\|"),
                                                symbols.replace("|", "\\|"))


def _plugin_name():
    """从 core/constants.py 读 PLUGIN_NAME（用于推导面板路由前缀）。"""
    tree = ast.parse(_read(os.path.join(ROOT, CORE_DIR, "constants.py")))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if getattr(target, "id", "") == "PLUGIN_NAME":
                    try:
                        return str(ast.literal_eval(node.value))
                    except (ValueError, TypeError):
                        return ""
    return ""


def _str_value(node, consts):
    """把字符串常量表达式求值成 str；无法静态解析时返回 None（不猜）。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _str_value(node.left, consts)
        right = _str_value(node.right, consts)
        return left + right if left is not None and right is not None else None
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    if isinstance(node, ast.Attribute):
        return consts.get(node.attr)
    return None


def _class_strings(path, class_name):
    """类体内的字符串常量 {名字: 文本}，供解析 Class.CONST 形式的拼接。"""
    try:
        tree = ast.parse(_read(path))
    except SyntaxError:
        return {}
    out = {}
    for node in tree.body:
        if not (isinstance(node, ast.ClassDef) and node.name == class_name):
            continue
        for item in node.body:
            if isinstance(item, ast.Assign) and len(item.targets) == 1:
                name = getattr(item.targets[0], "id", "")
                value = _str_value(item.value, out)
                if name and value is not None:
                    out[name] = value
    return out


def _route_spec():
    """解析 PanelApi._ROUTE_SPEC，连同类内字符串常量拼接（如 TidyRoutesMixin.EXTRA_ROUTES）。"""
    try:
        tree = ast.parse(_read(PANEL_API_PATH))
    except SyntaxError:
        return ""
    consts = _class_strings(PANEL_TIDY_PATH, "TidyRoutesMixin")
    for node in tree.body:
        if not (isinstance(node, ast.ClassDef) and node.name == "PanelApi"):
            continue
        for item in node.body:
            if not (isinstance(item, ast.Assign)
                    and getattr(item.targets[0], "id", "") == "_ROUTE_SPEC"):
                continue
            value = _str_value(item.value, consts)
            if value is not None:
                return value
            raise SystemExit("docmap：无法静态解析 PanelApi._ROUTE_SPEC；"
                             "请只用字符串字面量、隐式拼接或类内字符串常量拼接")
    return ""


def _routes():
    """面板路由行：(方法, 注册 URL, 处理函数, 说明)；少于 MIN_ROUTES 直接失败。"""
    spec = _route_spec()
    prefix = "/" + _plugin_name() + "/panel"
    rows = []
    for item in spec.split("|"):
        parts = item.split()
        if len(parts) >= 4:
            rows.append((parts[1], prefix + parts[0], parts[2], parts[3]))
    if len(rows) < MIN_ROUTES:
        raise SystemExit("docmap：只解析到 %d 条面板路由，少于下限 %d 条；"
                         "检查 _ROUTE_SPEC 的拼接是否被静态解析完整" % (len(rows), MIN_ROUTES))
    return rows


def _stats_section(files):
    """统计：运行期文件数/总行数 + 目录行数表。"""
    runtime_lines = sum(_count_lines(_read(path)) for path in files)
    pages = _files_in(PAGES_DIR)
    pages_lines = sum(_count_lines(_read(path)) for path in pages)
    out = ["## 1. 统计", "",
           "- 运行期文件：%d 个（main.py + core/*.py），共 %d 行。" % (len(files), runtime_lines),
           "- 面板文件：%d 个（pages/persona_completion/），共 %d 行。" % (len(pages), pages_lines),
           "- 目录行数（docs/ 为文档目录，不计入代码行数，避免 CODE-MAP.md 自引用）：", "",
           "| 目录 | 文件数 | 行数 |", "| --- | ---: | ---: |"]
    groups = [("main.py", [os.path.join(ROOT, "main.py")]), ("core/", _files_in(CORE_DIR, ".py")),
              ("pages/persona_completion/", pages), ("tools/", _files_in("tools")),
              ("tests/", _files_in("tests", ".py"))]
    for name, group in groups:
        group = [path for path in group if os.path.isfile(path)]
        out.append("| %s | %d | %d |" % (name, len(group),
                                         sum(_count_lines(_read(path)) for path in group)))
    return out


def _module_section(files):
    out = ["", "## 2. 模块表（运行期文件）", "",
           "| 路径 | 行数 | 职责一句话 | 关键公开符号（≤6） |", "| --- | ---: | --- | --- |"]
    out += [_module_row(path) for path in files]
    return out


def _route_section():
    rows = _routes()
    if not rows:
        raise SystemExit("docmap：未能从 core/panel_api.py 的 PanelApi._ROUTE_SPEC 解析到路由")
    out = ["", "## 3. 目录树", "", "~~~text", *_tree_lines(), "~~~", "",
           "## 4. 面板路由清单（自动解析 _ROUTE_SPEC + TidyRoutesMixin.EXTRA_ROUTES，共 %d 条）" % len(rows), "",
           "注册路径 = ROUTE_PREFIX + 后缀；宿主实际挂载前缀为",
           "/api/v1/plugins/extensions/<插件名>（新）或 /api/plug/<插件名>（旧前缀兼容）。", "",
           "| 方法 | 注册路径 | 处理函数 | 说明 |", "| --- | --- | --- | --- |"]
    for method, url, handler, desc in rows:
        out.append("| %s | `%s` | `%s` | %s |"
                   % (method, url, handler, desc.replace("|", "\\|")))
    return out


def build_map():
    """生成地图区正文（不含起止标记）。"""
    files = _runtime_files()
    sections = _stats_section(files) + _module_section(files) + _route_section()
    return "\n".join(sections).strip("\n")


HEADER = """# 代码地图（CODE-MAP）

> 本文件由 `tools/docmap.py` 自动生成，**勿手改地图区**。
> 地图区由 docmap:begin 与 docmap:end 两个 HTML 注释标记界定；区外说明文字可手工编辑。
> 刷新：`python3 tools/docmap.py`；一致性校验：`python3 tools/docmap.py --check`（门禁同款）。
> 地图内容不含时间戳，--check 只比较生成区，因此可在门禁中稳定复现。

"""


def _new_file_text(body):
    header = HEADER.replace("`", chr(96))
    return header + BEGIN + "\n" + body + "\n" + END + "\n"


def _split_map(text):
    """拆出 (区前, 区正文, 区后)；标记缺失/顺序错误返回 None。"""
    start = text.find(BEGIN)
    stop = text.find(END, start + len(BEGIN)) if start >= 0 else -1
    if start < 0 or stop < 0:
        return None
    before = text[:start]
    after = text[stop + len(END):]
    return before, text[start + len(BEGIN):stop].strip("\n"), after


def _check(body):
    """--check：与磁盘一致返回 0，不一致打印差异返回 1。"""
    text = _read(MAP_PATH)
    if not text:
        print("docmap --check：缺少 %s（先运行 python3 tools/docmap.py）" % _rel(MAP_PATH))
        return 1
    parts = _split_map(text)
    if parts is None:
        print("docmap --check：%s 缺少 docmap 起止标记" % _rel(MAP_PATH))
        return 1
    old = parts[1]
    if old == body:
        print("docmap --check：CODE-MAP 与源码一致（运行期文件 %d 个）" % len(_runtime_files()))
        return 0
    diff = list(difflib.unified_diff(old.splitlines(), body.splitlines(),
                                     "docs/CODE-MAP.md（磁盘）", "docmap（生成）",
                                     lineterm="", n=2))
    print("docmap --check：CODE-MAP 与源码不一致，请运行 python3 tools/docmap.py 刷新")
    for line in diff[:MAX_DIFF_LINES]:
        print(line)
    if len(diff) > MAX_DIFF_LINES:
        print("...（差异过长，已截断，共 %d 行）" % len(diff))
    return 1


def _write(body):
    """写入地图区：已有文件只替换区内容，区外文字原样保留。"""
    text = _read(MAP_PATH)
    body = body.replace("`", chr(96))
    if not text:
        os.makedirs(os.path.dirname(MAP_PATH), exist_ok=True)
        with open(MAP_PATH, "w", encoding="utf-8") as fh:
            fh.write(_new_file_text(body))
        return 0
    parts = _split_map(text)
    if parts is None:
        print("docmap：%s 已存在但缺少地图区标记，拒绝覆盖" % _rel(MAP_PATH))
        return 1
    before, _old, after = parts
    content = before + BEGIN + "\n" + body + "\n" + END + after
    with open(MAP_PATH, "w", encoding="utf-8") as fh:
        fh.write(content)
    print("docmap：已刷新 %s（运行期文件 %d 个，路由 %d 条）"
          % (_rel(MAP_PATH), len(_runtime_files()), len(_routes())))
    return 0


def main(argv):
    """命令行入口：默认刷新；--check 校验；--stdout 只打印。"""
    flags = set(argv[1:])
    unknown = flags - {"--check", "--stdout"}
    if unknown:
        print("docmap：未知参数 %s" % " ".join(sorted(unknown)))
        return 2
    body = build_map()
    if "--stdout" in flags:
        print((BEGIN + "\n" + body + "\n" + END).replace("`", chr(96)))
        return 0
    if "--check" in flags:
        return _check(body.replace("`", chr(96)))
    return _write(body)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
