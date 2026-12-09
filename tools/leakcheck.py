#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""私有词泄漏门禁：扫描工作树全部文本文件与 Git 暂存区，命中即打印 file:line 并非零退出。

黑名单用「片段拼接」声明，避免本文件自身命中自己的检查；扩展时在 _TERM_FRAGMENTS
追加 (左片段, 右片段) 即可。用法：python3 tools/leakcheck.py（全 PASS 退出码 0）。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TERM_FRAGMENTS = [
    ("亲密", "互动指南"),
    ("语言", "自然化指南"),
    ("人格", "补完计划"),
    ("/Users/", "wt", "wang"),
    (".dsh-", "switchman"),
    ("wt", "wang"),
    ("CTOS-", "home"),
    ("mails.", "ccnu"),
    ("39827", "0090"),
    ("如烟", "大帝"),
    ("ledger-", "memory"),
    ("测试-", "ledger"),
    ("onebot-user:39827", "0090"),
]
BLACKLIST = tuple("".join(parts) for parts in _TERM_FRAGMENTS)
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", "dist", "node_modules"}
SKIP_SUFFIX = (".pyc", ".pyo", ".db", ".sqlite", ".sqlite3", ".zip", ".gz", ".tar",
               ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".woff", ".woff2",
               ".ttf", ".pdf", ".bin")


def scan_text(text):
    """返回 [(行号, 命中词, 行内容截断)]。"""
    hits = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for term in BLACKLIST:
            if term in line:
                hits.append((lineno, term, line.strip()[:120]))
    return hits


def iter_text_files(root=ROOT):
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(names):
            if name.startswith("."):
                continue
            path = os.path.join(base, name)
            if name.endswith(SKIP_SUFFIX):
                continue
            try:
                raw = open(path, "rb").read()
                yield path, raw.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue


def scan_tree(root=ROOT):
    found = []
    for path, text in iter_text_files(root):
        for lineno, term, line in scan_text(text):
            found.append((os.path.relpath(path, root), lineno, term, line))
    return found


def scan_staged(root=ROOT):
    found = []
    try:
        names = subprocess.run(["git", "-C", root, "diff", "--cached", "--name-only",
                                "--diff-filter=ACMRT"], capture_output=True, text=True).stdout.split()
    except OSError:
        return found
    for rel in names:
        if rel.endswith(SKIP_SUFFIX):
            continue
        blob = subprocess.run(["git", "-C", root, "show", ":" + rel], capture_output=True)
        try:
            text = blob.stdout.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, term, line in scan_text(text):
            found.append((rel, lineno, term, line))
    return found


def main():
    hits = scan_tree() + scan_staged()
    seen, out = set(), []
    for hit in hits:
        if hit in seen:
            continue
        seen.add(hit)
        out.append(hit)
    for rel, lineno, term, line in out:
        print("%s:%d: 命中私有词 %s | %s" % (rel, lineno, term, line))
    print("LEAKCHECK: %d 处命中" % len(out))
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main())
