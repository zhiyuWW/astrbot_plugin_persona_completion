#!/usr/bin/env python3
"""项目门禁（SPEC §10）：py_compile → pytest → JSON/行数/命名/注入/sqlite 静态检查 → 私有词泄漏扫描。

用法：<宿主 AstrBot 后端 Python> tools/gate.py（如 <AstrBot安装目录>/backend/python/bin/python3）
全 PASS 退出码 0，任一 FAIL 退出码 1。
"""
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
BANNED_SEGMENTS = {"legacy", "old", "v2", "copy", "tmp", "backup", "test1", "_bak"}
BANNED_NAME = re.compile(r"^(legacy|old|v2|copy|tmp|backup|test1|_bak)[_A-Za-z0-9]*$", re.I)
# v33 注入库备份引擎（任务书指定命名）：仅放行 core 下两个存储层模块，其余 backup 命名仍禁用
ALLOWED_BACKUP_MODULES = {"core/backup.py", "core/backup_store.py"}
SKIP_DIRS = {"__pycache__", ".git", "devdata", "pages"}
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (("：" + detail) if detail else ""))
    return ok


def py_files():
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in names:
            if name.endswith(".py"):
                yield os.path.join(base, name)


def main():
    files = sorted(py_files())
    failed = subprocess.run([PY, "-m", "py_compile"] + files, capture_output=True, text=True)
    check("py_compile 全部通过", failed.returncode == 0, failed.stderr.strip()[:800])
    pytest = subprocess.run([PY, "-m", "pytest", "-q"], cwd=ROOT, capture_output=True, text=True)
    tail = (pytest.stdout or "").strip().splitlines()[-1:] or [""]
    check("pytest 通过", pytest.returncode == 0, tail[0][:200])
    try:
        schema = json.load(open(os.path.join(ROOT, "_conf_schema.json"), encoding="utf-8"))
        ok_json = isinstance(schema, dict) and bool(schema)
    except (OSError, ValueError) as exc:
        schema, ok_json = None, False
        check("_conf_schema.json 合法", False, str(exc))
    if schema is not None:
        check("_conf_schema.json 合法", ok_json)
    meta = os.path.join(ROOT, "metadata.yaml")
    check("metadata.yaml 存在且含 name", os.path.isfile(meta) and "name" in open(meta, encoding="utf-8").read())
    long_files = []
    for path in files:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = sum(1 for _ in fh)
        if lines > 400:
            long_files.append("%s:%d" % (os.path.relpath(path, ROOT), lines))
    check("单文件 ≤400 行", not long_files, ", ".join(long_files[:6]))
    bad_names = []
    for path in files:
        rel = os.path.relpath(path, ROOT)
        parts = rel.replace("\\", "/").split("/")
        if any(part.lower() in BANNED_SEGMENTS for part in parts):
            bad_names.append(rel)
        if BANNED_NAME.match(os.path.splitext(parts[-1])[0]) and rel not in ALLOWED_BACKUP_MODULES:
            bad_names.append(rel)
    check("无禁用命名", not bad_names, ", ".join(bad_names[:6]))
    system_prompt = []
    for path in files:
        rel = os.path.relpath(path, ROOT).replace("\\", "/")
        if not (rel.startswith("core/") or rel == "main.py"):
            continue
        text = open(path, encoding="utf-8", errors="replace").read()
        if re.search(r"system_prompt\s*(\+|)=[^=]", text):
            system_prompt.append(rel)
    check("无 system_prompt 赋值", not system_prompt, ", ".join(system_prompt))
    sqlite_files = []
    for path in files:
        rel = os.path.relpath(path, ROOT).replace("\\", "/")
        if not rel.startswith("core/"):
            continue
        text = open(path, encoding="utf-8", errors="replace").read()
        if "import sqlite3" in text or "sqlite3.connect" in text:
            sqlite_files.append(rel)
    allowed = {"core/store.py", "core/store_sections.py", "core/identity.py"}
    check("直连 sqlite 仅限 store/identity", set(sqlite_files) <= allowed, ", ".join(sorted(sqlite_files)))
    identity = os.path.join(ROOT, "core", "identity.py")
    if os.path.isfile(identity):
        text = open(identity, encoding="utf-8", errors="replace").read()
        check("identity sqlite 只读(mode=ro)", "mode=ro" in text)
    leak_script = os.path.join(ROOT, "tools", "leakcheck.py")
    leak = subprocess.run([PY, leak_script], cwd=ROOT, capture_output=True, text=True)
    leak_tail = ((leak.stdout or "").strip().splitlines()[-1:] or [""])[0]
    check("无私有词泄漏", leak.returncode == 0, leak_tail[:200])
    map_script = os.path.join(ROOT, "tools", "docmap.py")
    map_check = subprocess.run([PY, map_script, "--check"], cwd=ROOT, capture_output=True, text=True)
    map_tail = ((map_check.stdout or "").strip().splitlines()[-1:] or [""])[0]
    check("CODE-MAP 与源码一致", map_check.returncode == 0, map_tail[:200])
    total = len(results)
    passed = sum(1 for _n, ok, _d in results if ok)
    print("\nGATE: %d/%d PASS" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
