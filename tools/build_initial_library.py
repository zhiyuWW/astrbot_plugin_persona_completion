#!/usr/bin/env python3
"""建初始库：扫描素材原目录 -> 全量重建（四层结构）-> devdata/library.db，并打印报告。

用法：
  python3 tools/build_initial_library.py [--src <目录>] [--db <文件>] [--dry-run]
"""
import argparse
import asyncio
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.rebuild_full import run_full  # noqa: E402
from core.store import LibraryStore  # noqa: E402

DEFAULT_SRC = os.environ.get("PERSONA_COMPLETION_SRC", "") or os.path.expanduser("~/Downloads/persona_materials")
DEFAULT_DB = os.path.join(ROOT, "devdata", "library.db")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", default=DEFAULT_SRC)
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    args.src = os.path.expanduser(args.src or "")
    if not args.src or not os.path.isdir(args.src):
        print("素材目录不存在：%s（用 --src 指定，或设置环境变量 PERSONA_COMPLETION_SRC）" % args.src)
        return 2
    if not args.dry_run and os.path.isfile(args.db):
        os.remove(args.db)
        for suffix in ("-wal", "-shm"):
            if os.path.isfile(args.db + suffix):
                os.remove(args.db + suffix)
    store = LibraryStore(args.db)
    try:
        report = asyncio.run(run_full(store, [args.src], apply=not args.dry_run))
    finally:
        store.close()
    print("== 重建报告 ==")
    print(json.dumps(report.get("summary") or report.get("report", {}).get("summary", {}),
                     ensure_ascii=False, indent=2))
    print("== 跳过 ==")
    print(json.dumps(report.get("skipped") or [], ensure_ascii=False))
    if report.get("distribution"):
        print("== 分布 ==")
        print(json.dumps(report["distribution"], ensure_ascii=False)[:4000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
