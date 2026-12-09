#!/usr/bin/env bash
# 我来教你怎样开口插件安装脚本：把插件目录复制到 AstrBot 插件目录，并提示重启。
# 用法：bash tools/install.sh [目标插件目录]
set -euo pipefail

PLUGIN_NAME="astrbot_plugin_persona_completion"
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TARGET_BASE="${1:-$HOME/.astrbot/data/plugins}"
DEST="${TARGET_BASE}/$PLUGIN_NAME"

if [ ! -d "$TARGET_BASE" ]; then
  echo "目标目录不存在：$TARGET_BASE" >&2
  echo "请先确认 AstrBot 插件目录（默认 ~/.astrbot/data/plugins）。" >&2
  exit 1
fi

echo "源目录：$SRC_DIR"
echo "目标：$DEST"
mkdir -p "$DEST"

# 只复制运行所需文件，避免把测试缓存带过去；devdata/library.db 是初始提示词库，必须随插件发布
# （插件首次启动、数据目录为空时由 core/bootstrap.py 用它初始化，否则面板提示词库是空的）
# 逐项按相对路径复制，保留 tools/ 等子目录结构（此前直接 cp 到 $DEST 会把子目录文件摊平到根）
for item in main.py metadata.yaml _conf_schema.json requirements.txt README.md AGENTS.md core pages docs prompts tools/install.sh tools/docmap.py devdata; do
  src="$SRC_DIR/$item"
  [ -e "$src" ] || continue
  mkdir -p "$DEST/$(dirname "$item")"
  if [ -d "$src" ]; then
    cp -R "$src/." "$DEST/$item/"
  else
    cp "$src" "$DEST/$item"
  fi
done

find "$DEST" -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$DEST" -name "*.pyc" -delete 2>/dev/null || true

echo "已复制到：$DEST"
echo "下一步：在 AstrBot 仪表盘「插件」页重载或重启 AstrBot，然后从侧栏进入「我来教你怎样开口」面板。"
